"""Jobs (J1 to J8): an event match plus one cap call with fixed arguments.

When an event on the bus (events.py) matches a job that is not paused, the
hub makes the job's call as the job's owner (J7, T5). The run ends by
emitting `job.success` or `job.fail` with the result (J3), which other jobs
can match, so jobs chain. Runs in one chain share a run ID (J5). A chain that
loops back on itself is allowed; it is reported as a warning when a job is
created and when jobs are listed (J4). There is nothing else: no conditions
beyond the match, no retries, no timeouts, no steps (J6).

A match is an event name plus, optionally, values the payload must have:
every key in `payload` must be present in the event's payload with an equal value.

Brief 59, with 0.5's names: `job.run` runs a job now, whatever its trigger, as its
owner, and the run ends with job.success or job.fail like any other; `job.cancel`
stops a run that is still running: its call ends with `call_stopped` and its
worker ends the work (Hub.stop_call), and the run then ends as a failure (J3);
`job.update` changes a job in place, keeping its GUID, moniker, owner, pause and
created time, so its runs in the journal stay its own.

Persistent jobs (Bake, 10 Dec): a job whose trigger is `persistent` has its one call kept running.
The call starts when the hub starts serving, when the job is made or un-paused, and again whenever
it ends, ok or failed; after a failed run the next starts after the pause the worker link waits
between its own tries (0.5 s doubling to 30 s, core/python/rook_worker.py), for ever. Each run is a
run like any other, journaled with its run ID and ending in job.success or job.fail. Pausing or
deleting the job ends its running call. A plugin ships its persistent jobs in its manifest
(`persistent_jobs`), made when it is installed; installing it again ends their running calls, so
the new code's start in their place. job.list says of each persistent job whether its call is
running and since when, and of every job calling a plugin's hub cap, the plugin. Nothing here
waits on a persistent job: its runs are tasks on the bus, started by the bus's tick (events.py).
"""

import asyncio
import json
import logging
import re
import time
import uuid

from rook_protocol import ProtocolError, validate

from .errors import HubError, error
from .journal import iso

log = logging.getLogger(__name__)  # rook_hub.jobs: where a run that raised is reported

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    guid        TEXT PRIMARY KEY,
    moniker     TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    description TEXT NOT NULL,
    owner       TEXT NOT NULL REFERENCES users(guid),
    event       TEXT NOT NULL,        -- the match: event name ...
    payload     TEXT NOT NULL,        -- ... and payload values it must have (JSON object)
    worker      TEXT NOT NULL,        -- the call: worker GUID, or "hub" ...
    cap         TEXT NOT NULL,
    args        TEXT NOT NULL,        -- ... and its fixed arguments (JSON object)
    paused      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_event ON jobs (event);
