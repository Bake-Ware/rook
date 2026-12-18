"""Agent runs (brief F1, part B; docs/agents.md): one standard way to start, track and talk to a running agent,
on any harness.

A harness is a plugin whose worker part serves the stream cap `<plugin>.run` (the contract is in
docs/agents.md; agents-claude-code is the first). A run is a record of type `agent-run`, owned by whoever
started it, and lives on a stream of that cap: its output, one JSON object a line, and the messages sent to it.

- `agent.start {worker, harness, task, cwd, model, effort, title}`: the prompt is the house rules and every
  approved preface that applies to that worker (guidance.py), then the task. The run gets its own agent token,
  minted as the caller, and the harness starts in its automatic permission mode. It answers once the harness
  has said its session id (the stream's first line), or with the harness's own error: never a half start.
- `agent.runs {query, state, worker, run}`: the catalogue, live and past, searchable by words.
- `agent.send {run, text}`: a message into a live run, taken at once; to a run whose process has ended, it
  resumes the same session under the same run, with a new token.
- `agent.report {state, note}`: the agent's own word, with its own token (that is how the hub knows the run):
  working, question, stuck or done.
- `agent.stop {run, why}` (F2): stop it now, with no debrief, as closing its stream does (which still works).
- `agent.skill {name}`: a skill's playbook by name, as runs and any other agent read it before following it:
  one a loaded plugin declares (Plugin.skill), else a knowledge page of kind skill by that slug. It came
  here from the house agent's plugin when that moved out of core (to the Rookie repo, github.com/Bake-Ware/rookie).

The persistent job "Agent runs" (`agent.follow`, shipped in plugin.json: what runs as long as the hub runs is a
job people can see, Bake 10 Dec) follows every live run's stream. Each change of state is an event on the bus,
`agent.run.started`, `.question`, `.stuck`, `.done` and `.ended`, with run, title, worker, note and parent; when
the parent is itself a run, the child's question, stuck, done and ended also go to it as a message. A run is
done when the agent reported done, or a turn ended with no question or stuck report standing and nothing
queued; then ONE debrief turn holding every approved debrief that applies is sent (none approved: none), its
answer is kept on the run, and the process ends. A resumed run is debriefed again only if it did more turns. A
process that ends any other way (a closed stream, a kill, a crash, the harness's own error) leaves the run
`ended` with its exit code and last output. The run's token is revoked when its process ends. The hub never
guesses `stuck` from silence.
"""

import asyncio
import base64
import json
import logging
import pathlib
import time

from rook_hub.library import Error

log = logging.getLogger("rook_hub.plugins.agent_runs")

RUN = "agent-run"                        # the record type of a run
HARNESS = "agents-claude-code"           # the harness when none is named
READ_WAIT = 40                           # seconds between looks at an idle run's worker (relinked?); a read
                                         # that comes back empty is simply made again, until the stream closes
REPORTS = ("working", "question", "stuck", "done")
_wake = None                             # set when a run starts or resumes, so the follow job picks it up
_following = {}                          # (run guid, stream) -> the task following it, in the follow job


def setup(plugin):
    plugin.record_type(RUN)
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


# ------------------------------------------------------------------ runs as records

def _run(call, run):
    try:
        record = call.get(run)
    except Error:
        record = None
    if record is None or record["type"] != RUN:
        raise Error("unknown_run", f"No agent run is called {run!r}.", "List the runs with agent.runs.")
    return record


def _change(call, guid, **fields):
    """Read the run's body as it is now and change `fields`: no await between, so nothing is lost."""
    body = dict(call.get(guid)["body"], **fields, updated_at=time.time())
    call.update(guid, body=body)
    return body


def _of_token(call):
    """The run whose token the caller came with, or None."""
    token = (call.acting()["token"] or {}).get("moniker")
    if token is None:
        return None
    return next((r for r in call.search(RUN, limit=-1) if r["body"].get("token") == token), None)


def _iso(at):
    return None if at is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def summary(record):
    b = record["body"]
    return {"run": record["moniker"], "title": record["title"], "harness": b["harness"], "worker": b["worker"],
            "cwd": b.get("cwd"), "state": b["state"], "by": b["by_name"], "parent": b.get("parent"),
            "stream": b.get("stream"), "session": b.get("session"), "report": b.get("report"),
            "started_at": _iso(b.get("started_at")), "updated_at": _iso(b.get("updated_at")),
            "ended_at": _iso(b.get("ended_at"))}


