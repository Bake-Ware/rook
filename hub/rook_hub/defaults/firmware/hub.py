"""The firmware feed (parity brief E1; PLAN U3, U5, U7): the hub holds builds for devices that run
Rook Core firmware, says which version each kind of device should run, and sends it to those that
run another, forward or back, over the link they are already on.

**What the hub holds.** Builds in this plugin's data folder, `builds/<kind>/<version>.bin`, and
the wanted version per kind in `feed.json`. A kind names a board and what it is for
(`remote-xiao-esp32s3`): a device reports its own in `firmware.status`, and a build carries its
kind and version inside it, as the text `rook-firmware-kind:<kind>` and
`rook-firmware-version:<version>`, each ended by a zero byte (the firmware's build puts them there,
firmware/README.md). `firmware.add` reads them and refuses a build whose inside disagrees with what
it is filed as, so the version a device reports after an update is always the one it was sent. A
build from elsewhere, without them (the 0.5 remote's, to go back), is filed under the kind and
version given; `marked` false says the hub took the version on trust.

**How a device gets there (U7: rollout is a job).** `firmware.want {kind, version}` sets what a
kind should run and makes sure of one job, owned by whoever set it: event `firmware.ask` calls hub
`firmware.offer`. A device emits `firmware.ask` when it links and when a person asks from its own
menu (0.5's remote.update.check). `firmware.offer` reads `firmware.status` from every online
worker that serves the firmware caps, and for each one whose kind has a wanted version it does not
run, sends that build: `firmware.begin {version, size, sha256, trial}`, then `firmware.write
{offset, data}` piece by piece, then `firmware.finish`. The device writes it into its spare slot
(U5), checks the SHA-256, boots it and keeps it only once it reaches a Rook Core hub within
`trial` seconds, the window the hub sets (U3); otherwise its bootloader goes back to the build
before. Nothing updates until someone says what a kind should run (U7: nothing updates on its own
by default).

A device that asked from its menu and has nothing to take is told so on its screen
(`remote.display`, as 0.5's remote-update did), when it serves that cap.

**Trust.** Only the hub can call a worker's caps, over the link the worker opened to the hub key
it was approved by (docs/link-design.md), and the device checks the whole build against the
SHA-256 that came with it. Builds are not signed apart from that: a hub signature (U9) would need
the hub's key from plugin code, which the library does not give (the pull request's Needs Bake).

One send per device at a time (call.later keyed by the worker), each in order. Nothing of ours
bounds a send: no timeout, no size cap, no retry count.
"""

import asyncio
import base64
import hashlib
import json
import os
import pathlib
import re
import shutil
import tempfile
import urllib.parse
import urllib.request

from rook_hub.library import Error

KIND = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*\Z")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]*\Z")
KIND_MARK, VERSION_MARK = b"rook-firmware-kind:", b"rook-firmware-version:"
CAPS = ("firmware.status", "firmware.begin", "firmware.write", "firmware.finish")
READ = 1 << 20


def setup(plugin):
    plugin.setting("trial", "Seconds a device's new build has to reach a Rook Core hub before the device goes back "
                            "to the build it ran before (U3).", default=300)
    for name, (handler, description, schema) in TABLE.items():
        plugin.cap(name, description, schema)(handler)


# ------------------------------------------------------------------------ what the hub holds

def _feed_path(call):
    return pathlib.Path(call.data) / "feed.json"


def _feed(call):
    try:
        feed = json.loads(_feed_path(call).read_text())
    except (OSError, ValueError):
        feed = {}
    feed.setdefault("wanted", {})
    feed.setdefault("last", {})
    return feed


def _save(call, feed):
    path = _feed_path(call)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(feed, indent=1, sort_keys=True))
    os.replace(tmp, path)


def _build(call, kind, version):
    return pathlib.Path(call.data) / "builds" / kind / f"{version}.bin"