"""

COMPLETIONS = ("job.success", "job.fail")
PERSISTENT = "persistent"   # the trigger of a job whose call is kept running (Bake, 10 Dec)
RETRY_FIRST, RETRY_MOST = 0.5, 30.0     # after a failed run: as the worker link retries (rook_worker.py)

# Schedules (J2): "every <N>m" fires at each multiple of N minutes since the Unix
# epoch; "at HH:MM" fires once a day at that time on the hub's local clock.
_EVERY = re.compile(r"every ([1-9][0-9]*)m\Z")
_AT = re.compile(r"at ([01][0-9]|2[0-3]):([0-5][0-9])\Z")


def schedule_due(spec, start, end):
    """True if `spec` has a due time in (start, end]."""
    every = _EVERY.match(spec)
    if every:
        period = int(every.group(1)) * 60
        return end // period > start // period
    hour, minute = (int(x) for x in _AT.match(spec).groups())
    for moment in {time.localtime(start)[:3], time.localtime(end)[:3]}:
        due = time.mktime((*moment, hour, minute, 0, 0, 0, -1))
        if start < due <= end:
            return True
    return False


def _need(args, name, kind=str, default=None):
    value = args.get(name, default)
    if not isinstance(value, kind) or (kind is str and not value):
        raise HubError("bad_message", f"args.{name} is required and must be {'a string' if kind is str else 'an object'}.",
                       "Call again with the arguments in this cap's schema (see the caps tool).")
    return value


def _job(hub, job):
    row = hub._db.execute("SELECT * FROM jobs WHERE guid = ? OR moniker = ?", (job, job)).fetchone()
    if row is None:
        raise HubError("unknown_job", f"No job is called {job!r}.", "List the jobs and use a moniker or GUID from there.")
    return row


def _edges(rows):
    """job GUID -> GUIDs of the jobs its completion triggers."""
    edges = {row["guid"]: [] for row in rows}
    for row in rows:
        if row["event"] not in COMPLETIONS:
            continue
        wanted = json.loads(row["payload"])
        for source in rows:
            if wanted.get("job", source["guid"]) == source["guid"] and \
                    wanted.get("job_moniker", source["moniker"]) == source["moniker"]:
                edges[source["guid"]].append(row["guid"])
    return edges


def _loops(rows):
    """job GUID -> a warning naming the loop it is on (J4)."""
    edges, names, warnings = _edges(rows), {row["guid"]: row["moniker"] for row in rows}, {}
    for start in edges:
        path, stack, seen = None, [(start, [start])], set()
        while stack and path is None:
            node, trail = stack.pop()
            for nxt in edges[node]:
                if nxt == start:
                    path = trail + [start]
                elif nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, trail + [nxt]))
        if path:
            warnings[start] = ("This job is on a loop: " + " -> ".join(names[g] for g in path) +
                               ". Each run triggers the next and nothing ends it; pause or delete a job to stop it.")
    return warnings


def _record(hub, row, warnings):
    record = {
        "guid": row["guid"], "moniker": row["moniker"], "title": row["title"], "description": row["description"],
        "owner": hub.auth._user(row["owner"])["moniker"],
        "match": {"event": row["event"], "payload": json.loads(row["payload"])},
        "call": {"worker": row["worker"] if row["worker"] == "hub" else hub._moniker(row["worker"]),
                 "cap": row["cap"], "args": json.loads(row["args"])},
        "paused": bool(row["paused"]), "created_at": iso(row["created_at"]),
    }
    plugin = _plugin(hub, row)
    if plugin is not None:
        record["plugin"] = plugin
    if row["event"] == PERSISTENT:
        kept = hub.events.kept.get(row["guid"], {})
        record["running"] = {"run": kept["run"], "since": iso(kept["since"])} if kept.get("run") else None
    if row["guid"] in warnings:
        record["warning"] = warnings[row["guid"]]
    return record


def _plugin(hub, row):
    """The plugin whose hub cap the job calls, or None."""
    return hub.plugins.caps.get(row["cap"], (None,))[0] if row["worker"] == "hub" else None


def _all(hub):
    return hub._db.execute("SELECT * FROM jobs ORDER BY created_at").fetchall()


# The built-in jobs: owned by the system owner (auth.py), made at start when not there.
# Today one: the heartbeat roll-up every 12 hours (H5 as Bake narrowed it after the stress test;
# brief 50 item 4, and Bake 19 Nov on who owns it). It is a job like any other: the Jobs page
# shows it, and it is paused, un-paused or deleted as any job is.
BUILT_IN = [{
    "title": "Heartbeat roll-up",
    "description": "Every 12 hours: heartbeats older than 12 hours become one-minute buckets "
                   "(lowest, highest, how many) and the raw rows are deleted.",
    "event": "schedule", "payload": {"schedule": "every 720m"},
    "worker": "hub", "cap": "heartbeat.roll-up", "args": {},
}]


def make_built_in(hub):
    """Make each built-in job the system owner does not have, calling the same cap. Every start."""
    with hub._lock, hub._db:
        for job in BUILT_IN:
            if hub._db.execute("SELECT 1 FROM jobs WHERE owner = ? AND worker = ? AND cap = ?",
                               (hub.auth.system, job["worker"], job["cap"])).fetchone():
                continue
            guid = str(uuid.uuid4())
            hub._db.execute(
                "INSERT INTO jobs (guid, moniker, title, description, owner, event, payload, worker, cap, args, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (guid, hub._new_moniker(guid), job["title"], job["description"], hub.auth.system, job["event"],
                 json.dumps(job["payload"]), job["worker"], job["cap"], json.dumps(job["args"]), hub.clock()))


# ------------------------------------------------------------- hub caps (J7)

def _checked(args):
    """A job's fields from job.create's arguments, checked: (title, description, event, payload,
    worker as given, cap, call args)."""
    title, description = _need(args, "title"), args.get("description", "")
    match, call = _need(args, "match", dict), _need(args, "call", dict)
    event, payload = _need(match, "event"), match.get("payload", {})
    worker, cap, call_args = _need(call, "worker"), _need(call, "cap"), call.get("args", {})
    if not isinstance(description, str) or not isinstance(payload, dict) or not isinstance(call_args, dict):
        raise HubError("bad_message", "description must be a string, and match.payload and call.args objects.",
                       "Call again with the arguments in this cap's schema (see the caps tool).")
    if event == "schedule" and not (_EVERY.match(str(payload.get("schedule"))) or _AT.match(str(payload.get("schedule")))):
        raise HubError("bad_message", "A schedule job needs match.payload.schedule like \"every 15m\" or \"at 07:30\".",
                       "Use \"every <N>m\" for every N minutes, or \"at HH:MM\" for a time of day on the hub's clock.")
    try:
        validate({"type": "call", "id": "-", "cap": cap, "args": call_args})
    except ProtocolError as e:
        raise HubError("bad_message", str(e), "Fix the cap name or arguments.") from None
    return title, description, event, payload, worker, cap, call_args


def _target(hub, worker):
    """The GUID a job's call goes to: a device's (D1), a worker's, or "hub". The lock is held."""
    device = hub._db.execute("SELECT guid FROM devices WHERE guid = ? OR moniker = ?", (worker, worker)).fetchone()
    return worker if worker == "hub" else device["guid"] if device else hub._resolve(worker)["guid"]