def full(record):
    b = record["body"]
    return {**summary(record), "task": record["description"], "model": b.get("model"), "effort": b.get("effort"),
            "streams": b.get("streams", []), "turns": b.get("turns", 0), "reply": b.get("reply"),
            "debrief": b.get("debrief"), "exit_code": b.get("exit_code"), "output": b.get("output")}


def _payload(record, note):
    b = record["body"]
    return {"run": record["moniker"], "title": record["title"], "worker": b["worker"], "note": note,
            "parent": b.get("parent"), "by": b["by_name"], "state": b["state"]}


# ------------------------------------------------------------------ starting and resuming

def _worker(call, worker, cap):
    """The worker a run starts on: the one named, else the one online worker announcing `cap`."""
    if worker:
        found = [w["moniker"] for w in call.workers() if worker in (w["moniker"], w["name"], w["guid"])]
        if not found:
            raise Error("unknown_worker", f"No worker is called {worker!r}.", "List the workers and use a moniker.")
        return found[0]
    serving = [w["moniker"] for w in call.workers() if w["online"] and cap in w["caps"]]
    if len(serving) == 1:
        return serving[0]
    raise Error("no_worker" if not serving else "several_workers",
                f"{'No online worker announces' if not serving else str(len(serving)) + ' online workers announce'} "
                f"{cap}{': ' + ', '.join(serving) if serving else ''}.",
                "Name the worker with worker." if serving else
                f"Start a worker with the harness's plugin, or name another harness (agent.start's harness).")


async def _launch(call, guid, worker, harness, args, why):
    """Start the harness's run cap for run `guid` with a new token minted as the caller, kept on the run before
    the harness starts (so the agent can report at once). Returns (opened, session, token moniker) once the
    stream's first line has said the session id; else raises the harness's own error, the token revoked."""
    token = await call.call("hub", "token.create", {"purpose": "agent"},
                            f"The door token of agent run '{args.get('title')}'; revoked when its process ends.")
    _change(call, guid, token=token["moniker"])
    opened = None
    try:
        opened = await call.call(worker, f"{harness}.run", dict(args, door=token["token"]), why)
        if not isinstance(opened, dict) or not isinstance(opened.get("stream"), str):
            raise Error("not_a_harness", f"{harness}.run on {worker} did not open a stream.",
                        f"Use a harness whose worker part serves the stream cap {harness}.run (docs/agents.md).")
        session = await _first_session(call, opened["stream"])
    except BaseException:                    # never a half start: its stream (so its process) and its token go
        if isinstance(opened, dict) and isinstance(opened.get("stream"), str):
            try:
                await call.close(opened["stream"], "The agent run did not start: its process ends.")
            except Error as e:
                log.info("agent run %s: stream %s not closed: %s", guid, opened["stream"], e.message["message"])
        await _revoke(call, token["moniker"])
        raise
    return opened, session, token["moniker"]


async def _first_session(call, stream):
    """The session id from the stream's first line, {"run": "started", "session"}, as the harness writes it."""
    position, held = 0, b""
    while True:
        got = await call.read(stream, position, READ_WAIT)
        position = got["next"]
        for entry in got["entries"]:
            if entry["direction"] == "out":
                held += base64.b64decode(entry["data"])
        for line in held.split(b"\n")[:-1]:
            try:
                body = json.loads(line)
            except ValueError:
                continue
            if isinstance(body, dict) and body.get("run") == "started" and isinstance(body.get("session"), str):
                return body["session"]
        if not got["open"]:
            raise Error("run_ended", f"The run's stream {stream} closed before its harness said its session.",
                        f"Read stream {stream} for what the harness said.")


async def _revoke(call, token):
    try:
        await call.call("hub", "token.revoke", {"id": token}, "The agent run's process has ended: its token goes.")
    except Error as e:
        log.warning("agent run token %s not revoked: %s", token, e.message["message"])


async def _give(call, guid, stream, text):
    """A message into the run's live process. `given` counts them, so a turn's reply that has not taken them all
    (its `taken`) is not the run's end (review 1, item 4). Returns the message's number."""
    given = _change(call, guid, given=call.get(guid)["body"].get("given", 0) + 1)["given"]
    await call.write(stream, json.dumps({"text": text}, ensure_ascii=False) + "\n")
    return given


