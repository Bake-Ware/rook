"""The event bus (J2): one bus; an event is a name and a JSON payload.

Sources: hub state changes (worker.online, worker.offline, token.used), the
schedule, webhooks, agents (the event.emit hub cap) and workers (the `event`
protocol message). worker.offline comes as soon as a worker's link closes (brief
51), or when a linked worker misses three heartbeats (H3). Every event is journaled
(J8), except token.used for now (see the pull request). Each event is matched
against the jobs (jobs.py).

`emit` only queues the event, so any code may call it, even while holding the
hub's lock. One task, started with the hub, journals each event in order and
starts the runs of the jobs it matches. A second task wakes every second to
notice workers that have missed three heartbeats (H3), schedules that are due,
and device status polls that are due (D6, devices.py).
"""

import asyncio
import collections
import json
import logging

from aiohttp import web

from . import caps, devices, jobs, unkept
from .errors import HubError

TICK = 1.0  # seconds between looks at heartbeats and schedules

log = logging.getLogger(__name__)  # rook_hub.events: where an event that could not be handled is reported


class Events:
    def __init__(self, hub):
        self.hub = hub
        self._queue = collections.deque()
        self._wake = None        # an asyncio.Event while running
        self._tasks = set()
        self._online = {}        # workers the hub has seen come online and not yet go offline -> event payload
        self._last_tick = None
        self.kept = {}           # persistent job GUID -> its kept call: run, since, the pause after a failure (jobs.keep)

    def emit(self, name, payload, *, user=None, token=None, worker=None, journal=True, unkept=None):
        """Put an event on the bus. Never blocks and never touches the database. `unkept` is, for the
        completion of a job whose cap returns file contents, the field that holds them (unkept.py)."""
        self._queue.append({"name": name, "payload": payload, "user": user, "token": token,
                            "worker": worker, "journal": journal, "unkept": unkept})
        if self._wake is not None:
            self._wake.set()

    # --------------------------------------------------------- running

    def start(self):
        self._wake = asyncio.Event()
        self._wake.set()
        self._last_tick = self.hub.clock()
        for loop in (self._dispatch(), self._watch()):
            self._spawn(loop)
        jobs.keep(self.hub)      # persistent jobs start as the hub starts serving

    async def stop(self):
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._wake = None

    def _spawn(self, coroutine):
        task = asyncio.get_running_loop().create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _dispatch(self):
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._queue:
                event = self._queue.popleft()
                try:
                    if event["journal"]:
                        self._journal(event)
                    for job in jobs.matching(self.hub, event):
                        self._spawn(jobs.run(self.hub, job, event))
                except Exception:   # this event is lost; the bus goes on with the next one
                    log.exception("Event %r could not be handled", event["name"])

    def _journal(self, event):
        payload, job, run = event["payload"], None, None
        if event["name"] in jobs.COMPLETIONS:     # anyone may emit these names: assume nothing of the payload
            if "result" in payload:               # never journal a usable token a hub cap returned
                payload = dict(payload, result=caps.for_journal(payload["result"]))
                if event["unkept"] is not None:
                    payload["result"] = unkept.kept(payload["result"], event["unkept"])
            job, run = (value if isinstance(value, str) else None for value in (payload.get("job"), payload.get("run")))
        with self.hub._lock, self.hub._db:
            self.hub._journal("event", (event["user"], event["token"]), event["worker"],
                              {"event": event["name"], "payload": payload}, job=job, run=run)

    async def _watch(self):
        while True:
            await asyncio.sleep(TICK)
            self.tick()

    def tick(self):
        """Look at the clock: emit worker.offline for workers that missed three
        heartbeats (H3), and a schedule event for each schedule that came due."""
        now, last = self.hub.clock(), self._last_tick
        self._last_tick = now
        for guid in list(self._online):
            record = self.hub.get_worker(guid)
            if not record["online"]:
                del self._online[guid]
                self.emit("worker.offline", _worker(record), worker=guid)
        for spec in jobs.schedules(self.hub) if last is not None else ():   # a first look has nothing behind it
            if jobs.schedule_due(spec, last, now):
                self.emit("schedule", {"schedule": spec})
        for device in devices.due(self.hub, now):       # device status polls (D6)
            self._spawn(devices.poll(self.hub, device))
        jobs.keep(self.hub)      # persistent jobs whose call is not running start again

    def heartbeat(self, record):
        """A worker heartbeated: worker.online if it was not online before."""
        online = record["guid"] in self._online
        self._online[record["guid"]] = _worker(record)
        if not online:
            self.emit("worker.online", _worker(record), worker=record["guid"])

    def unlinked(self, guid):
        """A worker's link closed: worker.offline at once if it was online (brief 51). The payload is
        the one from its last heartbeat, so this reads nothing from the database."""
        payload = self._online.pop(guid, None)
        if payload is not None:
            self.emit("worker.offline", payload, worker=guid)


def _worker(record):
    return {"worker": record["guid"], "worker_moniker": record["moniker"], "name": record["name"]}


# ------------------------------------------------------------------ webhooks

def add_routes(app, hub):
    async def webhook(request):
        """`POST /webhook` with a webhook token: the body becomes a `webhook` event (J2)."""
        header = request.headers.get("Authorization", "")
        try:
            if not header.startswith("Bearer ") or not header[7:].strip():
                raise HubError("token_missing", "The webhook needs a webhook token.",
                               "Send the header \"Authorization: Bearer <token>\" with a webhook token from this hub.")
            with hub._lock, hub._db:
                user, token = hub.auth.use(header[7:].strip(), "webhook")
                moniker = hub._moniker(token)
        except HubError as e:
            status = 403 if e.message["code"] == "token_scope" else 401
            return web.json_response(e.message, status=status)
        body = await request.content.read()
        try:
            body = json.loads(body) if body else None
        except ValueError:
            body = body.decode("utf-8", "replace")
        hub.events.emit("webhook", {"token": token, "token_moniker": moniker, "body": body}, user=user, token=token)
        return web.json_response({"emitted": "webhook"}, status=202)

    app.router.add_post("/webhook", webhook)

