"""The cutover import of Telegram account links from the live band (cutover brief P4, with I1).

I1's entry command (deploy/cutover/import05.py) calls `run(call, live, dry_run, ids)` once for this
plugin: `call` is this plugin's Call as the hub's system owner, `live` the folder of a read-only copy
of the live hub's data, `ids` the dict every importer shares ("person:<name>" -> Core user GUID once
I1's people step ran).

Each live link (0.5's record `telegram.link` in live/"data"/"records.db", table "r:telegram.link":
person, user, chat, name), not archived, becomes one `telegram-link` record for the same person, with
body.from05 the live id; one whose from05 is already here is skipped, so a second run changes
nothing. A person not on this hub, or one who linked here already (this hub's link is newer), is
skipped and said in the notes. Nothing is read from live but that table, opened read-only.
"""

import pathlib
import sqlite3

from rook_hub.library import Error

PLUGIN, TYPE = "telegram", "telegram-link"
TABLE = f"r:{PLUGIN}.link"


def run(call, live, dry_run, ids):
    path = pathlib.Path(live) / "data" / "records.db"
    if not path.is_file():
        raise Error("no_live_records", f"No live records at {path}.",
                    "Make the live copy first (deploy/cutover/copy_live.py) and give its folder.")
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)).fetchone():
            return {TYPE: {"live": 0, "new": 0, "skipped": 0}, "notes": [f"live has no {TABLE} table"]}
        rows = db.execute(f'SELECT * FROM "{TABLE}" WHERE archived IS NULL ORDER BY updated').fetchall()
    finally:
        db.close()
    here = call.search(TYPE, limit=-1)
    done = {r["body"].get("from05") for r in here}
    linked = {r["body"].get("person") for r in here} | {r["body"].get("user") for r in here}
    made, skipped, notes = 0, 0, []
    for row in rows:
        name = str(row["person"] or "").removeprefix("person:")
        if row["id"] in done:
            skipped += 1
            continue
        guid = ids.get(f"person:{name}") or _guid(call, name)
        if guid is None:
            skipped += 1
            notes.append(f"{name or 'a link with no person'}: no such person here; they link again (telegram.link)")
            continue
        if guid in linked or str(row["user"]) in linked:
            skipped += 1
            notes.append(f"{name}: already linked on this hub; that link is kept")
            continue
        if not dry_run:
            call.create(TYPE, f"Telegram account of {name}", body={
                "person": guid, "user": str(row["user"]), "chat": str(row["chat"] or ""),
                "name": str(row["name"] or ""), "from05": row["id"]}, owner=guid)
        linked |= {guid, str(row["user"])}
        made += 1
    return {TYPE: {"live": len(rows), "new": made, "skipped": skipped}, "notes": notes}


def _guid(call, name):
    same = [u for u in call._hub.auth.list_users() if not u.get("revoked_at") and u["name"].casefold() == name.casefold()]
    return same[0]["guid"] if len(same) == 1 else None
