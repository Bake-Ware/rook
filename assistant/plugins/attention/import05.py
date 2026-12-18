"""The cutover import of attention records from the live band (cutover brief G2).

I1's entry command (deploy/cutover/import05.py) calls `run(call, live, dry_run, ids)` once for this
plugin: `call` is this plugin's Call as the hub's system owner, `live` the folder of a read-only copy
of the live hub's data (records in live/"data"/"records.db", table "r:attention.attention"), `ids`
a dict every importer shares, live id -> Core record GUID.

Every live attention record, archived ones too, becomes one Core record whose body is the record as
live's caps gave it, with its live id, revision, times, creator and person kept, and body.from05,
the live row it came from; a row whose from05 is already here is skipped, so a second run changes
nothing. Nothing is read from live but the records file, which is opened read-only. The attention
job itself is a live job like any other: I1's jobs step brings it.
"""

import importlib.util
import pathlib
import sqlite3

_spec = importlib.util.spec_from_file_location(f"{__name__}_hub", pathlib.Path(__file__).with_name("hub.py"))
attention = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(attention)

TABLE = f"r:{attention.TYPE}"


def run(call, live, dry_run, ids):
    out = {attention.TYPE: {"live": 0, "new": 0, "skipped": 0}, "notes": []}
    path = pathlib.Path(live) / "data" / "records.db"
    if not path.is_file():
        out["notes"].append(f"no live records at {path}")
        return out
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone():
            out["notes"].append("the live copy has no attention records")
            return out
        made = {r["body"]["from05"]: r["guid"] for r in call.search(attention.TYPE, limit=-1)
                if r["body"].get("from05")}
        n = out[attention.TYPE]
        for row in db.execute(f'SELECT * FROM "{TABLE}" ORDER BY created, id'):
            n["live"] += 1
            if row["id"] in made:
                n["skipped"] += 1
                ids[row["id"]] = made[row["id"]]
                continue
            n["new"] += 1
            if dry_run:
                continue
            keys = row.keys()
            body = {**{c: row[c] for c in attention.KIT},
                    **{f: row[f] if f in keys else None for f in attention.FIELDS}, "from05": row["id"]}
            ids[row["id"]] = call.create(attention.TYPE, body["summary"] or "", body=body)["guid"]
    finally:
        db.close()
    return out