def _kind(args):
    kind = str(args.get("kind") or "")
    if not KIND.match(kind):
        raise Error("bad_kind", f"{kind!r} is not a device kind.",
                    "A kind is lowercase letters and digits with hyphens between, as firmware.status reports it "
                    "(remote-xiao-esp32s3).")
    return kind


def _version(value):
    version = str(value or "")
    if not VERSION.match(version):
        raise Error("bad_version", f"{version!r} is not a firmware version.",
                    "Give the version as the build reports it (firmware.status), such as 1.0.0.")
    return version


def _marked(path, mark):
    """The text after `mark` up to the next zero byte in the file, or None."""
    with open(path, "rb") as f:
        tail = b""
        while chunk := f.read(READ):
            data = tail + chunk
            at = data.find(mark)
            if at >= 0:
                end = data.find(b"\0", at + len(mark))
                while end < 0:
                    more = f.read(READ)
                    if not more:
                        return None
                    data += more
                    end = data.find(b"\0", at + len(mark))
                try:
                    return data[at + len(mark):end].decode("ascii")
                except UnicodeDecodeError:
                    return None
            tail = data[-(len(mark) + 64):]
    return None


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(READ):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(url, to):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rook-hub-firmware"})) as r, \
            open(to, "wb") as out:
        shutil.copyfileobj(r, out, READ)


async def add(call, args):
    kind = _kind(args)
    given = args.get("version")
    sources = [name for name in ("path", "url", "data") if args.get(name)]
    if len(sources) != 1:
        raise Error("bad_message", "firmware.add takes the build from one of path, url or data.",
                    "Give path (a file on the hub's disk), url (http or https) or data (base64).")
    folder = pathlib.Path(call.data) / "builds" / kind
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
    os.close(fd)
    try:
        if sources == ["path"]:
            src = pathlib.Path(str(args["path"])).expanduser()
            if not src.is_file():
                raise Error("not_found", f"There is no file at {src} on the hub.", "Give the build's path on the hub's disk.")
            await asyncio.to_thread(shutil.copyfile, src, tmp)
        elif sources == ["url"]:
            url = str(args["url"])
            if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
                raise Error("bad_url", f"{url!r} is not an http or https address.", "Give the build's http or https URL.")
            try:
                await asyncio.to_thread(_fetch, url, tmp)
            except OSError as e:
                raise Error("download_failed", f"The build could not be fetched from {url}: {e}.",
                            "Check the address from the hub, or give the file with path or data.")
        else:
            try:
                pathlib.Path(tmp).write_bytes(base64.b64decode(str(args["data"]), validate=True))
            except ValueError:
                raise Error("bad_data", "data is not base64.", "Give the build as standard base64.")
        inner_kind = await asyncio.to_thread(_marked, tmp, KIND_MARK)
        inner_version = await asyncio.to_thread(_marked, tmp, VERSION_MARK)
        if inner_version is None and given in (None, ""):
            raise Error("not_a_build", "This file does not say which version of Rook firmware it is.",
                        "Give version as well: a build of firmware/ in this repository says it inside "
                        "(rook-firmware-version:, firmware/README.md); one from elsewhere, such as the 0.5 "
                        "remote's, is filed under the kind and version given.")
        if inner_kind is not None and inner_kind != kind:
            raise Error("wrong_kind", f"This build is for {inner_kind}, not {kind}.",
                        f"File it as kind {inner_kind}, or give the {kind} build.")
        version = _version(inner_version if given in (None, "") else given)
        if inner_version is not None and version != inner_version:
            raise Error("wrong_version", f"This build says it is version {inner_version}, not {version}.",
                        f"File it as {inner_version} (leave version out), or give the build of {version}.")
        sha = await asyncio.to_thread(_sha256, tmp)
        if args.get("sha256") and str(args["sha256"]).lower() != sha:
            raise Error("sha256_mismatch", f"The build's SHA-256 is {sha}, not the one given.",
                        "Check the file, or give the SHA-256 it has.")
        size = os.path.getsize(tmp)
        os.replace(tmp, _build(call, kind, version))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    feed = _feed(call)
    return {"kind": kind, "version": version, "size": size, "sha256": sha, "marked": inner_version is not None,
            "wanted": feed["wanted"].get(kind) == version}


