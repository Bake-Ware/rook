# Sign-in for claude.ai connectors: the core seam it needs

Brief O1, cutover gap 1 (docs/cutover-gaps.md). Bake, 11 Dec: "it has to be a plugin because HOW signin works should be configurable", and if the plugin cannot do its job without a seam in core, write down the smallest seam and stop. This is that note.

**Status (11 Dec 10:49 and 10:59 CT): Bake chose this seam ("1"), exactly as written below and nothing wider. It is applied in PR 503. The plugin ships as a default, `hub/rook_hub/defaults/signin/` (Bake, 10:59 CT: Claude app access depends on it), replaceable by another sign-in plugin. A broken one does not stop hub start, and the door and tokens then work as before. Plugin removal is wanted in Core after cutover, not in this round.** The sections below are the note as Bake read it; "today" in them means before the seam, and `plugins/signin/` is now `hub/rook_hub/defaults/signin/`.

## What a connector needs

A claude.ai custom connector (web and phone) reaches an MCP server only through OAuth 2.1, authorization code with PKCE. It cannot send a pasted `Authorization` header. Given the door's address (`https://<hub>/mcp`) it:

1. posts to `/mcp` with no token and gets 401;
2. reads `GET /.well-known/oauth-protected-resource/mcp` (or `/.well-known/oauth-protected-resource`) at the door's own origin (RFC 9728), which names the authorization server, and reads that server's `GET /.well-known/oauth-authorization-server` (RFC 8414);
3. registers with `POST /register` (RFC 7591);
4. sends the person's browser to `/authorize`, where they prove who they are, and gets a code back at its callback;
5. trades the code for a token at `POST /token`, and from then on sends `Authorization: Bearer <token>` to `/mcp`.

The paths in step 2 are fixed by those RFCs at the door's origin. The others are named in the metadata, but older clients (MCP spec 2025-03-26) fall back to `/authorize`, `/token` and `/register` at the root when metadata is missing, and the live hub serves them there.

## What the plugin does today

`plugins/signin/` is the whole sign-in, ported from the live hub's door (`rook/core2/hub/doors/mcp_oauth.py` on `live`):

- the endpoints above, as one function `SignIn.answer(call, request)`;
- how a person proves who they are behind one small interface (`page`, `person`), with the live hub's way as the first implementation: the hub's own user name and password (`Password`);
- what it hands out is an ordinary agent token, minted with the hub cap `token.create` as the person who signed in (`call.as_caller(person)`, the plugin library), so the door, the Auth page, revoking and the journal treat it as any agent token;
- a refresh checks the token is still a good agent token (`call.as_caller(token=...)`) and hands it back.

Minting and checking tokens already go through the plugin library, with no change. Two things do not.

## Why a plugin cannot do it on today's core

**1. No plugin can answer an HTTP path.** Core's HTTP routes are fixed in `hub/rook_hub/web.py` (`app`) and the modules it calls. What a plugin can be reached through today:

| Way in | Why it cannot carry OAuth |
|---|---|
| `/plugins/<plugin>/<page>` | serves the site's shell page, not the plugin's bytes, and only to a signed-in session |
| `/plugin-files/<plugin>/<file>` | a session only, and only the JS and CSS files its manifest names |
| `POST /api/call` | a session only |
| `POST /webhook` | a webhook token only, and the answer is always `202 {"emitted": "webhook"}` |

None answers a client that is not signed in, at a path the RFCs fix, with an answer the plugin chooses. The site's session cookie is `SameSite=Strict`, so it is not even sent on the redirect from claude.ai to `/authorize`. PLAN.md PL2 says it outright: "No plugin hooks into routing, auth or the journal. If a higher layer ever needs one, it is a core change made on purpose."

**2. No plugin can check a password.** The library has no call that does. The site's login (`site.py`, `login`) calls `hub.auth.login`, which a plugin may not reach (the library is a plugin's only way in).

Installing `plugins/signin` on today's hub is refused with `plugin_load_failed` ("'Plugin' object has no attribute 'http'"), nothing of it is kept, and the door is unchanged. `tests/test_signin.py` shows both.

## The smallest seam

Three frozen core files, about 45 lines in all, no line of the door changed. Line numbers are on house-agent f353e731. `tests/signin_seam.py` applies exactly this, with monkeypatch, for the tests that need it. Only the cache line differs in form there: a second response hook instead of the one changed test in `cache_header`.

### `hub/rook_hub/library.py` (+17)

After line 68 (`self.loaders = []`, in `Plugin.__init__`):

```python
        self.paths = {}           # HTTP path -> async handler(call, request): what it answers (Plugin.http)
```

After line 123 (the end of `Plugin.driver`):

```python
    def http(self, path):
        """Answer HTTP requests to `path` on the hub's own address, any method, with nobody signed in (as
        /knock and /webhook are). Only a path for which no core route exists reaches it (PL1: adds, never
        replaces), and two plugins may not declare one path. Decorates `async handler(call, request)`:
        `call` is as the hub's system owner; `request` is {"method", "url", "headers" (lower-case names),
        "body" (bytes)}; it returns (status, body, headers), body bytes, a JSON value or None. Never cached."""
        def register(handler):
            self.paths[path] = handler
            return handler
        return register
```

