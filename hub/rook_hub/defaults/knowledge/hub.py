"""knowledge: the shared wiki, ported from the live band's plugin (0.5, origin/live rook/plugins/knowledge,
cutover brief P2). The same caps, arguments and replies: knowledge.list, .search, .get, .create, .update,
.archive, .history, .review and .link.

A page links others as [[slug]]; get shows links both ways and the page's child pages (a folder page is
a page's `parent`). Provenance instead of verification: a statement cites its source as a footnote
[^key], and `sources` say where it came from (the person said so, a journal entry, a commit, a file, a
page, or the agent's own conclusion), who added it and when. A person's review (verified, disputed,
unverified) is kept with the page. A page of kind `skill` is a playbook: agent.skill reads it when no
plugin ships a skill by that name.

Storage. On the live band the records kit kept a page as a row with a revision, a snapshot per write and
an FTS5 index over title and body. Rook Core's records have no revisions, so this plugin keeps them
itself, in two record types it owns (K2):

- `knowledge`: one record per page. Its title is the page's title; its body is the page as the live
  band's caps gave it: id (r_ and 16 hex, minted here as the kit minted it, so a page keeps its live
  id when imported), revision, created, updated, archived, creator, person, and the fields title, slug,
  body, kind, parent (a page id), tags, sources, verification, review_note, reviewed_by, reviewed_at.
- `knowledge-revision`: one record per write, as the kit's history table: {page, revision, ts, actor,
  op, data}, data being the page's fields after the write.

Each load reads them all once into an index in memory: pages by id and slug, and an FTS5 table over
title and body ranked by bm25, as the kit's search was. Every write goes through this module, which
keeps the index in step. Handlers are plain functions, so a read-check-write (a revision check) runs
whole on the hub's loop with nothing in between.

Nothing here bounds a call: list and search give every match unless the caller passes `limit`.
"""

import re
import sqlite3
import time
import uuid

from rook_hub.library import Error

PAGE, REVISION = "knowledge", "knowledge-revision"
KINDS = ["fact", "decision", "procedure", "observation", "question", "summary", "skill"]
VERDICTS = ["verified", "disputed", "unverified"]
FIELDS = ("title", "slug", "body", "kind", "parent", "tags", "sources", "verification", "review_note",
          "reviewed_by", "reviewed_at")
KIT = ("id", "revision", "created", "updated", "archived", "creator", "person")
ORDERS = ("created", "updated") + FIELDS

WIKI = re.compile(r"\[\[([a-z0-9][a-z0-9-]{0,79})\]\]")
CITE = re.compile(r"\[\^([A-Za-z0-9_-]{1,32})\](?!:)")
DEFINED = re.compile(r"^\[\^([A-Za-z0-9_-]{1,32})\]:", re.M)
SLUG = "^[a-z0-9][a-z0-9-]{0,79}$"
KEY = "^[A-Za-z0-9_-]{1,32}$"
SOURCE_KIND = "^[a-z][a-z0-9_]{0,31}$"
SOURCE_KINDS = ("user (the person said so; quote their words), agent (your own conclusion), journal, commit, pr, "
                "file, url, page, task, chat, session.")


# ------------------------------------------------------------------ the arguments each cap takes

def _s(doc=None, **more):
    return dict({"type": "string"}, **({"description": doc} if doc else {}), **more)


ID = _s("Id or slug.")
SOURCE = {"type": "object", "required": ["kind"], "additionalProperties": False, "properties": {
    "key": _s("What the body cites: [^key].", pattern=KEY),
    "kind": _s(SOURCE_KINDS, pattern=SOURCE_KIND),
    "ref": _s("Where to find it: a journal id, commit, path, URL, slug, or who said it."),
    "quote": _s(), "note": _s()}}
SOURCES = {"type": "array", "items": SOURCE}
TAGS = {"type": "array", "items": {"type": "string"}}
KIND = _s(None, enum=KINDS)


def _obj(required, **properties):
    return {"type": "object", "required": list(required), "additionalProperties": False, "properties": properties}


