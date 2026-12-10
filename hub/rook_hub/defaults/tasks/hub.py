"""Tasks, projects and concepts (cutover brief P1): the live band's `task`, `project` and
`concept` plugins (origin/live rook/plugins/{tasks,projects,concepts}), ported to one built-in
Rook Core plugin. Same cap names, same arguments, same replies.

On live each record type was a manifest `records:` block and the records kit generated its caps
(<prefix>.list, get, search, create, update, archive, history). Core has no kit, so this module
is that kit for these five types, on Core's own records (K1): each live record is one Core record
whose JSON body is the live record as live gave it (id, revision, created, updated, archived,
creator, person and the fields). The Core record's GUID and moniker are Core's; the live `id`
(r_ and 16 hex digits) is kept in the body and is what every cap takes, so ids agents, whiteboards
and huddles hold today still work. A type with `history` keeps a snapshot of every write as a
record of type `<type>.history`.

The task verbs live wrote by hand (scripts/task.py: claim, release, link, comment, handoff,
request_signoff, signoff) and concept.pool (scripts/concept.py) follow. What live did and this
does not, and why, is in the pull request: the trust levels and sign-off rights (gates), the
retry loop and the list limits (bounds), and the page.created hooks (Core has no agent pages).

A plain (not async) handler runs on the hub's loop from start to end, so no two of these caps
interleave: a read-change-write here always works on the current revision, with no retry.
"""

import re
import time
import uuid

from rook_hub.library import Error

KIT = ("id", "revision", "created", "updated", "archived", "creator", "person")
TASK_STATES = ["todo", "in_progress", "blocked", "paused", "done", "cancelled"]
OPEN = ("todo", "in_progress", "blocked", "paused")
SLUG = "^[a-z0-9][a-z0-9-]*$"        # live's slug pattern, without its 80-character cap
DATE = "^\\d{4}-\\d{2}-\\d{2}$"
NAME = "^[a-z][a-z0-9_]*$"           # live's kind and relation pattern, without its 32-character cap

STR, MD = {"type": "str"}, {"type": "markdown"}
STRS = {"type": "list", "items": {"type": "str"}}


class Kind:
    """One live record type: its Core type name, its caps' prefix and its fields (live's spec)."""

    def __init__(self, type, prefix, fields, search=(), history=False, verbs=None):
        self.type, self.prefix, self.fields = type, prefix, fields
        self.search, self.history = list(search), history
        self.verbs = verbs or (["list", "get"] + (["search"] if search else []) + ["create", "update", "archive"]
                               + (["history"] if history else []))


TASK = Kind("task.task", "task", {
    "title": {"type": "str", "required": True, "doc": "The result, not the activity."},
    "slug": {"type": "str", "unique": True, "pattern": SLUG},
    "body": {"type": "markdown", "doc": "What and why."},
    "project": {"type": "ref", "to": "project.project"},
    "parent": {"type": "ref", "to": "task.task", "doc": "The bigger task this one is part of."},
    "state": {"type": "str", "enum": TASK_STATES, "default": "todo",
              "doc": "blocked: say why with a blocked_by link or a comment. done: set outcome and link the evidence."},
    "criteria": dict(STRS, doc="What done means."),
    "outcome": {"type": "markdown", "doc": "What came of it."},
    "assignee": {"type": "str", "doc": "Who picks it up next (a person, an agent or a role); task.handoff sets it."},
    "due": {"type": "str", "pattern": DATE, "doc": "YYYY-MM-DD."},
    "tags": STRS,
    "claims": {"type": "list", "items": {"type": "map"},
               "doc": "Who works on it now: [{actor, person, session, since}] (task.claim, task.release)."},
    "links": {"type": "list", "items": {"type": "map"}, "doc": "[{kind, ref, relation, note, by, when}] (task.link)."},
}, search=("title", "body", "outcome"), history=True)

