"""The site (P1): Vue 3 with no build step, served by the hub on its one HTTP server.

A person logs in with a name and a password (T4). A good login gives the browser
a session: a hub token (T1) of purpose `session`, owned by the user, kept in a
cookie the page's scripts cannot read, so the person never sees it (T3).
Logging out revokes it. Without a session every page shows the login, and
every data request is refused with what to do. While the hub has no user at
all, the login gives way to setup, which makes the first user.

Pages are installed into segments of the navigation (P2). Core's own Workers
page is installed by `install_page`, the same way a plugin's page will be (P1).
The data requests are only what the pages need, as the logged-in user.
Approving a worker goes through the `worker.approve` hub cap, revoking its key
through `worker.revoke` (R5), and a redact through `journal.redact`, so each is
a call in the journal (L1).

Every file the pages load carries a version in its address (brief HA5): a short hash
of its bytes, `/site/shell.js?v=3fa9c1d2e5b7`, which changes when the file does. A proxy in front
of the hub (Cloudflare keeps scripts and stylesheets for hours whatever the hub says) then never
hands out an old copy for a new one. The page shell names its own files at their versioned
addresses and carries an import map from each file's plain address to its versioned one, so a
module's `import ... from '/site/shell.js'` reaches the same versioned address the page loaded;
`/api/session` gives plugins' files at theirs. A file asked for at its current version may be kept
for good (web.cache_header); the same file without a version, or at another, is `no-cache` as before.
"""

import asyncio
import hashlib
import json
import pathlib
import re
import shutil
import tempfile

from aiohttp import web

from . import bands, caps, devices, history, jobs, journal, plugins, records
from .errors import HubError
from .journal import iso

FILES = pathlib.Path(__file__).parent / "site"
COOKIE = "rook_session"

# ------------------------------------------------- versioned addresses (brief HA5)

SERVED = web.RequestKey("served", pathlib.Path)   # the plugin file a request is answered with

_VERSIONS = {}  # a file's path -> ((inode, size, modified), its version): worked out once until it changes


def version(path):
    """A short hash of the file's bytes as served. Remembered until the file changes on disk (a plugin
    install, a new start), which its inode, size and modification time show."""
    stat = path.stat()
    seen = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    known = _VERSIONS.get(path)
    if known is None or known[0] != seen:
        known = _VERSIONS[path] = (seen, hashlib.sha256(path.read_bytes()).hexdigest()[:12])
    return known[1]


def site_versions():
    """{plain address: versioned address} for every file under /site/."""
    return {f"/site/{p.relative_to(FILES).as_posix()}": f"/site/{p.relative_to(FILES).as_posix()}?v={version(p)}"
            for p in sorted(FILES.rglob("*")) if p.is_file()}


def plugin_versions(hub):
    """{plain address: versioned address} for every file a plugin's site section names."""
    return {plain: versioned for plugin, folder, site in plugins.site_parts(hub)
            for part in plugins.SITE_FIELDS for entry in site.get(part, [])
            for plain, versioned in [(_plain_url(plugin, folder, entry["file"]), _file_url(plugin, folder, entry["file"]))]}


def served_file(request):
    """The file on disk a request for a site file is answered with, or None: /site/* here, and a
    plugin's file as its handler noted it. web.cache_header compares its version with the address's."""
    if SERVED in request:
        return request[SERVED]
    if request.path.startswith("/site/"):
        path = (FILES / request.path[len("/site/"):]).resolve()
        if path.is_relative_to(FILES.resolve()) and path.is_file():
            return path
    return None


def _signed_in(hub, request):
    """Whether the request carries a session that works, looked at without recording a use (T6)."""
    token = request.cookies.get(COOKIE)
    if not token:
        return False
    with hub._lock:
        try:
            return hub.auth._refusal(hub.auth._row(token), "session") is None
        except HubError:
            return False


def shell_page(hub, request):
    """The page shell (`/` and every page path): index.html with its files at their versioned addresses,
    and the import map. A plugin's files are in the map for a person signed in, as the files themselves
    are served only to a session (P1), and while the hub is open until claimed (HA3), when the site
    signs every visitor in. An ETag, so an unchanged shell is answered 304, as before."""
    imports = site_versions()
    if _signed_in(hub, request) or hub.auth.unclaimed_owner() is not None:
        imports.update(plugin_versions(hub))
    html = versioned_page(FILES / "index.html", imports)
    etag = f'"{hashlib.sha256(html).hexdigest()[:16]}"'
    if etag in request.headers.get("If-None-Match", ""):
        return web.Response(status=304, headers={"ETag": etag})
    return web.Response(body=html, content_type="text/html", charset="utf-8", headers={"ETag": etag})


def versioned_page(file, imports):
    """A page's HTML with its /site/ files at their versioned addresses, and the import map (HA5)."""
    html = re.sub(r'(src|href)="(/site/[^"?]+)"', lambda m: f'{m[1]}="{imports.get(m[2], m[2])}"',
                  file.read_text("utf-8"))
    table = json.dumps({"imports": imports}).replace("</", "<\\/")
    return html.replace("</head>", f'<script type="importmap">{table}</script>\n</head>', 1).encode("utf-8")


SCHEMA = """
CREATE TABLE IF NOT EXISTS pins (           -- saved views in a user's Pinned strip (P6)
    user     TEXT NOT NULL REFERENCES users(guid),
    position INTEGER NOT NULL,
    label    TEXT NOT NULL,
    href     TEXT NOT NULL,                 -- the page's path and its view: filter, tab or selection
    PRIMARY KEY (user, position)
);
"""

# The navigation: segments, each with the pages installed into it (P2).
SEGMENTS = {}


def install_page(segment, page, label, script):
    """Put a page in a segment. The segment appears once something is installed in it."""
    SEGMENTS.setdefault(segment, []).append({"id": page, "label": label, "path": f"/{page}", "script": script})


install_page("Hub", "workers", "Workers", "/site/pages/workers.js")
# the Jobs, Secrets and Auth pages (their data and actions are the last block of this file)
install_page("Hub", "auth", "Auth", "/site/pages/auth.js")
install_page("Hub", "secrets", "Secrets", "/site/pages/secrets.js")
install_page("Hub", "jobs", "Jobs", "/site/pages/jobs.js")
install_page("Hub", "data", "Data", "/site/pages/data.js")
# The Vue components shell.js registers by name, for every page to use. A plugin's component
# may not take one of these names (PL1); keep this in step with the app.component calls there.
COMPONENTS = ("side-bar", "login-view", "pin-view", "row-menu", "toast-line")


def _refused(error):
    """An error reply; 401 when the request has no good session."""
    unauthorised = error.message["code"] == "no_session" or error.message["code"].startswith("token_")
    return web.json_response(error.message, status=401 if unauthorised else 400)