def _woken():
    if _wake is not None:
        _wake.set()


async def start(call, args):
    task = args.get("task")
    if not isinstance(task, str) or not task.strip():
        raise Error("bad_message", "task is required: what the agent is to do.", "Give the task as text.")
    harness = args.get("harness") or HARNESS
    worker = _worker(call, args.get("worker"), f"{harness}.run")
    title = args.get("title") or task.strip().splitlines()[0]
    prompt = "\n\n".join(p for p in (call.guidance(worker)["preface"], task) if p)
    parent = _of_token(call)
    person = call.person()
    given = {k: args[k] for k in ("cwd", "model", "effort") if args.get(k)}
    record = call.create(RUN, title, task, body={
        "harness": harness, "worker": worker, **{k: args.get(k) for k in ("cwd", "model", "effort")},
        "state": "starting", "by": person["guid"], "by_name": person["name"],
        "parent": parent["moniker"] if parent else None, "streams": [], "turns": 0, "debriefed": 0,
        "started_at": time.time(), "updated_at": time.time()}, owner=person["guid"])
    async def launched():
        opened, session, token = await _launch(call, record["guid"], worker, harness, dict(given, prompt=prompt, title=title),
                                               f"Start agent run '{title}' ({record['moniker']}).")
        state = call.get(record["guid"])["body"]["state"]      # what the agent may have reported meanwhile stays
        body = _change(call, record["guid"], state="working" if state == "starting" else state, stream=opened["stream"],
                       streams=[opened["stream"]], session=session, token=token, live=True, position=0, n=0, given=0)
        call.emit("agent.run.started", _payload(dict(record, body=body), None))
        _woken()
        return opened, session

    try:
        opened, session = await _starting(call, record["guid"], launched())
    except BaseException:
        if not _stopped(call, record["guid"]):
            call.delete(record["guid"])
            raise
        raise _stopped(call, record["guid"]) from None
    return {"run": record["moniker"], "stream": opened["stream"], "session": session, "title": title, "worker": worker}


async def deliver(call, record, text):
    """`text` into a run as `call`: into its stream while its process lives, else resuming its session.
    Returns what agent.send answers."""
    b = record["body"]
    if b.get("live") and b.get("ending"):
        ended = _ended.setdefault(record["guid"], asyncio.Event())
        await ended.wait()                                     # it is ending: resume once it has
        record, b = call.get(record["guid"]), call.get(record["guid"])["body"]
    if b.get("live"):
        await _give(call, record["guid"], b["stream"], text)
        _change(call, record["guid"], standing=None,           # more to do: an answer, or more work
                state="working" if b["state"] in ("question", "stuck", "done") else b["state"])
        return {"run": record["moniker"], "stream": b["stream"], "sent": True}
    if not b.get("session"):
        raise Error("run_not_started", f"Agent run {record['moniker']} has no session to resume.",
                    "Start a new run with agent.start.")
    given = {k: b[k] for k in ("cwd", "model", "effort") if b.get(k)}
    was = {"state": b["state"], "standing": b.get("standing")}
    _change(call, record["guid"], state="starting", standing=None, stop=None)   # a report made while it starts is kept

    async def launched():
        opened, session, token = await _launch(call, record["guid"], b["worker"], b["harness"],
                                               dict(given, prompt=text, session=b["session"], title=record["title"]),
                                               f"Resume agent run '{record['title']}' ({record['moniker']}).")
        state = call.get(record["guid"])["body"]["state"]
        body = _change(call, record["guid"], state="working" if state == "starting" else state, stream=opened["stream"],
                       streams=b.get("streams", []) + [opened["stream"]], session=session, token=token, live=True,
                       position=0, n=0, given=0, ending=False, debriefing=False, ended_at=None, exit_code=None,
                       output=None, failed=None)
        call.emit("agent.run.started", dict(_payload(dict(record, body=body), None), resumed=True))
        _woken()
        return opened, session

    try:
        opened, session = await _starting(call, record["guid"], launched())
    except BaseException:
        if not _stopped(call, record["guid"]):
            _change(call, record["guid"], **was)
            raise
        raise _stopped(call, record["guid"]) from None
    return {"run": record["moniker"], "stream": opened["stream"], "session": session, "resumed": True}


