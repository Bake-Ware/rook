"""The core seam docs/cutover-signin-seam.md proposes, applied for one test at a time with pytest's
monkeypatch. Core does NOT have it: Bake decides (cutover/STEWARD-NOTES.md, 11 Dec ruling). Each piece
here is a piece the doc names, written as the doc's lines would behave:

1. library.Plugin.http(path): a plugin declares an HTTP path it answers.
2. library.Call.sign_in(name, password): a name and password checked as the site's login checks them.
3. plugins.Plugins: keeps each loaded plugin's paths; a path another plugin has is refused (PL1).
4. web.app: one middleware beside in_turn, so a plugin answers only a path for which routing found no
   core route at all (core's 404); its answers are never cached (web.cache_header), as the API's are.

Only the cache line differs in form: the doc changes the one test in web.cache_header; here a second
response hook, run after it, does the same."""

from aiohttp import web

from rook_hub import library, plugins, web as hub_web
from rook_hub.errors import HubError

PLUGIN_HTTP = web.RequestKey("plugin_http", bool)


def apply(monkeypatch):
    # 1. library.Plugin.http
    def http(self, path):
        def register(handler):
            self.__dict__.setdefault("paths", {})[path] = handler
            return handler
        return register
    monkeypatch.setattr(library.Plugin, "http", http, raising=False)

    # 2. library.Call.sign_in
    def sign_in(self, name, password):
        user = self._hub.auth.login(name, password)
        return {k: user[k] for k in ("guid", "moniker", "name")}
    monkeypatch.setattr(library.Call, "sign_in", sign_in, raising=False)

    # 3. plugins.Plugins: refuse a taken path, then serve the plugin's paths with its caps
    clashes, serve = plugins.Plugins._clashes, plugins.Plugins._serve

    def _clashes(self, declared):
        clashes(self, declared)
        for path in getattr(declared, "paths", {}):
            owner = getattr(self, "paths", {}).get(path, (None,))[0]
            if owner is not None and owner != declared.name:
                raise HubError("path_taken", f"Path {path} is already answered by plugin {owner}.",
                               "Plugins add, never replace: answer another path and install again.")

    def _serve(self, declared, module_name):
        serve(self, declared, module_name)
        kept = {p: e for p, e in getattr(self, "paths", {}).items() if e[0] != declared.name}
        kept.update({p: (declared.name, h) for p, h in getattr(declared, "paths", {}).items()})
        self.paths = kept
    monkeypatch.setattr(plugins.Plugins, "_clashes", _clashes)
    monkeypatch.setattr(plugins.Plugins, "_serve", _serve)

    # 4. web.app: one middleware beside in_turn; it answers only where routing found no core route at all
    original = hub_web.app

    def app(hub):
        application = original(hub)

        @web.middleware
        async def plugin_paths(request, handler):
            entry = getattr(hub.plugins, "paths", {}).get(request.path)
            if entry is None or not isinstance(request.match_info.http_exception, web.HTTPNotFound):
                return await handler(request)          # core's own answer, 405s included, untouched
            name, answer = entry
            system = hub.auth.system
            call = library.Call(hub, name, {"user": system, "token": None}, system, None)
            request[PLUGIN_HTTP] = True
            status, body, headers = await answer(call, {
                "method": request.method, "url": str(request.url),
                "headers": {k.lower(): v for k, v in request.headers.items()}, "body": await request.read()})
            if body is None or isinstance(body, bytes):
                return web.Response(status=status, body=body, headers=headers)
            return web.json_response(body, status=status, headers=headers)

        async def no_store(request, response):
            if request.get(PLUGIN_HTTP):
                response.headers["Cache-Control"] = "no-store"

        application.middlewares.append(plugin_paths)
        application.on_response_prepare.append(no_store)
        return application
    monkeypatch.setattr(hub_web, "app", app)
