"""The cutover import of tasks, projects and concepts from the live band (cutover brief P1).

I1's entry command (deploy/cutover/import05.py) calls `run(call, live, dry_run, ids)` once for this
plugin: `call` is this plugin's Call as the hub's system owner, `live` the folder of a read-only
copy of the live hub's data (records in live/"data"/"records.db"), `ids` a dict every importer
shares, live id -> Core record GUID (history rows have no id of their own and are not in it).

Every live record of the five types (task.task, task.comment, task.signoff, project.project,
concept.concept) becomes one Core record whose body is the record as live's caps gave it, with
its live id, revision, times, creator and person kept; every history row of a type that keeps
history (h:<type>) becomes one `<type>.history` record. Each record made carries body.from05, the
live row it came from; a row whose from05 is already there is skipped, so a second run changes
nothing. Nothing is read from live but the records file, which is opened read-only.
"""

import json
import pathlib
import sqlite3

from rook_hub.library import Error

kit = None

KIT_COLUMNS = ("id", "revision", "created", "updated", "archived", "creator", "person")


def _kit():
    """The plugin's hub module, beside this file, loaded once."""
    global kit
    if kit is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("rook_tasks_import05_hub", pathlib.Path(__file__).with_name("hub.py"))
        kit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kit)
    return kit


def _open(live):
    path = pathlib.Path(live) / "data" / "records.db"
    if not path.is_file():
        raise Error("no_live_records", f"No live records at {path}.",
                    "Make the live copy first (deploy/cutover/copy_live.py) and give its folder.")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _value(spec, value):
    if value is not None and spec.get("type") in ("list", "map", "json"):
        return json.loads(value)
    if value is not None and spec.get("type") == "bool":
        return bool(value)
    return value


def _made(call, type):
    """{from05: Core GUID} of what an earlier run made of this type."""
    return {r["body"]["from05"]: r["guid"] for r in call.search(type, limit=-1) if r["body"].get("from05")}


def run(call, live, dry_run=True, ids=None):
    """Import every task, comment, sign-off, project and concept, with history. Returns counts per type."""
    k = _kit()
    ids = {} if ids is None else ids
    db = _open(live)
    tables, counts, notes = _tables(db), {}, []
    try:
        # Projects and concepts first: a task's project names one.
        for kind in (k.PROJECT, k.CONCEPT, k.TASK, k.COMMENT, k.SIGNOFF):
            table = f"r:{kind.type}"
            rows = db.execute(f'SELECT * FROM "{table}" ORDER BY created, id').fetchall() if table in tables else []
            if table not in tables:
                notes.append(f"live has no table {table}")
            made, n = _made(call, kind.type), {"live": len(rows), "new": 0, "skipped": 0}
            for row in rows:
                if row["id"] in made:
                    n["skipped"] += 1
                    ids[row["id"]] = made[row["id"]]
                    continue
                body = {**{c: row[c] for c in KIT_COLUMNS},
                        **{f: _value(spec, row[f] if f in row.keys() else None) for f, spec in kind.fields.items()},
                        "from05": row["id"]}
                n["new"] += 1
                if not dry_run:
                    ids[row["id"]] = call.create(kind.type, k._title(kind, body), body=body)["guid"]
            counts[kind.type] = n
            if kind.history:
                counts[kind.type + ".history"] = _history(call, db, tables, kind, dry_run, notes)
    finally:
        db.close()
    return {**counts, "notes": notes}


def _history(call, db, tables, kind, dry_run, notes):
    table = f"h:{kind.type}"
    if table not in tables:
        notes.append(f"live has no table {table}")
        return {"live": 0, "new": 0, "skipped": 0}
    rows = db.execute(f'SELECT * FROM "{table}" ORDER BY id, revision').fetchall()
    made, n = _made(call, kind.type + ".history"), {"live": len(rows), "new": 0, "skipped": 0}
    for row in rows:
        key = f"{row['id']}@{row['revision']}"
        if key in made:
            n["skipped"] += 1
            continue
        n["new"] += 1
        if not dry_run:
            body = {"id": row["id"], "revision": row["revision"], "ts": row["ts"], "actor": row["actor"],
                    "op": row["op"], "data": json.loads(row["data"]), "from05": key}
            call.create(kind.type + ".history", f"{row['id']} revision {row['revision']}", body=body)["guid"]
    return n
