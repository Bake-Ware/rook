"""file.send: files from one worker to another (Bake, 25 Dec 2026), the one way to do it.

A caller names the two ends and nothing about how the bytes travel, so that can change without any caller
noticing. Today they go through the hub, a chunk at a time, and the reply says so (`via: "hub"`).

For each file the sending worker first gives its size, its sha256 and the sha256 of every chunk (file.chunks).
The receiving worker checks each chunk as it lands and puts the file in place, whole, only when the whole
matches (file.write in pieces); until then what was at that path stays. A send that broke off is carried on
by calling again: files that are there already are left, and of an unfinished one only the chunks it lacks,
or has wrong, are sent. The hub holds two chunks at a time, never a file.

The hub keeps none of what is sent (Bake, 25 Dec 2026): plugin.json lists file.bytes under `unkept`, so the
journal's entry for each chunk says how long it was and not what it was, and no call's arguments are kept."""

import asyncio
import base64

from rook_hub.library import Error


def _sep(path):
    """The separator of the worker that `path` is on: Windows' when it has a drive or a backslash."""
    return "\\" if "\\" in path or path[1:2] == ":" else "/"


def _join(folder, relative, sender):
    """`relative`, as file.list on the worker with separator `sender` gave it, under `folder` on this one."""
    return _sep(folder).join([folder.rstrip("/\\" if _sep(folder) != "/" else "/"), *relative.split(sender)])


async def _send_file(call, worker, path, to_worker, to, overwrite, parents):
    """One file. Returns (bytes sent, the file's facts), 0 when it was there already."""
    facts = await call.call(worker, "file.chunks", {"path": path}, f"file.send: what {path} holds, chunk by chunk.")
    size, whole, step = facts["size"], facts["sha256"], facts["chunk"]
    there = await call.call(to_worker, "file.stat", {"path": to}, f"file.send: is {to} there already?")
    if there["exists"]:
        same = there["type"] == "file" and there["size"] == size and (await call.call(
            to_worker, "file.stat", {"path": to, "hash": True}, f"file.send: is {to} the same file?"))["sha256"] == whole
        if same:
            return 0, facts
        if there["type"] == "dir" or not overwrite:
            raise Error("exists", f"{to} is on {to_worker} already, and is not the same file.",
                        "Give another `to`" + ("." if there["type"] == "dir" else ", or overwrite true to replace it."))
    left = (await call.call(to_worker, "file.chunks", {"path": to, "unfinished": True},
                            f"file.send: what an earlier try left of {to}."))["chunks"]
    missing = [n for n, digest in enumerate(facts["chunks"]) if n >= len(left) or left[n] != digest]

    async def read(n):
        got = await call.call(worker, "file.bytes", {"path": path, "offset": n * step}, f"file.send: chunk {n + 1} of {path}.")
        return got["data"]

    async def write(n, data, last):
        args = {"path": to, "content": data, "encoding": "base64", "offset": n * step, "create_parents": parents}
        if data:
            args["piece_sha256"] = facts["chunks"][n]
        await call.call(to_worker, "file.write", dict(args, sha256=whole) if last else args,
                        f"file.send: chunk {n + 1} of {to}.")

    # One chunk is read while the one before is written. The last write ends the file, so it is the file's own last
    # chunk (an empty file has one, empty), sent again if it was there.
    end = max(len(facts["chunks"]) - 1, 0)
    order = [n for n in missing if n != end] + [end]
    reading = asyncio.ensure_future(read(order[0])) if size else None
    sent = 0
    try:
        for at, n in enumerate(order):
            data = await reading if reading else ""
            reading = asyncio.ensure_future(read(order[at + 1])) if at + 1 < len(order) else None
            await write(n, data, at + 1 == len(order))
            sent += len(data) * 3 // 4 - data.count("=", -2)
    finally:
        if reading:
            reading.cancel()
    return sent, facts


def setup(plugin):
    @plugin.cap("file.send",
                "Copy a file or a folder from one worker to another, checked by hash; call again to carry on after a break.",
                {"type": "object", "required": ["worker", "path", "to_worker", "to"], "additionalProperties": False,
                 "properties": {
                     "worker": {"type": "string", "description": "The worker that has it (moniker or GUID)."},
                     "path": {"type": "string", "description": "The file or folder there."},
                     "to_worker": {"type": "string", "description": "The worker it goes to."},
                     "to": {"type": "string", "description": "Its whole path there, with the name it will have. A folder's "
                                                             "files go into it, beside what is there."},
                     "overwrite": {"type": "boolean", "description": "Replace files that differ; refused unless given."},
                     "create_parents": {"type": "boolean", "description": "Make missing folders first; false unless given."}}})
    async def send(call, args):
        for name in ("worker", "path", "to_worker", "to"):
            if not isinstance(args.get(name), str) or not args[name]:
                raise Error("bad_message", f"file.send needs {name}.", "Give worker, path, to_worker and to.")
        unknown = sorted(set(args) - {"worker", "path", "to_worker", "to", "overwrite", "create_parents"})
        if unknown:
            raise Error("bad_message", f"file.send takes no argument {', '.join(unknown)}.", "Call again without it.")
        worker, path, to_worker, to = (args[n] for n in ("worker", "path", "to_worker", "to"))
        overwrite, parents = args.get("overwrite") is True, args.get("create_parents") is True
        start = await call.call(worker, "file.stat", {"path": path}, f"file.send: is {path} there?")
        if not start["exists"]:
            raise Error("not_found", f"{worker} has no {path}.", f"Look for it with file.list on {worker}.")
        if start["type"] != "dir":
            sent, facts = await _send_file(call, worker, path, to_worker, to, overwrite, parents)
            return {"to_worker": to_worker, "to": to, "size": facts["size"], "sha256": facts["sha256"], "sent": sent, "via": "hub"}
        await call.call(to_worker, "file.mkdir", {"path": to, "create_parents": parents}, "file.send: the folder it goes into.")
        entries = (await call.call(worker, "file.list", {"path": path, "recursive": True}, f"file.send: what {path} holds."))["entries"]
        files = size = sent = 0
        skipped = []
        for entry in entries:
            target = _join(to, entry["path"], _sep(path))
            if entry["type"] == "dir":
                await call.call(to_worker, "file.mkdir", {"path": target, "create_parents": True}, "file.send: a folder in it.")
            elif entry["type"] == "file":
                moved, facts = await _send_file(call, worker, _join(path, entry["path"], _sep(path)), to_worker, target,
                                                overwrite, True)
                files, size, sent = files + 1, size + facts["size"], sent + moved
            else:
                skipped.append(entry["path"])
        return {"to_worker": to_worker, "to": to, "files": files, "size": size, "sent": sent, "via": "hub",
                **({"skipped": skipped} if skipped else {})}
