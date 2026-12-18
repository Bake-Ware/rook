"""Huddles (cutover brief P3): the live band's `huddle` plugin (origin/live rook/plugins/huddle 0.5.0,
castling-streams and castling-agents) on Rook Core, with its caps and arguments.

A huddle is a group thread where people and agents in roles work something out: a `huddle` record
(title, roles, project, state) and a stream the plugin opens at the hub (Call.open_stream), kept for
good. The stream's entries are 0.5's stream events without their seq ({at, type, by, data}; seq is
the entry's position + 1), as the agents plugin keeps its conversations: `text` (a post: {text,
mentions}) and `status` (the plugin's own lines: {text}). The stream tool lists, searches and reads
the stream like any other; only huddle.post adds to it.

Caps, on worker `hub`, as live: huddle.start {title, roles, project}, huddle.post {huddle, text},
huddle.read {huddle, after, limit, wait}, huddle.close {huddle}, and the record caps live generated
for the type: huddle.list {where, archived, limit, offset, order}, huddle.get {id} and
huddle.search {query, limit}.

A post that names one of the huddle's roles (`@qa`), or `@all`, also goes to those agents through
agent.chat.send, called as the poster, so the agent acts with no more than the poster may. A role no
agent answers to is reported in the reply's `not_told` with the error, as live. Core serves no
agent.chat.send itself (an agent plugin such as the Rook Assistant's does): on a hub without one, every
named role is in `not_told`, saying so, and the post stands.

Ids: every huddle has an `id` like live's (`r_` and 16 hex digits); an imported one keeps its live
id (body `from05` marks it), so an id an agent kept from the live band still works. The record's
GUID and moniker are taken too. Replies have live's fields and no more.

As live, but on Core:
- Nothing of ours bounds a call (cutover rules): no length cap on a title or a post, no cap on roles,
  `limit` and `wait` as large as asked; `limit` not given means every event from `after` on.
- Core has no roles among users: any user (or agent with a user's token) may close a huddle.
- A plugin cannot close its own stream on Core (the library has no such call), so huddle.close
  writes the last event live's stream close wrote (`status` {state: closed}) and marks the record:
  huddle.read says `closed` from the record and does not wait on a closed huddle, and huddle.post
  refuses it, as live. The stream itself stays open in the stream tool's list.
"""

import base64
import json
import re
import time
import uuid

from rook_hub.library import Error

TYPE = "huddle.huddle"                 # live's record type name
MENTION = re.compile(r"@([a-z][a-z0-9_-]*)")
ROLE = re.compile(r"[a-z][a-z0-9_-]*\Z")