COMMENT = Kind("task.comment", "task.comment", {
    "task": {"type": "ref", "to": "task.task", "required": True},
    "text": {"type": "markdown", "required": True},
}, verbs=["list"])

SIGNOFF = Kind("task.signoff", "task.signoff", {
    "task": {"type": "ref", "to": "task.task", "required": True},
    "reviewer": {"type": "str", "required": True, "doc": "Who was asked: a person, an agent or a role."},
    "state": {"type": "str", "enum": ["requested", "approved", "declined"], "required": True},
    "note": STR,
    "by": {"type": "str", "doc": "Who answered (or asked)."},
    "key": {"type": "str", "unique": True, "doc": "<task> <reviewer>: one row each."},
}, verbs=["list"])

PROJECT = Kind("project.project", "project", {
    "title": {"type": "str", "required": True},
    "slug": {"type": "str", "unique": True, "pattern": SLUG, "doc": "Short name for [[links]]."},
    "body": {"type": "markdown", "doc": "The goal and scope."},
    "state": {"type": "str", "enum": ["active", "paused", "done"], "default": "active"},
    "concepts": dict(STRS, doc="Concept slugs: what kind of work this is (concept.pool gives its experts)."),
    "due": {"type": "str", "pattern": DATE, "doc": "YYYY-MM-DD."},
}, search=("title", "body"), history=True)

CONCEPT = Kind("concept.concept", "concept", {
    "title": {"type": "str", "required": True},
    "slug": {"type": "str", "unique": True, "required": True, "pattern": SLUG},
    "doc": {"type": "markdown", "doc": "What this kind of work is and how the person likes it done."},
    "roles": dict(STRS, doc="Expert roles (agent personas) to draw on."),
    "skills": dict(STRS, doc="Skill page slugs (knowledge kind skill)."),
    "signoff": {"type": "str", "enum": ["none", "experts"], "default": "experts",
                "doc": "Whether a task needs reviewers from the roles to sign off (a grocery list: none)."},
    "trust": {"type": "str", "enum": ["sacred", "normal", "ship-it"], "default": "normal",
              "doc": "Suggested trust level for new projects."},
    "from": {"type": "str", "doc": "plugin@version when a plugin's concepts: section seeded it."},
}, search=("title", "doc"), history=True)

KINDS = {k.type: k for k in (TASK, COMMENT, SIGNOFF, PROJECT, CONCEPT)}


# ------------------------------------------------------------------ who

def actor(call):
    """Who is calling, as a string, as Core's house agent names a speaker (brief MEM5): `job:<job>` for a
    job's run, `person:<name>` for a person (directly or from their site session), else `agent:<token>`."""
    how = call.acting()
    if how["job"]:
        return f"job:{how['job']}"
    if how["token"] is None or how["token"]["purpose"] == "session":
        return f"person:{call.person()['name']}"
    return f"agent:{how['token']['moniker']}"


def person(call):
    """The person an agent or a job acts for (live's ctx.person); None when a person acts themselves."""
    return None if actor(call).startswith("person:") else f"person:{call.person()['name']}"


def session(call):
    """Live's ctx.session: the caller's session. Here the token they came with, by moniker."""
    how = call.acting()
    return how["token"]["moniker"] if how["token"] else None


# --------------------------------------------------------------- checks

_PY = {"str": str, "markdown": str, "ref": str, "list": list, "map": dict, "bool": bool, "float": (int, float),
       "int": int}


def check(name, spec, value):
    """Raise bad_args if `value` does not fit field `spec` (live's type language). None passes."""
    if value is None:
        return
    kind = spec.get("type", "str")
    if not isinstance(value, _PY[kind]) or (kind in ("int", "float") and isinstance(value, bool)):
        raise Error("bad_args", f"{name}: expected {kind}, got {type(value).__name__}.",
                    f"Give {name} as a {kind}.")
    if "enum" in spec and value not in spec["enum"]:
        raise Error("bad_args", f"{name}: {value!r} is not one of {', '.join(spec['enum'])}.",
                    f"Give {name} as one of those.")
    if "pattern" in spec and not re.search(spec["pattern"], value):
        raise Error("bad_args", f"{name}: {value!r} does not match {spec['pattern']}.", f"Give {name} in that form.")
    if kind == "list" and "items" in spec:
        for i, item in enumerate(value):
            check(f"{name}.{i}", spec["items"], item)


