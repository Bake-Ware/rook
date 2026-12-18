"""Attention (cutover brief G2, gap 2 of docs/cutover-gaps.md): the live band's `attention` plugin
(origin/live rook/plugins/attention 0.5.1) on Rook Core, with its caps and arguments.

What is trying to get the person's attention, curated in one place by the house agent. Live had no
code of its own here: a manifest `records:` block (record `attention`, private, caps list, get,
search, create, update, archive), the skill `attention` and a ready-made job. Core has no records
kit, so this module is that kit for the one type, as the tasks plugin is for its five (cutover brief
P1): each attention record is one Core record of type `attention.attention` whose JSON body is the
record as live's caps gave it (id, revision, created, updated, archived, creator, person, summary,
source, whose, due, told). The live `id` (r_ and 16 hex digits) is kept in the body and is what every
cap takes, so ids imported from the live band (import05.py) still work.

Caps, on worker `hub`, as live: attention.list {where, archived, limit, offset, order},
attention.get {id}, attention.search {query, limit}, attention.create {summary, source, whose, due,
told}, attention.update {id, revision, ...fields}, attention.archive {id, revision, restore}. Writes
emit attention.attention.created, .updated and .archived with {id, revision, by} and, as live did
for a private type, not the record.

As live, but on Core: no character caps on summary (500) and source (200), and no list and search
bounds (500, 200): nothing of ours bounds a call (cutover rules). Live's `private` (a person's
records hidden from other people's agents, the band's owners seeing all) is not carried: on Core
owner is a fact, not a gate, and login is the only gate; `whose` is kept and filters a list
(where={"whose": "person:<name>"}). The every-15-minute job is not made here: the cutover import
brings live's (I1's jobs step), and the skill says how the house agent makes it on a hub that has
none.

A plain (not async) handler runs on the hub's loop from start to end, so no two of these caps
interleave: a read-change-write here always works on the current revision.
"""

import re
import time
import uuid

from rook_hub.library import Error

TYPE = "attention.attention"             # live's record type name
KIT = ("id", "revision", "created", "updated", "archived", "creator", "person")
FIELDS = {
    "summary": {"type": "str", "required": True,
                "doc": "What it is and what to do about it, in a line or two: the answer, not the raw data."},
    "source": {"type": "str", "doc": "Where it came from (e.g. 'phone: Gmail, the school office')."},
    "whose": {"type": "str", "doc": "Whose attention it is for (person:<name>); blank: the owners."},
    "due": {"type": "float", "doc": "When it must be done by or stops mattering (epoch seconds), if it has a date."},
    "told": {"type": "float", "doc": "When the person was told (blank: not yet)."},
}
SEARCH = ("summary", "source")


