"""Huddles from the live band (cutover brief P3), for the cutover's import command (brief I1:
deploy/cutover/import05.py), which calls run(call, live, dry_run, ids) with this plugin's Call as the
hub's system owner.

`live` is the folder of the read-only copy of the live hub (I1's copy_live.py): the huddle records are
in live/data/records.db (table "r:huddle.huddle") and their threads in live/data/stream-events.db
(events of the stream each record names). Both are opened read-only.

Each live huddle becomes a huddle here as the plugin makes them: a stream at the hub with every event
of the live thread, in order, at its live time and by its live author (so seq stays as it was: a
cursor an agent kept still points at the same event), then the record, keeping the live id (body `id`
and `from05`), title, roles, project, creator, person, state and times. 0.4's posts carried into 0.5
(status events with `kind04` / `data04`) come as they are. Pins and votes: live has none to bring (0.5
dropped them when it imported 0.4's rooms; they stay in the 0.4 archive).

Idempotent: a huddle whose live id is already here (body `from05`) is skipped and its GUID still goes
into `ids`. The record is made after its stream is full, so a run cut short leaves at most one stream
with no huddle, which the next run does not reuse (and reports nothing about: it is plain history).
A dry run reads and counts only.
"""

import importlib.util
import json
import pathlib
import sqlite3

_spec = importlib.util.spec_from_file_location(f"{__name__}_hub", pathlib.Path(__file__).with_name("hub.py"))
huddle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(huddle)


def _ro(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _json(value, default):
    try:
        got = json.loads(value) if value else default
    except ValueError:
        return default
    return got if isinstance(got, type(default)) else default


def run(call, live, dry_run, ids):
    live = pathlib.Path(live)
    out = {"huddle": {"live": 0, "new": 0, "skipped": 0}, "events": {"live": 0, "new": 0, "skipped": 0}, "notes": []}
    records, streams = _ro(live / "data" / "records.db"), _ro(live / "data" / "stream-events.db")
    try:
        if "r:huddle.huddle" not in _tables(records):
            out["notes"].append("the live copy has no huddle records")
            return out
        have = {r["body"]["from05"]: r for r in huddle.everyone(call) if r["body"].get("from05")}
        rows = records.execute('SELECT * FROM "r:huddle.huddle" ORDER BY created, id').fetchall()
        for row in rows:
            events = streams.execute("SELECT seq, at, type, by, body FROM events WHERE stream = ? ORDER BY seq",
                                     (row["stream"],)).fetchall()
            out["huddle"]["live"] += 1
            out["events"]["live"] += len(events)
            if row["archived"] is not None:
                out["notes"].append(f"huddle {row['id']} is archived on the live hub; brought as it is, state "
                                    f"{row['state']}")
            if row["id"] in have:
                ids[row["id"]] = have[row["id"]]["guid"]
                out["huddle"]["skipped"] += 1
                out["events"]["skipped"] += len(events)
                continue
            if [e["seq"] for e in events] != list(range(1, len(events) + 1)):
                out["notes"].append(f"huddle {row['id']}: its live seqs are not 1 to {len(events)}; they are "
                                    "renumbered from 1 here")
            out["huddle"]["new"] += 1
            out["events"]["new"] += len(events)
            if dry_run:
                continue
            title = row["title"] or f"huddle {row['id']}"
            stream = call.open_stream(title, "A huddle: a group thread where people and agents in roles work "
                                             "something out. Read it with huddle.read; add to it with huddle.post. "
                                             f"Brought from the live band (its huddle {row['id']}).")
            for e in events:
                try:
                    data = json.loads(e["body"])
                except ValueError:                   # not JSON: kept as its text
                    data = {"text": bytes(e["body"]).decode("utf-8", "replace")}
                call.append(stream["guid"], huddle.event(e["type"], e["by"], data, e["at"]))
            record = call.create(huddle.TYPE, title, "A huddle.", body={
                "id": row["id"], "from05": row["id"], "roles": [str(r) for r in _json(row["roles"], [])],
                "project": row["project"], "stream": stream["guid"], "stream_moniker": stream["moniker"],
                "state": row["state"] or "open", "creator": row["creator"], "person": row["person"],
                "created05": row["created"], "updated05": row["updated"], "stream05": row["stream"]})
            ids[row["id"]] = record["guid"]
    finally:
        records.close()
        streams.close()
    return out