async def _body(request):
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HubError("bad_message", "The request body must be a JSON object.", "Send JSON, as the site does.")
    return body


def _text(body, name):
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise HubError("bad_message", f"{name} is required.", f"Give {name}.")
    return value.strip()


def workers_view(hub):
    """Everything the Workers page shows (P4, P7, B2, B5, R4, W6), with the devices
    in the band they are on (D1, D4, D6), each worker's opt-outs (D8, P4) and the plugin
    worker parts it reports (PL3)."""
    members, owners, out = bands.membership(hub), {}, devices.opted_out(hub)
    with hub._lock:     # workers whose every key was revoked (R5): no key to link with
        keyless = {r[0] for r in hub._db.execute(
            "SELECT worker FROM keys GROUP BY worker HAVING count(*) = count(revoked_at)")}
    no_plugins = hub.plugins.opted_out()
    open_streams = {}
    for stream in hub.streams.list(open=True):
        open_streams.setdefault(stream["worker"], []).append(stream_view(hub, stream))

    def owner(guid):
        if guid not in owners:
            user = hub.auth.get_user(guid)
            owners[guid] = {"name": user["name"], "moniker": user["moniker"]}
        return owners[guid]

    def cap_list(announced):
        return [{"name": c["name"], "description": c["description"], "returns": c["returns"]} for c in announced]

    def worker(w):
        return {"guid": w["guid"], "moniker": w["moniker"], "name": w["name"], "online": w["online"],
                "owner": owner(w["owner"]), "last_heartbeat": iso(w["last_heartbeat"]),
                "facts": w["facts"] or {}, "health": w["health"] or {}, "caps": cap_list(w["caps"]),
                "streams": open_streams.get(w["moniker"], []), "serves_devices": w["guid"] not in out,
                "receives_plugins": w["guid"] not in no_plugins, "plugins": w["plugins"] or [],
                "key_revoked": w["guid"] in keyless}

    def device(d):
        return {"guid": d["guid"], "moniker": d["moniker"], "name": d["name"], "device": True,
                "driver": d["driver"], "owner": owner(d["owner"]), "route": d["route"], "interval": d["interval"],
                "reachable": d["reachable"], "status": d["status"], "polled_at": d["polled_at"],
                "caps": cap_list(d["caps"])}

    workers, all_devices = hub.list_workers(), devices.list_devices(hub)
    groups = [{"band": {"guid": b["guid"], "moniker": b["moniker"], "name": b["name"], "gateways": b["gateways"]},
               "workers": [worker(w) for w in workers if (members.get(w["guid"]) or {}).get("guid") == b["guid"]],
               "devices": [device(d) for d in all_devices if (d["band"] or {}).get("guid") == b["guid"]]}
              for b in bands.list_bands(hub)]
    groups.append({"band": None, "workers": [worker(w) for w in workers if members.get(w["guid"]) is None],
                   "devices": [device(d) for d in all_devices if d["band"] is None]})
    pending = [{"key": k["key"], "name": k["name"], "macs": k["macs"], "first_seen": iso(k["first_at"]),
                "caps": [{"name": c["name"], "description": c["description"]} for c in k["caps"]]}
               for k in hub.list_pending()]
    users = [{"name": u["name"], "moniker": u["moniker"], "revoked": u["revoked_at"] is not None}
             for u in hub.auth.list_users()]     # whom a worker's owner can be changed to (W6)
    return {"stats": {"online": sum(w["online"] for w in workers), "pending": len(pending),
                      "devices": len(all_devices)},
            "groups": groups, "pending": pending, "unrecognised": bands.unrecognised(hub), "users": users}


def stream_view(hub, stream):
    """A stream as a worker card shows it (S3, S5): title, description, who opened it and when,
    and, once closed, who closed it and when."""
    def person(moniker):
        if moniker in (None, "worker", "hub"):
            return moniker
        user = hub.auth.get_user(moniker)
        return {"name": user["name"], "moniker": user["moniker"]}
    return {"moniker": stream["moniker"], "title": stream["title"], "description": stream["description"],
            "worker": stream["worker"], "cap": stream["cap"], "open": stream["open"],
            "opened_by": person(stream["opened_by"]), "opened_at": stream["opened_at"],
            "closed_by": person(stream["closed_by"]), "closed_at": stream["closed_at"],
            "terminal": is_terminal(hub, stream)}


def is_terminal(hub, stream):
    """Whether a stream is a terminal, so the site tells its worker the terminal's size: by the
    protocol's convention (Bake 13 Nov), its cap, as its worker announces it, opens a stream and
    takes cols and rows. A long call's stream never is."""
    with hub._lock:
        worker = hub._db.execute("SELECT state FROM workers WHERE moniker = ?", (stream["worker"],)).fetchone()
        follows = hub._db.execute("SELECT 1 FROM call_streams WHERE stream = ?", (stream["guid"],)).fetchone()
    announced = json.loads(worker["state"] or "{}").get("caps", []) if worker else []
    for cap in announced:
        if cap["name"] == stream["cap"] and cap.get("returns") == "stream" and not follows:
            properties = (cap.get("schema") or {}).get("properties") or {}
            return "cols" in properties and "rows" in properties
    return False


# ----------------------------------------------------------- the Data page

KINDS = ("call", "auth", "band", "event", "job", "stream", "config")   # what the journal holds (L1)
JOURNAL_FILTERS = ("kind", "worker", "cap", "user", "text", "since", "until", "job", "run")


STREAM_READ_LIMIT = 1000     # entries per terminal read; the terminal reads on until it has them all


def _query_text(request, name):
    value = request.query.get(name, "").strip()
    if not value:
        raise HubError("bad_message", f"{name} is required.", f"Give {name}.")
    return value


def _limit(query, default=50):
    """The `limit` of a query string: how many to show. Any whole number from 1 up."""
    try:
        limit = int(query.get("limit", default))
    except ValueError:
        limit = 0
    if limit < 1:
        raise HubError("bad_message", "limit must be a whole number, 1 or more.", "Give how many to show, like 50.")
    return limit


def journal_choices(hub):
    """What the Journal tab's filters offer: the kinds, users, workers and devices, caps and jobs (L2)."""
    workers, all_devices = hub.list_workers(), devices.list_devices(hub)
    announced = {c["name"] for c in caps.descriptors(hub)}
    announced.update(c["name"] for w in [*workers, *all_devices] for c in w["caps"])
    return {"kinds": list(KINDS),
            "users": [{"name": u["name"], "moniker": u["moniker"]}      # the system owner acts too (its jobs)
                      for u in [*hub.auth.list_users(), hub.auth.get_user(hub.auth.system)]],
            "workers": [{"name": "hub", "moniker": "hub", "device": False}]
                       + [{"name": w["name"], "moniker": w["moniker"], "device": False} for w in workers]
                       + [{"name": d["name"], "moniker": d["moniker"], "device": True} for d in all_devices],
            "caps": sorted(announced),
            "jobs": [{"title": j["title"], "moniker": j["moniker"]} for j in jobs.list_jobs(hub, {}, None)["jobs"]]}