def setup(plugin):
    plugin.record_type(TYPE)
    plugin.skill("attention", "skills/attention.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(_checked(name, schema, handler))


# ------------------------------------------------------------------ who

def actor(call):
    """Who is calling, as Core's house agent names a speaker (as the tasks plugin does): `job:<job>`
    for a job's run, `person:<name>` for a person (directly or from their site session), else
    `agent:<token>`."""
    how = call.acting()
    if how["job"]:
        return f"job:{how['job']}"
    if how["token"] is None or how["token"]["purpose"] == "session":
        return f"person:{call.person()['name']}"
    return f"agent:{how['token']['moniker']}"


def person(call):
    """The person an agent or a job acts for (live's ctx.person); None when a person acts themselves."""
    return None if actor(call).startswith("person:") else f"person:{call.person()['name']}"


# --------------------------------------------------------------- checks

def _checked(name, schema, handler):
    """The handler, after refusing an argument the cap does not take or one it needs and lacks."""
    props, required = schema["properties"], schema.get("required", [])

    def run(call, args):
        extra = [a for a in args if a not in props]
        if extra:
            raise Error("bad_args", f"{name} takes no {', '.join(extra)}.", f"It takes {', '.join(props)}.")
        missing = [a for a in required if args.get(a) is None]
        if missing:
            raise Error("bad_args", f"{name} needs {', '.join(missing)}.", f"Call {name} again with them.")
        return handler(call, args)
    return run


def _check(name, value):
    """Refuse a field value that is not of its type (live's type language). None passes."""
    if value is None:
        return
    kind = FIELDS[name]["type"]
    ok = isinstance(value, str) if kind == "str" else isinstance(value, (int, float)) and not isinstance(value, bool)
    if not ok:
        raise Error("bad_args", f"{name}: expected {kind}, got {type(value).__name__}.", f"Give {name} as a {kind}.")


def _clean(values, creating):
    data = {}
    for f, v in values.items():
        if f not in FIELDS:
            raise Error("bad_args", f"{TYPE} has no field {f}.", f"Its fields are {', '.join(FIELDS)}.")
        _check(f, v)
        data[f] = v
    for f, spec in FIELDS.items():
        if spec.get("required") and (creating or f in data) and data.get(f) is None:
            raise Error("bad_args", f"{f} is required.", f"Give {f}.")
    return data


# -------------------------------------------------------------- the kit

def _stored(call):
    return [(r, r["body"]) for r in call.search(TYPE, limit=-1)]


def find(call, id):
    """(Core record, body) of the live-shaped record `id`, or not_found."""
    if not isinstance(id, str) or not id:
        raise Error("bad_args", "id must be a record's id.", "List them with attention.list.")
    for record, body in _stored(call):
        if body.get("id") == id:
            return record, body
    raise Error("not_found", f"No {TYPE} {id}.", "List them with attention.list and use an id from there.")


def out(body):
    """A record as live gave it: the kit's columns, then every field (None when unset)."""
    return {**{k: body.get(k) for k in KIT}, **{f: body.get(f) for f in FIELDS}}


def _event(call, what, body, who):
    call.emit(f"{TYPE}.{what}", {"id": body["id"], "revision": body["revision"], "by": who})


def _revision(body, revision):
    if revision is not None and int(revision) != body["revision"]:
        raise Error("conflict", f"Record changed: {body['id']} is at revision {body['revision']}, not {revision}.",
                    "Get it and re-apply.")


def _write(call, record, body, changes, what):
    who = actor(call)
    body = {**body, **changes, "revision": body["revision"] + 1, "updated": time.time()}
    call.update(record["guid"], title=body.get("summary") or "", body=body)
    _event(call, what, body, who)
    return out(body)


def create(call, args):
    data = _clean(args, creating=True)
    now, who = time.time(), actor(call)
    body = {"id": "r_" + uuid.uuid4().hex[:16], "revision": 1, "created": now, "updated": now, "archived": None,
            "creator": who, "person": person(call), **{f: data.get(f) for f in FIELDS}}
    call.create(TYPE, body["summary"], body=body)
    _event(call, "created", body, who)
    return out(body)


def get(call, args):
    return out(find(call, args["id"])[1])


def update(call, args):
    record, body = find(call, args["id"])
    data = _clean({k: v for k, v in args.items() if k not in ("id", "revision")}, creating=False)
    _revision(body, args.get("revision"))
    return _write(call, record, body, data, "updated")


def archive(call, args):
    record, body = find(call, args["id"])
    _revision(body, args.get("revision"))
    restore = bool(args.get("restore"))
    return _write(call, record, body, {"archived": None if restore else time.time()},
                  "updated" if restore else "archived")


def listing(call, args):
    """Live's list: field = value filters, archived or not, ordered (default -updated, then id)."""
    where = args.get("where") or {}
    if not isinstance(where, dict):
        raise Error("bad_args", "where is an object of field = value.", f"Its fields are {', '.join(FIELDS)}.")
    for f in where:
        if f not in FIELDS:
            raise Error("bad_args", f"{TYPE} has no field {f}.", f"Its fields are {', '.join(FIELDS)}.")
    order = args.get("order") or "-updated"
    col = order.lstrip("-")
    if col not in ("created", "updated") and col not in FIELDS:
        raise Error("bad_args", f"Can't order by {col}.", f"Order by created, updated or a field of {TYPE}.")
    archived = bool(args.get("archived"))
    rows = [b for _, b in _stored(call) if bool(b.get("archived")) == archived
            and all(b.get(f) == v for f, v in where.items())]
    rows.sort(key=lambda b: b["id"])
    rows.sort(key=lambda b: (b.get(col) is not None, b.get(col)), reverse=order.startswith("-"))
    rows = rows[int(args.get("offset") or 0):]
    limit = args.get("limit")
    return [out(b) for b in (rows if limit is None else rows[:int(limit)])]


def _tokens(text):
    """Words as live's full-text index split them: letters and digits, with "_" between words."""
    return set(re.findall(r"[^\W_]+", text.casefold())) if isinstance(text, str) else set()


def searching(call, args):
    """Live's search: records (not archived) whose summary or source hold every word of `query`."""
    words = _tokens(args["query"])
    if not words:
        raise Error("bad_args", "search needs a query.", "Give the words to find.")
    found = [out(b) for _, b in _stored(call) if not b.get("archived")
             and words <= set().union(*(_tokens(b.get(f)) for f in SEARCH))]
    limit = args.get("limit")
    return found if limit is None else found[:int(limit)]


# ------------------------------------------------------- schemas of caps

_JSON = {"str": "string", "float": "number"}
FIELD_SCHEMAS = {f: {"type": _JSON[s["type"]], "description": s["doc"]} for f, s in FIELDS.items()}
RID = {"id": {"type": "string", "description": "Record id."}}
REV = {"revision": {"type": "integer", "description": "Current revision (refused if the record changed since)."}}


def obj(props, required=()):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": props}


CAPS = {
    "attention.list": (listing, f"List {TYPE} records: what the house agent curated.", obj({
        "where": {"type": "object", "description": "Field = value filters (e.g. whose)."},
        "archived": {"type": "boolean", "description": "List archived (handled) records instead."},
        "limit": {"type": "integer", "description": "At most this many (none: all)."},
        "offset": {"type": "integer"},
        "order": {"type": "string", "description": "Field to sort by; prefix - for descending (default -updated)."}})),
    "attention.get": (get, f"Get one {TYPE} record.", obj(RID, ["id"])),
    "attention.search": (searching, f"Find {TYPE} records by words (in summary and source).", obj({
        "query": {"type": "string", "description": "Words to find (all must match)."},
        "limit": {"type": "integer", "description": "At most this many (none: all)."}}, ["query"])),
    "attention.create": (create, f"Create a {TYPE} record: something worth the person's attention.",
                         obj(FIELD_SCHEMAS, ["summary"])),
    "attention.update": (update, f"Change a {TYPE} record (more about the same thing arrived; told).",
                         obj({**RID, **REV, **FIELD_SCHEMAS}, ["id"])),
    "attention.archive": (archive, f"Archive (or restore) a {TYPE} record: handled, or no longer matters.", obj({
        **RID, **REV, "restore": {"type": "boolean", "description": "Bring an archived record back."}}, ["id"])),
}