def create(hub, args, actor):
    title, description, event, payload, worker, cap, call_args = _checked(args)
    guid = str(uuid.uuid4())
    with hub._lock, hub._db:
        user, _ = hub.auth.actor(**actor)
        target = _target(hub, worker)
        hub._db.execute(
            "INSERT INTO jobs (guid, moniker, title, description, owner, event, payload, worker, cap, args, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (guid, hub._new_moniker(guid), title, description, user, event, json.dumps(payload), target, cap,
             json.dumps(call_args), hub.clock()))
        rows = _all(hub)
        warnings = _loops(rows)
        record = _record(hub, _job(hub, guid), warnings)
    return {"job": record, "warnings": [warnings[guid]] if guid in warnings else []}


def update(hub, args, actor):
    """Change a job (0.5's job.update): what is given of title, description, match and call replaces
    what the job had, each whole; the rest stays. Its identity, owner, pause and created time stay,
    so its past runs in the journal stay its own (J7, J8)."""
    with hub._lock, hub._db:
        hub.auth.actor(**actor)
        row = _job(hub, _need(args, "job"))
    had = {"title": row["title"], "description": row["description"],
           "match": {"event": row["event"], "payload": json.loads(row["payload"])},
           "call": {"worker": row["worker"], "cap": row["cap"], "args": json.loads(row["args"])}}
    title, description, event, payload, worker, cap, call_args = _checked(
        dict(had, **{name: args[name] for name in had if name in args}))
    with hub._lock, hub._db:
        _job(hub, row["guid"])     # still there
        hub._db.execute("UPDATE jobs SET title = ?, description = ?, event = ?, payload = ?, worker = ?, cap = ?, "
                        "args = ? WHERE guid = ?",
                        (title, description, event, json.dumps(payload), _target(hub, worker), cap,
                         json.dumps(call_args), row["guid"]))
        warnings = _loops(_all(hub))
        record = _record(hub, _job(hub, row["guid"]), warnings)
    return {"job": record, "warnings": [warnings[row["guid"]]] if row["guid"] in warnings else []}


def run_now(hub, args, actor):
    """Run a job now (0.5's job.run), whatever its trigger and even if it is paused: a run of its own,
    as its owner, ending with job.success or job.fail (J3). Answers at once with the run's ID."""
    with hub._lock, hub._db:
        user, _ = hub.auth.actor(**actor)
        row = _job(hub, _need(args, "job"))
        name = hub.auth._user(user)["name"]
    run_id = uuid.uuid4().hex
    hub.events._spawn(run(hub, row, {"name": "job.run", "payload": {}}, run_id=run_id,
                          why=f"Job {row['moniker']} ({row['title']}), run now by {name}."))
    return {"job": row["moniker"], "run": run_id}