def taking(cap, args, props, required=()):
    """The cap's arguments, refusing one it does not take or one it needs and lacks."""
    extra = [a for a in args if a not in props]
    if extra:
        raise Error("bad_args", f"{cap} takes no {', '.join(extra)}.", f"It takes {', '.join(props) or 'nothing'}.")
    missing = [a for a in required if args.get(a) is None]
    if missing:
        raise Error("bad_args", f"{cap} needs {', '.join(missing)}.", f"Call {cap} again with {', '.join(missing)}.")
    return args


# -------------------------------------------------------------- the kit

def _stored(call, kind, text=None):
    """[(Core record, body)] of one type; `text`: only records holding those words (a superset, checked after)."""
    return [(r, r["body"]) for r in call.search(kind.type, text=text or None, limit=-1)]


def _words(value):
    return isinstance(value, str) and bool(re.search(r"\w", value))


def find(call, kind, id):
    """(Core record, body) of the live-shaped record `id`, or not_found."""
    if not isinstance(id, str) or not id:
        raise Error("bad_args", "id must be a record's id.", f"List them with {kind.prefix}.list.")
    for record, body in _stored(call, kind, id if _words(id) else None):
        if body.get("id") == id:
            return record, body
    raise Error("not_found", f"No {kind.type} {id}.", f"List them with {kind.prefix}.list and use an id from there.")


def out(kind, body):
    """A record as live gave it: the kit's columns, then every field (None when unset)."""
    return {**{k: body.get(k) for k in KIT}, **{f: body.get(f) for f in kind.fields}}


def _clean(kind, values, creating):
    data = {}
    for f, v in values.items():
        if f not in kind.fields:
            raise Error("bad_args", f"{kind.type} has no field {f}.", f"Its fields are {', '.join(kind.fields)}.")
        check(f, kind.fields[f], v)
        data[f] = v
    for f, spec in kind.fields.items():
        if creating and data.get(f) is None and "default" in spec:
            data[f] = spec["default"]
        if spec.get("required") and (creating or f in data) and data.get(f) is None:
            raise Error("bad_args", f"{f} is required.", f"Give {f}.")
    return data


def _integrity(call, kind, data, id=None):
    """Unique fields stay unique; a ref names a record that is there (live's kit did both)."""
    for f, v in data.items():
        spec = kind.fields[f]
        if v is None:
            continue
        if spec.get("unique") and any(b.get(f) == v and b.get("id") != id
                                      for _, b in _stored(call, kind, v if _words(v) else None)):
            raise Error("taken", f"{kind.type}: {f} {v!r} is already used.", f"Choose another {f}.")
        if spec["type"] == "ref" and spec["to"] in KINDS:
            try:
                find(call, KINDS[spec["to"]], v)
            except Error:
                raise Error("bad_args", f"{f}: no {spec['to']} {v}.",
                            f"List them with {KINDS[spec['to']].prefix}.list and use an id from there.") from None


def _snapshot(call, kind, body, who, op):
    if kind.history:
        call.create(kind.type + ".history", f"{body['id']} revision {body['revision']}", body={
            "id": body["id"], "revision": body["revision"], "ts": body["updated"], "actor": who, "op": op,
            "data": {f: body.get(f) for f in kind.fields}})


def _event(call, kind, what, body, who):
    call.emit(f"{kind.type}.{what}", {"id": body["id"], "revision": body["revision"], "by": who, "record": out(kind, body)})


def _title(kind, body):
    if kind is COMMENT:
        return f"Comment on {body['task']}"
    if kind is SIGNOFF:
        return f"Sign-off of {body['task']} by {body['reviewer']}"
    return body.get("title") or ""