_ended = {}          # run guid -> an asyncio.Event set when its process has ended (a send waiting to resume)
_launching = {}      # run guid -> the task starting or resuming its process, which agent.stop cancels (F2)


async def _starting(call, guid, launched):
    """Start or resume a run's process as a task of its own, so agent.stop can cancel it while it starts."""
    task = asyncio.ensure_future(launched)
    _launching[guid] = task
    try:
        return await task
    finally:
        if _launching.get(guid) is task:
            del _launching[guid]


def _stopped(call, guid):
    """The error a start or resume answers when agent.stop stopped it while it started, else None."""
    try:
        record = call.get(guid)
    except Error:
        return None
    stop = record["body"].get("stop")
    if not stop or record["body"].get("live"):
        return None
    return Error("run_stopped", f"Agent run {record['moniker']} was {_stop_note(stop)} while it started.",
                 f"agent.send resumes it; agent.runs with run {record['moniker']} shows it.")


def _stop_note(stop):
    return f"stopped by {stop['by']}" + (f": {stop['why']}" if stop.get("why") else "")


def _process_ended(call, guid, code, gone):
    """The run's process has ended (its stream closed, or its start stopped): the run is done if it finished, else
    ended, with one event. Once only: False if it was already so. `gone`: the note when nobody stopped it."""
    b = call.get(guid)["body"]
    if not b.get("live") and b.get("state") != "starting":
        return False
    stop = b.get("stop")
    done = b["state"] == "done" and not b.get("failed") and not stop       # stopping is not finishing (F2)
    body = _change(call, guid, live=False, ending=False, debriefing=False, ended_at=time.time(), exit_code=code,
                   state="done" if done else "ended", output=b.get("failed") or b.get("output"))
    if not done:
        _told(call, dict(call.get(guid), body=body), "ended", _stop_note(stop) if stop else gone)
    return True


async def _after_end(call, guid, token):
    if token:
        await _revoke(call, token)
    ended = _ended.pop(guid, None)
    if ended is not None:
        ended.set()


async def stop(call, args):
    """agent.stop (F2): end the run's process now, through the same path as closing its stream; no debrief."""
    why = args.get("why")
    if why is not None and not isinstance(why, str):
        raise Error("bad_message", "why is text.", "Give why as text, or leave it out.")
    record = _run(call, args.get("run"))
    guid, b = record["guid"], record["body"]
    stopper = {"by": call.person()["moniker"], "why": why or None}
    launching = _launching.get(guid)
    if launching is not None and not launching.done():          # still starting: it must not slip through
        _change(call, guid, stop=stopper)
        launching.cancel()
        await asyncio.wait({launching})
        b = call.get(guid)["body"]
        if not b.get("live"):                                   # its start was undone: stream closed, token revoked
            _process_ended(call, guid, None, None)
            await _after_end(call, guid, None)
            return _stop_answer(call, guid, True)
    if not b.get("live"):
        return _stop_answer(call, guid, False)
    _change(call, guid, stop=stopper)
    try:
        await call.close(b["stream"], why or "Stopped with agent.stop.")
    except Error as e:                                          # it closed by itself meanwhile
        log.info("agent run %s: stream %s already closed: %s", guid, b["stream"], e.message["message"])
    stopped = _process_ended(call, guid, call.stream(b["stream"])["exit_code"], None)
    await _after_end(call, guid, b.get("token") if stopped else None)
    return _stop_answer(call, guid, stopped)


def _stop_answer(call, guid, stopped):
    record = call.get(guid)
    live = [r["moniker"] for r in call.search(RUN, limit=-1)
            if r["body"].get("parent") == record["moniker"] and (r["body"].get("live") or r["body"]["state"] == "starting")]
    out = {"run": full(record), "stopped": stopped, "live_children": live}
    if not stopped:
        out["note"] = f"Agent run {record['moniker']} had already ended; nothing was stopped."
    return out


async def send(call, args):
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Error("bad_message", "text is required: the message.", "Give the message as text.")
    return await deliver(call, _run(call, args.get("run")), text)


