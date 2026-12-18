"""inventory: counts of things on hand (Bake, 18 Dec 2026): the pantry, parts, filament, anything. The
kind of inventory is a tag, not a plugin or a type. Every change of count or fields is kept, with who,
when and why. Agents are the main users; people read the results.

Caps (worker "hub"): inventory.add, .adjust, .update, .get, .list, .search, .history, .archive.
An item is named by its id (its record's GUID), its moniker (G1), or its name when only one item has it.

Storage, as the knowledge plugin keeps its pages (records have no revisions, so the plugin keeps them),
in two record types it owns (K2):

- `inventory-item`: one record per thing. Its title is the item's name; its body is the item: name,
  quantity, unit, tags, location, low_at, note, expires (YYYY-MM-DD or null, Bake 18 Dec), in_use_by
  (who or what is using it, or null, Bake 18 Dec), revision, created, updated, archived, creator.
- `inventory-change`: one record per write: {item, revision, ts, actor, op, delta, quantity (after),
  reason, data (the fields after the write)}.

Each load reads them all once into an index in memory: items by GUID and moniker, the changes' GUIDs per
item, and an FTS5 table over name, tags, location, note, expires and in_use_by. Every write goes through
this module, which keeps the index in step. Handlers are plain functions, so a read-check-write (a revision check, a count
change) runs whole on the hub's loop with nothing in between.

Events: every write emits inventory-item.created, .updated or .archived, as the knowledge and tasks
plugins do; an adjust that takes an item from above its low_at to at or below it also emits
inventory.low, once, so a job can tell someone.

Nothing here bounds a call: list and search give every match unless the caller passes `limit`.
"""

import datetime
import re
import sqlite3
import time

from rook_hub.library import Error

ITEM, CHANGE = "inventory-item", "inventory-change"
FIELDS = ("name", "quantity", "unit", "tags", "location", "low_at", "note", "expires", "in_use_by")
KIT = ("revision", "created", "updated", "archived", "creator")
ORDERS = ("name", "quantity", "unit", "location", "low_at", "expires", "in_use_by", "created", "updated")
RECENT = 10          # changes inventory.get shows unless asked for all


# ------------------------------------------------------------------ the arguments each cap takes

def _s(doc=None, **more):
    return dict({"type": "string"}, **({"description": doc} if doc else {}), **more)


def _n(doc=None):
    return {"type": "number", **({"description": doc} if doc else {})}


def _obj(required, **properties):
    return {"type": "object", "required": list(required), "additionalProperties": False, "properties": properties}


DATE = r"^\d{4}-\d{2}-\d{2}$"
ID = _s("The item's id or moniker, or its name when only one item has it.")
TAGS = {"type": "array", "items": {"type": "string"},
        "description": "The kind of inventory and anything else to group by: pantry, parts, filament, resistor."}
REVISION = {"type": "integer", "description": "The item's current revision (refused if it changed since)."}
WHAT = dict(unit=_s("Free text: pcs, g, m, cans (default pcs)."), tags=TAGS,
            location=_s("Where it is: garage bin 4, pantry top shelf."),
            low_at=_n("Low at or below this count; null: never low."), note=_s(),
            expires=_s("The date it goes off, YYYY-MM-DD; null: it does not.", pattern=DATE),
            in_use_by=_s("Who or what is using it: a project, a person, a machine; null: nobody."))

SCHEMAS = {
    "add": _obj(["name"], name=_s(), quantity=_n("How many on hand (default 0)."), **WHAT),
    "adjust": _obj(["id", "reason"], id=ID,
                   delta=_n("Change the count by this much: + restocked, - used."),
                   set=_n("The count after a physical count."),
                   reason=_s("Why: what was used, bought or counted."),
                   revision=dict(REVISION, description="Refuse if the item changed since this revision (optional).")),
    "update": _obj(["id", "revision"], id=ID, revision=REVISION, name=_s(), **WHAT),
    "get": _obj(["id"], id=ID, all={"type": "boolean", "description": f"Every change, not the last {RECENT}."}),
    "list": _obj([], tag=_s("Only items with this tag."), location=_s("Only items whose location holds this text."),
                 in_use_by=_s("Only items whose in_use_by holds this text."),
                 expiring_before=_s("Only items that expire on or before this date (YYYY-MM-DD), soonest first.",
                                    pattern=DATE),
                 low={"type": "boolean", "description": "true: only items at or below low_at; false: only the others."},
                 archived={"type": "boolean", "description": "List archived items instead (default false)."},
                 limit={"type": "integer", "minimum": 1, "description": "At most this many; none: every one."},
                 offset={"type": "integer", "minimum": 0},
                 order=_s(f"Field to sort by ({', '.join(ORDERS)}); prefix - for descending (default name).")),
    "search": _obj(["query"], query=_s("Words to find in name, tags, location, note, expires and in_use_by (all must match)."),
                   limit={"type": "integer", "minimum": 1, "description": "At most this many; none: every match."}),
    "history": _obj(["id"], id=ID),
    "archive": _obj(["id", "revision"], id=ID, revision=REVISION,
                    restore={"type": "boolean", "description": "Bring an archived item back."}),
}