def remove(call, args):
    kind, version = _kind(args), _version(args.get("version"))
    path = _build(call, kind, version)
    if not path.is_file():
        raise Error("not_found", f"The hub holds no build {version} of {kind}.", "firmware.list lists the builds.")
    feed = _feed(call)
    if feed["wanted"].get(kind) == version:
        raise Error("wanted", f"{kind} devices are to run {version}.",
                    f"Want another version first (firmware.want {{kind: {kind}, version: ...}}), or none (version \"\").")
    path.unlink()
    return {"kind": kind, "removed": version}


def _devices(call):
    return [w for w in call.workers() if w["online"] and set(CAPS) <= set(w["caps"])]


def listed(call, args):
    feed = _feed(call)
    builds = []
    root = pathlib.Path(call.data) / "builds"
    for path in sorted(root.glob("*/*.bin")) if root.is_dir() else []:
        kind, version = path.parent.name, path.stem
        builds.append({"kind": kind, "version": version, "size": path.stat().st_size, "sha256": _sha256(path),
                       "wanted": feed["wanted"].get(kind) == version})
    return {"builds": builds, "wanted": feed["wanted"], "devices": [w["moniker"] for w in _devices(call)],
            "last": feed["last"]}


# ------------------------------------------------------------------------ rollout (U7)

async def _job(call):
    """The job that answers a device's firmware.ask: made once, by whoever first wants a version."""
    jobs = (await call.call("hub", "job.list", {}, "The firmware feed looks for its job."))["jobs"]
    for job in jobs:
        if job["match"]["event"] == "firmware.ask" and job["call"]["worker"] == "hub" and job["call"]["cap"] == "firmware.offer":
            return job["moniker"]
    made = await call.call("hub", "job.create", {
        "title": "Firmware feed",
        "description": "A device asked for the firmware it should run: offer each one the build its kind is to run.",
        "match": {"event": "firmware.ask"},
        "call": {"worker": "hub", "cap": "firmware.offer", "args": {}}}, "The firmware feed answers devices that ask.")
    return made.get("moniker") or made.get("job")


async def want(call, args):
    kind = _kind(args)
    version = "" if args.get("version") in (None, "") else _version(args.get("version"))
    if version and not _build(call, kind, version).is_file():
        raise Error("not_found", f"The hub holds no build {version} of {kind}.",
                    "Add it first with firmware.add, or pick one firmware.list shows.")
    feed = _feed(call)
    if version:
        feed["wanted"][kind] = version
    else:
        feed["wanted"].pop(kind, None)
    _save(call, feed)
    job = await _job(call) if version else None
    offered = (await offer(call, {}))["offered"] if version else []
    return {"kind": kind, "wanted": version or None, "job": job, "offered": offered}


async def offer(call, args):
    only = args.get("worker")
    offered = []
    for w in _devices(call):
        if only and only not in (w["guid"], w["moniker"], w["name"]):
            continue
        if call.busy(w["guid"]):
            offered.append(w["moniker"])       # a send to it is already under way; it reads its status after
            continue
        call.later(w["guid"], lambda w=w: _send(call, w))
        offered.append(w["moniker"])
    return {"offered": offered}


def _note(call, worker, **outcome):
    feed = _feed(call)
    feed["last"][worker["moniker"]] = outcome
    _save(call, feed)
    return outcome


async def _tell(call, worker, text):
    if "remote.display" in worker["caps"]:
        try:
            await call.call(worker["guid"], "remote.display", {"text": text, "seconds": 5},
                            "The firmware feed answers the device's own request.")
        except Exception:
            pass