SCHEMAS = {
    "list": _obj([], where={"type": "object", "description": "Field = value filters."},
                 archived={"type": "boolean", "description": "List archived records instead (default false)."},
                 limit={"type": "integer", "minimum": 1, "description": "At most this many; none: every one."},
                 offset={"type": "integer", "minimum": 0},
                 order=_s("Field to sort by; prefix - for descending (default -updated).")),
    "search": _obj(["query"], query=_s("Words to find (all must match)."),
                   limit={"type": "integer", "minimum": 1, "description": "At most this many; none: every match."}),
    "get": _obj(["id"], id=ID),
    "history": _obj(["id"], id=_s("Record id.")),
    "archive": _obj(["id", "revision"], id=_s("Record id."),
                    revision={"type": "integer", "description": "Current revision (refused if the record changed since)."},
                    restore={"type": "boolean", "description": "Bring an archived record back."}),
    "create": _obj(["title"], title=_s(), body=_s("Markdown; [[slug]] links a page, [^key] cites a source."),
                   slug=_s("Default from the title.", pattern=SLUG), kind=KIND,
                   parent=_s("Folder page id or slug."), tags=TAGS, sources=SOURCES),
    "update": _obj(["id", "revision"], id=ID, revision={"type": "integer"}, title=_s(), body=_s(),
                   slug=_s(None, pattern=SLUG), kind=KIND,
                   parent=_s("Folder page id or slug; empty to move to the top."), tags=TAGS, sources=SOURCES),
    "review": _obj(["id", "verdict"], id=ID, verdict=_s(None, enum=VERDICTS), note=_s(),
                   revision={"type": "integer", "description": "The revision you reviewed; blank: the current one."}),
    "link": _obj(["id", "kind"], id=ID, kind=_s(None, pattern=SOURCE_KIND), ref=_s(), key=_s(None, pattern=KEY),
                 quote=_s(), note=_s(), remove={"type": "boolean"}),
}

DOCS = {
    "list": "List knowledge.knowledge records.",
    "search": "Find knowledge.knowledge records by words.",
    "get": "A page by id or slug, with the pages it links ([[slug]]), the pages that link it, and its child pages.",
    "history": "Past revisions of a knowledge.knowledge record.",
    "archive": "Archive (or restore) a knowledge.knowledge record.",
    "create": "Write a new page. Cite each statement's source as a footnote [^key] with a matching sources entry "
              "(or a [^key]: line in the body). Search first so the same page isn't written twice.",
    "update": "Edit a page (needs its current revision). sources are added; one with an existing key replaces it. "
              "Fixing a wrong page: change it and cite why.",
    "review": "Verify a page, dispute it (say what's wrong in note: an agent fixes it) or set it back to unverified, "
              "as on the 0.4 Knowledge page.",
    "link": "Add a source or related link to a page (a commit, a task, the person's words), or remove=true to take "
            "it off (by key, else by kind and ref).",
}

_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def check(what, value, schema, top=None):
    """Refuse arguments the schema does not take, saying which (C3): a call is never half understood."""
    kind = schema.get("type")
    if kind and (not isinstance(value, _TYPES[kind]) or (kind in ("integer", "number") and isinstance(value, bool))):
        raise Error("bad_args", f"{what} must be a{'n' if kind[0] in 'aio' else ''} {kind}.", f"Give {what} as a {kind}.")
    if "enum" in schema and value not in schema["enum"]:
        raise Error("bad_args", f"{what} is {value!r}.", f"Give one of {', '.join(schema['enum'])}.")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        raise Error("bad_args", f"{what} {value!r} does not match {schema['pattern']}.", "Give one that does.")
    if "minimum" in schema and value < schema["minimum"]:
        raise Error("bad_args", f"{what} is {value}.", f"Give {schema['minimum']} or more.")
    if kind == "array":
        for i, item in enumerate(value):
            check(f"{what}[{i}]", item, schema["items"])
    if kind == "object" and "properties" in schema:
        props = schema["properties"]
        extra = sorted(set(value) - set(props))
        if extra and schema.get("additionalProperties") is False:
            raise Error("bad_args", f"{top or what} does not take {', '.join(extra)}.", f"It takes {', '.join(props)}.")
        missing = [k for k in schema.get("required", ()) if value.get(k) is None]
        if missing:
            raise Error("bad_args", f"{top or what} needs {', '.join(missing)}.", f"Give {', '.join(missing)}.")
        for k, v in value.items():
            if v is not None and k in props:
                check(f"{what}.{k}" if top is None else k, v, props[k])


# ------------------------------------------------------------------ the index