def setup(plugin):
    plugin.record_type(TYPE)
    plugin.skill("huddles", "skills/huddles.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


# -------------------------------------------------------------------- shared with import05.py

def new_id():
    """A huddle id in live's shape: r_ and 16 hex digits."""
    return "r_" + uuid.uuid4().hex[:16]


def event(type, by, data, at=None):
    """One stream entry: 0.5's event without its seq (its position + 1)."""
    return json.dumps({"at": time.time() if at is None else at, "type": type, "by": by, "data": data}, ensure_ascii=False)


def wire(entry):
    """A raw stream entry as 0.5's event wire: {seq, at, type, by, data}."""
    got = json.loads(base64.b64decode(entry["data"]))
    return {"seq": entry["position"] + 1, "at": got.get("at"), "type": got.get("type"), "by": got.get("by"),
            "data": got.get("data")}


def actor(call):
    """Who is calling, as live's caller.actor names them: `job:<job>` for a job's run,
    `agent:<token>` for an agent at the door with a person's token, `person:<name>` for a person
    (their own site session, or acting directly)."""
    how = call.acting()
    if how["job"]:
        return f"job:{how['job']}"
    if how["token"] is not None and how["token"]["purpose"] != "session":
        return f"agent:{how['token']['moniker']}"
    return f"person:{call.person()['name']}"


def everyone(call):
    return call.search(TYPE, limit=-1)


def find(call, hid):
    """A huddle's record by its id (live's or a new one), GUID or moniker."""
    hid = str(hid or "")
    for record in everyone(call):
        if hid in (record["body"].get("id"), record["guid"], record["moniker"]):
            return record
    raise Error("unknown_huddle", f"No huddle {hid}.", "Find it with huddle.list or huddle.search and use its id.")


def view(record):
    """A huddle as live's record caps gave it."""
    b = record["body"]
    changed = record["updated_at"] != record["created_at"]           # an imported one keeps its live times
    return {"id": b.get("id"), "created": b.get("created05", record["created_at"]),
            "updated": record["updated_at"] if changed or "updated05" not in b else b["updated05"], "archived": None,
            "creator": b.get("creator"), "person": b.get("person"), "title": record["title"],
            "roles": b.get("roles") or [], "project": b.get("project"), "stream": b.get("stream_moniker"),
            "state": b.get("state")}


def _text(args, name, required=True):
    value = args.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise Error("bad_message", f"{name} is required, as text.", f"Give {name} as a string.")
    return value


def _count(args, name, default):
    value = args.get(name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise Error("bad_message", f"{name} {value!r} is not a number of 0 or more.", f"Give {name} as a number.")
    return value


# ------------------------------------------------------------------------------------- caps

def start(call, args):
    title = " ".join(_text(args, "title").split())
    roles = args.get("roles") or []
    if not isinstance(roles, list) or not all(isinstance(r, str) and ROLE.match(r) for r in roles):
        raise Error("bad_message", "roles is a list of agent names (lowercase letters, digits, - and _).",
                    "Give roles such as [\"qa\", \"writer\"], or leave it out.")
    roles = list(dict.fromkeys(roles))
    project = _text(args, "project", required=False) or None
    me = actor(call)
    stream = call.open_stream(title, "A huddle: a group thread where people and agents in roles work something "
                                     "out. Read it with huddle.read; add to it with huddle.post.")
    hid = new_id()
    call.create(TYPE, title, "A huddle.", body={
        "id": hid, "roles": roles, "project": project, "stream": stream["guid"], "stream_moniker": stream["moniker"],
        "state": "open", "creator": me, "person": call.person()["name"]})
    call.append(stream["guid"], event("status", "huddle", {
        "text": f"{me} opened the huddle" + (f" with {', '.join(roles)}" if roles else "") + "."}))
    return {"huddle": hid, "stream": stream["moniker"], "title": title, "roles": roles, "project": project}


async def post(call, args):
    record = find(call, args.get("huddle"))
    text = _text(args, "text")
    b = record["body"]
    if b.get("state") != "open":
        raise Error("huddle_closed", f"huddle {b.get('id')} is closed.", "Read it with huddle.read, or start a new one.")
    me = actor(call)
    named = MENTION.findall(text)
    roles = b.get("roles") or []
    to = list(roles) if "all" in named else [r for r in dict.fromkeys(named) if r in roles]
    to = [r for r in to if me != f"agent:{r}"]                     # not back to the poster
    seq = call.append(b["stream"], event("text", me, {"text": text, "mentions": to}),
                      by_caller=True) + 1
    out = {"huddle": b["id"], "seq": seq, "told": [], "not_told": {}}
    note = f"[huddle {b['id']}: {record['title']}] {me}: {text}\n(Answer with huddle.post huddle={b['id']}.)"
    for role in to:
        try:
            await call.call("hub", "agent.chat.send", {"agent": role, "text": note, "wait": False},
                            f"Huddle {b['id']} ({record['title']}): {me} named @{role}.")
            out["told"].append(role)
        except Error as e:
            out["not_told"][role] = e.message["message"]
            if e.message["code"] == "unknown_cap":
                out["not_told"][role] = ("No agent takes messages on this hub: no plugin serves agent.chat.send, "
                                         "so @" + role + " was not told. The post is in the huddle.")
    return out


async def read(call, args):
    record = find(call, args.get("huddle"))
    after = _count(args, "after", 0)
    limit = _count(args, "limit", None)
    wait = _count(args, "wait", 0)
    if isinstance(after, float) or (limit is not None and (isinstance(limit, float) or limit < 1)):
        raise Error("bad_message", "after is a whole number of 0 or more, limit one of 1 or more.",
                    "Pass back the next a read gave; leave limit out for every event.")
    b = record["body"]
    closed = b.get("state") != "open"
    got = await call.read(b["stream"], after, 0 if closed else wait, limit)
    return {"huddle": b["id"], "title": record["title"], "roles": b.get("roles") or [], "state": b.get("state"),
            "events": [wire(e) for e in got["entries"]], "next": got["next"], "closed": closed or not got["open"]}


def close(call, args):
    record = find(call, args.get("huddle"))
    b = record["body"]
    if b.get("state") != "closed":
        record = call.update(record["guid"], body=dict(b, state="closed"))
        call.append(b["stream"], event("status", actor(call), {"state": "closed"}))   # as live's stream close
    return {"huddle": b["id"], "state": record["body"]["state"]}


def get(call, args):
    return view(find(call, args.get("id")))


def _paged(found, args):
    offset = _count(args, "offset", 0)
    limit = _count(args, "limit", None)
    found = found[int(offset):]
    return found if limit is None else found[:int(limit)]


def list_(call, args):
    where = args.get("where") or {}
    if not isinstance(where, dict):
        raise Error("bad_message", "where is a map of field = value.", "Give where such as {\"state\": \"open\"}.")
    if args.get("archived"):
        return []                         # Core keeps no archived huddles (live had none)
    order = args.get("order") or "-updated"
    if not isinstance(order, str):
        raise Error("bad_message", "order is a field name, - first for descending.", "Give order such as -updated.")
    field = order.lstrip("-")
    found = [v for v in map(view, everyone(call)) if all(v.get(k) == w for k, w in where.items())]
    found.sort(key=lambda v: (v.get(field) is None, v.get(field) if isinstance(v.get(field), (int, float)) else
                              str(v.get(field) or "")), reverse=order.startswith("-"))
    return _paged(found, args)


def search(call, args):
    words = _text(args, "query").casefold().split()
    found = [view(r) for r in everyone(call) if all(w in r["title"].casefold() for w in words)]
    found.sort(key=lambda v: v["updated"], reverse=True)
    return _paged(found, {"limit": args.get("limit")})


_ID = {"huddle": {"type": "string", "description": "The huddle's id (or GUID, or moniker)."}}
CAPS = {
    "huddle.start": (start, "Open a huddle with some roles (agent names) about a project.", {
        "type": "object", "required": ["title"], "additionalProperties": False, "properties": {
            "title": {"type": "string"},
            "roles": {"type": "array", "items": {"type": "string", "pattern": "^[a-z][a-z0-9_-]*$"}},
            "project": {"type": "string"}}}),
    "huddle.post": (post, "Say something in a huddle. @<role> (one of its roles) or @all sends it to those agents too.", {
        "type": "object", "required": ["huddle", "text"], "additionalProperties": False,
        "properties": {**_ID, "text": {"type": "string"}}}),
    "huddle.read": (read, "A huddle's thread after a cursor: {events, next, closed}; pass next back. wait holds an "
                          "empty read up to that many seconds.", {
        "type": "object", "required": ["huddle"], "additionalProperties": False, "properties": {
            **_ID, "after": {"type": "integer", "minimum": 0, "default": 0},
            "limit": {"type": "integer", "minimum": 1, "description": "At most this many events; left out: all."},
            "wait": {"type": "number", "minimum": 0, "default": 0}}}),
    "huddle.close": (close, "Close a huddle. Its thread stays readable.", {
        "type": "object", "required": ["huddle"], "additionalProperties": False, "properties": _ID}),
    "huddle.list": (list_, "List huddle records.", {
        "type": "object", "additionalProperties": False, "properties": {
            "where": {"type": "object", "description": "Field = value filters."},
            "archived": {"type": "boolean", "default": False, "description": "List archived records instead."},
            "limit": {"type": "integer", "minimum": 1, "description": "At most this many; left out: all."},
            "offset": {"type": "integer", "minimum": 0, "default": 0},
            "order": {"type": "string", "description": "Field to sort by; prefix - for descending (default -updated)."}}}),
    "huddle.get": (get, "Get one huddle record.", {
        "type": "object", "required": ["id"], "additionalProperties": False,
        "properties": {"id": {"type": "string", "description": "Record id."}}}),
    "huddle.search": (search, "Find huddle records by words.", {
        "type": "object", "required": ["query"], "additionalProperties": False, "properties": {
            "query": {"type": "string", "description": "Words to find (all must match)."},
            "limit": {"type": "integer", "minimum": 1, "description": "At most this many; left out: all."}}}),
}
