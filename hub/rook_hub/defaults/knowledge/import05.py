"""Import the live band's knowledge (0.5) into this hub, once, at the cutover (brief P2).

Called by the shared entry command (deploy/cutover/import05.py, brief I1) as
`run(call, live, dry_run, ids)`: `call` is this plugin's library Call as the hub's system owner, `live`
the folder of a read-only copy of the live hub (copy_live.py: live/data/records.db), `ids` the map
every importer shares (live id -> new GUID).

What it reads, opened read-only: the records kit's tables for knowledge.knowledge, `r:knowledge.knowledge`
(one row per page: id, revision, created, updated, archived, creator, person and the fields) and
`h:knowledge.knowledge` (one snapshot per write: revision, ts, actor, op, data), with `kit_schema` for
which fields hold JSON. Folders are each page's `parent` (the kit kept them in kit_refs too: the same
pairs), links are the [[slug]] text in the bodies, sources are a field: all of it comes over as it is.

What it writes, as hub.py keeps pages: one `knowledge` record per page whose body is the page with its
live id, slug, revision, times and creator unchanged, and one `knowledge-revision` record per snapshot.
Each carries `from05` (the page's live id; `<id>:<revision>` for a snapshot), so a second run finds
them and makes nothing again. A page already here is left as it is, even if the copy is newer. A live
page whose slug a page made on this hub already took is not imported, and the notes say which.
Columns the kit kept that this plugin has no field for (none today) are kept in the body as `attrs`.

Nothing is printed of a page but counts; a dry run (the default of the entry command) only counts.
"""

import json
import pathlib
import sqlite3

PAGE, REVISION = "knowledge", "knowledge-revision"
TABLE, HISTORY = "r:knowledge.knowledge", "h:knowledge.knowledge"
KIT = ("id", "revision", "created", "updated", "archived", "creator", "person")
FIELDS = ("title", "slug", "body", "kind", "parent", "tags", "sources", "verification", "review_note",
          "reviewed_by", "reviewed_at")
JSON_TYPES = {"json", "list", "map"}


def read(live):
    """(pages, snapshots, bands) from the copy: pages as hub.py keeps them, snapshots by page id."""
    path = pathlib.Path(live) / "data" / "records.db"
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if TABLE not in tables:
            return [], {}, set()
        row = db.execute("SELECT fields FROM kit_schema WHERE type = 'knowledge.knowledge'").fetchone()
        types = {f: spec.get("type", "str") for f, spec in json.loads(row["fields"]).items()} if row else {}

        def value(column, v):
            return json.loads(v) if v is not None and types.get(column) in JSON_TYPES else v

        pages, bands = [], set()
        for r in db.execute(f'SELECT * FROM "{TABLE}" ORDER BY created, id'):
            bands.add(r["band"])
            page = {k: value(k, r[k]) if k in r.keys() else None for k in KIT + FIELDS}
            extra = {k: value(k, r[k]) for k in r.keys() if k not in KIT + FIELDS + ("band",) and r[k] is not None}
            if extra:
                page["attrs"] = extra
            pages.append(page)
        snaps = {}
        if HISTORY in tables:
            for r in db.execute(f'SELECT id, revision, ts, actor, op, data FROM "{HISTORY}" ORDER BY id, revision'):
                snaps.setdefault(r["id"], []).append({"revision": r["revision"], "ts": r["ts"], "actor": r["actor"],
                                                      "op": r["op"], "data": json.loads(r["data"])})
        return pages, snaps, bands
    finally:
        db.close()


def run(call, live, dry_run, ids):
    pages, snaps, bands = read(live)
    here = call.search(PAGE, limit=-1)
    done = {r["body"].get("from05"): r["guid"] for r in here if r["body"].get("from05")}
    slugs = {r["body"].get("slug"): r["body"].get("id") for r in here}
    revs_done = {r["body"].get("from05") for r in call.search(REVISION, limit=-1) if r["body"].get("from05")}
    out = {PAGE: {"live": len(pages), "new": 0, "skipped": 0},
           REVISION: {"live": sum(map(len, snaps.values())), "new": 0, "skipped": 0}, "notes": []}
    if len(bands) > 1:
        out["notes"].append(f"knowledge: the copy holds pages of {len(bands)} bands; all are imported as one wiki.")
    for page in pages:
        pid = page["id"]
        if pid in done:
            out[PAGE]["skipped"] += 1
            ids[pid] = done[pid]
        elif slugs.get(page["slug"]) not in (None, pid):
            out[PAGE]["skipped"] += 1
            out[REVISION]["skipped"] += len(snaps.get(pid, ()))
            out["notes"].append(f"knowledge: live page {pid} not imported: slug {page['slug']} is taken here by "
                                f"{slugs[page['slug']]}.")
            continue
        else:
            out[PAGE]["new"] += 1
            if not dry_run:
                ids[pid] = done[pid] = call.create(PAGE, page["title"], body=dict(page, from05=pid))["guid"]
                slugs[page["slug"]] = pid
        for snap in snaps.get(pid, ()):
            mark = f"{pid}:{snap['revision']}"
            if mark in revs_done:
                out[REVISION]["skipped"] += 1
                continue
            out[REVISION]["new"] += 1
            if not dry_run:
                call.create(REVISION, f"{page['slug']} r{snap['revision']}", body=dict(snap, page=pid, from05=mark))
                revs_done.add(mark)
    orphans = set(snaps) - {p["id"] for p in pages}
    if orphans:
        out[REVISION]["skipped"] += sum(len(snaps[o]) for o in orphans)
        out["notes"].append(f"knowledge: {len(orphans)} pages in the history are gone from the copy; their "
                            f"snapshots are not imported.")
    return out