def cancel(hub, args, actor):
    """Stop a run that is still running (0.5's job.cancel): its call ends with call_stopped, saying
    who stopped it, and its worker ends the work. The run then ends as a failure (J3)."""
    run_id = _need(args, "run")
    with hub._lock, hub._db:
        who = hub.auth.actor(**actor)
    calls = [call_id for call_id, running in list(hub._running.items())
             if running["run"] == run_id and running["task"] is not asyncio.current_task()]
    if not calls:
        raise HubError("run_not_running", f"No run {run_id} is running.",
                       "List its steps with the journal (run set to it) to see how it ended.")
    for call_id in calls:
        hub.stop_call(call_id, who, "with job.cancel")
    return {"run": run_id, "stopped": calls}


def list_jobs(hub, args, actor):
    with hub._lock:
        rows = _all(hub)
        warnings = _loops(rows)
        return {"jobs": [_record(hub, row, warnings) for row in rows]}


def _set_paused(hub, args, actor, paused):
    with hub._lock, hub._db:
        who = hub.auth.actor(**actor)
        row = _job(hub, _need(args, "job"))
        hub._db.execute("UPDATE jobs SET paused = ? WHERE guid = ?", (int(paused), row["guid"]))
    if paused:
        _stop_kept(hub, row["guid"], who, "with job.pause")
    elif row["guid"] in hub.events.kept:
        hub.events.kept[row["guid"]].update(wait=0, after=0)    # un-paused: it starts at the next tick
    return {"job": row["moniker"], "paused": paused}


def pause(hub, args, actor):
    return _set_paused(hub, args, actor, True)


def unpause(hub, args, actor):
    return _set_paused(hub, args, actor, False)


def delete(hub, args, actor):
    """A hard delete: the row is gone. Its past runs stay in the journal (J7)."""
    with hub._lock, hub._db:
        who = hub.auth.actor(**actor)
        row = _job(hub, _need(args, "job"))
        hub._db.execute("DELETE FROM jobs WHERE guid = ?", (row["guid"],))
    _stop_kept(hub, row["guid"], who, "with job.delete")
    hub.events.kept.pop(row["guid"], None)
    return {"deleted": row["moniker"]}


def emit(hub, args, actor):
    """An agent puts an event on the bus (J2)."""
    name, payload = _need(args, "name"), args.get("payload", {})
    if not isinstance(payload, dict):
        raise HubError("bad_message", "args.payload must be an object.", "Send the payload as a JSON object.")
    with hub._lock, hub._db:
        user, token = hub.auth.actor(**actor)
    hub.events.emit(name, payload, user=user, token=token)
    return {"emitted": name}


_JOB_ARG = {"type": "object", "required": ["job"], "additionalProperties": False,
            "properties": {"job": {"type": "string", "description": "The job's moniker or GUID."}}}