def create(call, kind, values):
    data = _clean(kind, values, creating=True)
    _integrity(call, kind, data)
    now, who = time.time(), actor(call)
    body = {"id": "r_" + uuid.uuid4().hex[:16], "revision": 1, "created": now, "updated": now, "archived": None,
            "creator": who, "person": person(call), **{f: data.get(f) for f in kind.fields}}
    call.create(kind.type, _title(kind, body), body=body)
    _snapshot(call, kind, body, who, "create")
    _event(call, kind, "created", body, who)
    return out(kind, body)


def _revision(kind, body, revision):
    if revision is None:
        if kind.history:
            raise Error("bad_args", f"{kind.type} keeps history; pass the current revision.",
                        f"Get it with {kind.prefix}.get and pass its revision.")
        return
    if int(revision) != body["revision"]:
        raise Error("conflict", f"Record changed: {body['id']} is at revision {body['revision']}, not {revision}.",
                    "Get it and re-apply.")


def _write(call, kind, record, body, changes, op, what):
    who = actor(call)
    body = {**body, **changes, "revision": body["revision"] + 1, "updated": time.time()}
    call.update(record["guid"], title=_title(kind, body), body=body)
    _snapshot(call, kind, body, who, op)
    _event(call, kind, what, body, who)
    return out(kind, body)


def update(call, kind, id, revision=None, **values):
    record, body = find(call, kind, id)
    data = _clean(kind, values, creating=False)
    _revision(kind, body, revision)
    _integrity(call, kind, data, id)
    return _write(call, kind, record, body, data, "update", "updated")


def archive(call, kind, id, revision=None, restore=False):
    record, body = find(call, kind, id)
    _revision(kind, body, revision)
    return _write(call, kind, record, body, {"archived": None if restore else time.time()},
                  "restore" if restore else "archive", "updated" if restore else "archived")


def listing(call, kind, where=None, archived=False, limit=None, offset=0, order=None):
    """Live's list: field = value filters, archived or not, ordered (default -updated, then id)."""
    where = where or {}
    for f in where:
        if f not in kind.fields:
            raise Error("bad_args", f"{kind.type} has no field {f}.", f"Its fields are {', '.join(kind.fields)}.")
    order = order or "-updated"
    col = order.lstrip("-")
    if col not in ("created", "updated") and col not in kind.fields:
        raise Error("bad_args", f"Can't order by {col}.", f"Order by created, updated or a field of {kind.type}.")
    text = " ".join(v for v in where.values() if _words(v))
    rows = [b for _, b in _stored(call, kind, text) if bool(b.get("archived")) == bool(archived)
            and all(b.get(f) == v for f, v in where.items())]
    rows.sort(key=lambda b: b["id"])
    rows.sort(key=lambda b: (b.get(col) is not None, b.get(col)), reverse=order.startswith("-"))
    rows = rows[int(offset or 0):]
    return [out(kind, b) for b in (rows if limit is None else rows[:int(limit)])]


def _tokens(text):
    """Words as live's full-text index split them: letters and digits, with "_" between words."""
    return set(re.findall(r"[^\W_]+", text.casefold())) if isinstance(text, str) else set()


def searching(call, kind, query, limit=None):
    """Live's search: records (not archived) whose search fields hold every word of `query`."""
    words = _tokens(query)
    if not words:
        raise Error("bad_args", "search needs a query.", "Give the words to find.")
    found = []
    for _, b in _stored(call, kind, " ".join(sorted(words))):
        have = set().union(*(_tokens(b.get(f)) for f in kind.search))
        if not b.get("archived") and words <= have:
            found.append(out(kind, b))
    return found if limit is None else found[:int(limit)]


def history(call, kind, id):
    find(call, kind, id)
    rows = [b for _, b in _stored(call, Kind(kind.type + ".history", "", {}), id) if b.get("id") == id]
    return [{k: b[k] for k in ("revision", "ts", "actor", "op", "data")} for b in sorted(rows, key=lambda b: b["revision"])]