def runs(call, args):
    if args.get("run"):
        return {"run": full(_run(call, args["run"]))}
    found = call.search(RUN, text=args.get("query") or None, limit=-1)
    state, worker = args.get("state"), args.get("worker")
    return {"runs": [summary(r) for r in found if (not state or r["body"]["state"] == state)
                     and (not worker or r["body"]["worker"] == worker)]}


def report(call, args):
    state, note = args.get("state"), args.get("note")
    if state not in REPORTS:
        raise Error("bad_message", f"state is one of {', '.join(REPORTS)}.", "Give state, and a note saying why.")
    if note is not None and not isinstance(note, str):
        raise Error("bad_message", "note is text.", "Give the note as text.")
    record = _of_token(call)
    if record is None:
        raise Error("not_a_run", "Only an agent run reports, with the token it was started with.",
                    "agent.report is for an agent that agent.start started; anyone else reads agent.runs.")
    b = record["body"]
    changes = {"report": {"state": state, "note": note, "at": _iso(time.time())},
               "standing": None if state == "working" else state}
    if state in ("working", "question", "stuck"):
        changes["state"] = state
    body = _change(call, record["guid"], **changes)
    if state in ("question", "stuck") and b["state"] != state:
        _told(call, dict(record, body=body), state, note)
    return {"run": record["moniker"], "state": body["state"]}


def _told(call, record, state, note):
    """A change of state: an event on the bus, and a message to the parent when the parent is a run."""
    call.emit(f"agent.run.{state}", _payload(record, note))
    parent = record["body"].get("parent")
    if parent and state in ("question", "stuck", "done", "ended"):
        text = (f"Your agent run {record['moniker']} ('{record['title']}') is {state}"
                + (f": {note}" if note else "."))
        async def tell():
            try:
                found = _run(call, parent)
                await deliver(call.as_caller(found["body"]["by"]), found, text)
            except Exception:                               # noqa: BLE001 - the event stands either way
                log.exception("agent run %s: its parent %s was not told", record["moniker"], parent)
        call.later(f"parent:{parent}", tell)


# ------------------------------------------------------------------ the follow job