DOCS = {
    "add": "Start counting a thing on hand (search first: the same name in the same location is refused).",
    "adjust": "Change an item's count, with the reason: delta (+ restocked, - used) or set (after counting it).",
    "update": "Change an item's name, unit, tags, location, low_at, note, expires or in_use_by (not its count; "
              "null clears one); needs its revision.",
    "get": f"An item with its last {RECENT} changes (newest first) and how many there are; all=true for every one.",
    "list": "Items on hand, by tag, location, in_use_by, low (at or below low_at) or expiring_before; every one "
            "unless limit is given.",
    "search": "Find items by words in their name, tags, location, note, expires and in_use_by.",
    "history": "Every change of an item, oldest first: who, when, why, and the count after.",
    "archive": "Archive an item no longer kept (or restore=true to bring it back); nothing is deleted.",
}

_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def check(what, value, schema, top=None):
    """Refuse arguments the schema does not take, saying which (C3): a call is never half understood.
    As the knowledge plugin's check (plugins do not import each other)."""
    kind = schema.get("type")
    if kind and (not isinstance(value, _TYPES[kind]) or (kind in ("integer", "number") and isinstance(value, bool))):
        raise Error("bad_args", f"{what} must be a{'n' if kind[0] in 'aio' else ''} {kind}.", f"Give {what} as a {kind}.")
    if "enum" in schema and value not in schema["enum"]:
        raise Error("bad_args", f"{what} is {value!r}.", f"Give one of {', '.join(schema['enum'])}.")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        raise Error("bad_args", f"{what} {value!r} does not match {schema['pattern']}.", "Give one that does.")
    if schema.get("pattern") == DATE:
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            raise Error("bad_args", f"{what} {value!r} is not a date.", "Give a real date as YYYY-MM-DD.") from None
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
    """The query as plain words (every one must match), never FTS syntax."""
    words = [w for w in re.split(r"\s+", (text or "").strip()) if w]
    if not words:
        raise Error("bad_args", "search needs a query.", "Give query: the words to find.")
    return " ".join('"' + w.replace('"', '""') + '"' for w in words)


def _same(a, b):
    return (a or "").strip().casefold() == (b or "").strip().casefold()


class Stock:
    """The items by GUID (with their monikers), their changes' GUIDs in order, and the search index."""

    def __init__(self):
        self.loaded = False

    def load(self, call):
        self.items, self.monikers, self.changes = {}, {}, {}
        self.fts = sqlite3.connect(":memory:", check_same_thread=False)
        self.fts.execute("CREATE VIRTUAL TABLE f USING fts5(id UNINDEXED, archived UNINDEXED, name, tags, location, note, "
                         "expires, in_use_by)")
        for rec in call.search(ITEM, limit=-1):
            self._keep(dict({k: rec["body"].get(k) for k in KIT + FIELDS}, id=rec["guid"], moniker=rec["moniker"]))
        for rec in call.search(CHANGE, limit=-1):
            self.changes.setdefault(rec["body"].get("item"), []).append((rec["body"].get("revision") or 0, rec["guid"]))
        for changes in self.changes.values():
            changes.sort()
        self.loaded = True

    def ready(self, call):
        if not self.loaded:
            self.load(call)
        return self

    def _keep(self, item):
        self.items[item["id"]] = item
        self.monikers[item["moniker"]] = item["id"]
        self.fts.execute("DELETE FROM f WHERE id = ?", (item["id"],))
        self.fts.execute("INSERT INTO f (id, archived, name, tags, location, note, expires, in_use_by) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (item["id"], 1 if item["archived"] else 0, item["name"], " ".join(item["tags"] or ()),
                          item["location"] or "", item["note"] or "", item["expires"] or "", item["in_use_by"] or ""))

    def need(self, ref):
        """An item by id, moniker, or name when one item has it (a live one before an archived one)."""
        found = self.items.get(ref) or self.items.get(self.monikers.get(ref))
        if found:
            return dict(found)
        named = [i for i in self.items.values() if _same(i["name"], ref)]
        live = [i for i in named if not i["archived"]]
        named = live or named
        if len(named) == 1:
            return dict(named[0])
        if named:
            raise Error("ambiguous", f"{len(named)} items are named {ref}: " + "; ".join(
                        f"{i['id']} ({i['location'] or 'no location'})" for i in sorted(named, key=lambda i: i["id"])) + ".",
                        "Name one by its id.")
        raise Error("unknown_item", f"No inventory item {ref}.",
                    "Find it with inventory.search or inventory.list and use its id, or add it with inventory.add.")

    def twin(self, name, location, but=None):
        """A live item with the same name and location (case and outer spaces ignored), or None."""
        return next((i for i in self.items.values() if i["id"] != but and not i["archived"]
                     and _same(i["name"], name) and _same(i["location"], location)), None)

    def search(self, query, limit=None):
        rows = self.fts.execute("SELECT id FROM f WHERE f MATCH ? AND archived = 0 ORDER BY bm25(f) LIMIT ?",
                                (_fts_query(query), -1 if limit is None else limit)).fetchall()
        return [dict(self.items[r[0]]) for r in rows]

    def write(self, call, item, op, actor, delta=None, reason=None):
        """Keep `item` (its record, a change, the index) and tell the bus, as the knowledge plugin's write
        does. Returns the item and the change."""
        body = {k: item.get(k) for k in KIT + FIELDS}
        if item.get("id") is None:
            rec = call.create(ITEM, item["name"], body=body)
            item.update(id=rec["guid"], moniker=rec["moniker"])
        else:
            call.update(item["id"], title=item["name"], body=body)
        change = {"item": item["id"], "revision": item["revision"], "ts": item["updated"], "actor": actor, "op": op,
                  "delta": delta, "quantity": item["quantity"], "reason": reason,
                  "data": {f: item.get(f) for f in FIELDS}}
        rec = call.create(CHANGE, f"{item['name']} r{item['revision']}", body=change)
        self.changes.setdefault(item["id"], []).append((item["revision"], rec["guid"]))
        self._keep(dict(item))
        what = {"add": "created", "archive": "archived"}.get(op, "updated")
        call.emit(f"{ITEM}.{what}", {"id": item["id"], "revision": item["revision"], "by": actor, "record": dict(item)})
        return dict(item), change


