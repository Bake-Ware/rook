"""library: a place to keep and find works, of any kind (Bake, 25 Dec 2026: "something like library", with "a Git based
history"): writing, image, cad, audio, video, document, dataset, other. Rook's file caps move and read the bytes; the
library adds what files alone do not have: a catalog, details, and every version of a work with who made it and why.

Caps (worker "hub"): library.create, .libraries, .change; .add, .save, .update, .get, .list, .search, .history, .compare,
.restore, .open, .checkout, .check, .archive, .import; .branch, .branches, .merge, .make-main; .transfer, .link, .preview; and
.collections, .collection, .collect. A work is named by its id, its
moniker (G1), or its name when only one work has it; a library by its name, id or moniker. A branch belongs to one work; the
catalog, and so a list or a search, has what is on `main`. A collection is an ordered list of works, of any library.

A library is a name and a location: a worker and a folder there. Several may be; one is the default. Two sorts:
- stored: the library keeps the files and all their versions, one plain Git repository for each work (worker.py says how);
- in place: over a folder that exists. Its files are cataloged where they are and never written: no versions.

All that touches files is done by the library's own worker, through one cap, `library.work` (worker.py). Here is only the
catalog, in three record types of the plugin's own (K2):
- `library`: name, worker, folder, in_place, note, kind (what its works are unless they say), default, archived;
- `library-work`: a work as its worker last described it, with its library, and whether it is archived;
- `library-collection`: name, note, the ids of its works in order, archived. These are at the hub alone.
So everything can be listed and searched with every worker away. For a stored library the files are the truth and the catalog
follows them (library.check makes it again); for an in-place one the catalog is all there is. The words inside writing are
indexed on the library's worker, not here, and library.search asks the workers that are there.

Events: library-work.created, .updated and .archived, as other plugins' records have."""

import asyncio
import contextlib
import re
import sqlite3
import time
import uuid

from rook_hub.library import Error

LIBRARY, WORK, COLLECTION = "library", "library-work", "library-collection"
KINDS = ("writing", "image", "cad", "audio", "video", "document", "dataset", "other")
ORDERS = ("name", "kind", "saved", "created", "size")
ABOUT = ("name", "kind", "tags", "note", "fields", "main", "position")


# ------------------------------------------------------------------ the arguments each cap takes

def _s(doc=None, **more):
    return dict({"type": "string"}, **({"description": doc} if doc else {}), **more)


def _b(doc):
    return {"type": "boolean", "description": doc}


def _obj(required, **properties):
    return {"type": "object", "required": list(required), "additionalProperties": False, "properties": properties}


ID = _s("The work's id or moniker, or its name when only one work has it.")
LIB = _s("The library: its name, id or moniker (default: the default library).")
IN = _s("Only this library (default: all of them).")
NUMBER = {"type": "integer", "minimum": 1}
EITHER = {"type": ["integer", "string"]}
VERSION = dict(NUMBER, description="A version number (default: the newest).")
COLL = _s("The collection: its name, id or moniker.")
WORKS = {"type": "array", "items": {"type": "string"}}
BRANCH = _s("A branch of the work (default: main).")
WHY = _s("Why, in a sentence: kept with the version.")
TAGS = {"type": "array", "items": {"type": "string"}, "description": "Anything to group by."}
FIELDS = {"type": "object", "description": "Any fields of your own, name to text or number, such as {\"author\": \"Bake\", \"scale\": 0.5}."}
KIND = _s("What it is (default: guessed from its files).", enum=list(KINDS))
FILES = {"type": "array", "items": {"type": ["string", "object"]},
         "description": "Whole paths of files or folders (a folder's files go in as they lie in it), or {\"path\", \"as\"} to name one in the work."}
FROM = _s("The worker the files are on (default: the library's own). They are copied over with file.send.")
POSITION = _b("Also catalog where a photo or video was taken (left out unless true; the files themselves are never changed).")
WHAT = dict(tags=TAGS, note=_s(), fields=FIELDS, main=_s("The file to show first, by its name in the work (default: chosen by type)."), position=POSITION)
PATH = _s("One file, by its name in the work.")

SCHEMAS = {
    "create": _obj(["name", "worker", "folder"], name=_s(), worker=_s("The worker whose disk it is on."), folder=_s("Its folder there, a whole path."),
                   in_place=_b("Catalog the files that are in that folder where they are, writing nothing there; no versions."),
                   note=_s(), kind=_s("What its works are, unless they say.", enum=list(KINDS)), default=_b("Make it the default library (the first one is).")),
    "libraries": _obj([], archived=_b("The archived ones instead.")),
    "change": _obj(["library"], library=_s("The library: its name, id or moniker."), name=_s(), note=_s(), kind=_s(enum=list(KINDS)),
                   default=_b("true: make it the default."), archived=_b("true: put it away, touching no file; false: bring it back."),
                   worker=_s("Its new worker, once its folder is there."), folder=_s("Its new folder. Refused unless every work is there as cataloged.")),
    "add": _obj(["name", "files"], name=_s("What the work is called."), files=FILES, library=LIB, worker=FROM, kind=KIND, **WHAT,
                reason=_s("Why, kept with version 1 (default: Added).")),
    "save": _obj(["id", "reason"], id=ID, reason=WHY, files=dict(FILES, description=FILES["description"] + " They are laid over the work's files. None: "
                 "save what was edited in the work's own folder."), only=_b("The new version has just these files, not the earlier ones beside them."),
                 remove={"type": "array", "items": {"type": "string"}, "description": "Files to leave out of the new version, by their names in the work."},
                 worker=FROM, branch=dict(BRANCH, description="The branch the version goes on (default: main); any other needs files.")),
    "update": _obj(["id"], id=ID, branch=BRANCH, name=_s(), kind=dict(KIND, description="What it is; null: guess it from its files."), **WHAT,
                   reason=_s("Why (default: what changed).")),
    "get": _obj(["id"], id=ID, version=VERSION, branch=BRANCH, live=_b("Ask the library's worker, not the catalog: also says what was edited in its folder and not saved.")),
    "list": _obj([], library=IN, collection=_s("Only this collection's works, in its order unless `order` is given."), kind=_s(enum=list(KINDS)), tag=_s("Only works with this tag."), field=_s("Only works that have this field."),
                 value=_s("Only works whose `field` is this."), archived=_b("The archived ones instead."),
                 order=_s(f"{', '.join(ORDERS)}; prefix - for descending (default name)."),
                 limit=dict(NUMBER, description="At most this many; none: every one."), offset={"type": "integer", "minimum": 0}),
    "search": _obj(["query"], query=_s("Words to find, all of them: in names, tags, notes, fields, file names, details, and inside writing."),
                   library=IN, kind=_s(enum=list(KINDS)), limit=dict(NUMBER, description="At most this many; none: every match.")),
    "history": _obj(["id"], id=ID, branch=_s("Only the versions this branch has (default: every one).")),
    "compare": _obj(["id", "from"], id=ID, **{"from": dict(EITHER, description="The earlier: a version's number, or a branch for its newest.")},
                    to=dict(EITHER, description="The later (default: main's newest)."), file=PATH),
    "restore": _obj(["id", "version", "reason"], id=ID, branch=BRANCH, version=dict(NUMBER, description="The version whose files to bring back."), reason=WHY),
    "open": _obj(["id"], id=ID, version=VERSION, branch=BRANCH, file=_s("One file, by its name in the work (default: all of them).")),
    "checkout": _obj(["id", "to"], id=ID, to=_s("The folder they go into, a whole path."), worker=_s("The worker that folder is on (default: the library's own)."),
                     version=VERSION, branch=BRANCH, file=PATH, overwrite=_b("Replace files there that differ; refused unless true.")),
    "check": _obj([], library=LIB, full=_b("In place: read every file again, not only those whose size or date changed."),
                  accept=_b("In place: catalog changed files as they are now, and drop missing ones.")),
    "transfer": _obj(["id", "library"], id=ID, library=_s("The library it goes to: name, id or moniker."), copy=_b("Leave the work where it is, and make another of it there."),
                     name=_s("The copy's name (default: the same)."), reason=_s("Why; a copy keeps it with its first version.")),
    "link": _obj(["id", "to"], id=ID, to=_s("Another work (id, moniker or name), or an inventory item (id or moniker)."), inventory=_b("`to` is an inventory item."),
                 **{"as": _s("What it is to this work, such as \"cover of\" or \"printed for\".")}, remove=_b("Take the link away."), branch=BRANCH, reason=WHY),
    "preview": _obj(["id"], id=ID, file=_s("The file (default: the main one, or else the first that has one)."), version=VERSION, branch=BRANCH,
                    size={"type": "integer", "minimum": 16, "description": "Its longest side at most, in pixels (default 512)."}),
    "collections": _obj([], id=dict(COLL, description="One collection, with its works in order (default: a list of all)."), archived=_b("The archived ones instead.")),
    "collection": _obj(["name"], name=_s("What to call it."), note=_s("What it is."), works=dict(WORKS, description="Its works, in order.")),
    "collect": _obj(["id"], id=COLL, add=dict(WORKS, description="Works to put in; one that is in it already is moved."), at=dict(NUMBER, description="The place they get, 1 the first (default: the end)."),
                    remove=dict(WORKS, description="Works to take out; the works themselves stay."), works=dict(WORKS, description="All of its works, in their new order."),
                    name=_s("A new name."), note={"type": ["string", "null"]}, archived=_b("Put the collection away, or bring it back.")),
    "archive": _obj(["id"], id=ID, branch=_s("Only this branch of the work."), restore=_b("Bring it back.")),
    "branch": _obj(["id", "name", "reason"], id=ID, name=_s("The branch's name, one word."), reason=_s("What this way of going on is for."),
                   version=dict(NUMBER, description="The version it starts from (default: the newest)."), **{"from": _s("The branch whose newest it starts from (default: main).")}),
    "branches": _obj(["id"], id=ID),
    "merge": _obj(["id", "branch", "reason"], id=ID, branch=_s("The branch to take from."), into=_s("The branch that gets a new version (default: main)."), reason=WHY,
                  answers={"type": "object", "description": "The answer to each question, by its id: \"this\" (into's), \"that\" (branch's), \"both\" (a file under two names; for a "
                           "passage, one after the other), {\"both_as\": name for that one}, {\"text\": ...}, {\"file\": path}, or {\"value\": ...} for a field."},
                  seen={"type": "object", "description": "`seen` as it came with the questions."}, worker=_s("The worker that files in answers are on (default: the library's own).")),
    "make-main": _obj(["id", "branch", "reason"], id=ID, branch=_s("The branch to go on with as main."), reason=WHY,
                      keep_as=_s("What to call the branch that was main (default: main-until-v<its version>).")),
    "import": _obj(["path"], path=_s("The folder to import from."), library=LIB, worker=FROM,
                   every=_s("What makes a work: each folder that has files (the default), each file, or each name (files side by side called alike, such "
                            "as Case.step and Case.stl).", enum=["folder", "file", "name"]),
                   works={"type": "array", "items": _obj(["name", "files"], name=_s(), files=dict(FILES, description="Paths in the folder."), kind=KIND, origin=_s(), **WHAT),
                          "description": "Or say which works to make."},
                   tags=dict(TAGS, description="Tags for every one of them."), kind=KIND, fields=FIELDS, position=POSITION, reason=_s("Why (default: Imported from <path>).")),
}