After line 385 (the end of `Call.person`):

```python
    def sign_in(self, name, password):
        """The person with this name and password, {guid, moniker, name}, checked as the site's login
        checks them (T4) and journaled as a login; else HubError, as the site's login says it."""
        user = self._hub.auth.login(name, password)
        return {k: user[k] for k in ("guid", "moniker", "name")}
```

### `hub/rook_hub/plugins.py` (+9)

After line 167 (`self._later = set()`, in `Plugins.__init__`):

```python
        self.paths = {}      # HTTP path -> (plugin name, handler) (Plugin.http)
```

In `_clashes`, after the drivers loop (line 230):

```python
        for path in declared.paths:
            owner = self.paths.get(path, (None,))[0]
            if owner is not None and owner != declared.name:
                raise HubError("path_taken", f"Path {path} is already answered by plugin {owner}.",
                               "Plugins add, never replace: answer another path and install again.")
```

In `_serve`, after line 251 (`self.drivers = drivers`):

```python
        paths = {path: entry for path, entry in self.paths.items() if entry[0] != declared.name}
        paths.update({path: (declared.name, handler) for path, handler in declared.paths.items()})
        self.paths = paths
```

### `hub/rook_hub/web.py` (+19, 2 changed)

Imports: `from .library import Call`, and beside `API_PATHS`:

```python
PLUGIN_HTTP = web.RequestKey("plugin_http", bool)   # answered by a plugin (Plugin.http): never cached
```

Line 75, in `cache_header`, changed:

```python
    if _is_api(request.path) or request.path in PHONE_APP or request.get(PLUGIN_HTTP):
```

In `app(hub)`, after `in_turn`, a second middleware, and line 117 changed to `web.Application(middlewares=[in_turn, plugin_paths])`:

```python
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
```

Not core: a row in docs/plugins.md for `plugin.http` and `call.sign_in`.

### What the seam does not touch

- The door (`door.py`): not a line. Tokens through the door work exactly as today, with the plugin or without it. The door's 401 stays as it is, with no `WWW-Authenticate` header: the MCP SDK's own OAuth client found the sign-in from the 401 by reading the well-known paths (`test_a_stock_mcp_client_signs_in_by_itself`). Whether claude.ai does the same is not verified (see below). If it does not, the next smallest change is one header on the door's 401, and that would be a change to the door.
- Routing: every path and method core answers today answers the same with the seam. A plugin is reached only where routing found no core route at all, so it cannot shadow `/mcp`, the site or the API, and a `PUT /mcp` still gets 405. Checked with the seam applied: `PUT /mcp`, `POST /`, `PATCH /api/workers` answer 405 and `GET /nowhere` 404, before and after.
- Auth: the door's and the site's checks are unchanged. `sign_in` answers "who has this name and password", nothing more. It is the same check, with the same journal line, as the site's login.

### Why nothing smaller works

- **Only `/.well-known/` plus a fixed prefix per plugin:** the same middleware with a prefix test, so it is no smaller, and it loses the root `/authorize`, `/token` and `/register` that older clients fall back to.
- **Core hard-codes the OAuth paths and hands them to "the sign-in plugin":** about the same size, and core then knows about OAuth, which Bake ruled out.
- **No `sign_in`, with a different way to prove who you are:**
  - A pasted token breaks T3 (humans never type tokens).
  - Signing in through the hub site's session fails because the session cookie is `SameSite=Strict` and is not sent on claude.ai's redirect.
  - A loopback `POST /api/login` from the plugin to its own hub needs the hub's own address, which a plugin is not told. It also mints a session for every check and throws it away.
  - Reaching `call._hub.auth` is core's internals.

### The one way with no core change, for Bake to weigh

It works, but it costs more than the seam:

- The plugin runs its own small HTTP listener on a port of its own. The listener's cap is kept running as a persistent job (J1, PR 502, open), which is Bake's only allowed way to keep something running.
- The proxy in front of the hub sends `/.well-known/oauth-*`, `/authorize`, `/token` and `/register` to that port. On Bake's band that means ingress rules in the Cloudflare tunnel for rook05.
- Passwords are checked by the loopback `POST /api/login` above.

What it costs:

- J1 must land first.
- A second listening port runs in the hub's process.
- Every hub that wants connectors needs a proxy with path rules, so a hub reached without one cannot offer the sign-in at all.
- The plugin has to be told its hub's own address.
- A throwaway session is minted for every sign-in.

`SignIn.answer` is reused unchanged in either case; only its binding differs.

## Bake decides

1. **The seam above** (recommended: smallest, and no proxy rules), **or** the persistent-job listener behind proxy rules, **or** something else.
2. **Where the plugin is installed.** It stays outside `defaults/` until (1) is decided. After that, either it ships as a default on every hub, or it is installed by hand (`plugin.install` with its folder) on the hubs that serve claude.ai, rook05 at the flip. Core has no plugin removal today, so once installed it stays installed. It can only be replaced.