async def _send(call, worker):
    try:
        status = await call.call(worker["guid"], "firmware.status", {}, "The firmware feed reads what the device runs.")
        kind, runs = str(status.get("kind") or ""), str(status.get("version") or "")
        wanted = _feed(call)["wanted"].get(kind)
        if not wanted:
            if status.get("asked"):
                await _tell(call, worker, f"No build\nwanted\nfor\n{kind}")
            return _note(call, worker, kind=kind, runs=runs, state="none wanted")
        if wanted == runs:
            if status.get("asked"):
                await _tell(call, worker, f"Up to\ndate\n{runs}")
            return _note(call, worker, kind=kind, runs=runs, state="up to date")
        path = _build(call, kind, wanted)
        if not path.is_file():
            return _note(call, worker, kind=kind, runs=runs, wanted=wanted, state="failed",
                         error=f"the hub holds no build {wanted} of {kind}")
        size, sha = path.stat().st_size, await asyncio.to_thread(_sha256, path)
        trial = int(call.settings["trial"] or 300)
        began = await call.call(worker["guid"], "firmware.begin",
                                {"version": wanted, "size": size, "sha256": sha, "trial": trial},
                                f"The firmware feed sends {kind} {wanted} (it runs {runs}).")
        chunk = int(began.get("chunk") or 8192)
        offset = 0
        with open(path, "rb") as f:
            while piece := f.read(chunk):
                got = await call.call(worker["guid"], "firmware.write",
                                      {"offset": offset, "data": base64.b64encode(piece).decode()},
                                      f"The firmware feed sends {kind} {wanted}: bytes from {offset}.")
                offset += len(piece)
                if int(got.get("offset", offset)) != offset:
                    raise Error("send_failed", f"The device took {got.get('offset')} bytes, not {offset}.",
                                "Ask again: the next offer starts over.")
        await call.call(worker["guid"], "firmware.finish", {}, f"The firmware feed boots {kind} {wanted} on trial.")
        return _note(call, worker, kind=kind, runs=runs, wanted=wanted, state="sent", size=size, sha256=sha)
    except Exception as e:      # a later runs after its cap answered: what happened is kept for firmware.list
        return _note(call, worker, state="failed", error=str(getattr(e, "message", None) or e))


# ------------------------------------------------------------------------ the caps

TABLE = {
    "firmware.add": (add, "Give the hub a firmware build for devices of one kind, from a file on the hub's disk (path), "
                          "an http or https URL, or base64 data. A build of firmware/ says its kind and version inside "
                          "it, and what is given is checked against it; one from elsewhere needs version.", {
        "type": "object", "required": ["kind"],
        "properties": {"kind": {"type": "string"}, "version": {"type": "string"}, "path": {"type": "string"},
                       "url": {"type": "string"}, "data": {"type": "string"}, "sha256": {"type": "string"}}}),
    "firmware.want": (want, "Say which version devices of a kind are to run (forward or back); \"\" for none. Devices "
                            "that run another are sent it now and whenever they ask (a job on firmware.ask).", {
        "type": "object", "required": ["kind", "version"],
        "properties": {"kind": {"type": "string"}, "version": {"type": "string"}}}),
    "firmware.list": (listed, "The builds the hub holds, the version each kind is to run, the devices online that take "
                              "builds, and how the last offer to each went.", {"type": "object", "properties": {}}),
    "firmware.offer": (offer, "Send each online device (or the one named) the build its kind is to run, if it runs "
                              "another. The job on firmware.ask calls it.", {
        "type": "object", "properties": {"worker": {"type": "string"}}}),
    "firmware.remove": (remove, "Delete a build the hub holds, unless its kind is to run it.", {
        "type": "object", "required": ["kind", "version"],
        "properties": {"kind": {"type": "string"}, "version": {"type": "string"}}}),
}
