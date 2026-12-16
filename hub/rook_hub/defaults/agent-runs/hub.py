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
- Stopping a run is closing its stream, as for anything else.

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
    try:
        opened, session, token = await _launch(call, record["guid"], worker, harness, dict(given, prompt=prompt, title=title),
                                               f"Start agent run '{title}' ({record['moniker']}).")
    except BaseException:
        call.delete(record["guid"])
        raise
    state = call.get(record["guid"])["body"]["state"]          # what the agent may have reported meanwhile stays
    body = _change(call, record["guid"], state="working" if state == "starting" else state, stream=opened["stream"],
                   streams=[opened["stream"]], session=session, token=token, live=True, position=0, n=0, given=0)
    call.emit("agent.run.started", _payload(dict(record, body=body), None))
    _woken()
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
    _change(call, record["guid"], state="starting", standing=None)   # a report made while it starts is kept
    try:
        opened, session, token = await _launch(call, record["guid"], b["worker"], b["harness"],
                                               dict(given, prompt=text, session=b["session"], title=record["title"]),
                                               f"Resume agent run '{record['title']}' ({record['moniker']}).")
    except BaseException:
        _change(call, record["guid"], **was)
        raise
    state = call.get(record["guid"])["body"]["state"]
    body = _change(call, record["guid"], state="working" if state == "starting" else state, stream=opened["stream"],
                   streams=b.get("streams", []) + [opened["stream"]], session=session, token=token, live=True,
                   position=0, n=0, given=0, ending=False, debriefing=False, ended_at=None, exit_code=None,
                   output=None, failed=None)
    call.emit("agent.run.started", dict(_payload(dict(record, body=body), None), resumed=True))
    _woken()
    return {"run": record["moniker"], "stream": opened["stream"], "session": session, "resumed": True}


_ended = {}          # run guid -> an asyncio.Event set when its process has ended (a send waiting to resume)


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
        if not isinstance(got, dict) or not isinstance(got.get("n"), int):
            return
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
        if b.get("token"):
            await _revoke(self.call, b["token"])
        code = b.get("exit_code") if b.get("exit_code") is not None else got.get("exit_code")
        done = b["state"] == "done" and not b.get("failed")
        body = _change(self.call, self.guid, live=False, ending=False, ended_at=time.time(), exit_code=code,
                       state="done" if done else "ended", output=b.get("failed") or b.get("output"))
        if not done:
            closer = self.call.stream(self.stream)["closed_by"]
            note = (body.get("output") or "") if closer in (None, "worker", "hub") else f"stopped by {closer}"
            gone = f"exit code {code}" if code is not None else "its process is gone (the worker or its plugin part restarted)"
            _told(self.call, dict(self.call.get(self.guid), body=body), "ended", note or gone)
        ended = _ended.pop(self.guid, None)
        if ended is not None:
            ended.set()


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
    "agent.report": (report, "For an agent run itself, with its own token: say how it is going (working, question, "
                             "stuck, done) with a note for whoever started it.", {
        "type": "object", "required": ["state"], "additionalProperties": False, "properties": {
            "state": {"type": "string", "enum": list(REPORTS)},
            "note": {"type": "string", "description": "The question, why it is stuck, or what was done."}}}),
    "agent.follow": (follow, "The persistent job Agent runs: follows every live agent run. Not for calling by hand.", {
        "type": "object", "additionalProperties": False, "properties": {}}),
}