def _fts_query(text):
    """The query as plain words (every one must match), never FTS syntax, as the kit took it."""
    words = [w for w in re.split(r"\s+", (text or "").strip()) if w]
    if not words:
        raise Error("bad_args", "search needs a query.", "Give query: the words to find.")
    return " ".join('"' + w.replace('"', '""') + '"' for w in words)


class Wiki:
    """The pages, by id and slug, with their record GUIDs and revisions' GUIDs, and the search index."""

    def __init__(self):
        self.loaded = False

    def load(self, call):
        self.pages, self.guid, self.slugs, self.revs = {}, {}, {}, {}
        self.fts = sqlite3.connect(":memory:", check_same_thread=False)
        self.fts.execute("CREATE VIRTUAL TABLE f USING fts5(id UNINDEXED, archived UNINDEXED, title, body)")
        for rec in call.search(PAGE, limit=-1):
            page = {k: rec["body"].get(k) for k in KIT + FIELDS}
            if page["id"] and page["id"] not in self.pages:
                self._keep(page, rec["guid"])
        for rec in call.search(REVISION, limit=-1):
            self.revs.setdefault(rec["body"].get("page"), []).append((rec["body"].get("revision") or 0, rec["guid"]))
        for revs in self.revs.values():
            revs.sort()
        self.loaded = True

    def _keep(self, page, guid):
        old = self.pages.get(page["id"])
        if old is not None and self.slugs.get(old["slug"]) == page["id"]:
            del self.slugs[old["slug"]]
        self.pages[page["id"]], self.guid[page["id"]] = page, guid
        self.slugs[page["slug"]] = page["id"]
        self.fts.execute("DELETE FROM f WHERE id = ?", (page["id"],))
        self.fts.execute("INSERT INTO f (id, archived, title, body) VALUES (?, ?, ?, ?)",
                         (page["id"], 1 if page["archived"] else 0, page["title"], page["body"]))

    def ready(self, call):
        if not self.loaded:
            self.load(call)
        return self

    def page(self, ref):
        """A page by slug or id (archived ones too: their slugs stay taken), or None."""
        found = self.pages.get(self.slugs.get(ref)) or self.pages.get(ref)
        return dict(found) if found else None

    def need(self, ref):
        found = self.page(ref)
        if found is None:
            raise Error("unknown_page", f"No knowledge page {ref}.",
                        "Find it with knowledge.search or knowledge.list, and use its id or slug.")
        return found

    def search(self, query, limit=None):
        rows = self.fts.execute("SELECT id FROM f WHERE f MATCH ? AND archived = 0 ORDER BY bm25(f) LIMIT ?",
                                (_fts_query(query), -1 if limit is None else limit)).fetchall()
        return [dict(self.pages[r[0]]) for r in rows]

    def write(self, call, page, op, actor):
        """Keep `page` (its record, a revision, the index) and tell the bus, as the kit's write did."""
        body = {k: page.get(k) for k in KIT + FIELDS}
        guid = self.guid.get(page["id"])
        if guid is None:
            guid = call.create(PAGE, page["title"], body=body)["guid"]
        else:
            body = dict(call.get(guid)["body"], **body)          # what an import added (from05) stays
            call.update(guid, title=page["title"], body=body)
        rev = call.create(REVISION, f"{page['slug']} r{page['revision']}", body={
            "page": page["id"], "revision": page["revision"], "ts": page["updated"], "actor": actor, "op": op,
            "data": {f: page.get(f) for f in FIELDS}})
        self.revs.setdefault(page["id"], []).append((page["revision"], rev["guid"]))
        self._keep({k: page.get(k) for k in KIT + FIELDS}, guid)
        what = {"create": "created", "archive": "archived"}.get(op, "updated")
        call.emit(f"knowledge.knowledge.{what}", {"id": page["id"], "revision": page["revision"], "by": actor,
                                                    "record": dict(page)})
        return dict(page)


# ------------------------------------------------------------------ who is calling

def actor(call):
    """The identity a page names as its creator, as the kit named it: the agent if one acts (agent:<its
    token>), else the person (person:<name>)."""
    person = _person(call)
    token = (call.acting() or {}).get("token")
    if token and token.get("purpose") != "session":
        return f"agent:{token['moniker']}"
    return person


def _person(call):
    try:
        return f"person:{call.person()['name']}"
    except Exception:          # noqa: BLE001 - the system owner, for one: no person behind it
        return None


# ------------------------------------------------------------------ the verbs