DOCS = {
    "create": "Make a library: a name and a folder on a worker. in_place true catalogs the files a folder has, without copying them or keeping versions.",
    "libraries": "Every library: where it is, how many works it has, whether its worker is there, and which one is the default.",
    "change": "Change a library's name, note, kind or location, make it the default, or archive it; its files are never touched.",
    "add": "Add a work (search first): copies its files in and keeps every later version. Any file type.",
    "save": "Make a new version of a work, with the reason: from the files given, or from what was edited in its folder. No change makes no version.",
    "update": "Change a work's name, kind, tags, note, fields or main file (null clears one; fields are merged, null removes one).",
    "get": "A work: its files with their details, fields, newest version; or an older version's files.",
    "list": "Works, by library, kind, tag or field; every one unless limit is given.",
    "search": "Find works by words in their names, tags, notes, fields and details, and inside writing.",
    "history": "Every version of a work, newest first: number, when, who, why, and which files changed.",
    "compare": "What changed between two versions of a work: files, details, and for text the difference itself.",
    "restore": "Bring an older version's files back, as a new version; nothing is lost.",
    "open": "Where a version's files can be read: a path on the library's worker for file.read, file.bytes or file.send.",
    "checkout": "Put a work's files, of any version, into a folder on any worker.",
    "check": "Look a library over: what is damaged, missing or changed; brings the catalog in line with the files.",
    "transfer": "Move a work, or copy it, to another library with all its versions and branches, on the same worker or another.",
    "link": "Say that a work belongs with another work or an inventory item; both works show it.",
    "preview": "A small picture (JPEG) of a work's file: its path on the library's worker, to read with file.bytes.",
    "collections": "The collections (ordered lists of works from any library), or one of them with its works.",
    "collection": "Make a collection: an album, a series, the works for one project.",
    "collect": "Change a collection: put works in, take them out, order them, rename it, or put it away.",
    "archive": "Put a work, or one branch of it, away (or restore=true to bring it back); nothing is deleted.",
    "branch": "Go on with a work in another way beside main, from its newest or an older version; saves can then name the branch.",
    "branches": "The branches of a work: the newest version of each, and how many versions it has that main lacks.",
    "merge": "Bring a branch into another as one new version. What both changed comes back as questions, and nothing changes until they are answered.",
    "make-main": "Go on with a branch as main; what was main stays, as a branch of its own.",
    "import": "Add many works from a folder in one call; safe to run again: works that are there already are left as they are.",
}

_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def check(what, value, schema, top=None):
    """Refuse arguments the schema does not take, saying which (C3): a call is never half understood.
    As the inventory plugin's check (plugins do not import each other)."""
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind] if kind else []
    if kinds and not any(isinstance(value, _TYPES[k]) and not (k in ("integer", "number") and isinstance(value, bool)) for k in kinds):
        raise Error("bad_args", f"{what} must be a{'n' if kinds[0][0] in 'aio' else ''} {' or '.join(kinds)}.", f"Give {what} as {' or '.join(kinds)}.")
    if "enum" in schema and value not in schema["enum"]:
        raise Error("bad_args", f"{what} is {value!r}.", f"Give one of {', '.join(schema['enum'])}.")
    if "minimum" in schema and value < schema["minimum"]:
        raise Error("bad_args", f"{what} is {value}.", f"Give {schema['minimum']} or more.")
    if kind == "array":
        for i, item in enumerate(value):
            check(f"{what}[{i}]", item, schema["items"])
    if kind == "object" and "properties" in schema:
        props = schema["properties"]
        extra = sorted(set(value) - set(props))
        if extra:
            raise Error("bad_args", f"{top or what} does not take {', '.join(extra)}.", f"It takes {', '.join(props)}.")
        missing = [k for k in schema.get("required", ()) if value.get(k) in (None, "", [])]
        if missing:
            raise Error("bad_args", f"{top or what} needs {', '.join(missing)}.", f"Give {', '.join(missing)}.")
        for k, v in value.items():
            if v is not None:
                check(f"{what}.{k}" if top is None else k, v, props[k])


