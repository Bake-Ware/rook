"""Whiteboards from the live band (cutover brief P3), for the cutover's import command (brief I1:
deploy/cutover/import05.py), which calls run(call, live, dry_run, ids) with this plugin's Call as the
hub's system owner, after the workbench's import (brief P1).

`live` is the folder of the read-only copy of the live hub (I1's copy_live.py); the boards are in
live/data/records.db, table "r:whiteboard.board", opened read-only.

Each live board becomes a board here on the same task or project id: the workbench keeps live's ids
(P1), so the board stays on its task. It keeps its text, who wrote it last (`by`) and when
(`updated`), and its live id (body `id` and `from05`).

Idempotent: a board whose live id is here already (body `from05`) is skipped. A task or project that
already has a board written on this hub keeps it: the live one is skipped and named in the notes. A
board whose task or project the workbench's import did not bring (it runs first and puts every
task and project it brings in `ids`) is still brought, and counted in the notes. A dry run reads and counts only.
"""

import importlib.util
import pathlib
import sqlite3

_spec = importlib.util.spec_from_file_location(f"{__name__}_hub", pathlib.Path(__file__).with_name("hub.py"))
whiteboard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(whiteboard)


def run(call, live, dry_run, ids):
    out = {"whiteboard": {"live": 0, "new": 0, "skipped": 0}, "notes": []}
    db = sqlite3.connect(f"file:{pathlib.Path(live) / 'data' / 'records.db'}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'r:whiteboard.board'").fetchone():
            out["notes"].append("the live copy has no whiteboard records")
            return out
        here = call.search(whiteboard.TYPE, limit=-1)
        have = {r["body"]["from05"]: r for r in here if r["body"].get("from05")}
        taken = {(k, r["body"][k]) for r in here for k in ("task", "project") if r["body"].get(k)}
        orphans, found = 0, 0
        for row in db.execute('SELECT * FROM "r:whiteboard.board" ORDER BY created, id'):
            out["whiteboard"]["live"] += 1
            key = "task" if row["task"] is not None else "project"
            ref = row[key]
            if row["id"] in have:
                ids[row["id"]] = have[row["id"]]["guid"]
                out["whiteboard"]["skipped"] += 1
                continue
            if (key, ref) in taken:
                out["whiteboard"]["skipped"] += 1
                out["notes"].append(f"{key} {ref} has a board written on this hub already; live board {row['id']} "
                                    "left out")
                continue
            if ref in ids:
                found += 1
            else:
                orphans += 1
            out["whiteboard"]["new"] += 1
            if dry_run:
                continue
            record = call.create(whiteboard.TYPE, f"Whiteboard of {key} {ref}", f"The whiteboard of {key} {ref}.",
                                 body={key: ref, "text": row["text"] or "", "by": row["by"], "updated": row["updated"],
                                       "id": row["id"], "from05": row["id"], "created05": row["created"]})
            taken.add((key, ref))
            ids[row["id"]] = record["guid"]
        if dry_run:
            pass                                     # a dry run's ids are not filled: nothing to tell
        elif not found and orphans:
            out["notes"].append("no task or project of these boards came from the workbench's import (it did not run "
                                "first?); the boards are brought on their live ids all the same")
        elif orphans:
            out["notes"].append(f"{orphans} boards are on a task or project the workbench's import did not bring")
    finally:
        db.close()
    return out
