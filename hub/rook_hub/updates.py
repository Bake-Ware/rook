"""The worker version this hub wants, and the artefact of it (brief M2; U6).

`GET /worker/version`, with no token, answers {"version", "url", "sha256"}, or {} while the hub wants
nothing; every heartbeat_reply carries the version too. A worker that runs another gets the artefact
and becomes it (core/python/rook_switch.py). `setting.set worker` says which: "this", the worker this
hub ships with, packed into <data>/worker/<version>.tar.gz and kept there; a version kept there before;
{version, url, sha256}, one from elsewhere (an empty url: only machines that have it move); "" for none.
"""

import hashlib
import json
import pathlib
import re

from aiohttp import web

import rook_build

from .errors import HubError

TREE = pathlib.Path(__file__).resolve().parents[2]      # the source this hub runs from
NAME = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*")    # a version, a file's name here and a folder's on a worker


def wanted(hub):
    """What this hub wants, {"version", "url", "sha256"}, or {}."""
    with hub._lock:
        row = hub._db.execute("SELECT value FROM settings WHERE key = 'worker'").fetchone()
    return json.loads(row[0]) if row else {}


def want(hub, value, actor):
    """Set it, as `setting.set` takes it. Journaled (L1). Returns what is wanted now."""
    if value == "this":
        if not (TREE / "core" / "linux" / "start").exists():
            raise HubError("no_worker_source", f"There is no worker source in {TREE}, where this hub runs from.",
                           "Run the hub from a whole Rook source tree, or give {version, url, sha256}.")
        version = rook_build.version(TREE)
        path = _path(hub, version)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        rook_build.pack(TREE, path)
        path.chmod(0o600)
        value = _kept(hub, version)
    elif isinstance(value, str) and value:
        value = _kept(hub, value)
    elif isinstance(value, dict) and isinstance(value.get("version"), str) and NAME.fullmatch(value["version"]):
        value = {"version": value["version"], "url": value.get("url") or "", "sha256": value.get("sha256") or ""}
    elif value not in ("", None):
        raise HubError("bad_message", "value is \"this\", a version the hub kept, {version, url, sha256}, or \"\". A version "
                       "holds letters, digits, '.', '_', '+' and '-', and does not start with '.'.", "Give one of those.")
    with hub._lock, hub._db:
        by = hub.auth.actor(**actor)
        if value:
            hub._db.execute("INSERT INTO settings (key, value) VALUES ('worker', ?) "
                            "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (json.dumps(value),))
        else:
            hub._db.execute("DELETE FROM settings WHERE key = 'worker'")
        hub._journal("auth", by, None, {"worker_wanted": value or {}})
    return value or {}


def _path(hub, version):
    return hub.state_dir / "worker" / f"{version}.tar.gz"


def _kept(hub, version):
    path = _path(hub, version)
    if not NAME.fullmatch(version) or not path.exists():
        kept = sorted(p.name.removesuffix(".tar.gz") for p in (hub.state_dir / "worker").glob("*.tar.gz"))
        raise HubError("unknown_version", f"This hub keeps no worker version {version!r}; it keeps {', '.join(kept) or 'none'}.",
                       "Give one it keeps, \"this\", or {version, url, sha256}.")
    return {"version": version, "url": f"/worker/{version}.tar.gz", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def add_routes(app, hub):
    async def version(request):
        return web.json_response(wanted(hub))

    async def artefact(request):
        name = request.match_info["version"]
        path = _path(hub, name)
        if not NAME.fullmatch(name) or not path.exists():
            raise web.HTTPNotFound(text=f"This hub keeps no worker version {name}.")
        return web.FileResponse(path)

    app.router.add_get("/worker/version", version)
    app.router.add_get("/worker/{version}.tar.gz", artefact)