# ------------------------------------------------------- schemas of caps

_JSON = {"str": "string", "markdown": "string", "ref": "string", "list": "array", "map": "object", "bool": "boolean",
         "int": "integer", "float": "number"}


def schema_of(spec):
    s = {"type": _JSON[spec.get("type", "str")]}
    if spec.get("doc"):
        s["description"] = spec["doc"]
    if "enum" in spec:
        s["enum"] = spec["enum"]
    if "pattern" in spec:
        s["pattern"] = spec["pattern"]
    if "items" in spec:
        s["items"] = schema_of(spec["items"])
    return s


def obj(props, required=()):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": props}


RID = {"id": {"type": "string", "description": "Record id."}}
REV = {"revision": {"type": "integer", "description": "Current revision (refused if the record changed since)."}}


def _verb_schema(kind, verb):
    fields = {f: schema_of(s) for f, s in kind.fields.items()}
    if verb == "list":
        return obj({"where": {"type": "object", "description": "Field = value filters."},
                    "archived": {"type": "boolean", "description": "List archived records instead."},
                    "limit": {"type": "integer", "description": "At most this many (none: all)."},
                    "offset": {"type": "integer"},
                    "order": {"type": "string",
                              "description": "Field to sort by; prefix - for descending (default -updated)."}})
    if verb == "search":
        return obj({"query": {"type": "string", "description": "Words to find (all must match)."},
                    "limit": {"type": "integer", "description": "At most this many (none: all)."}}, ["query"])
    if verb == "create":
        return obj(fields, [f for f, s in kind.fields.items() if s.get("required")])
    if verb in ("get", "history"):
        return obj(RID, ["id"])
    if verb == "update":
        return obj({**RID, **REV, **fields}, ["id"] + (["revision"] if kind.history else []))
    return obj({**RID, **REV, "restore": {"type": "boolean", "description": "Bring an archived record back."}},
               ["id"] + (["revision"] if kind.history else []))


_DOC = {"list": "List {n} records.", "get": "Get one {n} record.", "search": "Find {n} records by words.",
        "create": "Create a {n} record.", "update": "Change a {n} record.",
        "archive": "Archive (or restore) a {n} record.", "history": "Past revisions of a {n} record."}


def _verb_handler(kind, verb, schema):
    name = f"{kind.prefix}.{verb}"
    props, required = schema["properties"], schema["required"]

    def handler(call, args):
        args = taking(name, args, props, required)
        if verb == "list":
            return listing(call, kind, **args)
        if verb == "search":
            return searching(call, kind, **args)
        if verb == "get":
            return out(kind, find(call, kind, args["id"])[1])
        if verb == "history":
            return history(call, kind, args["id"])
        if verb == "create":
            return create(call, kind, args)
        if verb == "update":
            rest = {k: v for k, v in args.items() if k not in ("id", "revision")}
            return update(call, kind, args["id"], args.get("revision"), **rest)
        return archive(call, kind, args["id"], args.get("revision"), bool(args.get("restore")))
    return name, handler


# -------------------------------------------------- the task verbs (task.py)

def _change(call, id, change):
    """Apply `change(task) -> fields` to the task's current revision."""
    record, t = find(call, TASK, id)
    if t["archived"]:
        raise Error("archived", f"Task {id} is archived.", f"Restore it with task.archive id={id} restore=true.")
    fields = change(out(TASK, t))
    data = _clean(TASK, fields, creating=False)
    _integrity(call, TASK, data, id)
    return _write(call, TASK, record, t, data, "update", "updated")


def _brief(t, *keys):
    return {"id": t["id"], "revision": t["revision"], "state": t["state"], **{k: t[k] for k in keys}}


