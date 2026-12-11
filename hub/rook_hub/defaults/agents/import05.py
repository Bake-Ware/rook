"""The live 0.5 hub's agents, brought here at cutover (brief I1). Called by deploy/cutover/import05.py
as `run(call, live, dry_run, ids)`, with this plugin's own Call (as the system owner), so only this
plugin's code writes its record types (K2). Not loaded by the hub: it is not hub.py nor a hub_*.py part.

What comes over, from the copy copy_live.py made (`live`, read-only):

- **agents** (0.5 records agent.agent): one `agent` record each, its fields as 0.5 kept them (persona,
  prompt, skills, grants, backend, model, always_on, cwd) in the body, with `from05` its 0.5 id. The house
  agent is the record this hub already has: its fields are taken from 0.5, except its prompt, which stays
  this plugin's persona (personas/house.md, the port of 0.5's own words); 0.5's text is kept as `prompt05`.
- **memory and notepad** (0.5 records agent.memory and agent.note): kept on their agent's record as
  `memory05` and `notes05`, [{id, text, created, updated, archived}], in order. The memory here is built by
  dreams from the conversations (hub_memory.py), which come over too, so it learns them again from there.
- **sessions** (0.5 streams of kind session): each becomes a stream here with every event in order, at
  its own time, as 0.5's wire event ({at, type, by, data}; 0.5's `agents.<name>` as `agent:<name>`), and an
  `agent-session` record keeping 0.5's harness session id and engine, so the next turn resumes it. The
  house agent's session with a person is that person's conversation here, unless they already have one on
  this hub: then it is kept beside it as history. Sessions with agents or jobs, and other agents' sessions,
  are kept as history: their records have no user, so no turn takes them up.

Running it again makes nothing twice: what carries `from05` is skipped. A session imported before gets
only the events 0.5 added to it since (its record keeps `seq05`, the last 0.5 event it has), so a rehearsal
import and the one at the flip leave every conversation whole. Agents' fields, memories and notes are taken
once, at their first import.
"""

import json
import sqlite3

AGENT, SESSION, HOUSE = "agent", "agent-session", "house"
FIELDS = ("persona", "prompt", "skills", "grants", "backend", "model", "always_on", "cwd")