def _slug(wiki, title):
    base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:72].strip("-") or "page"
    slug, n = base, 1
    while wiki.page(slug) is not None:
        n += 1
        slug = f"{base}-{n}"
    return slug


def _stamp(me, sources):
    now = time.time()
    return [{k: v for k, v in s.items() if v is not None} | {"by": me, "when": now} for s in sources or ()]


def _merge(old, new):
    """New sources over old: same key (else same kind and ref) replaces."""
    def ident(s):
        return ("key", s["key"]) if s.get("key") else ("ref", s["kind"], s.get("ref"))
    fresh = {ident(s) for s in new}
    return [s for s in old or () if ident(s) not in fresh] + list(new)


def _check_cites(body, sources):
    keys = {s["key"] for s in sources if s.get("key")} | set(DEFINED.findall(body or ""))
    missing = sorted(set(CITE.findall(body or "")) - keys)
    if missing:
        raise Error("bad_args", "The body cites " + ", ".join(f"[^{k}]" for k in missing) + " with no source.",
                    "Add sources entries with those keys.")


def _stub(p):
    return {"id": p["id"], "slug": p["slug"], "title": p["title"]}


def _revision(page, revision):
    if int(revision) != page["revision"]:
        raise Error("changed", f"Record changed: {page['id']} is at revision {page['revision']}, not {revision}.",
                    "Get it and re-apply.")


def _slug_free(wiki, slug, page_id=None):
    other = wiki.slugs.get(slug)
    if other is not None and other != page_id:
        raise Error("slug_taken", f"knowledge.knowledge: slug {slug} is already used.",
                    f"Choose another slug, or edit page {slug}.")


def _saved(wiki, call, page, op):
    """Stamp a write as the kit did (revision, updated) and keep it."""
    now = time.time()
    if op == "create":
        page.update(id="r_" + uuid.uuid4().hex[:16], revision=1, created=now, updated=now, archived=None,
                    creator=actor(call), person=_person(call))
    else:
        page.update(revision=page["revision"] + 1, updated=now)
    return wiki.write(call, page, op, actor(call))


def list_(wiki, call, args):
    where, archived = args.get("where") or {}, bool(args.get("archived"))
    for f in where:
        if f not in FIELDS:
            raise Error("bad_args", f"knowledge.knowledge has no field {f}.", f"Filter on {', '.join(FIELDS)}.")
    order = args.get("order") or "-updated"
    col = order.lstrip("-")
    if col not in ORDERS:
        raise Error("bad_args", f"Can't order by {col}.", f"Order by {', '.join(ORDERS)}.")
    found = [p for p in wiki.pages.values() if bool(p["archived"]) == archived
             and all(p.get(f) == v for f, v in where.items())]
    found.sort(key=lambda p: p["id"])
    found.sort(key=lambda p: (p.get(col) is not None, p.get(col) if p.get(col) is not None else 0),
               reverse=order.startswith("-"))
    offset, limit = args.get("offset") or 0, args.get("limit")
    return [dict(p) for p in found[offset:None if limit is None else offset + limit]]


def search(wiki, call, args):
    return wiki.search(args["query"], args.get("limit"))


def get(wiki, call, args):
    p = wiki.need(args["id"])
    linked = list(dict.fromkeys(WIKI.findall(p["body"] or "")))
    pages = {s: wiki.page(s) for s in linked}
    mark = f"[[{p['slug']}]]"
    backlinks = [h for h in wiki.search(p["slug"].replace("-", " ")) if h["id"] != p["id"] and mark in (h["body"] or "")]
    children = sorted((c for c in wiki.pages.values() if c["parent"] == p["id"] and not c["archived"]),
                      key=lambda c: (c["updated"], c["id"]), reverse=True)
    out = {**p, "links_out": [_stub(x) for x in pages.values() if x is not None],
           "backlinks": [_stub(h) for h in backlinks], "children": [_stub(c) for c in children]}
    missing = [s for s, x in pages.items() if x is None]
    if missing:
        out["missing"] = missing
    return out


def history(wiki, call, args):
    p = wiki.need(args["id"])
    out = []
    for _, guid in wiki.revs.get(p["id"], ()):
        b = call.get(guid)["body"]
        out.append({"revision": b["revision"], "ts": b["ts"], "actor": b["actor"], "op": b["op"], "data": b["data"]})
    return out


def archive(wiki, call, args):
    p = wiki.need(args["id"])
    _revision(p, args["revision"])
    restore = bool(args.get("restore"))
    p["archived"] = None if restore else time.time()
    return _saved(wiki, call, p, "restore" if restore else "archive")