def claim(call, id):
    me, now = actor(call), time.time()

    def change(t):
        if t["state"] not in OPEN:
            raise Error("closed", f"Task {id} is {t['state']}.", "Set its state to todo to reopen it.")
        mine = next((c for c in t["claims"] or () if c["actor"] == me), None)
        claims = [c for c in t["claims"] or () if c["actor"] != me]
        claims.append({"actor": me, "person": person(call), "session": session(call),
                       "since": mine["since"] if mine else now})
        return {"claims": claims, **({"state": "in_progress"} if t["state"] in ("todo", "paused") else {})}

    t = _change(call, id, change)
    return {"task": t, "also_claimed_by": [c["actor"] for c in t["claims"] if c["actor"] != me]}


def _without(t, who, state=None):
    claims = [c for c in t["claims"] or () if c["actor"] != who]
    fields = {"claims": claims}
    if state:
        fields["state"] = state
    elif not claims and t["state"] == "in_progress":
        fields["state"] = "todo"
    return fields


def release(call, id, actor_=None, state=None):
    who = actor_ or actor(call)

    def change(t):
        if not any(c["actor"] == who for c in t["claims"] or ()):
            raise Error("no_claim", f"{who} holds no claim on task {id}.", f"See who does with task.get id={id}.")
        return _without(t, who, state)

    return _brief(_change(call, id, change), "claims")


def link(call, id, kind, ref, relation="evidence", note=None, remove=False):
    def change(t):
        links = [x for x in t["links"] or () if (x["kind"], x["ref"]) != (kind, ref)]
        if remove:
            if len(links) == len(t["links"] or ()):
                raise Error("no_link", f"Task {id} has no {kind} link {ref}.", f"See its links with task.get id={id}.")
        else:
            links.append({"kind": kind, "ref": ref, "relation": relation, "note": note or "",
                          "by": actor(call), "when": time.time()})
        return {"links": links}

    return _brief(_change(call, id, change), "links")


def comment(call, id, text):
    if not text.strip():
        raise Error("bad_args", "text is empty.", "Say something in text.")
    t = find(call, TASK, id)[1]
    if t["archived"]:
        raise Error("archived", f"Task {id} is archived.", f"Restore it with task.archive id={id} restore=true.")
    c = create(call, COMMENT, {"task": id, "text": text})
    return {"id": c["id"], "task": id, "by": c["creator"]}


def handoff(call, id, to, note):
    me = actor(call)

    def change(t):
        if t["state"] not in OPEN:
            raise Error("closed", f"Task {id} is {t['state']}; nothing to hand off.", "Set its state to todo to reopen it.")
        return {**_without(t, me), "assignee": to}

    t = _change(call, id, change)
    create(call, COMMENT, {"task": id, "text": f"Handed to {to}: {note}"})
    call.emit("task.handed_off", {"id": t["id"], "title": t["title"], "to": to, "by": me, "note": note})
    return _brief(t, "assignee", "claims")


def _signoffs(call, id):
    return listing(call, SIGNOFF, where={"task": id}, order="created")


def _set_signoff(call, id, reviewer, **fields):
    """One row per (task, reviewer): asking again or answering rewrites it."""
    key = f"{id} {reviewer}"
    row = next(iter(listing(call, SIGNOFF, where={"key": key}, limit=1)), None)
    if row is not None:
        return update(call, SIGNOFF, row["id"], **fields)
    return create(call, SIGNOFF, {"task": id, "reviewer": reviewer, "key": key, **fields})


def _view(s):
    return {k: s[k] for k in ("reviewer", "state", "note", "by", "updated")}


def _pool_of(call, t):
    """The expert pool of the task's project's concepts; {} without a project or concepts."""
    if not t.get("project"):
        return {}
    p = out(PROJECT, find(call, PROJECT, t["project"])[1])
    return pool(call, p["concepts"]) if p.get("concepts") else {}