# ------------------------------------------------------------------ who is calling

def actor(call):
    """Who made a change, as the knowledge plugin names them: the agent if one acts (agent:<its token>),
    else the person (person:<name>)."""
    token = (call.acting() or {}).get("token")
    if token and token.get("purpose") != "session":
        return f"agent:{token['moniker']}"
    try:
        return f"person:{call.person()['name']}"
    except Exception:          # noqa: BLE001 - the system owner, for one: no person behind it
        return None


# ------------------------------------------------------------------ the verbs

def _revision(item, revision):
    if int(revision) != item["revision"]:
        raise Error("changed", f"Item changed: {item['name']} ({item['id']}) is at revision {item['revision']}, "
                    f"not {revision}.", "inventory.get it and apply your change again.")


def _no_twin(stock, name, location, but=None):
    other = stock.twin(name, location, but)
    if other is not None:
        raise Error("duplicate", f"{other['name']} at {other['location'] or 'no location'} is already counted "
                    f"({other['id']}, {_count(other)}).",
                    f"Change its count with inventory.adjust id={other['id']}, or give a different location.")


def _count(item):
    return f"{item['quantity']} {item['unit']}"


def _tidy(n):
    """A count without float noise (0.1 + 0.2 is 0.3)."""
    return round(n, 9) if isinstance(n, float) else n


def _saved(stock, call, item, op, delta=None, reason=None):
    now, me = time.time(), actor(call)
    if op == "add":
        item.update(revision=1, created=now, updated=now, archived=None, creator=me)
    else:
        item.update(revision=item["revision"] + 1, updated=now)
    return stock.write(call, item, op, me, delta, reason)


def add(stock, call, args):
    name = args["name"].strip()
    if not name:
        raise Error("bad_args", "name is blank.", "Give the thing's name.")
    _no_twin(stock, name, args.get("location"))
    item = {"id": None, "name": name, "quantity": _tidy(args.get("quantity") or 0), "unit": args.get("unit") or "pcs",
            "tags": args.get("tags") or [], "location": args.get("location"), "low_at": args.get("low_at"),
            "note": args.get("note"), "expires": args.get("expires"), "in_use_by": args.get("in_use_by")}
    return _saved(stock, call, item, "add", delta=item["quantity"], reason="added")[0]