def _person(hub, guid, names):
    """{name, moniker} of a user GUID, or None."""
    if guid is None:
        return None
    if guid not in names:
        user = hub.auth.get_user(guid)
        names[guid] = {"name": user["name"], "moniker": user["moniker"]}
    return names[guid]


def record_view(hub, record, names):
    """A record as the Records tab shows it (K1): owner and creator by name, the token an agent used."""
    with hub._lock:
        token = hub._db.execute("SELECT moniker FROM monikers WHERE guid = ?",
                                (record["creator_token"],)).fetchone() if record["creator_token"] else None
    return {"guid": record["guid"], "moniker": record["moniker"], "type": record["type"], "title": record["title"],
            "description": record["description"], "owner": _person(hub, record["owner"], names),
            "creator": _person(hub, record["creator"], names), "creator_token": token[0] if token else None,
            "body": record["body"], "created_at": iso(record["created_at"]), "updated_at": iso(record["updated_at"])}


def record_types(hub):
    """Every record type, the plugin that owns it, and how many records it has (K2)."""
    with hub._lock:
        counts = dict(hub._db.execute("SELECT type, count(*) FROM records GROUP BY type").fetchall())
    return [dict(t, count=counts.get(t["type"], 0)) for t in records.list_types(hub)]


def add_routes(app, hub):
    def session(request):
        """(session token, user GUID) of the request, recording the use (T6); else HubError."""
        token = request.cookies.get(COOKIE)
        if not token:
            raise HubError("no_session", "You are not logged in.", "Log in with your name and password.")
        with hub._lock, hub._db:
            user, _ = hub.auth.use(token, "session")
        return token, user

    def logged_in(handler):
        async def answer(request):
            try:
                token, user = session(request)
                return web.json_response(await handler(request, token, user))   # no-store: web.cache_header
            except HubError as e:
                return _refused(e)
        return answer

    async def page(request):
        return shell_page(hub, request)

    def signed_in(user):
        """A reply that signs the user in: a new session, in the cookie (T3, T4)."""
        token = hub.auth.mint("session", user=user["guid"])
        reply = web.json_response({"user": {"name": user["name"], "moniker": user["moniker"]}})
        reply.set_cookie(COOKIE, token, httponly=True, samesite="Strict", path="/")
        return reply

    async def login(request):
        try:
            body = await _body(request)
            return signed_in(hub.auth.login(_text(body, "name"), body.get("password") or ""))
        except HubError as e:
            return web.json_response(e.message, status=401 if e.message["code"] != "bad_message" else 400)

    # Setup (Bake 13 Nov: "First user needs a setup wizard if no user is created."): while the
    # hub has no user, the site shows a setup page in place of the login page. It makes the
    # first user and signs them in; once any user exists, setup is over for good.
    async def setup_state(request):
        with hub._lock:
            needed = not hub.auth.has_users()
        key_file = str(hub.vault_key_file) if needed and hub.vault_key_file else None
        return web.json_response({"needed": needed, "vault_key_file": key_file})

    async def setup(request):
        try:
            body = await _body(request)
            password = body.get("password")
            if not isinstance(password, str) or not password:
                raise HubError("bad_message", "password is required.", "Give a password.")
            return signed_in(hub.auth.create_user(_text(body, "name"), password, first=True))
        except HubError as e:
            return web.json_response(e.message, status=403 if e.message["code"] == "setup_done" else 400)

    async def logout(request):
        reply = web.json_response({"logged_out": True})
        reply.del_cookie(COOKIE, path="/")
        try:
            token, _ = session(request)
            hub.auth.revoke_token(hub.auth.verify(token)["guid"], token=token)
        except HubError:
            pass   # no session to end
        return reply

    def session_view(user):
        person = hub.auth.get_user(user)
        return {"user": {"name": person["name"], "moniker": person["moniker"]}, "hub": {"name": hub.name()},
                "nav": navigation(hub), "components": plugin_components(hub), "shell": plugin_shell(hub),
                "password": hub.auth.has_password(user), "unclaimed": hub.auth.unclaimed_owner() is not None}

    async def me(request):
        """Who is signed in. While the hub is open until claimed (brief HA3; 0.5's `--no-password`), a
        visitor with no good session is signed in as its first owner, with a new session in the cookie."""
        try:
            _, user = session(request)
        except HubError as e:
            owner = hub.auth.unclaimed_owner()
            if owner is None:
                return _refused(e)
            token = hub.auth.mint("session", user=owner["guid"])
            reply = web.json_response(session_view(owner["guid"]))
            reply.set_cookie(COOKIE, token, httponly=True, samesite="Strict", path="/")
            return reply
        return web.json_response(session_view(user))

    @logged_in
    async def workers(request, token, user):
        return workers_view(hub)

    @logged_in
    async def approve(request, token, user):
        key = _text(await _body(request), "key")
        reply = await hub.call("hub", "worker.approve", {"key": key}, "Approved on the Workers page.", token=token)
        if reply["type"] == "error":
            raise HubError(reply["code"], reply["message"], reply["next"])
        return reply["result"]

    @logged_in
    async def reassign(request, token, user):
        """A worker's owner changed on its row (W6, P3), through the worker.reassign hub cap (L1)."""
        owner = _text(await _body(request), "owner")
        return await _hub_cap(hub, "worker.reassign", {"worker": request.match_info["worker"], "owner": owner},
                              "Owner changed on the Workers page.", token)

    @logged_in
    async def revoke(request, token, user):
        """A worker's key revoked on its row (R5, P3), through the worker.revoke hub cap (L1)."""
        return await _hub_cap(hub, "worker.revoke", {"worker": request.match_info["worker"]},
                              "Revoked on the Workers page.", token)

    @logged_in
    async def name_band(request, token, user):
        body = await _body(request)
        return bands.create(hub, _text(body, "name"), _text(body, "gateway_mac"), token=token)

    @logged_in
    async def add_gateway(request, token, user):
        body = await _body(request)
        return bands.add_gateway(hub, request.match_info["band"], _text(body, "gateway_mac"), token=token)

    @logged_in
    async def rename_band(request, token, user):
        return bands.rename(hub, request.match_info["band"], _text(await _body(request), "name"), token=token)

    @logged_in
    async def merge_band(request, token, user):
        """The band in the path joins band `into` and is gone (P4: merge on the group header)."""
        return bands.merge(hub, request.match_info["band"], _text(await _body(request), "into"), token=token)

    def pins_of(user):
        with hub._lock:
            rows = hub._db.execute("SELECT label, href FROM pins WHERE user = ? ORDER BY position", (user,)).fetchall()
        return {"pins": [pin_view(hub, r["label"], r["href"]) for r in rows]}

    @logged_in
    async def get_pins(request, token, user):
        return pins_of(user)

    @logged_in
    async def put_pins(request, token, user):
        """Replace the user's pins with this list, in this order (P6)."""
        pins = (await _body(request)).get("pins")
        if not isinstance(pins, list) or not all(
                isinstance(p, dict) and isinstance(p.get("label"), str) and p["label"]
                and isinstance(p.get("href"), str) and p["href"].startswith("/") and not p["href"].startswith("//")
                for p in pins):
            raise HubError("bad_message", "pins must be a list of {label, href}, each href a path on this hub.",
                           "Send the whole Pinned strip, in order.")
        with hub._lock, hub._db:
            hub._db.execute("DELETE FROM pins WHERE user = ?", (user,))
            hub._db.executemany("INSERT INTO pins (user, position, label, href) VALUES (?, ?, ?, ?)",
                                [(user, i, p["label"], p["href"]) for i, p in enumerate(pins)])
        return pins_of(user)

    # ------------------------------------------- heartbeat history for the Workers page's graphs (P4, P7, H5)

    @logged_in
    async def heartbeat_counts(request, token, user):
        """Every worker's heartbeats per step over the last `span` seconds: the heartbeats graph (P7)."""
        return await history.counts(hub, request.query.get("span", 60), request.query.get("step"))

    @logged_in
    async def heartbeat_series(request, token, user):
        """One worker's health per step over the last `span` seconds: its health charts (P4, H4)."""
        return await history.series(hub, request.match_info["worker"], request.query.get("span", 86400),
                                    request.query.get("step"))

    app.router.add_get("/api/heartbeats", heartbeat_counts)
    app.router.add_get("/api/heartbeats/{worker}", heartbeat_series)

    # ----------------------------------------------- streams as a terminal on the worker card (P8, S2-S5, L1)

    @logged_in
    async def worker_streams(request, token, user):
        """A worker's streams, newest first; `open=false` for the closed ones (S5)."""
        worker = hub.get_worker(_query_text(request, "worker"))["moniker"]
        wanted = {"true": True, "false": False}.get(request.query.get("open"))
        return {"streams": [stream_view(hub, s) for s in hub.streams.list(wanted) if s["worker"] == worker]}

    @logged_in
    async def one_stream(request, token, user):
        return {"stream": stream_view(hub, hub.streams.get(request.match_info["stream"]))}

    @logged_in
    async def read_stream(request, token, user):
        """The recording's bytes from `from` on, as recorded; waits up to `wait` seconds for more (S2)."""
        try:
            position, wait = int(request.query.get("from", 0)), float(request.query.get("wait", 0))
        except ValueError:
            raise HubError("bad_message", "from must be a whole number and wait a number of seconds.",
                           "Read from the position the last read gave as next.") from None
        return await hub.streams.read(request.match_info["stream"], position, wait, STREAM_READ_LIMIT, raw=True,
                                      token=token)

    @logged_in
    async def stream_input(request, token, user):
        """What the person typed, to the worker, recorded as theirs (S2)."""
        text = (await _body(request)).get("text")
        if not isinstance(text, str) or not text:
            raise HubError("bad_message", "text is required.", "Send what was typed as text.")
        return await hub.streams.write(request.match_info["stream"], text, token=token)

    @logged_in
    async def close_stream(request, token, user):
        """Close on purpose, with a reason, journaled under the user (S4, L1)."""
        why = _text(await _body(request), "why")
        return await hub.streams.close(request.match_info["stream"], why, token=token)

    app.router.add_get("/api/streams", worker_streams)
    app.router.add_get("/api/streams/{stream}", one_stream)
    app.router.add_get("/api/streams/{stream}/read", read_stream)
    app.router.add_post("/api/streams/{stream}/input", stream_input)
    app.router.add_post("/api/streams/{stream}/close", close_stream)

    @logged_in
    async def resize_stream(request, token, user):
        """The size the person's terminal shows the stream at, to its worker (Bake 13 Nov). Not recorded."""
        body = await _body(request)
        return await hub.streams.resize(request.match_info["stream"], body.get("cols"), body.get("rows"), token=token)

    app.router.add_post("/api/streams/{stream}/resize", resize_stream)

    # ------------------------------- the Data page, and device and plugin opt-outs (P4, L1, L2, L5, K1-K4, D8, PL3)

    @logged_in
    async def read_journal(request, token, user):
        filters = {name: request.query[name] for name in JOURNAL_FILTERS if request.query.get(name)}
        return {"entries": await asyncio.to_thread(journal.read, hub, **filters, limit=_limit(request.query))}

    @logged_in
    async def choices(request, token, user):
        return journal_choices(hub)

    @logged_in
    async def redact(request, token, user):
        """journal.redact as a call by the user; the value is never kept or echoed (L5)."""
        body = await _body(request)
        if not isinstance(body.get("value"), str) or not body["value"]:
            raise HubError("bad_message", "value is required.", "Give the exact text to take out of the journal.")
        reply = await hub.call("hub", "journal.redact", {"value": body["value"]}, "Redacted on the Data page.",
                               token=token)
        if reply["type"] == "error":
            raise HubError(reply["code"], reply["message"], reply["next"])
        return reply["result"]

    @logged_in
    async def list_records(request, token, user):
        names = {}
        found = records.search(hub, type=request.query.get("type") or None, text=request.query.get("text") or None,
                               limit=_limit(request.query))
        return {"records": [record_view(hub, r, names) for r in found]}

    @logged_in
    async def types(request, token, user):
        return {"types": record_types(hub)}

    @logged_in
    async def unlinked(request, token, user):
        names = {}
        return {"records": [record_view(hub, r, names) for r in records.unlinked_blobs(hub)]}

    @logged_in
    async def one_record(request, token, user):
        names, name = {}, request.match_info["record"]
        linked = records.links(hub, name)
        return {"record": record_view(hub, records.get(hub, name), names),
                "links": {way: [record_view(hub, r, names) for r in linked[way]] for way in ("to", "from")}}

    async def blob_bytes(request):
        """A blob's bytes, as a download: never shown as a page of this site."""
        try:
            session(request)
            name = request.match_info["record"]
            record, data = records.get(hub, name), records.read_blob(hub, name)
        except HubError as e:
            return _refused(e)
        filename = json.dumps(record["title"] or record["moniker"], ensure_ascii=True)
        return web.Response(body=data, headers={
            "Content-Type": record["body"]["mime"], "Content-Disposition": f"attachment; filename={filename}",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    @logged_in
    async def serves_devices(request, token, user):
        serves = (await _body(request)).get("serves")
        if not isinstance(serves, bool):
            raise HubError("bad_message", "serves must be true or false.", "Send {\"serves\": true} or false.")
        return {"serves_devices": devices.set_serves_devices(hub, request.match_info["worker"], serves, token=token)}

    @logged_in
    async def receives_plugins(request, token, user):
        receives = (await _body(request)).get("receives")
        if not isinstance(receives, bool):
            raise HubError("bad_message", "receives must be true or false.", "Send {\"receives\": true} or false.")
        return {"receives_plugins": hub.plugins.set_receives(request.match_info["worker"], receives, token=token)}

    app.router.add_get("/api/journal", read_journal)
    app.router.add_get("/api/journal/choices", choices)
    app.router.add_post("/api/redact", redact)
    app.router.add_get("/api/records", list_records)
    app.router.add_get("/api/record-types", types)
    app.router.add_get("/api/unlinked-blobs", unlinked)
    app.router.add_get("/api/records/{record}", one_record)
    app.router.add_get("/api/records/{record}/bytes", blob_bytes)
    app.router.add_post("/api/workers/{worker}/serves-devices", serves_devices)
    app.router.add_post("/api/workers/{worker}/plugins", receives_plugins)

    app.router.add_get("/", page)
    for pages in SEGMENTS.values():
        for p in pages:
            app.router.add_get(p["path"], page)
    app.router.add_static("/site/", FILES)
    app.router.add_post("/api/login", login)
    app.router.add_get("/api/setup", setup_state)
    app.router.add_post("/api/setup", setup)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/session", me)
    app.router.add_get("/api/workers", workers)
    app.router.add_post("/api/approve", approve)
    app.router.add_post("/api/workers/{worker}/revoke", revoke)
    app.router.add_post("/api/bands", name_band)
    app.router.add_post("/api/bands/{band}/gateways", add_gateway)
    app.router.add_post("/api/bands/{band}/name", rename_band)
    app.router.add_post("/api/bands/{band}/merge", merge_band)
    app.router.add_post("/api/workers/{worker}/owner", reassign)
    app.router.add_get("/api/pins", get_pins)
    app.router.add_put("/api/pins", put_pins)
    jobs_secrets_auth_routes(app, hub, logged_in)
    settings_routes(app, hub, logged_in)
    plugin_site_routes(app, hub, logged_in, session)
    phone_app_routes(app, hub)


# ------------------------------------------------- the Jobs, Secrets and Auth pages

RUNS_SHOWN = 50   # the newest chain runs the Jobs page shows; older ones stay in the journal


def _names(hub):
    """{moniker: name} for every worker, device and user, to show names beside monikers."""
    names = {w["moniker"]: w["name"] for w in hub.list_workers()}
    names.update({d["moniker"]: d["name"] for d in devices.list_devices(hub)})
    names.update({u["moniker"]: u["name"] for u in [*hub.auth.list_users(), hub.auth.get_user(hub.auth.system)]})
    return names


def chains(hub):
    """Every chain of jobs as a tree (J3): a root job, and under each job the jobs its completion
    starts. A job met again on its own path is a loop node and is not followed further (J4)."""
    with hub._lock:
        rows = jobs._all(hub)
        edges = jobs._edges(rows)
    by_guid = {row["guid"]: row for row in rows}
    started = {guid for following in edges.values() for guid in following}
    linked = started | {guid for guid, following in edges.items() if following}

    def node(guid, path):
        row = by_guid[guid]
        loop = guid in path
        return {"job": row["moniker"], "on": row["event"], "loop": loop,
                "children": [] if loop else [node(nxt, path | {guid}) for nxt in edges[guid]]}

    def jobs_in(tree):
        return {tree["job"]} | set().union(*(jobs_in(child) for child in tree["children"]))

    trees, placed = [], set()
    roots = [row["guid"] for row in rows if row["guid"] in linked and row["guid"] not in started]
    loops_only = [row["guid"] for row in rows if row["guid"] in linked]   # a chain that is all loop has no root
    for guid in roots + loops_only:
        if by_guid[guid]["moniker"] not in placed:
            tree = node(guid, frozenset())
            placed |= jobs_in(tree)
            trees.append(tree)
    return trees


def runs(hub, job=None):
    """Job runs from the journal, grouped by run ID (J5), newest run first; each step
    oldest first, with the call's reply (P8). With `job`, the chain runs it took part in."""
    entries = journal.read(hub, kind="job", job=job, limit=RUNS_SHOWN * 20)
    order = list(dict.fromkeys(e["run"] for e in entries))[:RUNS_SHOWN]
    with hub._lock:
        titles = {row["moniker"]: row["title"] for row in jobs._all(hub)}
    names = _names(hub)
    grouped = []
    for run in order:
        steps = entries if job is None else journal.read(hub, kind="job", run=run, limit=1000)
        steps = [e for e in steps if e["run"] == run][::-1]
        grouped.append({"run": run, "at": steps[0]["at"], "steps": [
            {"id": e["id"], "at": e["at"], "job": e.get("job"), "title": titles.get(e.get("job")),
             "worker": e["worker"], "name": names.get(e["worker"], e["worker"]), "cap": e["cap"], "why": e["why"],
             "ok": e["result"].get("type") != "error", "result": e["result"],
             "stream": e["result"].get("stream") if e["result"].get("type") == "stream_open" else None}  # P8
            for e in steps]})
    return grouped


def jobs_view(hub):
    """What the Jobs page lists (P4): every job, with owner and call target named, and the chains."""
    names = _names(hub)
    listed = jobs.list_jobs(hub, {}, None)["jobs"]
    for job in listed:
        job["owner"] = {"moniker": job["owner"], "name": names.get(job["owner"], job["owner"])}
        job["call"]["name"] = names.get(job["call"]["worker"], job["call"]["worker"])
    return {"jobs": listed, "chains": chains(hub)}


def job_targets(hub):
    """What a new job can call: the hub, every worker and every device, each with its caps' schemas."""
    def caps_of(caps_list):
        return [{"name": c["name"], "description": c.get("description", ""), "schema": c.get("schema") or {}}
                for c in caps_list]
    targets = [{"worker": "hub", "name": "hub", "kind": "hub", "caps": caps_of(caps.descriptors(hub))}]
    targets += [{"worker": w["moniker"], "name": w["name"], "kind": "worker", "caps": caps_of(w["caps"])}
                for w in hub.list_workers()]
    targets += [{"worker": d["moniker"], "name": d["name"], "kind": "device", "caps": caps_of(d["caps"])}
                for d in devices.list_devices(hub)]
    return {"targets": targets}


def secrets_view(hub, token):
    """What the Secrets page lists (X3): scope, name, moniker, who made it and when; never a value.
    Also the scopes a new secret can have."""
    names = _names(hub)
    listed = hub.vault.list({}, {"user": None, "token": token})["secrets"]
    for secret in listed:
        secret["created_by"] = secret["created_by"] and {"moniker": secret["created_by"],
                                                         "name": names.get(secret["created_by"])}
    return {"secrets": listed,
            "scopes": {"workers": [{"moniker": w["moniker"], "name": w["name"]} for w in hub.list_workers()]
                       + [{"moniker": d["moniker"], "name": d["name"]} for d in devices.list_devices(hub)],
                       "bands": [{"moniker": b["moniker"], "name": b["name"]} for b in bands.list_bands(hub)]}}


def auth_view(hub, token, user):
    """What the Auth page lists (T6): users, and tokens with purpose, scope, owner, times and use.
    Users are the people who can sign in; the system owner is not one (auth.py)."""
    users = hub.auth.list_users()
    names = {u["guid"]: u["name"] for u in [*users, hub.auth.get_user(hub.auth.system)]}
    tokens = hub.auth.list_tokens()
    monikers = {t["guid"]: t["moniker"] for t in tokens}
    session = hub.auth.verify(token)["guid"]
    return {
        "me": hub.auth.get_user(user)["moniker"],
        "users": [{"moniker": u["moniker"], "name": u["name"], "created_at": iso(u["created_at"]),
                   "revoked_at": iso(u["revoked_at"])} for u in users],
        "tokens": [{"moniker": t["moniker"], "purpose": t["purpose"], "scopes": t["scopes"],
                    "owner": {"moniker": t["owner_moniker"], "name": names[t["owner"]]},
                    "minted_by": monikers.get(t["minted_by"]), "minted_at": iso(t["minted_at"]),
                    "expires_at": iso(t["expires_at"]), "last_used": iso(t["last_used"]),
                    "spent_at": iso(t["spent_at"]), "revoked_at": iso(t["revoked_at"]),
                    "this_session": t["guid"] == session} for t in tokens][::-1]}   # newest first


async def _hub_cap(hub, cap, args, why, token):
    """Call one of the hub's caps as the logged-in user, journaled as a call (L1); its result, or HubError."""
    reply = await hub.call("hub", cap, args, why, token=token)
    if reply["type"] == "error":
        raise HubError(reply["code"], reply["message"], reply["next"])
    return reply["result"]


def jobs_secrets_auth_routes(app, hub, logged_in):
    """The data and actions of the Jobs, Secrets and Auth pages, as the logged-in user.
    Actions a hub cap already does go through it as a call, so they are journaled as calls (L1)."""
    async def hub_cap(cap, args, why, token):
        return await _hub_cap(hub, cap, args, why, token)

    # Jobs (P4, J1, J3, J4, J5, J7, P8)
    @logged_in
    async def get_jobs(request, token, user):
        return jobs_view(hub)

    @logged_in
    async def get_runs(request, token, user):
        return {"runs": await asyncio.to_thread(runs, hub, request.query.get("job") or None)}

    @logged_in
    async def get_targets(request, token, user):
        return job_targets(hub)

    @logged_in
    async def new_job(request, token, user):
        return await hub_cap("job.create", await _body(request), "Created on the Jobs page.", token)

    def job_action(cap, why):
        @logged_in
        async def act(request, token, user):
            return await hub_cap(cap, {"job": request.match_info["job"]}, why, token)
        return act

    # Secrets (X3)
    @logged_in
    async def get_secrets(request, token, user):
        return secrets_view(hub, token)

    @logged_in
    async def new_secret(request, token, user):
        body = await _body(request)
        args = {name: body.get(name) for name in ("scope", "name", "value")}
        return await hub_cap("secret.create", args, "Added on the Secrets page.", token)

    @logged_in
    async def reveal(request, token, user):
        return {"value": hub.vault.reveal(request.match_info["secret"], token=token)}

    # Auth (T3, T5, T6)
    @logged_in
    async def get_auth(request, token, user):
        return auth_view(hub, token, user)

    @logged_in
    async def new_token(request, token, user):
        # The person mints it directly (T5: "a user mints directly"), not through the session,
        # so the token hangs on the person and not on this browser's login. An agent token, or
        # with {"purpose": "webhook"} a webhook token (J2), the reply as token.create gives it.
        purpose = (await _body(request)).get("purpose", "agent") if request.can_read_body else "agent"
        return caps.token_create(hub, {"purpose": purpose}, {"user": user})

    @logged_in
    async def revoke_token(request, token, user):
        hub.auth.revoke_token(request.match_info["token"], token=token)
        return {"revoked": request.match_info["token"]}

    @logged_in
    async def revoke_user(request, token, user):
        hub.auth.revoke_user(request.match_info["user"], token=token)
        return {"revoked": request.match_info["user"]}

    @logged_in
    async def change_password(request, token, user):
        password = (await _body(request)).get("password")
        if not isinstance(password, str) or not password:
            raise HubError("bad_message", "password is required.", "Give the new password.")
        hub.auth.change_password(user, password, token=token)
        return {"changed": True}

    app.router.add_get("/api/jobs", get_jobs)
    app.router.add_get("/api/jobs/runs", get_runs)
    app.router.add_get("/api/jobs/targets", get_targets)
    app.router.add_post("/api/jobs", new_job)
    app.router.add_post("/api/jobs/{job}/pause", job_action("job.pause", "Paused on the Jobs page."))
    app.router.add_post("/api/jobs/{job}/unpause", job_action("job.unpause", "Un-paused on the Jobs page."))
    app.router.add_post("/api/jobs/{job}/delete", job_action("job.delete", "Deleted on the Jobs page."))
    app.router.add_get("/api/secrets", get_secrets)
    app.router.add_post("/api/secrets", new_secret)
    app.router.add_post("/api/secrets/{secret}/reveal", reveal)
    app.router.add_get("/api/auth", get_auth)
    app.router.add_post("/api/tokens", new_token)
    app.router.add_post("/api/tokens/{token}/revoke", revoke_token)
    app.router.add_post("/api/users/{user}/revoke", revoke_user)
    app.router.add_post("/api/password", change_password)


# ------------------------------------------------- the Settings page: its Hub and Plugins sections

# The Settings page is the last page of the Hub segment (P4). Its sections are installed the
# way pages are installed into segments (P2), so a plugin's settings section can be added
# the same way later (PL1). Core installs two: the hub's name, and Plugins.
install_page("Hub", "settings", "Settings", "/site/pages/settings.js")
SETTINGS = []


def install_settings_section(section, label, script):
    """Put a section on the Settings page. The page shows the sections installed, in order."""
    SETTINGS.append({"id": section, "label": label, "script": script})


install_settings_section("hub", "Hub", "/site/sections/hub.js")
install_settings_section("plugins", "Plugins", "/site/sections/plugins.js")
install_settings_section("phone", "Phone app", "/site/sections/phone.js")       # brief AP1


def settings_routes(app, hub, logged_in):
    """The Settings page's sections, its Hub section's name ("Hubs have names"; P4 Settings,
    hub name), and its Plugins section's data and install (P4, PL3, PL4)."""
    @logged_in
    async def get_settings(request, token, user):
        return {"sections": SETTINGS + plugin_sections(hub)}

    @logged_in
    async def get_hub(request, token, user):
        return {"name": hub.name()}

    @logged_in
    async def name_hub(request, token, user):
        return {"name": hub.set_name(_text(await _body(request), "name"), token=token)}

    @logged_in
    async def get_plugins(request, token, user):
        return {"plugins": [dict(p, **plugin_adds(hub, p["name"])) for p in hub.plugins.list()]}

    @logged_in
    async def check_plugin(request, token, user):
        """What installing from `path` would do, before the person confirms: the folder's plugin,
        and the installed one it would replace at once (PL3). Or the refusal, with what to fix."""
        path = _text(await _body(request), "path")
        if path.startswith(("http://", "https://")):        # a URL (PL4): fetched to look, then again to install
            work = pathlib.Path(tempfile.mkdtemp(prefix="rook-plugin-"))
            try:
                manifest = plugins.read_manifest(await asyncio.to_thread(plugins.fetch, path, work))
            finally:
                shutil.rmtree(work, ignore_errors=True)
        else:
            manifest = plugins.read_manifest(pathlib.Path(path).expanduser().resolve())
        try:
            installed = hub.plugins.get(manifest["name"])
        except HubError:
            installed = None
        return {"plugin": {"name": manifest["name"], "version": manifest["version"]}, "replaces": installed}

    @logged_in
    async def install_plugin(request, token, user):
        path = _text(await _body(request), "path")
        where = {"url": path} if path.startswith(("http://", "https://")) else {"path": path}
        reply = await _hub_cap(hub, "plugin.install", where, "Installed on the Settings page.", token)
        return {"installed": dict(reply["installed"], **plugin_adds(hub, reply["installed"]["name"]))}

    app.router.add_get("/api/settings", get_settings)
    app.router.add_get("/api/hub", get_hub)
    app.router.add_post("/api/hub/name", name_hub)
    app.router.add_get("/api/plugins", get_plugins)
    app.router.add_post("/api/plugins/check", check_plugin)
    app.router.add_post("/api/plugins", install_plugin)


# ------------------------------------------------- what plugins add to the site (PL1, P1, P2, P6)
#
# A plugin's site section (plugins.py) adds pages, settings sections and Vue components. They
# are read from the installed plugins on every request, so installing or replacing a plugin
# shows on the next page load, with no restart (PL3). A page is at /plugins/<plugin>/<page>:
# a pin names the plugin and the page, so it survives a reinstall and never reaches another
# plugin's page (Bake 13 Nov). The files are served only to a session, and only those the
# manifest names. A plugin's page calls caps with shell.js's call(), through POST /api/call,
# as the logged-in user, journaled under them (Bake 13 Nov).

def _plain_url(plugin, folder, file):
    return f"/plugin-files/{plugin}/{plugins.site_file(folder, file)}"


def _file_url(plugin, folder, file):
    """A plugin's file at its versioned address (HA5); at its plain one if it is not on disk, as
    before (the load says the file failed)."""
    plain = _plain_url(plugin, folder, file)
    try:
        return f"{plain}?v={version(folder / plugins.site_file(folder, file))}"
    except OSError:
        return plain


def navigation(hub):
    """The segments and their pages: core's, then each plugin's in install order. A segment
    appears with the first page installed into it (P2)."""
    segments = {name: list(pages) for name, pages in SEGMENTS.items()}
    for plugin, folder, site in plugins.site_parts(hub):
        for page in site.get("pages", []):
            name = plugins.page_name(page["title"])
            segments.setdefault(page["segment"], []).append({
                "id": f"{plugin}/{name}", "label": page["title"], "path": f"/plugins/{plugin}/{name}",
                "script": _file_url(plugin, folder, page["file"]), "plugin": plugin})
    return [{"segment": name, "pages": pages} for name, pages in segments.items()]


def plugin_components(hub):
    return [{"name": c["name"], "script": _file_url(plugin, folder, c["file"]), "plugin": plugin}
            for plugin, folder, site in plugins.site_parts(hub) for c in site.get("components", [])]


def plugin_shell(hub):
    """Plugins' shell files (brief HA1; 0.5's manifest `shell:`): each plugin's in its
    manifest's order, plugins in install order. The shell loads them on every page once a person
    is signed in: a stylesheet as a <link>, a script as a classic <script>, each after the last."""
    return [{"plugin": plugin, "kind": plugins.SHELL_KINDS[pathlib.PurePosixPath(entry["file"]).suffix],
             "url": _file_url(plugin, folder, entry["file"])}
            for plugin, folder, site in plugins.site_parts(hub) for entry in site.get("shell", [])]


def plugin_sections(hub):
    """Plugins' sections on the Settings page, after core's (P4, PL1)."""
    return [{"id": f"{plugin}/{plugins.page_name(s['title'])}", "label": s["title"],
             "script": _file_url(plugin, folder, s["file"]), "plugin": plugin}
            for plugin, folder, site in plugins.site_parts(hub) for s in site.get("settings", [])]


def plugin_adds(hub, name):
    """What one plugin adds to the site, as the Settings page's Plugins list shows it."""
    for plugin, _, site in plugins.site_parts(hub):
        if plugin == name:
            return {"pages": [{"segment": p["segment"], "title": p["title"],
                               "path": f"/plugins/{plugin}/{plugins.page_name(p['title'])}"}
                              for p in site.get("pages", [])],
                    "settings_sections": [s["title"] for s in site.get("settings", [])],
                    "components": [c["name"] for c in site.get("components", [])]}
    return {"pages": [], "settings_sections": [], "components": []}


def pin_view(hub, label, href):
    """A pin (P6). A pin on a plugin's page that is gone, because the plugin no longer has that
    page, says so: `gone` with what is missing, and the strip shows it as gone."""
    pin = {"label": label, "href": href}
    parts = href.split("?")[0].split("/")
    if len(parts) == 4 and parts[1] == "plugins":
        plugin, name = parts[2], parts[3]
        installed = {p: site for p, _, site in plugins.site_parts(hub)}
        if plugin not in installed:
            pin["gone"] = f"No plugin called {plugin} is installed."
        elif name not in [plugins.page_name(p["title"]) for p in installed[plugin].get("pages", [])]:
            pin["gone"] = f"Plugin {plugin} has no page {name} now."
    return pin


def plugin_site_routes(app, hub, logged_in, session):
    async def plugin_file(request):
        """One file a plugin's manifest names, to a session only (P1)."""
        try:
            session(request)
            plugin, wanted = request.match_info["plugin"], request.match_info["file"]
            for name, folder, site in plugins.site_parts(hub):
                files = {plugins.site_file(folder, entry["file"])
                         for part in plugins.SITE_FIELDS for entry in site.get(part, [])}
                if name == plugin and wanted in files:
                    kind = "text/css" if wanted.endswith(".css") else "text/javascript"     # a shell file may be CSS
                    request[SERVED] = folder / wanted          # for its version (web.cache_header, HA5)
                    return web.FileResponse(folder / wanted, headers={
                        "Content-Type": f"{kind}; charset=utf-8"})   # no-cache: web.cache_header
            raise HubError("unknown_file", f"Plugin {plugin} has no site file {wanted}.",
                           "Load the plugin's pages through the site's navigation.")
        except HubError as e:
            return web.json_response(e.message, status=404) if e.message["code"] == "unknown_file" else _refused(e)

    @logged_in
    async def call(request, token, user):
        """One cap call as the logged-in user, journaled under them (L1): what a page's call() sends.
        A call still running after CALL_WAIT answers {type: "running", id, worker, stream} and goes on,
        as the door's call does (Bake 13 Nov): its reply ends up as that stream's last entry."""
        body = await _body(request)
        args = body.get("args", {})
        if not isinstance(args, dict):
            raise HubError("bad_message", "args must be an object.", "Send the cap's arguments as an object.")
        reply = await hub.call_or_follow(_text(body, "worker"), _text(body, "cap"), args, _text(body, "why"),
                                         token=token)
        if reply["type"] == "error":
            raise HubError(reply["code"], reply["message"], reply["next"])
        return reply

    async def page(request):
        return shell_page(hub, request)   # the shell finds the page, or says it is gone

    app.router.add_get("/plugins/{plugin}/{page}", page)
    app.router.add_get("/plugin-files/{plugin}/{file:.+}", plugin_file)
    app.router.add_post("/api/call", call)


# ------------------------------------------------- the phone app, public (brief AP1)
# `/app`: a page with a QR code and a button for `/app/rook.apk`, and how to allow the install.
# `/app/rook.apk`: the APK at <data>/app/rook.apk with this hub's public address stamped into it,
# so the app opens the hub that handed it out with nothing typed. Neither needs a login.
#
# The stamp is one ID-value pair added to the APK Signing Block, the block that sits just before
# the zip's central directory. The v2 and v3 signatures cover the zip's entries, its central
# directory and its end record, never that block, so adding to it keeps every signature good;
# only the end record's pointer to the central directory moves, and the verifier puts the
# block's own offset there before it checks. The app reads the pair back (HubStamp.kt).

APK_SIG_MAGIC = b"APK Sig Block 42"
HUB_ADDRESS_ID = 0x6b6f6f72       # the pair the address goes in: "rook" as a little-endian uint32
VERITY_PADDING_ID = 0x42726577    # apksigner's padding pair, which keeps the block a multiple of 4096 bytes
APP_TYPE = "application/vnd.android.package-archive"


def apk_file(hub):
    return hub.state_dir / "app" / "rook.apk"


def public_address(request):
    """This hub's address as the asker reached it: scheme from X-Forwarded-Proto when a proxy says,
    host (with any port) from Host."""
    scheme = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() or request.scheme
    return f"{scheme}://{request.host}"


def _signing_block(pairs):
    body = b"".join((4 + len(value)).to_bytes(8, "little") + key.to_bytes(4, "little") + value
                    for key, value in pairs)
    size = (len(body) + 24).to_bytes(8, "little")
    return size + body + size + APK_SIG_MAGIC


def stamp_apk(apk, address):
    """`apk` (bytes) with `address` in its signing block, in place of any address stamped before.
    An APK with no signing block (signed with v1 only, or not at all) comes back as it was."""
    end = apk.rfind(b"PK\x05\x06")
    if end < 0:
        return apk
    directory = int.from_bytes(apk[end + 16:end + 20], "little")
    if directory < 32 or apk[directory - 16:directory] != APK_SIG_MAGIC:
        return apk
    start = directory - 8 - int.from_bytes(apk[directory - 24:directory - 16], "little")
    pairs, at = [], start + 8
    while at < directory - 24:
        length = int.from_bytes(apk[at:at + 8], "little")
        pairs.append((int.from_bytes(apk[at + 8:at + 12], "little"), apk[at + 12:at + 8 + length]))
        at += 8 + length
    padded = any(key == VERITY_PADDING_ID for key, _ in pairs)
    pairs = [(key, value) for key, value in pairs if key not in (HUB_ADDRESS_ID, VERITY_PADDING_ID)]
    pairs.append((HUB_ADDRESS_ID, address.encode("utf-8")))
    block = _signing_block(pairs)
    if padded:
        block = _signing_block(pairs + [(VERITY_PADDING_ID, bytes(-(len(block) + 12) % 4096))])
    moved = (start + len(block)).to_bytes(4, "little")
    return apk[:start] + block + apk[directory:end + 16] + moved + apk[end + 20:]


def phone_app_routes(app, hub):
    def shown_where(request):
        """The APK's place on this server, for a person signed in (or any visitor while the hub is open
        until claimed, as the site signs them in): it names the server's folders, the OS user's among
        them, so someone not signed in is not told it (brief AP6)."""
        return _signed_in(hub, request) or hub.auth.unclaimed_owner() is not None

    async def page(request):
        """The page, or for `Accept: application/json` what it shows: whether the hub has the APK,
        and, for a person signed in, the file it would be."""
        if "application/json" in request.headers.get("Accept", ""):
            state = {"apk": apk_file(hub).is_file()}
            if shown_where(request):
                state["file"] = str(apk_file(hub))
            return web.json_response(state)
        return web.Response(body=versioned_page(FILES / "app.html", site_versions()), content_type="text/html",
                            charset="utf-8")

    async def apk(request):
        try:
            data = await asyncio.to_thread(apk_file(hub).read_bytes)
        except FileNotFoundError:
            where = (f"Put the APK at {apk_file(hub)}." if shown_where(request)
                     else "Whoever runs this hub can put the app on it; Settings > Phone app says where.")
            return web.json_response({"code": "no_app", "message": "This hub has no app file yet.", "next": where},
                                     status=404)
        stamped = await asyncio.to_thread(stamp_apk, data, public_address(request))
        return web.Response(body=stamped, content_type=APP_TYPE,
                            headers={"Content-Disposition": 'attachment; filename="rook.apk"'})

    app.router.add_get("/app", page)
    app.router.add_get("/app/rook.apk", apk)