def _db(live, name):
    db = sqlite3.connect(f"file:{live / 'data' / name}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _rows(db, table):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
        return []
    return [dict(r) for r in db.execute(f'SELECT * FROM "{table}" ORDER BY created')]


def _decode(rec):
    for key in ("skills", "grants", "model"):
        if isinstance(rec.get(key), str):
            rec[key] = json.loads(rec[key])
    if rec.get("always_on") is not None:
        rec["always_on"] = rec["always_on"] not in (0, "0", False, "false")
    return rec


class _At:
    """What is written meanwhile carries the 0.5 time `when` (a record's created time, an event's)."""

    def __init__(self, call, when):
        self.hub, self.when = call._hub, when

    def __enter__(self):
        self.clock = self.hub.clock
        if self.when:
            self.hub.clock = lambda: self.when

    def __exit__(self, *exc):
        self.hub.clock = self.clock


def _wire(event):
    """A 0.5 stream event as this plugin keeps a conversation entry: {at, type, by, data}."""
    by = event["by"] or ""
    if by.startswith("agents."):
        by = "agent:" + by[len("agents."):]
    data = json.loads(event["body"]) if event["body"] else {}
    if event["type"] == "input" and isinstance(data, dict) and "from" not in data:
        kind = by.partition(":")[0]
        data = dict(data, **{"from": by, "channel": {"person": "site", "agent": "door", "system": "job"}.get(kind, "door")})
    return json.dumps({"at": event["at"], "type": event["type"], "by": by, "data": data}, ensure_ascii=False)


def run(call, live, dry_run, ids):
    records = _db(live, "records.db")
    try:
        agents = [_decode(r) for r in _rows(records, "r:agent.agent")]
        memory = _rows(records, "r:agent.memory")
        notes = _rows(records, "r:agent.note")
    finally:
        records.close()
    report = {"agent": {"live": 0, "new": 0, "skipped": 0}, "agent.memory": {"live": len(memory), "new": 0, "skipped": 0},
              "agent.note": {"live": len(notes), "new": 0, "skipped": 0},
              "agent-session": {"live": 0, "new": 0, "skipped": 0}, "notes": []}
    here = {r["body"].get("from05"): r for r in call.search(AGENT, limit=-1) if r["body"].get("from05")}
    house = next((r for r in call.search(AGENT, limit=-1) if r["body"].get("name") == HOUSE), None)

    def kept(rows, agent):
        return [{"id": r["id"], "text": r["text"], "created": r["created"], "updated": r["updated"],
                 "archived": r["archived"]} for r in rows if r["agent"] == agent]

    for rec in agents:
        if rec.get("archived"):
            report["notes"].append(f"agent {rec['name']} is archived on 0.5: left out.")
            continue
        report["agent"]["live"] += 1
        mem, pad = kept(memory, rec["name"]), kept(notes, rec["name"])
        if rec["id"] in here:
            report["agent"]["skipped"] += 1
            report["agent.memory"]["skipped"] += len(mem)
            report["agent.note"]["skipped"] += len(pad)
            ids[rec["id"]] = here[rec["id"]]["guid"]
            continue
        report["agent"]["new"] += 1
        report["agent.memory"]["new"] += len(mem)
        report["agent.note"]["new"] += len(pad)
        if dry_run:
            continue
        fields = {k: rec.get(k) for k in FIELDS if rec.get(k) is not None}
        body = {"name": rec["name"], **fields, "from05": rec["id"], "memory05": mem, "notes05": pad}
        if rec["name"] == HOUSE and house is not None:
            body["prompt05"] = body.pop("prompt", None)
            made = call.update(house["guid"], body=dict(house["body"], **body))
        else:
            with _At(call, rec.get("created")):
                made = call.create(AGENT, rec.get("title") or rec["name"], rec.get("summary") or "", body=body)
        ids[rec["id"]] = made["guid"]
    others = sorted({r["name"] for r in agents if r["name"] != HOUSE and not r.get("archived")})
    if others:
        report["notes"].append(f"agents {', '.join(others)} are kept as records; this hub's agent caps answer for "
                               "the house agent only, so they do not take turns here.")
    if any(r.get("grants") for r in agents):
        report["notes"].append("0.5's per-agent grants are kept in each record's body; Rook Core has no grants.")
    if memory or notes:
        report["notes"].append("0.5 memories and notepad notes are kept on their agent's record (memory05, notes05); "
                               "the house agent's memory here is dreamed from the imported conversations.")
    _sessions(call, live, dry_run, ids, report)
    return report


def _sessions(call, live, dry_run, ids, report):
    events = _db(live, "stream-events.db")
    try:
        streams = [dict(r) for r in events.execute("SELECT * FROM streams WHERE kind = 'session' ORDER BY created")]
        here = {r["body"].get("from05"): r for r in call.search(SESSION, limit=-1) if r["body"].get("from05")}
        current = {r["body"].get("user") for r in call.search(SESSION, limit=-1)
                   if r["body"].get("agent") == HOUSE and r["body"].get("user")}
        for stream in streams:
            attrs = json.loads(stream["attrs"] or "{}")
            agent, party = attrs.get("agent") or "", attrs.get("party") or ""
            report["agent-session"]["live"] += 1
            if stream["id"] in here:
                report["agent-session"]["skipped"] += 1
                ids[stream["id"]] = here[stream["id"]]["guid"]
                _tail(call, events, stream, here[stream["id"]], dry_run, report)
                continue
            report["agent-session"]["new"] += 1
            person, user = None, None
            if agent == HOUSE and party.startswith("person:"):
                try:
                    # the people step put the live name's user here in ids, whatever its case (bake, Bake)
                    person = call.person(ids.get(party) or party[len("person:"):])
                except Exception:          # that person is not here: kept as history, said below
                    report["notes"].append(f"session {stream['title']}: {party} is not on this hub; kept as history.")
                if person and person["guid"] in current:
                    report["notes"].append(f"session {stream['title']}: {person['name']} already talks with the house "
                                           "agent on this hub, so 0.5's conversation is kept beside it as history.")
                elif person:
                    user = person["guid"]
                    current.add(user)
            count = events.execute("SELECT COUNT(*) FROM events WHERE stream = ?", (stream["id"],)).fetchone()[0]
            if dry_run:
                continue
            writer = call.as_caller(person["guid"]) if person else call
            with _At(call, stream["created"]):
                opened = writer.open_stream(stream["title"], f"{stream['title']}: the conversation as 0.5 kept it, "
                                            f"{count} events, imported at cutover.")
            last = _append(call, writer, events, stream["id"], opened["guid"], 0, person is not None)
            body = {"agent": agent, "user": user, "party": party, "stream": opened["guid"],
                    "harness": attrs.get("harness"), "harness_backend": attrs.get("harness_backend"),
                    "from05": stream["id"], "seq05": last}
            with _At(call, stream["created"]):
                made = writer.create(SESSION, stream["title"], f"{stream['title']}, from 0.5.", body=body,
                                     owner=person["guid"] if person else None)
            ids[stream["id"]] = made["guid"]
    finally:
        events.close()


def _append(call, writer, events, live_stream, stream, after, as_person):
    """Append the 0.5 events of `live_stream` after seq `after`, in order, each at its own time; the last seq."""
    last = after
    for event in events.execute("SELECT * FROM events WHERE stream = ? AND seq > ? ORDER BY seq", (live_stream, after)):
        with _At(call, event["at"]):
            writer.append(stream, _wire(event), by_caller=event["type"] == "input" and as_person)
        last = event["seq"]
    return last


def _tail(call, events, stream, record, dry_run, report):
    """A session imported by an earlier run: what 0.5 added to it since (the live hub ran on until the flip)."""
    body = record["body"]
    after = body.get("seq05") or 0
    more = events.execute("SELECT COUNT(*) FROM events WHERE stream = ? AND seq > ?", (stream["id"], after)).fetchone()[0]
    if not more:
        return
    report["agent-session"].setdefault("events_added", 0)
    report["agent-session"]["events_added"] += more
    if dry_run:
        return
    writer = call.as_caller(body["user"]) if body.get("user") else call
    last = _append(call, writer, events, stream["id"], body["stream"], after, bool(body.get("user")))
    call.update(record["guid"], body=dict(call.get(record["guid"])["body"], seq05=last))
