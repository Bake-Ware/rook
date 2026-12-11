"""The hub's one HTTP server: the knock endpoint, the MCP door, webhooks and the site.

aiohttp, because the hub is asyncio already: a handler awaits a call on a
worker directly, and the same server can later serve the site and live
streams (WebSocket) from the same address.

Every request takes its turn before its handler runs (`Turns`), so that a burst of requests is
taken one at a time and the workers' links are read between any two (docs/stress.md, fault 1).
"""

import asyncio

from aiohttp import web

from rook_protocol import ProtocolError, decode, encode

from . import door, events, link, site, updates
from .errors import error
from .library import Call


class Turns:
    """Requests wait, in the order they came, for the hub's loop to take them one at a time.

    The hub runs on one asyncio loop. In each of its turns the loop runs every task that is ready,
    then reads its sockets. Requests that arrive together are ready together: 10,000 calls at once
    ran back to back in one turn of about 5 s, during which the hub read nothing from the workers'
    links. A worker's Telesthete Channel that hears no acknowledgement for ten retransmits (about
    5.5 s) gives up on the link, and every call in flight on it was answered worker_disconnected
    although no worker had it (docs/stress.md, fault 1; brief 49).

    `await take()` returns once every request that took a turn before this one has had its own,
    and never in the same turn of the loop as the one before it: between any two, the loop reads its
    sockets. A request with none before it goes at once. Nothing is refused, dropped or cut short,
    and there is no maximum: a burst waits as long as the work ahead of it takes."""

    def __init__(self):
        self._last = None       # done one turn of the loop after the latest request's turn came

    async def take(self):
        loop = asyncio.get_running_loop()
        before, after = self._last, loop.create_future()
        self._last = after
        try:
            if before is not None and not before.done():
                await asyncio.shield(before)      # a request that stops waiting leaves before untouched
        finally:
            if before is None or before.done():
                loop.call_soon(_done, after)
            else:   # it stopped waiting (cancelled): the next one's turn still comes after the one before
                before.add_done_callback(lambda _: loop.call_soon(_done, after))


# Paths whose answers are data, not the site's files: never kept by a browser or a proxy (brief 66).
# /band is the workers' carrier (a WebSocket), not a file of the site either.
API_PATHS = ("/api/", "/mcp", "/knock", "/link", "/webhook", "/band", "/worker/")
PLUGIN_HTTP = web.RequestKey("plugin_http", bool)   # answered by a plugin (Plugin.http): never cached
# The phone app's page and APK (brief AP6): the APK is stamped per request with the address it was asked
# at, and Cloudflare keeps .apk files by their extension, so neither is kept anywhere.
PHONE_APP = ("/app", "/app/rook.apk")


def _is_api(path):
    return any(path == p or path.startswith(p if p.endswith("/") else p + "/") for p in API_PATHS)


async def cache_header(request, response):
    """Every answer says how it may be cached (brief 66). The site's files (the index at `/` and at each
    page path, `/site/*`, a plugin's pages and files) are `no-cache`: a browser or proxy such as
    Cloudflare may keep a copy but asks the hub before each use, and the ETag answers 304 when nothing
    changed, so a deploy is seen on the next load and old modules never run against a new hub. API
    answers are `no-store`: a revealed value or a new token is never kept anywhere, and so are the phone
    app's page and APK (PHONE_APP).

    A site file asked for at its current version (`?v=`, house agent HA5) may be kept for good: those
    bytes never change at that address, and a changed file has a new one."""
    if _is_api(request.path) or request.path in PHONE_APP or request.get(PLUGIN_HTTP):
        response.headers["Cache-Control"] = "no-store"
    elif response.status in (200, 304) and request.query.get("v") and _current(request):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = "no-cache"


def _current(request):
    """Whether the address's version is the version of the file it is answered with (HA5)."""
    path = site.served_file(request)
    try:
        return path is not None and site.version(path) == request.query["v"]
    except OSError:
        return False


def _done(future):
    if not future.done():
        future.set_result(None)


def app(hub):
    turns = Turns()

    @web.middleware
    async def in_turn(request, handler):
        await turns.take()
        return await handler(request)

    async def knock(request):
        """`POST /knock`: a knock in, a knock_reply or error out (docs/protocol.md)."""
        try:
            message = decode(await request.read())
            if message["type"] != "knock":
                raise ProtocolError(f"expected a knock, got {message['type']}")
            reply = hub.knock(message)
        except ProtocolError as e:
            reply = error("bad_message", str(e), "Send a knock as docs/protocol.md defines it.")
        status = 200 if reply["type"] == "knock_reply" else 400 if reply["code"] == "bad_message" else 403
        return web.Response(body=encode(reply), status=status, content_type="application/json")

    @web.middleware
    async def plugin_paths(request, handler):
        """A path for which no core route exists, that a plugin answers (Plugin.http)."""
        entry = hub.plugins.paths.get(request.path)
        if entry is None or not isinstance(request.match_info.http_exception, web.HTTPNotFound):
            return await handler(request)          # core's own answer, 404 and 405 included, untouched
        name, answer = entry
        system = hub.auth.system
        request[PLUGIN_HTTP] = True
        status, body, headers = await answer(Call(hub, name, {"user": system, "token": None}, system, None), {
            "method": request.method, "url": str(request.url),
            "headers": {k.lower(): v for k, v in request.headers.items()}, "body": await request.read()})
        if body is None or isinstance(body, bytes):
            return web.Response(status=status, body=body, headers=headers)
        return web.json_response(body, status=status, headers=headers)

    application = web.Application(middlewares=[in_turn, plugin_paths])
    application.on_response_prepare.append(cache_header)
    application.router.add_post("/knock", knock)
    link.add_routes(application, hub)
    updates.add_routes(application, hub)
    door.add_routes(application, hub)
    events.add_routes(application, hub)
    site.add_routes(application, hub)
    return application


async def serve(hub, host, port):
    """Start serving. Returns (runner, (host, port)); `await runner.cleanup()` stops it."""
    runner = web.AppRunner(app(hub), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    return runner, runner.addresses[0][:2]