CAPS = {
    "job.create": (create, {
        "description": "Create a job: when an event matching `match` happens, the hub calls one cap with fixed "
                       "arguments, as you. Events: worker.online, worker.offline, schedule, webhook, token.used, "
                       "job.success, job.fail, or any name an agent or worker emits; or persistent: the call is "
                       "kept running, started again whenever it ends.",
        "schema": {"type": "object", "required": ["title", "match", "call"], "additionalProperties": False,
                   "properties": {
                       "title": {"type": "string"},
                       "description": {"type": "string"},
                       "match": {"type": "object", "required": ["event"], "properties": {
                           "event": {"type": "string", "description": "The event name."},
                           "payload": {"type": "object", "description":
                                       "Values the event's payload must have, such as {\"worker_moniker\": "
                                       "\"brave-quiet-otter\"} or, for event schedule, {\"schedule\": "
                                       "\"every 15m\"} or {\"schedule\": \"at 07:30\"}; for job.success and "
                                       "job.fail, {\"job_moniker\": ...} picks the job."}}},
                       "call": {"type": "object", "required": ["worker", "cap"], "properties": {
                           "worker": {"type": "string", "description": "Moniker or GUID of a worker or a device, or \"hub\"."},
                           "cap": {"type": "string"},
                           "args": {"type": "object"}}}}},
    }),
    "job.update": (update, {
        "description": "Change a job: title, description, match or call, each given replaces the job's whole; "
                       "its moniker, owner, pause and past runs stay.",
        "schema": {"type": "object", "required": ["job"], "additionalProperties": False, "properties": {
            "job": {"type": "string", "description": "The job's moniker or GUID."},
            "title": {"type": "string"}, "description": {"type": "string"},
            "match": {"type": "object", "description": "As job.create's match."},
            "call": {"type": "object", "description": "As job.create's call."}}},
    }),
    "job.run": (run_now, {
        "description": "Run a job now, whatever its trigger, as its owner. Answers at once with the run's ID; "
                       "the journal (run set to it) shows the run, and job.cancel stops it.",
        "schema": _JOB_ARG,
    }),
    "job.cancel": (cancel, {
        "description": "Stop a job's run that is still running: its call ends, saying you stopped it, and the "
                       "work on the worker ends.",
        "schema": {"type": "object", "required": ["run"], "additionalProperties": False, "properties": {
            "run": {"type": "string", "description": "The run's ID, from job.run or the journal."}}},
    }),
    "job.list": (list_jobs, {
        "description": "List every job with its match, call, owner and whether it is paused, and a warning on "
                       "any job that is part of a loop.",
        "schema": {"type": "object", "additionalProperties": False, "properties": {}},
    }),
    "job.pause": (pause, {"description": "Pause a job: it does not run until un-paused.", "schema": _JOB_ARG}),
    "job.unpause": (unpause, {"description": "Un-pause a paused job.", "schema": _JOB_ARG}),
    "job.delete": (delete, {"description": "Delete a job for good. Its past runs stay in the journal.",
                            "schema": _JOB_ARG}),
    "event.emit": (emit, {
        "description": "Put an event on the hub's bus; jobs that match it run.",
        "schema": {"type": "object", "required": ["name"], "additionalProperties": False, "properties": {
            "name": {"type": "string"}, "payload": {"type": "object"}}},
    }),
}


# --------------------------------------------------------------- running (J7)

def matching(hub, event):
    """The jobs, not paused, whose match this event meets. Persistent jobs match no event: they are kept."""
    if event["name"] == PERSISTENT:
        return []
    with hub._lock:
        rows = hub._db.execute("SELECT * FROM jobs WHERE event = ? AND paused = 0", (event["name"],)).fetchall()
    return [row for row in rows
            if all(event["payload"].get(k) == v for k, v in json.loads(row["payload"]).items())]


def schedules(hub):
    """The schedule specs of the jobs that are not paused."""
    with hub._lock:
        rows = hub._db.execute("SELECT payload FROM jobs WHERE event = 'schedule' AND paused = 0").fetchall()
    return sorted({json.loads(row[0]).get("schedule") for row in rows} - {None})


async def run(hub, job, event, run_id=None, why=None):
    """One run: the job's call as its owner, then job.success or job.fail (J3).
    A run started by a completion joins that chain's run ID; any other starts one (J5),
    unless `run_id` is given (job.run)."""
    if run_id is None:
        run_id = event["payload"].get("run") if event["name"] in COMPLETIONS else None
    if not isinstance(run_id, str) or not run_id:
        run_id = uuid.uuid4().hex
    why = why or f"Job {job['moniker']} ({job['title']}) on event {event['name']}."
    try:
        reply = await hub.call(job["worker"], job["cap"], json.loads(job["args"]), why,
                               user=job["owner"], job=job["guid"], run=run_id)
    except Exception as e:   # the call raised instead of answering: the run still ends, as a failure (J3)
        log.exception("Job %s run %s raised", job["moniker"], run_id)   # Hub.call ended its journal entry
        reply = error("run_failed", f"The run stopped inside the hub: {type(e).__name__}: {e}",
                      "Read the hub's log (logger rook_hub.jobs) for the details; the job itself is unchanged.")
    outcome = "job.fail" if reply["type"] == "error" else "job.success"
    hub.events.emit(outcome, {"job": job["guid"], "job_moniker": job["moniker"], "run": run_id, "result": reply},
                    user=job["owner"], unkept=hub.plugins.unkept(job["cap"]))
    return outcome


# ------------------------------------------------------ persistent jobs (Bake, 10 Dec)

