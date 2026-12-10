"""Whiteboards (cutover brief P3): the live band's `whiteboard` plugin (origin/live
rook/plugins/whiteboard 0.5.0, castling-workbench) on Rook Core, with its caps and arguments.

One whiteboard per task and per project: the short, current picture of the work (the problem, the
plan and why, findings, the step now). Anyone on the task rewrites or erases it. It is volatile on
purpose: no revisions are kept, the last write wins (an append never loses a line), and the journal
keeps every write.

Caps, on worker `hub`, as live: whiteboard.read {task | project}, whiteboard.write {task | project,
text | append} and whiteboard.clear {task | project}; each answers {task or project, text, by,
updated}. A board is a `whiteboard.board` record made on its first write, its body {task or project,
text, by, id}; `by` names who wrote it last as live did (`agent:<token>`, `person:<name>`,
`job:<job>`).

Task and project ids are the workbench's (cutover brief P1), which keeps live's ids, so a board
imported from the live band stays on its task. As live checked its `ref` fields, a first write
checks that the task or project is there (task.get / project.get {id}, called as the writer); on a
hub with no workbench plugin there is nothing to check against and the board is made.

As live, but on Core: no 16,000-character cap on a board (cutover rules: nothing of ours bounds a
call), and no retries on a revision race: a handler's read and write of a board run with no wait
between them, so a write cannot be lost to another.
"""

import time
import uuid

from rook_hub.library import Error

TYPE = "whiteboard.board"              # live's record type name


def setup(plugin):
    plugin.record_type(TYPE)
    plugin.skill("whiteboard", "skills/whiteboard.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


def new_id():
    return "r_" + uuid.uuid4().hex[:16]


def actor(call):
    """Who is writing, as live's caller.actor named them (as the huddle plugin does)."""
    how = call.acting()
    if how["job"]:
        return f"job:{how['job']}"
    if how["token"] is not None and how["token"]["purpose"] != "session":
        return f"agent:{how['token']['moniker']}"
    return f"person:{call.person()['name']}"


def which(args):
    task, project = args.get("task"), args.get("project")
    if (task is None) == (project is None):
        raise Error("bad_message", "bad args: give task or project (one).",
                    "Give task=<task id> for a task's board, or project=<project id> for a project's.")
    key, ref = ("task", task) if task is not None else ("project", project)
    if not isinstance(ref, str) or not ref:
        raise Error("bad_message", f"{key} is an id, as text.", f"Give {key} as the {key}'s id.")
    return key, ref


def find(call, key, ref):
    for record in call.search(TYPE, limit=-1):
        if record["body"].get(key) == ref:
            return record
    return None


def view(key, ref, record):
    if record is None:
        return {key: ref, "text": "", "by": None, "updated": None}
    b = record["body"]
    return {key: ref, "text": b.get("text") or "", "by": b.get("by"), "updated": b.get("updated", record["updated_at"])}


def put(call, key, ref, new_text, me):
    """Set the board's text to new_text(old text), making the board if there is none."""
    record = find(call, key, ref)
    old = (record["body"].get("text") or "") if record else ""
    body = {key: ref, "text": new_text(old), "by": me, "updated": time.time()}
    if record is None:
        return view(key, ref, call.create(TYPE, f"Whiteboard of {key} {ref}", f"The whiteboard of {key} {ref}.",
                                          body={**body, "id": new_id()}))
    return view(key, ref, call.update(record["guid"], body={**record["body"], **body}))


async def there(call, key, ref):
    """Refuse a board for a task or project the workbench does not have (live's ref check)."""
    try:
        await call.call("hub", f"{key}.get", {"id": ref}, f"Is {key} {ref} there, before its whiteboard is made?")
    except Error as e:
        if e.message["code"] == "unknown_cap":       # no workbench on this hub: nothing to check against
            return
        raise Error("unknown_" + key, f"No {key} {ref}: {e.message['message']}",
                    f"Give the id of a {key} that is there ({key}.list or {key}.search finds it).") from None


def read(call, args):
    key, ref = which(args)
    return view(key, ref, find(call, key, ref))


async def write(call, args):
    key, ref = which(args)
    text, append = args.get("text"), args.get("append")
    if (text is None) == (append is None):
        raise Error("bad_message", "bad args: give text (the whole board) or append (one).",
                    "text rewrites the board; append adds a line or a few at its end.")
    if not isinstance(text if append is None else append, str):
        raise Error("bad_message", "text and append are markdown, as text.", "Give them as strings.")
    me = actor(call)
    if find(call, key, ref) is None:
        await there(call, key, ref)
    if text is not None:
        return put(call, key, ref, lambda old: text, me)
    return put(call, key, ref, lambda old: f"{old.rstrip()}\n{append}".lstrip("\n"), me)


def clear(call, args):
    key, ref = which(args)
    if find(call, key, ref) is None:
        return view(key, ref, None)
    return put(call, key, ref, lambda old: "", actor(call))


_WHICH = {"task": {"type": "string", "description": "Task id."},
          "project": {"type": "string", "description": "Project id."}}
CAPS = {
    "whiteboard.read": (read, "The whiteboard of a task or a project (give one). Empty text when nobody has written "
                              "it yet.", {"type": "object", "additionalProperties": False, "properties": _WHICH}),
    "whiteboard.write": (write, "Rewrite a whiteboard (text), or add to it (append: a line or a few). Keep it to "
                                "essentials: the problem, the plan and why, findings, the step now; not logs.", {
        "type": "object", "additionalProperties": False, "properties": {
            **_WHICH, "text": {"type": "string", "description": "The whole board."},
            "append": {"type": "string", "description": "Added at the end."}}}),
    "whiteboard.clear": (clear, "Erase a whiteboard (\"this isn't working, start over\").", {
        "type": "object", "additionalProperties": False, "properties": _WHICH}),
}