async def follow(call, args):
    """The persistent job "Agent runs": follow every live run's stream, for as long as it runs."""
    global _wake
    _wake = asyncio.Event()
    try:
        while True:
            _wake.clear()
            for record in call.search(RUN, limit=-1):
                b = record["body"]
                key = (record["guid"], b.get("stream"))
                if b.get("live") and key not in _following:
                    task = asyncio.ensure_future(_follow_one(call, record["guid"], b["stream"]))
                    _following[key] = task
                    task.add_done_callback(lambda t, key=key: _following.pop(key, None))
            await _wake.wait()
    finally:
        tasks = list(_following.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _follow_one(call, guid, stream):
    try:
        await Follower(call, guid, stream).run()
    except asyncio.CancelledError:
        raise
    except Exception:                                       # noqa: BLE001 - one run's fault never ends the job
        log.exception("agent run %s: following stream %s failed", guid, stream)


class Follower:
    """One run's stream, line by line (docs/agents.md, the harness contract)."""

    def __init__(self, call, guid, stream):
        self.call, self.guid, self.stream = call, guid, stream
        self.held, self.asked = b"", None
        self.online = False              # not seen yet: a follower that starts after a hub restart, or with the job
                                         # unpaused, asks once for what the run wrote while nobody was following

    def body(self):
        return self.call.get(self.guid)["body"]

    async def run(self):
        while True:
            b = self.body()
            if b.get("stream") != self.stream:
                return                                     # resumed on another stream: its own follower has it
            got = await self.call.read(self.stream, b.get("position", 0), READ_WAIT)
            for entry in got["entries"]:
                if entry["direction"] == "out":
                    self.held += base64.b64decode(entry["data"])
            *lines, self.held = self.held.split(b"\n")
            for line in lines:
                await self.line(line)
            if self.body().get("stream") == self.stream:
                _change(self.call, self.guid, position=got["next"])
            if not got["open"]:
                await self.closed(got)
                return
            if not got["entries"]:
                await self.relinked()

    async def relinked(self):
        """Lines written while the worker's link was down are lost on the way: when the worker is back after
        being away (or is first seen by this follower), ask the harness for every line from the next one (its
        `sync`)."""
        worker = self.body()["worker"]
        online = any(w["online"] for w in self.call.workers() if worker in (w["moniker"], w["name"], w["guid"]))
        if online and not self.online:
            await self.sync(self.body().get("n", 0))
        self.online = online

    async def sync(self, n):
        try:
            await self.call.write(self.stream, json.dumps({"sync": n}) + "\n")
            self.asked = n
        except Error as e:
            log.info("agent run %s: sync not sent: %s", self.guid, e.message["message"])

    async def line(self, raw):
        try:
            got = json.loads(raw)
        except ValueError:
            return
        if not isinstance(got, dict) or not isinstance(got.get("n"), int) or not self.body().get("live"):
            return                                         # not a line, or the run was stopped meanwhile (F2)
        expected = self.body().get("n", 0)
        if got["n"] < expected:
            return                                         # seen already (a sync sends again from where it was)
        if got["n"] > expected:
            if self.asked != expected:                     # a line was lost on the way: ask again from it
                await self.sync(expected)
            return
        self.asked = None
        kind = got.get("run")
        if kind == "reply":
            await self.reply(got)
        elif kind == "exited":
            _change(self.call, self.guid, exit_code=got.get("code"), output=got.get("output"))
        elif kind == "started" and isinstance(got.get("session"), str):
            _change(self.call, self.guid, session=got["session"])
        _change(self.call, self.guid, n=got["n"] + 1)

    async def reply(self, got):
        """A turn ended: what it means for the run (module docstring). More work stands while a message given to
        the process is not yet taken (`taken` below `given`) or the harness says some are queued."""
        b = _change(self.call, self.guid, turns=self.body().get("turns", 0) + 1, reply=got.get("text"))
        record = self.call.get(self.guid)
        taken = got.get("taken") if isinstance(got.get("taken"), int) else b.get("given", 0)
        more = bool(got.get("queued")) or taken < b.get("given", 0)
        if got.get("error"):
            _change(self.call, self.guid, failed=got.get("text") or "the harness reported an error")
            await self.end()
        elif b.get("debriefing") and taken >= b.get("debrief_at", 0):    # the turn that took the debrief
            _change(self.call, self.guid, debrief=got.get("text"), debriefing=False, debriefed=b["turns"])
            if not more:
                await self.end()
        elif b.get("debriefing") or more or b.get("standing") in ("question", "stuck"):
            return                                         # more is coming, or it waits for an answer
        else:
            note = (b.get("report") or {}).get("note") if b.get("standing") == "done" else None
            body = _change(self.call, self.guid, state="done", standing=None)
            _told(self.call, dict(record, body=body), "done", note or got.get("text"))
            debriefs = self.call.guidance(b["worker"])["debriefs"]
            if debriefs and b["turns"] > b.get("debriefed", 0):
                _change(self.call, self.guid, debriefing=True, debrief_at=b.get("given", 0) + 1)
                await _give(self.call, self.guid, self.stream, "\n\n".join(t for _, t in debriefs))
            else:
                await self.end()

    async def end(self):
        """End the run's process: its input closes, so it ends when its turn does."""
        _change(self.call, self.guid, ending=True)
        try:
            await self.call.write(self.stream, json.dumps({"end": True}) + "\n")
        except Error as e:
            log.info("agent run %s: end not sent: %s", self.guid, e.message["message"])

    async def closed(self, got):
        """The stream closed: the process has ended. Its token goes."""
        b = self.body()
        if b.get("stream") != self.stream:
            return
        code = b.get("exit_code") if b.get("exit_code") is not None else got.get("exit_code")
        closer = self.call.stream(self.stream)["closed_by"]
        note = (b.get("failed") or b.get("output") or "") if closer in (None, "worker", "hub") else f"stopped by {closer}"
        gone = f"exit code {code}" if code is not None else "its process is gone (the worker or its plugin part restarted)"
        if _process_ended(self.call, self.guid, code, note or gone):
            await _after_end(self.call, self.guid, b.get("token"))


# ------------------------------------------------------------------ skills

def skill_text(path):
    """(front matter, body) of a skill file: `description:` and `when:` lines between --- lines."""
    text = pathlib.Path(path).read_text(encoding="utf-8")
    front = {}
    if text.startswith("---\n"):
        head, sep, body = text[4:].partition("\n---\n")
        if sep:
            for line in head.splitlines():
                key, colon, value = line.partition(":")
                if colon and key.strip():
                    front[key.strip()] = value.strip()
            return front, body
    return front, text


async def skill(call, args):
    """A skill a plugin declares, else the knowledge page of kind skill by that slug (0.5's agents:
    the skill library lives in the knowledge store as its own kind; cutover brief P2)."""
    name = args.get("name")
    have = call.skills()
    if name in have:
        front, body = skill_text(have[name][1])
        return {"name": name, **front, "text": body.strip()}
    try:
        page = await call.call("hub", "knowledge.get", {"id": name}, f"Read skill {name}, kept as a knowledge page.")
    except Exception:           # noqa: BLE001 - no knowledge plugin, or no such page
        page = None
    if not isinstance(page, dict) or page.get("kind") != "skill":
        raise Error("unknown_skill", f"No skill {name}.",
                    f"The skills are {', '.join(sorted(have)) or 'none yet'}, and knowledge pages of kind skill.")
    return {"name": name, "description": page.get("title", ""), "text": (page.get("body") or "").strip(),
            "page": page.get("slug") or page.get("id")}


# ------------------------------------------------------------------ caps

_TEXT = {"type": "string"}
CAPS = {
    "agent.start": (start, "Start an agent on a worker in a harness (Claude Code by default): the prompt is the house "
                           "rules, the approved prefaces, then the task. Answers the run and its stream once started.", {
        "type": "object", "required": ["task"], "additionalProperties": False, "properties": {
            "task": {"type": "string", "description": "What the agent is to do."},
            "worker": {"type": "string", "description": "The worker it runs on; blank: the one online worker with the harness."},
            "harness": {"type": "string", "description": "The harness plugin (its worker part serves <harness>.run); "
                                                         "blank: agents-claude-code."},
            "cwd": {"type": "string", "description": "The folder it works in on the worker; blank: the harness's own."},
            "model": {"type": "string", "description": "The model; blank: the harness's setting."},
            "effort": {"type": "string", "description": "The reasoning effort, as the harness takes it."},
            "title": {"type": "string", "description": "What to call the run; blank: the task's first line."}}}),
    "agent.runs": (runs, "The agent runs, live and past, newest first: title, harness, worker, cwd, state, who started "
                         "it, stream, session, last report, when. run: one in full.", {
        "type": "object", "additionalProperties": False, "properties": {
            "query": {"type": "string", "description": "Only runs holding every one of these words."},
            "state": {"type": "string", "enum": ["starting", "working", "question", "stuck", "done", "ended"]},
            "worker": {"type": "string", "description": "Only runs on this worker (its moniker)."},
            "run": {"type": "string", "description": "One run, in full (its moniker)."}}}),
    "agent.send": (send, "A message into an agent run, taken at once even mid-turn; a run that has ended is resumed "
                         "in the same session with it.", {
        "type": "object", "required": ["run", "text"], "additionalProperties": False, "properties": {
            "run": {"type": "string", "description": "The run's moniker (agent.runs)."},
            "text": {"type": "string", "description": "The message."}}}),
    "agent.stop": (stop, "Stop an agent run now, mid-turn or not, with no debrief: its process ends (as closing its "
                         "stream does). Answers once it has: the run in full, and its child runs still live.", {
        "type": "object", "required": ["run"], "additionalProperties": False, "properties": {
            "run": {"type": "string", "description": "The run's moniker (agent.runs)."},
            "why": {"type": "string", "description": "Why it is stopped; it goes in the ended event's note."}}}),
    "agent.report": (report, "For an agent run itself, with its own token: say how it is going (working, question, "
                             "stuck, done) with a note for whoever started it.", {
        "type": "object", "required": ["state"], "additionalProperties": False, "properties": {
            "state": {"type": "string", "enum": list(REPORTS)},
            "note": {"type": "string", "description": "The question, why it is stuck, or what was done."}}}),
    "agent.follow": (follow, "The persistent job Agent runs: follows every live agent run. Not for calling by hand.", {
        "type": "object", "additionalProperties": False, "properties": {}}),
    "agent.skill": (skill, "A skill's playbook (markdown) by name, to read before following it.", {
        "type": "object", "required": ["name"], "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "The skill, as an agent's prompt lists it."}}}),
}