def keep(hub):
    """Start the call of each persistent job that is not paused, has no kept call running, and is
    not waiting out the pause after a failed run. Called by the bus as it starts and at every tick;
    it only starts tasks, so it never waits on a job."""
    now = hub.clock()
    with hub._lock:
        rows = hub._db.execute("SELECT * FROM jobs WHERE event = ? AND paused = 0", (PERSISTENT,)).fetchall()
    for row in rows:
        kept = hub.events.kept.setdefault(row["guid"], {"run": None, "since": None, "wait": 0, "after": 0})
        if kept["run"] is None and now >= kept["after"]:
            kept.update(run=uuid.uuid4().hex, since=now, plugin=_plugin(hub, row))
            hub.events._spawn(_kept(hub, row, kept))


async def _kept(hub, row, kept):
    """One kept run. When it ends the next may start: at the next tick after one that went well,
    or after the worker link's pause after one that failed, doubling while runs fail in a row; a
    run that lasted the longest pause starts the doubling again, as a link that worked does."""
    outcome = None
    try:
        outcome = await run(hub, row, {"name": PERSISTENT, "payload": {}}, run_id=kept["run"],
                            why=f"Job {row['moniker']} ({row['title']}), kept running.")
    finally:
        now = hub.clock()
        if outcome == "job.success":
            kept["wait"] = 0
        elif kept["wait"] == 0 or now - kept["since"] >= RETRY_MOST:
            kept["wait"] = RETRY_FIRST
        else:
            kept["wait"] = min(kept["wait"] * 2, RETRY_MOST)
        kept.update(run=None, after=now + kept["wait"])


def _stop_kept(hub, guid, who, how):
    """End the kept call of persistent job `guid`, if one runs, as job.cancel ends a run: its call
    ends with call_stopped, saying who and `how`, and the run ends as a failure."""
    kept = hub.events.kept.get(guid)
    if kept is None or kept["run"] is None:
        return
    for call_id, running in list(hub._running.items()):
        if running["run"] == kept["run"] and running["task"] is not asyncio.current_task():
            hub.stop_call(call_id, who, how)


def check_shipped(name, manifest, declared_caps):
    """A plugin's `persistent_jobs`, checked at install: a list of {title, description, cap, args},
    each cap one of the plugin's own hub caps. Else HubError, and nothing of the plugin is kept."""
    shipped = manifest.get("persistent_jobs", [])
    fix = f"Fix persistent_jobs in plugin {name}'s plugin.json as docs/plugins.md describes, then install again."
    if not isinstance(shipped, list):
        raise HubError("bad_manifest", f"Plugin {name}: persistent_jobs must be a list.", fix)
    for job in shipped:
        if not (isinstance(job, dict) and isinstance(job.get("title"), str) and job["title"]
                and isinstance(job.get("description", ""), str) and isinstance(job.get("args", {}), dict)
                and job.get("cap") in declared_caps):
            raise HubError("bad_manifest", f"Plugin {name}: each persistent job needs a title, one of the plugin's "
                                           f"own hub caps as cap, and optionally a description and args (an "
                                           f"object); {job!r} has not.", fix)


def installed(hub, name, manifest, actor):
    """Plugin `name` was installed or replaced by `actor` (None: the hub's own defaults): end the kept
    calls into its hub caps, so its new code's start in their place (no old connection beside a new
    one), and make each persistent job its manifest ships that the system owner does not have."""
    with hub._lock:
        who = (hub.auth.system, None) if actor is None else hub.auth.actor(**actor)
    for guid, kept in list(hub.events.kept.items()):
        if kept.get("plugin") == name:
            _stop_kept(hub, guid, who, f"as plugin {name} was installed again")
    with hub._lock, hub._db:
        for job in manifest.get("persistent_jobs", []):
            if hub._db.execute("SELECT 1 FROM jobs WHERE owner = ? AND worker = 'hub' AND cap = ?",
                               (hub.auth.system, job["cap"])).fetchone():
                continue
            guid = str(uuid.uuid4())
            hub._db.execute(
                "INSERT INTO jobs (guid, moniker, title, description, owner, event, payload, worker, cap, args, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, '{}', 'hub', ?, ?, ?)",
                (guid, hub._new_moniker(guid), job["title"], job.get("description", ""), hub.auth.system,
                 PERSISTENT, job["cap"], json.dumps(job.get("args", {})), hub.clock()))