def adjust(stock, call, args):
    item = stock.need(args["id"])
    if args.get("revision") is not None:
        _revision(item, args["revision"])
    reason = args["reason"].strip()
    if not reason:
        raise Error("bad_args", "reason is blank.", "Say why the count changes: what was used, bought or counted.")
    if (args.get("delta") is None) == (args.get("set") is None):
        raise Error("bad_args", "inventory.adjust needs delta or set, not both or neither.",
                    "Give delta (+ restocked, - used) or set (the count after counting it).")
    before = item["quantity"]
    if args.get("set") is not None:
        after, op = _tidy(args["set"]), "set"
    else:
        after, op = _tidy(before + args["delta"]), "adjust"
        if after < 0 <= before:
            raise Error("below_zero", f"{item['name']} has {_count(item)}; {args['delta']} would take it to {after}.",
                        "Count what is there and give set, or a smaller delta.")
    item["quantity"] = after
    item, change = _saved(stock, call, item, op, delta=_tidy(after - before), reason=reason)
    low = item["low_at"]
    if low is not None and before > low >= after:
        call.emit("inventory.low", {"id": item["id"], "name": item["name"], "quantity": after, "unit": item["unit"],
                                    "low_at": low, "tags": item["tags"]})
    return {"item": item, "change": change}


def update(stock, call, args):
    item = stock.need(args["id"])
    _revision(item, args["revision"])
    changes = {k: args[k] for k in FIELDS if k != "quantity" and k in args}
    if "name" in changes:
        changes["name"] = (changes["name"] or "").strip()
        if not changes["name"]:
            raise Error("bad_args", "name is blank.", "Give the thing's name, or leave name out.")
    if changes.get("unit") is None and "unit" in changes:
        changes["unit"] = "pcs"
    if changes.get("tags") is None and "tags" in changes:
        changes["tags"] = []
    if not changes:
        raise Error("bad_args", "Nothing to change.", "Give name, unit, tags, location, low_at, note, expires or in_use_by.")
    item.update(changes)
    if not item["archived"]:
        _no_twin(stock, item["name"], item["location"], item["id"])
    return _saved(stock, call, item, "update")[0]


def get(stock, call, args):
    item = stock.need(args["id"])
    guids = stock.changes.get(item["id"], [])
    shown = guids if args.get("all") else guids[-RECENT:]
    return {**item, "changes_count": len(guids),
            "changes": [call.get(guid)["body"] for _, guid in reversed(shown)]}


def list_(stock, call, args):
    soon = args.get("expiring_before")
    order = args.get("order") or ("expires" if soon else "name")
    col = order.lstrip("-")
    if col not in ORDERS:
        raise Error("bad_args", f"Can't order by {col}.", f"Order by {', '.join(ORDERS)}.")
    tag, where, low, user = args.get("tag"), args.get("location"), args.get("low"), args.get("in_use_by")
    found = [i for i in stock.items.values() if bool(i["archived"]) == bool(args.get("archived"))
             and (tag is None or any(_same(t, tag) for t in i["tags"] or ()))
             and (where is None or where.strip().casefold() in (i["location"] or "").casefold())
             and (user is None or user.strip().casefold() in (i["in_use_by"] or "").casefold())
             and (soon is None or (i["expires"] is not None and i["expires"] <= soon))
             and (low is None or low == (i["low_at"] is not None and i["quantity"] <= i["low_at"]))]

    def key(i):
        v = i.get(col)
        return (v is not None, v.casefold() if isinstance(v, str) else (v if v is not None else 0))
    found.sort(key=lambda i: i["id"])
    found.sort(key=key, reverse=order.startswith("-"))
    offset, limit = args.get("offset") or 0, args.get("limit")
    return [dict(i) for i in found[offset:None if limit is None else offset + limit]]


def search(stock, call, args):
    return stock.search(args["query"], args.get("limit"))


def history(stock, call, args):
    item = stock.need(args["id"])
    return [call.get(guid)["body"] for _, guid in stock.changes.get(item["id"], ())]


def archive(stock, call, args):
    item = stock.need(args["id"])
    _revision(item, args["revision"])
    restore = bool(args.get("restore"))
    if restore:
        _no_twin(stock, item["name"], item["location"], item["id"])
    item["archived"] = None if restore else time.time()
    return _saved(stock, call, item, "restore" if restore else "archive")[0]


VERBS = {"add": add, "adjust": adjust, "update": update, "get": get, "list": list_, "search": search,
         "history": history, "archive": archive}


def setup(plugin):
    plugin.record_type(ITEM)
    plugin.record_type(CHANGE)
    plugin.skill("inventory", "skills/inventory.md")
    stock = Stock()

    def serve(verb, fn):
        @plugin.cap(f"inventory.{verb}", DOCS[verb], SCHEMAS[verb])
        def handler(call, args):
            check("args", args, SCHEMAS[verb], top=f"inventory.{verb}")
            return fn(stock.ready(call), call, args)

    for verb, fn in VERBS.items():
        serve(verb, fn)

    @plugin.on_load
    def index(call):
        stock.load(call)