def request_signoff(call, id, reviewers=None, note=None):
    me, t = actor(call), out(TASK, find(call, TASK, id)[1])
    if t["archived"] or t["state"] not in OPEN:
        raise Error("closed", f"Task {id} is {'archived' if t['archived'] else t['state']}.",
                    "Reopen it before asking for sign-off.")
    p = _pool_of(call, t)
    experts = [] if reviewers or p.get("signoff") == "none" else [f"role:{r}" for r in p.get("roles") or []]
    reviewers = list(dict.fromkeys(reviewers or experts))
    if not reviewers:
        if p.get("signoff") == "none":
            create(call, COMMENT, {"task": id, "text": "No sign-off needed: its concepts say sign-off: none."})
            return {"id": id, "signoff": [], "needed": False}
        raise Error("no_reviewers", "The task's project has no concepts with expert roles.",
                    "Name reviewers: person:<name>, agent:<name> or role:<name>.")
    for r in reviewers:
        _set_signoff(call, id, r, state="requested", note=note or "", by=me)
    call.emit("task.signoff_requested", {"id": id, "title": t["title"], "reviewers": reviewers, "by": me,
                                         "person": person(call) or "", "note": note or ""})
    return {"id": id, "signoff": [_view(s) for s in _signoffs(call, id)]}


def signoff(call, id, approve, note=None, reviewer=None):
    """Answer the request made to `reviewer` (a role you were asked as), or to you."""
    me = actor(call)
    find(call, TASK, id)
    _set_signoff(call, id, reviewer or me, state="approved" if approve else "declined", note=note or "", by=me)
    return {"id": id, "signoff": [_view(s) for s in _signoffs(call, id)]}


# --------------------------------------------------- concept.pool (concept.py)

SIGNOFF_NORMS = ("none", "experts")          # loosest first
TRUST = ("ship-it", "normal", "sacred")


def _concept(call, ref):
    by_slug = listing(call, CONCEPT, where={"slug": ref}, limit=1)
    if by_slug:
        return by_slug[0]
    try:
        return out(CONCEPT, find(call, CONCEPT, ref)[1])
    except Error:
        return None


def pool(call, concepts):
    roles, skills, found, missing = [], [], [], []
    norm, trust = "none", "ship-it"
    for ref in dict.fromkeys(concepts):
        c = _concept(call, ref)
        if c is None or c["archived"]:
            missing.append(ref)
            continue
        roles += [r for r in c["roles"] or () if r not in roles]
        skills += [s for s in c["skills"] or () if s not in skills]
        norm = max(norm, c["signoff"] if c["signoff"] in SIGNOFF_NORMS else "experts", key=SIGNOFF_NORMS.index)
        trust = max(trust, c["trust"] or "normal", key=TRUST.index)
        found.append({"id": c["id"], "slug": c["slug"], "title": c["title"], "doc": c["doc"]})
    answer = {"concepts": found, "roles": roles, "skills": skills,
              "signoff": norm if found else None, "trust": trust if found else None}
    if missing:
        answer["missing"] = missing
    return answer


# ------------------------------------------------------------------ setup