def _files(args):
    """`files` with every entry a path or {path, as}."""
    for f in args or ():
        if isinstance(f, dict) and (set(f) - {"path", "as"} or not isinstance(f.get("path"), str) or not isinstance(f.get("as", ""), str)):
            raise Error("bad_args", f"files holds {f!r}.", "Give paths, or {\"path\": ..., \"as\": its name in the work}.")
    return args


def _tidy(args):
    """Tags and fields as they are kept."""
    out = dict(args)
    for key in ("name", "note"):
        if isinstance(out.get(key), str):
            out[key] = out[key].strip()
    if "name" in out and not out["name"]:
        raise Error("bad_args", "name is blank.", "Give a name.")
    if out.get("tags"):
        out["tags"] = list(dict.fromkeys(t.strip() for t in out["tags"] if t.strip()))
    for k, v in (out.get("fields") or {}).items():
        if not isinstance(v, (str, int, float, bool, type(None))):
            raise Error("bad_args", f"The field {k} is a {type(v).__name__}.", "Give text, a number, true or false; null removes a field.")
    return out


# ------------------------------------------------------------------ the catalog

def _same(a, b):
    return str(a if a is not None else "").strip().casefold() == str(b if b is not None else "").strip().casefold()


def _words(query):
    """The query as plain words (every one must match, a word's beginning is enough), never FTS syntax."""
    words = [w for w in re.split(r"\s+", (query or "").strip()) if re.search(r"\w", w)]
    if not words:
        raise Error("bad_args", "search needs a query.", "Give query: the words to find.")
    return " ".join('"' + w.replace('"', '""') + '"*' for w in words)


def _flat(value):
    if isinstance(value, dict):
        return " ".join(f"{k} {_flat(v)}" for k, v in value.items())
    return " ".join(map(_flat, value)) if isinstance(value, list) else str(value)


class Catalog:
    """The libraries and works, read once from the records, with a search index in memory. Every write goes through here."""

    def __init__(self):
        self.loaded = False

    def ready(self, call):
        if not self.loaded:
            self.load(call)
        return self

    def load(self, call):
        self.libraries, self.works, self.records = {}, {}, {}       # by their ids; and id -> its record's GUID
        self.fts = sqlite3.connect(":memory:", check_same_thread=False)
        self.fts.execute("CREATE VIRTUAL TABLE f USING fts5(id UNINDEXED, name, tags, note, fields, files, details)")
        for rec in call.search(LIBRARY, limit=-1):
            self.libraries[rec["body"]["id"]] = dict(rec["body"], moniker=rec["moniker"])
            self.records[rec["body"]["id"]] = rec["guid"]
        for rec in call.search(WORK, limit=-1):
            self._keep(dict(rec["body"], moniker=rec["moniker"]), rec["guid"])
        self.collections = {rec["guid"]: dict(rec["body"], id=rec["guid"], moniker=rec["moniker"], name=rec["title"]) for rec in call.search(COLLECTION, limit=-1)}
        self.loaded = True

    def _keep(self, work, record):
        self.works[work["id"]], self.records[work["id"]] = work, record
        self.fts.execute("DELETE FROM f WHERE id = ?", (work["id"],))
        self.fts.execute("INSERT INTO f VALUES (?, ?, ?, ?, ?, ?, ?)", (
            work["id"], work["name"], " ".join(work["tags"]) + " " + work["kind"], work["note"] or "", _flat(work["fields"]),
            " ".join([work.get("origin") or "", *(f["name"] for f in work["files"])]), _flat([f["details"] for f in work["files"]])))

    # ---- libraries

    def library(self, ref=None):
        live = [x for x in self.libraries.values() if not x["archived"]]
        if ref is None:
            found = [x for x in live if x["default"]] or (live if len(live) == 1 else [])
            if not found:
                raise Error("no_library", "There is no default library." if live else "There is no library yet.",
                            "Name one with `library` (library.libraries lists them)." if live else "Make one with library.create: a name, a worker and a folder.")
            return found[0]
        found = [x for x in self.libraries.values() if ref in (x["id"], x["moniker"])] or [x for x in live if _same(x["name"], ref)] \
            or [x for x in self.libraries.values() if _same(x["name"], ref)]
        if not found:
            raise Error("unknown_library", f"There is no library {ref}.", "library.libraries lists them; library.create makes one.")
        return found[0]

    def keep_library(self, call, lib):
        body = {k: v for k, v in lib.items() if k != "moniker"}
        if lib["default"]:
            for other in list(self.libraries.values()):
                if other["default"] and other["id"] != lib["id"]:
                    self.keep_library(call, dict(other, default=False))
        if lib["id"] not in self.records:
            rec = call.create(LIBRARY, lib["name"], body=body)
            lib, self.records[lib["id"]] = dict(lib, moniker=rec["moniker"]), rec["guid"]
        else:
            call.update(self.records[lib["id"]], title=lib["name"], body=body)
        self.libraries[lib["id"]] = lib
        return lib

    # ---- collections

    def collection(self, ref):
        found = [c for c in self.collections.values() if ref in (c["id"], c["moniker"])] or [c for c in self.collections.values() if _same(c["name"], ref)]
        found = [c for c in found if not c["archived"]] or found
        if not found:
            raise Error("unknown_collection", f"There is no collection {ref}.", "library.collections lists them; library.collection makes one.")
        return found[0]

    def keep_collection(self, call, col):
        twin = next((c for c in self.collections.values() if _same(c["name"], col["name"]) and c["id"] != col.get("id") and not c["archived"]), None)
        if twin and not col["archived"]:
            raise Error("duplicate", f"There is a collection called {twin['name']} already.", "Change that one with library.collect, or give another name.")
        body = {k: col[k] for k in ("note", "works", "archived")}
        if col.get("id") is None:
            rec = call.create(COLLECTION, col["name"], body=body)
            col = dict(col, id=rec["guid"], moniker=rec["moniker"])
        else:
            call.update(col["id"], title=col["name"], body=body)
        self.collections[col["id"]] = col
        return col

    # ---- works

    def of(self, lib):
        return [w for w in self.works.values() if w["library"] == lib["id"]]

    def need(self, ref):
        found = self.works.get(ref) or next((w for w in self.works.values() if w["moniker"] == ref or self.records[w["id"]] == ref), None)
        if found:
            return found
        named = [w for w in self.works.values() if _same(w["name"], ref)]
        named = [w for w in named if not w["archived"]] or named
        if len(named) == 1:
            return named[0]
        if named:
            raise Error("ambiguous", f"{len(named)} works are called {ref}: " + "; ".join(
                f"{w['id']} (in {self.libraries[w['library']]['name']})" for w in named) + ".", "Name one by its id.")
        raise Error("unknown_work", f"There is no work {ref}.", "Find it with library.search or library.list and use its id, or add it with library.add.")

    def write(self, call, lib, said, **more):
        """Keep a work as its worker described it (or as it was, with `more`), and tell the bus. An answer that comes after
        a later one is left: `turn` counts a stored work's writes."""
        old = self.works.get(said["id"])
        if old and more.get("archived", old["archived"]) == old["archived"] and said.get("turn", 0) < old.get("turn", 0):
            return old
        work = {**(old or {"archived": None}), **said, "library": lib["id"], **more}
        work.pop("tools_missing", None)
        if old == work:
            return old
        body = {k: v for k, v in work.items() if k != "moniker"}
        if old is None:
            rec = call.create(WORK, work["name"], body=body)
            work["moniker"], record = rec["moniker"], rec["guid"]
        else:
            record = self.records[work["id"]]
            call.update(record, title=work["name"], body=body)
        self._keep(work, record)
        done = "created" if old is None else "archived" if work["archived"] and not old["archived"] else "updated"
        call.emit(f"{WORK}.{done}", {"id": work["id"], "name": work["name"], "library": lib["name"], "kind": work["kind"], "version": work.get("version")})
        return work


# ------------------------------------------------------------------ who is calling, and what a work looks like