def _parent(wiki, ref):
    return wiki.need(ref)["id"] if ref else None


def create(wiki, call, args):
    me = actor(call)
    srcs = _stamp(me, args.get("sources"))
    body = args.get("body") or ""
    _check_cites(body, srcs)
    slug = args.get("slug") or _slug(wiki, args["title"])
    _slug_free(wiki, slug)
    page = {"title": args["title"], "slug": slug, "body": body, "kind": args.get("kind") or "observation",
            "parent": _parent(wiki, args.get("parent")), "tags": args.get("tags") or [], "sources": srcs,
            "verification": None, "review_note": None, "reviewed_by": None, "reviewed_at": None}
    return _saved(wiki, call, page, "create")


def update(wiki, call, args):
    p = wiki.need(args["id"])
    _revision(p, args["revision"])
    changes = {k: args[k] for k in ("title", "body", "slug", "kind", "tags") if args.get(k) is not None}
    if "slug" in changes:
        _slug_free(wiki, changes["slug"], p["id"])
    if args.get("parent") is not None:
        changes["parent"] = up = _parent(wiki, args["parent"])
        seen = set()
        while up is not None and up not in seen:      # walk up: a page can't sit under itself
            if up == p["id"]:
                raise Error("bad_args", "A page can't sit under itself.", "Choose a parent outside this page's subpages.")
            seen.add(up)
            up = (wiki.pages.get(up) or {}).get("parent")
    sources = args.get("sources")
    srcs = _merge(p["sources"], _stamp(actor(call), sources)) if sources else p["sources"] or []
    if sources:
        changes["sources"] = srcs
    _check_cites(changes.get("body", p["body"]), srcs)
    p.update(changes)
    return _saved(wiki, call, p, "update")


def link(wiki, call, args):
    kind, ref, key = args["kind"], args.get("ref"), args.get("key")
    if not (ref or key or args.get("quote")):
        raise Error("bad_args", "A link needs a ref, key or quote.", "Give ref, key or quote.")
    p = wiki.need(args["id"])
    old = p["sources"] or []
    if args.get("remove"):
        keep = [s for s in old if not ((s.get("key") == key) if key else (s["kind"], s.get("ref")) == (kind, ref))]
        if len(keep) == len(old):
            raise Error("no_such_source", f"Page {p['slug']} has no such source.",
                        "knowledge.get shows its sources: name one by key, else by kind and ref.")
        if key and key in CITE.findall(p["body"] or "") and key not in DEFINED.findall(p["body"] or ""):
            raise Error("still_cited", f"The body still cites [^{key}].", "Change the body first.")
        srcs = keep
    else:
        srcs = _merge(old, _stamp(actor(call), [{"key": key, "kind": kind, "ref": ref,
                                                 "quote": args.get("quote"), "note": args.get("note")}]))
    p["sources"] = srcs
    p = _saved(wiki, call, p, "update")
    return {"id": p["id"], "slug": p["slug"], "revision": p["revision"], "sources": p["sources"]}


def review(wiki, call, args):
    """A person's verdict on a page (the 0.4 Knowledge page's Verify / Dispute / Unverify): who and when
    are kept with it."""
    p = wiki.need(args["id"])
    _revision(p, args.get("revision") or p["revision"])
    p.update(verification=args["verdict"], review_note=args.get("note") or "",
             reviewed_by=_person(call) or actor(call), reviewed_at=time.time())
    return _saved(wiki, call, p, "update")


VERBS = {"list": list_, "search": search, "get": get, "history": history, "archive": archive, "create": create,
         "update": update, "review": review, "link": link}


def setup(plugin):
    plugin.record_type(PAGE)
    plugin.record_type(REVISION)
    plugin.skill("knowledge", "skills/knowledge.md")
    plugin.skill("wiki-sweep", "skills/wiki-sweep.md")
    wiki = Wiki()

    def serve(verb, fn):
        @plugin.cap(f"knowledge.{verb}", DOCS[verb], SCHEMAS[verb])
        def handler(call, args):
            check("args", args, SCHEMAS[verb], top=f"knowledge.{verb}")
            return fn(wiki.ready(call), call, args)

    for verb, fn in VERBS.items():
        serve(verb, fn)

    @plugin.on_load
    def index(call):
        wiki.load(call)