STATE_ARG = {"type": "string", "enum": TASK_STATES}
TASK_CAPS = {
    "claim": ("Claim a task before working on it (it goes in_progress from todo or paused). Several may hold a "
              "claim; the reply names the others. Read whiteboard.read next.",
              obj(RID, ["id"]), lambda call, a: claim(call, a["id"])),
    "release": ("Drop a claim (yours, or a stale one named by actor), optionally setting the state. The last claim "
                "leaving puts an in_progress task back to todo.",
                obj({**RID, "actor": {"type": "string", "description": "Whose claim; default yours."},
                     "state": STATE_ARG}, ["id"]),
                lambda call, a: release(call, a["id"], a.get("actor"), a.get("state"))),
    "link": ("Link something to a task: evidence, what it produced, what blocks it. remove=true takes the link "
             "(same kind and ref) off again.",
             obj({**RID, "kind": {"type": "string", "pattern": NAME,
                                  "description": "journal, commit, pr, file, url, page, task, session, chat, ..."},
                  "ref": {"type": "string"},
                  "relation": {"type": "string", "pattern": NAME,
                               "description": "evidence, produced, blocked_by, touched, supersedes, ... (default evidence)"},
                  "note": {"type": "string"}, "remove": {"type": "boolean"}}, ["id", "kind", "ref"]),
             lambda call, a: link(call, a["id"], a["kind"], a["ref"], a.get("relation") or "evidence", a.get("note"),
                                  bool(a.get("remove")))),
    "comment": ("Add a comment to a task (task.comment.list where={task} reads them).",
                obj({**RID, "text": {"type": "string"}}, ["id", "text"]),
                lambda call, a: comment(call, a["id"], a["text"])),
    "handoff": ("Hand a task to whoever is next (engineer to QA to whoever deploys): sets assignee, drops your "
                "claim, notes why, and tells them (event task.handed_off).",
                obj({**RID, "to": {"type": "string", "description": "A person, an agent or a role."},
                     "note": {"type": "string", "description": "What they need to know; the whiteboard holds the rest."}},
                    ["id", "to", "note"]),
                lambda call, a: handoff(call, a["id"], a["to"], a["note"])),
    "request_signoff": ("Ask reviewers to sign off before the task is done (event task.signoff_requested; "
                        "task.signoff.list where={task} shows where it stands). No reviewers: the expert roles of "
                        "the project's concepts (concept.pool), as role:<name>, unless their sign-off norm is none "
                        "(then it notes that none is needed).",
                        obj({**RID, "reviewers": {"type": "array", "items": {"type": "string"},
                                                  "description": "person:<name>, agent:<name> or role:<name>; blank: "
                                                                 "the project's expert pool."},
                             "note": {"type": "string", "description": "What to look at."}}, ["id"]),
                        lambda call, a: request_signoff(call, a["id"], a.get("reviewers"), a.get("note"))),
    "signoff": ("Sign off on a task (approve) or decline with what to fix.",
                obj({**RID, "approve": {"type": "boolean"}, "note": {"type": "string"},
                     "reviewer": {"type": "string",
                                  "description": "The request you answer (a role you were asked as); default you."}},
                    ["id", "approve"]),
                lambda call, a: signoff(call, a["id"], a["approve"], a.get("note"), a.get("reviewer"))),
}
POOL = ("The merged pool for some concepts (a project's concepts list): every role and skill (sign-off reviewers come "
        "from the roles), the strictest sign-off norm and trust, and each concept's doc.",
        obj({"concepts": {"type": "array", "items": {"type": "string"}, "description": "Concept slugs or ids."}},
            ["concepts"]),
        lambda call, a: pool(call, a["concepts"]))
SKILLS = ("tasks", "projects", "concepts", "handoff", "signoff", "ticket-sweep", "verify")


def _checked(name, description, schema, run):
    def handler(call, args):
        args = taking(name, args, schema["properties"], schema["required"])
        for arg, spec in schema["properties"].items():
            if arg in args and "pattern" in spec:
                check(arg, {"type": "str", "pattern": spec["pattern"]}, args[arg])
            if arg in args and "enum" in spec:
                check(arg, {"type": "str", "enum": spec["enum"]}, args[arg])
        return run(call, args)
    return handler


def setup(plugin):
    for kind in KINDS.values():
        plugin.record_type(kind.type)
        if kind.history:
            plugin.record_type(kind.type + ".history")
        for verb in kind.verbs:
            schema = _verb_schema(kind, verb)
            name, handler = _verb_handler(kind, verb, schema)
            plugin.cap(name, _DOC[verb].format(n=kind.type), schema)(handler)
    for verb, (description, schema, run) in TASK_CAPS.items():
        plugin.cap(f"task.{verb}", description, schema)(_checked(f"task.{verb}", description, schema, run))
    plugin.cap("concept.pool", POOL[0], POOL[1])(_checked("concept.pool", *POOL))
    for name in SKILLS:
        plugin.skill(name, f"skills/{name}.md")