def actor(call):
    """Who makes a version, as the inventory plugin names them: agent:<its token> or person:<name>."""
    token = (call.acting() or {}).get("token")
    if token and token.get("purpose") != "session":
        return f"agent:{token['moniker']}"
    try:
        return f"person:{call.person()['name']}"
    except Exception:          # noqa: BLE001 - the system owner, for one: no person behind it
        return "Rook"


def _time(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at else None


def short(cat, work):
    """A work in a list."""
    lib = cat.libraries[work["library"]]
    out = {"id": work["id"], "moniker": work["moniker"], "name": work["name"], "kind": work["kind"], "library": lib["name"], "tags": work["tags"],
           "main": work["main"], "files": len(work["files"]), "size": sum(f["size"] for f in work["files"]), "saved": _time(work["saved"])}
    if lib["in_place"]:
        out["in_place"] = True
    else:
        out["version"] = work["version"]
    if work["archived"]:
        out["archived"] = _time(work["archived"])
    return out


def full(cat, work):
    """A work with all the catalog has of it."""
    lib = cat.libraries[work["library"]]
    out = {**short(cat, work), "worker": lib["worker_name"], "folder": lib["folder"] if lib["in_place"] else f"{lib['folder']}/{work['folder']}",
           **{k: work.get(k) for k in ("note", "fields", "origin", "files", "saved_by", "reason", "creator")}, "created": _time(work.get("created"))}
    links = [_link(cat, x) for x in work.get("links") or []]
    links += [{**({"as": f"{x['as']} (said there)"} if x.get("as") else {}), "to": w["id"], "work": w["name"]} for w in cat.works.values()
              for x in w.get("links") or [] if x["to"] == work["id"] and w["id"] not in [y["to"] for y in work.get("links") or []]]
    if links:
        out["links"] = links
    into = [c["name"] for c in cat.collections.values() if work["id"] in c["works"] and not c["archived"]]
    if into:
        out["collections"] = sorted(into)
    if lib["in_place"]:
        out["about_in_place"] = "These files are cataloged where they are. The library keeps no copy and no versions of them."
    else:
        out["versions"] = work["versions"]
        if len(work["branches"]) > 1:
            out["branches"] = work["branches"]
        if work.get("archived_branches"):
            out["archived_branches"] = work["archived_branches"]
    return out


def _link(cat, link):
    """A link as it is shown: a work by the name it has now."""
    there = cat.works.get(link["to"])
    return {**link, **({"work": there["name"], **({"archived": True} if there["archived"] else {})} if there else {})}


# ------------------------------------------------------------------ asking the library's worker

async def ask(call, lib, do, why, **args):
    """One operation of the library's worker part. A refusal there is this call's refusal."""
    try:
        said = await call.call(lib["worker"], "library.work", {"do": do, "library": lib["id"], "folder_of_library": lib["folder"],
                                                              "in_place": lib["in_place"], **args}, why)
    except Error as e:
        raise _away(lib, e) from None
    if "refused" in said:
        raise Error(said["refused"]["code"], said["refused"]["message"], said["refused"]["next"])
    return said


def _away(lib, e):
    """An error of the worker itself, said of the library."""
    code = e.message["code"]
    if code in ("worker_offline", "worker_disconnected"):
        return Error(code, f"The library {lib['name']} is on {lib['worker_name']}, which is not connected.",
                     "Its catalog still answers (library.list, .search, .get). Its files can be used when that worker is back.")
    if code == "unknown_cap":
        return Error("no_library_part", f"{lib['worker_name']} does not run the library's part.",
                     "It needs git, and to take plugins' worker parts; when it has them, try again.")
    return e


def _about(work):
    return {"work": work["id"], "folder": work.get("folder")}


def _stored(lib, what):
    if lib["in_place"]:
        raise Error("in_place", f"The library {lib['name']} catalogs files where they are and keeps no versions, so it cannot {what}.",
                    "Add the work to a stored library with library.add (its files are copied there), and do it with that one.")


def _why(cap, what):
    return f"{cap}: {what}"


async def fetch(call, lib, files, worker):
    """Files that are on another worker, copied beside the library first. Returns (the files as they are there, the name of
    the folder to forget afterwards, or None when they are on the library's own worker)."""
    if worker is None or _is(call, worker, lib["worker"]):
        return files, None
    if lib["in_place"]:
        _stored(lib, "take files from another worker")
    stay, out = uuid.uuid4().hex, []
    for n, one in enumerate(files):
        path, name = (one, None) if isinstance(one, str) else (one["path"], one.get("as"))
        last = re.split(r"[/\\]", path.rstrip("/\\"))[-1]
        to = f"{lib['folder']}/.cache/incoming/{stay}/{n}/{last}"
        await call.call("hub", "file.send", {"worker": worker, "path": path, "to_worker": lib["worker"], "to": to, "create_parents": True},
                        _why("library", f"{last} into the library {lib['name']}"))
        out.append({"path": to, **({"as": name} if name else {})})
    return out, stay


def _is(call, worker, guid):
    return worker == guid or machine(call, worker)["guid"] == guid


def machine(call, ref):
    """A worker by its GUID, moniker, or name when one has it."""
    every = call.workers()
    found = [w for w in every if ref in (w["guid"], w["moniker"])] or [w for w in every if w["name"] == ref]
    if len(found) != 1:
        raise Error("unknown_worker", f"{len(found) or 'No'} worker{'s are' if found else ' is'} called {ref!r}.", "Use a worker's moniker from the workers tool.")
    return found[0]


async def forget(call, lib, stay):
    if stay:
        await ask(call, lib, "forget", _why("library", "done with files that were copied over"), incoming=stay)


# ------------------------------------------------------------------ the caps

async def create(cat, call, args):
    if any(_same(x["name"], args["name"]) for x in cat.libraries.values()):
        raise Error("duplicate", f"There is a library called {args['name']} already.", "Give another name, or use that one.")
    there = machine(call, args["worker"])
    lib = {"id": str(uuid.uuid4()), "name": args["name"], "worker": there["guid"], "worker_name": there["moniker"], "folder": args["folder"],
           "in_place": bool(args.get("in_place")), "note": args.get("note"), "kind": args.get("kind"),
           "default": args.get("default", not any(x["default"] for x in cat.libraries.values())), "archived": None, "created": time.time(), "creator": actor(call)}
    made = await ask(call, lib, "open", _why("library.create", args["name"]))
    lib["folder"], lib["id"] = made["folder"], made.get("id", lib["id"])      # a folder that is a library already keeps its own id
    twin = cat.libraries.get(lib["id"]) or next((x for x in cat.libraries.values() if (x["worker"], x["folder"]) == (lib["worker"], lib["folder"])), None)
    if twin:
        raise Error("duplicate", f"That folder is the library {twin['name']}.", "Use it, or give another folder; library.change moves a library.")
    lib = cat.keep_library(call, lib)
    if lib["in_place"]:
        return {"library": seen(cat, call, lib), "next": f"The folder has {made['files']} files; none is cataloged yet. library.import path={lib['folder']} "
                "catalogs them, or library.add some of them."}
    found = await sync(cat, call, lib)
    return {"library": seen(cat, call, lib), **({"found": f"{found['works']} works were in that folder already."} if found["works"] else {})}


def seen(cat, call, lib):
    """A library as it is shown."""
    there = next((w for w in call.workers() if w["guid"] == lib["worker"]), None)
    works = [w for w in cat.of(lib) if not w["archived"]]
    out = {k: lib[k] for k in ("id", "moniker", "name", "folder", "in_place", "note", "kind", "default")}
    return {**out, "worker": there["moniker"] if there else lib["worker_name"], "online": bool(there and there["online"]), "works": len(works),
            "size": sum(f["size"] for w in works for f in w["files"]), **({"archived": _time(lib["archived"])} if lib["archived"] else {})}


def libraries(cat, call, args):
    found = [x for x in cat.libraries.values() if bool(x["archived"]) == bool(args.get("archived"))]
    return [seen(cat, call, x) for x in sorted(found, key=lambda x: (not x["default"], x["name"].casefold()))]


async def change(cat, call, args):
    lib = dict(cat.library(args["library"]))
    if args.get("name") and any(_same(x["name"], args["name"]) and x["id"] != lib["id"] for x in cat.libraries.values()):
        raise Error("duplicate", f"There is a library called {args['name']} already.", "Give another name.")
    lib.update({k: args[k] for k in ("note", "kind") if k in args}, **({"name": args["name"]} if args.get("name") else {}))
    if args.get("default") is not None:
        lib["default"] = args["default"]
    if args.get("archived") is not None:
        lib["archived"] = (lib["archived"] or time.time()) if args["archived"] else None
        lib["default"] = lib["default"] and not args["archived"]
    if args.get("worker") or args.get("folder"):
        there = machine(call, args.get("worker") or lib["worker"])
        lib.update(worker=there["guid"], worker_name=there["moniker"], folder=(args.get("folder") or lib["folder"]).rstrip("/") or "/")
        works = cat.of(lib)
        why = _why("library.change", f"is all of {lib['name']} at its new place?")
        if lib["in_place"]:
            said = await ask(call, lib, "check", why, placed={w["id"]: w["files"] for w in works}, full=True)
            wrong = [f"{x['file']} is {how}" for how in ("missing", "changed") for x in said[how]]
        else:
            said = await ask(call, lib, "check", why, works=[w["id"] for w in works])
            there = {w["id"]: w for w in said["works"]}
            wrong = [f"{w['name']} is {'missing' if w['id'] not in there else 'at other versions'}" for w in works
                     if there.get(w["id"], {}).get("heads") != w["heads"]]
        if wrong:
            raise Error("not_the_same", f"{lib['folder']} on {lib['worker_name']} does not hold what the catalog has: {'; '.join(wrong[:10])}"
                        + (f"; and {len(wrong) - 10} more" if len(wrong) > 10 else "") + ".",
                        "Copy the library's whole folder there first, .git and all (rsync -a), with nobody saving meanwhile; then call again.")
    return {"library": seen(cat, call, cat.keep_library(call, lib))}


async def add(cat, call, args):
    lib = cat.library(args.get("library"))
    files, me = _files(args["files"]), actor(call)
    twin = next((w for w in cat.of(lib) if _same(w["name"], args["name"])), None)
    if twin:
        raise Error("duplicate", f"{lib['name']} has a work called {twin['name']} already ({twin['id']}{', archived' if twin['archived'] else ''}).",
                    "Add a version to it with library.save, or give this one another name.")
    files, stay = await fetch(call, lib, files, args.get("worker"))
    new = str(uuid.uuid4())
    try:
        said = await ask(call, lib, "add", _why("library.add", args["name"]), work=new, files=files, who=me,
                         reason=args.get("reason") or "Added", **{k: args[k] for k in ABOUT if args.get(k) is not None and k != "kind"},
                         kind=args.get("kind") or lib["kind"])
    except Error as e:
        if e.message["code"] == "duplicate":            # made by a call that was cut off before the catalog had it
            await sync(cat, call, lib)
        raise
    finally:
        await forget(call, lib, stay)
    if lib["in_place"]:
        said["work"].update(_first(call, args.get("reason") or "Cataloged"), id=new)
    return {"work": full(cat, cat.write(call, lib, said["work"])), **_notes(said)}


def _first(call, reason):
    """What the catalog alone says of a work in place: who cataloged it, when and why."""
    now, me = time.time(), actor(call)
    return {"saved": now, "saved_by": me, "reason": reason, "created": now, "creator": me}


def _notes(said):
    """What else a reply says: a tool that machine lacks, what was left out, what somebody edited in the folder."""
    out = {}
    if said.get("work", {}).get("tools_missing"):
        out["fewer_details"] = f"That worker has no {' or '.join(said['work']['tools_missing'])}, so some files have no details. library.check reads them once it has."
    if said.get("skipped"):
        out["left_out"] = said["skipped"]
    if said.get("edited"):
        out["edited"] = said["edited"]
        out["edited_note"] = "These were edited in the work's folder and are in no version yet: library.save without files makes one."
    return out


async def _write(cat, call, cap, work, do, why, stay=None, **args):
    """An operation that makes a version, and what the caller is told of it."""
    lib = cat.libraries[work["library"]]
    try:
        said = await ask(call, lib, do, _why(cap, why), **_about(work), who=actor(call), **args)
    finally:
        await forget(call, lib, stay)
    kept = cat.write(call, lib, said["work"])
    out = {"saved": said["saved"], "version": said["version"], **({"branch": said["branch"]} if said["branch"] != "main" else {}),
           **({"made_from": said["made_from"]} if "made_from" in said else {}), "work": short(cat, kept), **_notes(said)}
    if not said["saved"]:
        out["note"] = f"Nothing differs from version {said['version']}, so no version was made."
    return out


async def save(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    _stored(lib, "save a version")
    files, stay = await fetch(call, lib, _files(args.get("files")) or [], args.get("worker"))
    return await _write(cat, call, "library.save", work, "save", args["reason"], stay, reason=args["reason"], files=files,
                        remove=args.get("remove") or [], only=bool(args.get("only")), branch=args.get("branch"))


async def update(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    changes = {k: args[k] for k in ABOUT if k in args and not (k in ("name", "main") and args[k] is None)}
    if not changes:
        raise Error("bad_args", "Nothing to change.", f"Give {', '.join(ABOUT)}.")
    if any(_same(w["name"], changes.get("name", "")) and w["id"] != work["id"] for w in cat.of(lib)) and "name" in changes:
        raise Error("duplicate", f"{lib['name']} has a work called {changes['name']} already.", "Give another name.")
    if not lib["in_place"]:
        return await _write(cat, call, "library.update", work, "update", f"{work['name']}: {', '.join(changes)}", changes=changes, branch=args.get("branch"),
                            reason=args.get("reason") or f"Changed {', '.join(changes)}")
    new = dict(work, **{k: v for k, v in changes.items() if k in ("name", "note")})
    if "tags" in changes:
        new["tags"] = changes["tags"] or []
    if "fields" in changes:
        new["fields"] = {k: v for k, v in {**work["fields"], **(changes["fields"] or {})}.items() if v is not None}
    if "main" in changes:
        if changes["main"] not in [f["name"] for f in work["files"]]:
            raise Error("unknown_file", f"There is no file {changes['main']} in the work.", "Its files: " + ", ".join(f["name"] for f in work["files"]) + ".")
        new["main"] = changes["main"]
    if "kind" in changes or "position" in changes:
        new.update(kind=changes.get("kind", work["kind"]), kind_set=bool(changes.get("kind", work["kind_set"])), position=bool(changes.get("position", work["position"])))
        new = (await _again(call, lib, new, "library.update"))["work"]
    return {"saved": True, "work": short(cat, cat.write(call, lib, new))}


async def _again(call, lib, work, cap, files=None):
    """A work in place, cataloged as its files are now."""
    said = await ask(call, lib, "add", _why(cap, work["name"]), work=work["id"], name=work["name"], files=[f"{lib['folder']}/{n}" for n in files or [f["name"] for f in work["files"]]],
                     kind=work["kind"] if work["kind_set"] else None, main=work["main"] if work["main"] in (files or [work["main"]]) else None,
                     **{k: work[k] for k in ("tags", "note", "fields", "origin", "position")})
    said["work"] = {**work, **said["work"], "saved": time.time(), "saved_by": actor(call)}
    return said


async def get(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    if args.get("version") is None and not args.get("live") and args.get("branch") in (None, "main"):
        return full(cat, work)
    _stored(lib, "show a version")
    said = await ask(call, lib, "get", _why("library.get", work["name"]), **_about(work), version=args.get("version"), branch=args.get("branch"))
    out = {**full(cat, cat.write(call, lib, said["work"])), **_notes(said)}
    return {**out, **said["about"], "shown": said["version"], "files": said["files"]} if "files" in said else out


def list_(cat, call, args):
    order = args.get("order") or "name"
    col = order.lstrip("-")
    if col not in ORDERS:
        raise Error("bad_args", f"Can't order by {col}.", f"Order by {', '.join(ORDERS)}.")
    if args.get("value") is not None and not args.get("field"):
        raise Error("bad_args", "value needs field.", "Give the field whose value it is.")
    lib = cat.library(args["library"]) if args.get("library") else None
    tag, kind, field, value = (args.get(k) for k in ("tag", "kind", "field", "value"))
    found = [w for w in cat.works.values() if bool(w["archived"]) == bool(args.get("archived"))
             and (lib is None or w["library"] == lib["id"]) and (lib is not None or not cat.libraries[w["library"]]["archived"])
             and (tag is None or any(_same(t, tag) for t in w["tags"])) and (kind is None or w["kind"] == kind)
             and (field is None or any(_same(k, field) and (value is None or _same(v, value)) for k, v in w["fields"].items()))]
    if args.get("collection"):
        place = {i: n for n, i in enumerate(cat.collection(args["collection"])["works"])}
        found = sorted((w for w in found if w["id"] in place), key=lambda w: place[w["id"]])
        if not args.get("order"):
            found = found[args.get("offset") or 0:]
            return [short(cat, w) for w in found[:args.get("limit")]]
    found = [short(cat, w) for w in sorted(found, key=lambda w: w["id"])]
    if col == "created":
        found.sort(key=lambda w: cat.works[w["id"]]["created"], reverse=order[0] == "-")
    else:
        found.sort(key=lambda w: w[col].casefold() if isinstance(w[col], str) else w[col] or 0, reverse=order[0] == "-")
    offset, limit = args.get("offset") or 0, args.get("limit")
    return found[offset:None if limit is None else offset + limit]


async def search(cat, call, args):
    words, only = _words(args["query"]), cat.library(args["library"]) if args.get("library") else None
    libs = {x["id"]: x for x in cat.libraries.values() if (x["id"] == only["id"] if only else not x["archived"])}
    ids = [r[0] for r in cat.fts.execute("SELECT id FROM f WHERE f MATCH ? ORDER BY bm25(f, 0, 10, 5, 2, 3, 3, 1)", (words,))]
    here = [x for x in libs.values() if any(w["library"] == x["id"] and not w["archived"] for w in cat.works.values())]
    inside = await asyncio.gather(*(ask(call, x, "find", _why("library.search", args["query"]), match=words) for x in here), return_exceptions=True)
    passages, away = {}, []
    for lib, said in zip(here, inside):
        if isinstance(said, Error):
            away.append({"library": lib["name"], "worker": lib["worker_name"], "says": said.message["message"]})
        elif isinstance(said, BaseException):
            raise said
        else:
            for one in said["found"]:
                passages.setdefault(one["work"], []).append({"file": one["file"], "text": one["text"]})
    works = [cat.works[i] for i in [*ids, *(w for w in passages if w not in ids)] if i in cat.works]
    works = [w for w in works if w["library"] in libs and not w["archived"] and args.get("kind") in (None, w["kind"])]
    works = works[:args.get("limit")]
    return {"works": [{**short(cat, w), **({"inside": passages[w["id"]]} if w["id"] in passages else {})} for w in works],
            **({"not_searched_inside": away} if away else {})}


async def _read(cat, call, cap, args, do, **more):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    _stored(lib, {"history": "show versions", "compare": "compare versions"}[do])
    return work, await ask(call, lib, do, _why(cap, work["name"]), **_about(work), **more)


async def history(cat, call, args):
    work, said = await _read(cat, call, "library.history", args, "history", branch=args.get("branch"))
    return {"id": work["id"], "name": work["name"], "versions": [{**v, "at": _time(v["at"])} for v in said["versions"]]}


async def compare(cat, call, args):
    work, said = await _read(cat, call, "library.compare", args, "compare", **{"from": args["from"]}, to=args.get("to"), file=args.get("file"))
    return {"id": work["id"], "name": work["name"], **said}


async def restore(cat, call, args):
    work = cat.need(args["id"])
    _stored(cat.libraries[work["library"]], "restore a version")
    return await _write(cat, call, "library.restore", work, "restore", args["reason"], version=args["version"], reason=args["reason"], branch=args.get("branch"))


async def _paths(cat, call, cap, args):
    """(the work, its library, its files of a version with a path to read each at on the library's worker)."""
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    if args.get("version") is not None or args.get("branch") is not None:
        _stored(lib, "give an older version")
    return work, lib, await ask(call, lib, "path", _why(cap, work["name"]), **_about(work), version=args.get("version"), branch=args.get("branch"), file=args.get("file"),
                                **({"files": work["files"]} if lib["in_place"] else {}))


async def open_(cat, call, args):
    work, lib, said = await _paths(cat, call, "library.open", args)
    out = {"id": work["id"], "name": work["name"], "worker": lib["worker_name"], "main": work["main"], "files": said["files"],
           "read": "Read or copy each at its path on that worker with file.read, file.bytes or file.send. Do not write there: library.save makes a version."}
    return {**out, "in_place": True} if lib["in_place"] else {**out, "version": said["version"]}


async def checkout(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    to = machine(call, args["worker"]) if args.get("worker") else None
    if to is None or to["guid"] == lib["worker"]:
        if args.get("version") is not None or args.get("branch") is not None:
            _stored(lib, "give an older version")
        said = await ask(call, lib, "checkout", _why("library.checkout", f"{work['name']} to {args['to']}"), **_about(work), to=args["to"],
                         version=args.get("version"), branch=args.get("branch"), file=args.get("file"), overwrite=bool(args.get("overwrite")),
                         **({"files": work["files"]} if lib["in_place"] else {}))
        return {"id": work["id"], "name": work["name"], "worker": lib["worker_name"], **said}
    work, lib, said = await _paths(cat, call, "library.checkout", args)
    sep = "\\" if "\\" in args["to"] or args["to"][1:2] == ":" else "/"
    for f in said["files"]:
        await call.call("hub", "file.send", {"worker": lib["worker"], "path": f["path"], "to_worker": to["guid"], "create_parents": True,
                                             "to": sep.join([args["to"].rstrip("/\\"), *f["name"].split("/")]), "overwrite": bool(args.get("overwrite"))},
                        _why("library.checkout", f"{f['name']} of {work['name']}"))
    return {"id": work["id"], "name": work["name"], "worker": to["moniker"], "version": said["version"], "to": args["to"], "files": [f["name"] for f in said["files"]],
            "size": sum(f["size"] for f in said["files"])}


async def sync(cat, call, lib):
    """Look a stored library over, and bring the catalog in line with it."""
    mine = {w["id"]: w for w in cat.of(lib)}
    said, elsewhere = await ask(call, lib, "check", _why("library.check", lib["name"]), works=list(mine)), []
    for work in list(said["works"]):            # one that the catalog has in another library: a move that was cut off, or a folder copied by hand
        other = cat.works.get(work["id"])
        if other and other["library"] != lib["id"]:
            home = cat.libraries[other["library"]]
            try:
                await ask(call, home, "get", _why("library.check", f"is {other['name']} still in {home['name']}?"), **_about(other))
            except Error as e:
                if e.message["code"] == "work_missing":
                    continue                    # it is here and not there: it is here
            said["works"].remove(work)
            elsewhere.append({"name": other["name"], "library": home["name"], "folder": work["folder"]})
    new = [w["name"] for w in said["works"] if w["id"] not in mine]
    late = [w["name"] for w in said["works"] if w["id"] in mine and w["turn"] > mine[w["id"]]["turn"]]
    for work in said["works"]:
        cat.write(call, lib, {k: v for k, v in work.items() if k != "edited"})
    out = {"works": len(said["works"]), "missing": [{"id": i, "name": mine[i]["name"]} for i in said["missing"]], "damaged": said["problems"],
           "edited": [{"id": w["id"], "name": w["name"], "files": w["edited"]} for w in said["works"] if w.get("edited")]}
    return {**out, **({"left_out": elsewhere, "next": "The catalog has those works in another library, so these folders were left alone. Move them out by hand if they are not wanted."} if elsewhere else {}),
            **({"new_in_catalog": new} if new else {}), **({"brought_up_to_date": late} if late else {})}


async def check_(cat, call, args):
    lib = cat.library(args.get("library"))
    if not lib["in_place"]:
        return {"library": lib["name"], **await sync(cat, call, lib)}
    works = {w["id"]: w for w in cat.of(lib)}
    said = await ask(call, lib, "check", _why("library.check", lib["name"]), placed={i: w["files"] for i, w in works.items()}, full=bool(args.get("full")))
    out = {"library": lib["name"], "in_place": True, "same": said["same"],
           **{k: [{**x, "name": works[x["work"]]["name"]} for x in said[k]] for k in ("missing", "changed")}}
    if args.get("accept"):
        gone = {(x["work"], x["file"]) for x in said["missing"]}
        for i in dict.fromkeys(x["work"] for x in said["changed"] + said["missing"]):
            left = [f["name"] for f in works[i]["files"] if (i, f["name"]) not in gone]
            cat.write(call, lib, (await _again(call, lib, works[i], "library.check", left))["work"] if left else works[i],
                      **({} if left else {"archived": works[i]["archived"] or time.time()}))
        out["accepted"] = "The catalog has the changed files as they are now, without the missing ones; a work with no file left is archived."
    elif out["missing"] or out["changed"]:
        out["next"] = "library.check accept=true catalogs them as they are now."
    return out


async def branch(cat, call, args):
    work = cat.need(args["id"])
    _stored(cat.libraries[work["library"]], "make a branch")
    return await _write(cat, call, "library.branch", work, "branch", f"{args['name']} of {work['name']}", name=args["name"], reason=args["reason"],
                        version=args.get("version"), branch=args.get("from"))


async def branches(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    _stored(lib, "have branches")
    said = await ask(call, lib, "branches", _why("library.branches", work["name"]), **_about(work))
    return {"id": work["id"], "name": work["name"], "branches": [{**b, "at": _time(b["at"])} for b in said["branches"]]}


async def merge(cat, call, args):
    work, answers = cat.need(args["id"]), dict(args.get("answers") or {})
    lib = cat.libraries[work["library"]]
    _stored(lib, "merge")
    files = [(k, v["file"]) for k, v in answers.items() if isinstance(v, dict) and isinstance(v.get("file"), str)]
    there, stay = await fetch(call, lib, [path for _, path in files], args.get("worker")) if files else ([], None)
    answers.update({k: {"file": f if isinstance(f, str) else f["path"]} for (k, _), f in zip(files, there)})
    try:
        said = await ask(call, lib, "merge", _why("library.merge", args["reason"]), **_about(work), branch=args["branch"], into=args.get("into"),
                         reason=args["reason"], who=actor(call), answers=answers, seen=args.get("seen"))
    finally:
        await forget(call, lib, stay)
    if not said["merged"]:
        return {**said, "this": args.get("into") or "main", "that": args["branch"],
                "next": "Nothing has changed. Answer each question by its id and call library.merge again with these answers and this `seen`."}
    kept = cat.write(call, lib, said["work"])
    return {**{k: said[k] for k in ("merged", "saved", "version", "branch", "from", "note") if k in said}, "work": short(cat, kept), **_notes(said)}


async def make_main(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    _stored(lib, "have branches")
    said = await ask(call, lib, "promote", _why("library.make-main", args["reason"]), **_about(work), branch=args["branch"], reason=args["reason"],
                     keep_as=args.get("keep_as"), who=actor(call))
    return {"version": said["version"], "old_main": said["old_main"], "work": short(cat, cat.write(call, lib, said["work"])), **_notes(said),
            "note": f"main goes on from {args['branch']}, which is no longer a branch of its own. What was main is the branch {said['old_main']}."}


async def transfer(cat, call, args):
    work, dst, copy = cat.need(args["id"]), cat.library(args["library"]), bool(args.get("copy"))
    src = cat.libraries[work["library"]]
    if src["in_place"]:
        raise Error("in_place", f"The library {src['name']} catalogs files where they are and keeps no versions, so there is no history to take along.",
                    f"library.add with library={dst['name']} makes a work of its files there.")
    _stored(dst, "take a work with its versions")
    if args.get("name") and not copy:
        raise Error("bad_args", "Only a copy gets another name on the way.", "Rename the work with library.update, or give copy=true.")
    if src["id"] == dst["id"] and not copy:
        raise Error("bad_args", f"{work['name']} is in {dst['name']} already.", "Give another library, or copy=true with a name for a second one.")
    name = args.get("name") or work["name"]
    twin = next((w for w in cat.of(dst) if _same(w["name"], name)), None)
    if twin:
        raise Error("duplicate", f"{dst['name']} has a work called {twin['name']} already.", "Rename one of them with library.update" + (", or give the copy a name." if copy else "."))
    stay, new = uuid.uuid4().hex, str(uuid.uuid4()) if copy else work["id"]
    why = _why("library.transfer", f"{work['name']} from {src['name']} to {dst['name']}")
    came = None
    try:
        packed = await ask(call, src, "pack", why, **_about(work), stay=stay, whole=not copy, near=src["worker"] == dst["worker"])
        path = packed["path"]
        if src["worker"] != dst["worker"]:
            path = f"{dst['folder']}/.cache/incoming/{stay}/work.bundle"
            try:
                await call.call("hub", "file.send", {"worker": src["worker"], "path": packed["path"], "to_worker": dst["worker"], "to": path, "create_parents": True}, why)
            except Error as e:
                raise _away(dst, e) from None           # the other one has just answered
        said = await ask(call, dst, "unpack", why, work=new, path=path, who=actor(call), **{k: packed[k] for k in ("heads", "archived", "turn")},
                         **({"copy": True, "name": name, "reason": args.get("reason") or f"Copied from {work['name']}, version {work['version']}, in {src['name']}"} if copy else {}))
        if not copy:
            came = said["work"]
            left = await ask(call, src, "aside", why, **_about(work), heads=packed["heads"])
            came = None
    except Error as e:
        if came and e.message["code"] in ("moved", "edited"):           # it changed on its way, so it stays where it was, and what came of it here goes again
            await ask(call, dst, "aside", why, work=new, folder=came["folder"], heads=packed["heads"], drop=True)
        raise
    finally:
        for lib in (src, dst):
            with contextlib.suppress(Error):        # one that has gone away meanwhile: library.check clears it later
                await forget(call, lib, stay)
    kept = cat.write(call, dst, said["work"])
    if copy:
        return {"work": full(cat, kept), "copied_from": work["id"]}
    return {"work": full(cat, kept), "left_at": left["left_at"],
            "note": f"The folder it had on {src['worker_name']} was put aside, whole, at {left['left_at']}. Nothing uses it any more; a person can delete it."}


async def link(cat, call, args):
    work, remove = cat.need(args["id"]), bool(args.get("remove"))
    lib = cat.libraries[work["library"]]
    if args.get("inventory"):
        item = next((x for x in work.get("links") or [] if remove and args["to"] in (x["to"], x.get("inventory"))), None)
        if item is None:
            item = (await call.call("hub", "inventory.get", {"id": args["to"]}, _why("library.link", args["to"])))
        to = {"to": item["to"], "inventory": item["inventory"]} if "to" in item else {"to": item["id"], "inventory": item["name"]}
        other = to["inventory"]
    else:
        there = cat.need(args["to"])
        if there["id"] == work["id"]:
            raise Error("bad_args", "A work cannot be linked to itself.", "Give another one.")
        to, other = {"to": there["id"]}, there["name"]
        if remove and to["to"] not in [x["to"] for x in work.get("links") or []] and work["id"] in [x["to"] for x in there.get("links") or []]:
            work, to, lib = there, {"to": work["id"]}, cat.libraries[there["library"]]       # the link is the other one's: it is one link, seen from both
    if args.get("as"):
        to["as"] = args["as"]
    reason = args.get("reason") or (f"No longer linked to {other}" if remove else f"Linked to {other}")
    if lib["in_place"]:
        links = [x for x in work.get("links") or [] if x["to"] != to["to"]] + ([] if remove else [to])
        kept = cat.write(call, lib, dict(work, links=links))
        return {"work": full(cat, kept)}
    return await _write(cat, call, "library.link", work, "update", reason, changes={"unlink": to["to"]} if remove else {"link": to}, reason=reason, branch=args.get("branch"))


async def preview(cat, call, args):
    work = cat.need(args["id"])
    lib = cat.libraries[work["library"]]
    if args.get("version") is not None or args.get("branch") is not None:
        _stored(lib, "show an older version")
    said = await ask(call, lib, "preview", _why("library.preview", work["name"]), **_about(work), version=args.get("version"), branch=args.get("branch"), file=args.get("file"),
                     size=args.get("size") or 512, main=work["main"], **({"files": work["files"]} if lib["in_place"] else {}))
    return {"id": work["id"], "name": work["name"], "worker": lib["worker_name"], **said, **({"in_place": True} if lib["in_place"] else {})}


# ---- collections

def _col(cat, col, whole=False):
    works = [cat.works[i] for i in col["works"] if i in cat.works]
    return {**{k: col[k] for k in ("id", "moniker", "name", "note")}, "works": [short(cat, w) for w in works] if whole else len(works),
            **({"archived": _time(col["archived"])} if col["archived"] else {})}


def _ids(cat, refs):
    return list(dict.fromkeys(cat.need(ref)["id"] for ref in refs or ()))


def collections(cat, call, args):
    if args.get("id"):
        return _col(cat, cat.collection(args["id"]), whole=True)
    return [_col(cat, c) for c in sorted(cat.collections.values(), key=lambda c: c["name"].casefold()) if bool(c["archived"]) == bool(args.get("archived"))]


def collection(cat, call, args):
    return _col(cat, cat.keep_collection(call, {"name": args["name"], "note": args.get("note"), "works": _ids(cat, args.get("works")), "archived": None}), whole=True)


def collect(cat, call, args):
    col = dict(cat.collection(args["id"]))
    if args.get("works") is not None:
        works = _ids(cat, args["works"])
        lost = [cat.works[i]["name"] for i in col["works"] if i in cat.works and i not in works]
        if lost:
            raise Error("bad_args", f"That order leaves out {', '.join(lost)}.", "Give all of its works in `works`; take one out with `remove`.")
        col["works"] = works
    if args.get("remove"):
        gone = _ids(cat, args["remove"])
        col["works"] = [i for i in col["works"] if i not in gone]
    if args.get("add"):
        new = _ids(cat, args["add"])
        rest = [i for i in col["works"] if i not in new]
        at = min(args["at"] - 1, len(rest)) if args.get("at") else len(rest)
        col["works"] = [*rest[:at], *new, *rest[at:]]
    if args.get("name"):
        col["name"] = args["name"]
    if "note" in args:
        col["note"] = args["note"] or None
    if args.get("archived") is not None:
        col["archived"] = (col["archived"] or time.time()) if args["archived"] else None
    return _col(cat, cat.keep_collection(call, col), whole=True)


async def archive(cat, call, args):
    work = cat.need(args["id"])
    back = bool(args.get("restore"))
    if args.get("branch"):
        lib = cat.libraries[work["library"]]
        _stored(lib, "have branches")
        said = await ask(call, lib, "archive_branch", _why("library.archive", f"{args['branch']} of {work['name']}"), **_about(work), branch=args["branch"], restore=back)
        return {"work": full(cat, cat.write(call, lib, said["work"]))}
    return {"work": short(cat, cat.write(call, cat.libraries[work["library"]], work, archived=None if back else work["archived"] or time.time()))}


async def import_(cat, call, args):
    lib, path, stay = cat.library(args.get("library")), args["path"].rstrip("/\\") or "/", None
    for one in args.get("works") or ():
        _files(one["files"])
    if args.get("worker") and not _is(call, args["worker"], lib["worker"]):
        if lib["in_place"]:
            _stored(lib, "take files from another worker")
        # The same name for the same folder, so that a call after a break goes on with what is there already.
        stay = uuid.uuid5(uuid.UUID(lib["id"]), f"{machine(call, args['worker'])['guid']} {path}").hex
        await call.call("hub", "file.send", {"worker": args["worker"], "path": path, "to_worker": lib["worker"], "to": f"{lib['folder']}/.cache/incoming/{stay}",
                                             "create_parents": True, "overwrite": True}, _why("library.import", f"{path} into the library {lib['name']}"))
    said = await ask(call, lib, "import", _why("library.import", path), path=f"{lib['folder']}/.cache/incoming/{stay}" if stay else path,
                     works=[_tidy(w) for w in args.get("works") or ()], every=args.get("every") or "folder", who=actor(call), reason=args.get("reason") or f"Imported from {path}",
                     kind=args.get("kind") or lib["kind"], **{k: args[k] for k in ("tags", "fields", "position") if args.get(k) is not None},
                     **({"have": [w["name"].casefold() for w in cat.of(lib)]} if lib["in_place"] else {}))
    first, lacked = _first(call, args.get("reason") or f"Cataloged from {path}"), set()
    for work in said["works"]:
        lacked.update(work.get("tools_missing") or ())
        cat.write(call, lib, {**work, **first} if lib["in_place"] else work)
    await forget(call, lib, stay)
    out = {"library": lib["name"], "made": said["made"], "already": len(said["already"]), "different": said["different"], "refused": said["not_made"],
           **({"in_place": True} if lib["in_place"] else {}), **_notes({"work": {"tools_missing": sorted(lacked)}, "skipped": said.get("skipped")})}
    if said["different"]:
        out["next"] = "The different ones were left as they are: library.save makes the files in that folder a new version of one."
    return out


VERBS = {"create": create, "libraries": libraries, "change": change, "add": add, "save": save, "update": update, "get": get, "list": list_, "search": search,
         "history": history, "compare": compare, "restore": restore, "open": open_, "checkout": checkout, "check": check_, "archive": archive, "import": import_,
         "branch": branch, "branches": branches, "merge": merge, "make-main": make_main,
         "transfer": transfer, "link": link, "preview": preview, "collections": collections, "collection": collection, "collect": collect}


def setup(plugin):
    plugin.record_type(LIBRARY)
    plugin.record_type(WORK)
    plugin.record_type(COLLECTION)
    plugin.skill("library", "skills/library.md")
    cat = Catalog()

    def serve(verb, fn):
        @plugin.cap(f"library.{verb}", DOCS[verb], SCHEMAS[verb])
        def handler(call, args):
            check("args", args, SCHEMAS[verb], top=f"library.{verb}")
            return fn(cat.ready(call), call, _tidy(args))

    for verb, fn in VERBS.items():
        serve(verb, fn)

    @plugin.on_load
    def index(call):
        cat.load(call)
