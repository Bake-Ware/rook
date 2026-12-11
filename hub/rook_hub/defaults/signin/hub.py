"""Sign-in for claude.ai connectors (cutover gap 1, brief O1; Bake, 11 Dec: "it has to be a plugin
because HOW signin works should be configurable").

claude.ai's web and phone connectors reach an MCP server only through OAuth (authorization code with
PKCE); they cannot send a pasted `Authorization` header as Claude Code can. This plugin is that OAuth,
in front of the door at `/mcp`, ported from the live hub's door (`rook/core2/hub/doors/mcp_oauth.py` on
`live`). What it hands out is an ordinary agent token, owned by the person who signed in, minted with
the hub cap `token.create` as that person: the door takes it as it takes any agent token, the Auth page
lists it, and revoking it cuts the connector off. Without this plugin the door works as it does today.

It answers, on the hub's own address:

    GET  /.well-known/oauth-protected-resource[/mcp]   RFC 9728: the door, and who signs in for it
    GET  /.well-known/oauth-authorization-server       RFC 8414 (also at openid-configuration)
    POST /register                                     RFC 7591: any client, nothing kept
    GET  /authorize                                    the sign-in page
    POST /authorize                                    the person proves who they are -> a code
    POST /token                                        authorization_code | refresh_token

How a person proves who they are is `METHOD`: one small interface (`page`, `person`), with the live
hub's way, the hub's own user name and password, as the first implementation (`Password`). Another way
is another class with those two methods; another sign-in plugin can replace this one altogether.

The addresses in the metadata are the one the request came in on (Host, and X-Forwarded-Proto when a
proxy says), as the phone app's APK stamp works out the hub's address: a connector added at any name
that reaches this hub gets that name back, so moving a name to this hub is only a DNS change.

Codes live in memory and are good once. The access token is also the refresh token: a refresh checks it
is still a good agent token and hands it back.

It reaches the hub through the core seam Bake chose on 11 Dec (docs/cutover-signin-seam.md): `plugin.http`
(a plugin answers HTTP paths for which no core route exists) and `call.sign_in` (a name and password
checked as the site's login checks them). It ships as a default plugin (Bake, 11 Dec 10:59 CT: Claude app
access depends on it), so a fresh hub has it; another sign-in plugin of the same name replaces it.
"""

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import secrets
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from rook_hub.library import Error

DOOR = "/mcp"                     # the MCP door's path (rook_hub.door.PATH)
PRM = "/.well-known/oauth-protected-resource"
ASM = "/.well-known/oauth-authorization-server"
OIDC = "/.well-known/openid-configuration"
SCOPE = "rook"
ACCESS_SECS = 31536000            # advertised only, as live: the token lasts until it is revoked
PARAMS = ("response_type", "client_id", "redirect_uri", "code_challenge", "code_challenge_method", "state",
          "scope", "resource")
PAGE_HEADERS = {"Content-Type": "text/html; charset=utf-8", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; "
                                           "base-uri 'none'"}


# ------------------------------------------------------------ how a person proves who they are

class Password:
    """The live hub's way: the same user name and password as the hub's site (T4)."""

    def page(self, to, hidden, message):
        """The sign-in page, as bytes. `to`: the host the connector goes back to; `hidden`: the OAuth
        fields as hidden inputs, to post back with the form; `message`: why the last try failed, or ""."""
        e = html.escape
        note = f'<p class="bad">{e(message)}</p>' if message else ""
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Rook: connect</title>
<style>:root{{color-scheme:light dark}}body{{font:15px/1.45 system-ui,sans-serif;margin:0;display:flex;min-height:100vh}}
.box{{margin:auto;width:min(360px,100% - 32px);display:flex;flex-direction:column;gap:10px}}
input{{font:inherit;padding:8px;border:1px solid #8888;border-radius:6px}}
button{{font:inherit;padding:8px;border:0;border-radius:6px;background:#2563eb;color:#fff}}
.bad{{color:#d33}}</style></head><body>
<form method="post" action="/authorize" class="box"><b>Rook</b>
<div>Connect <b>{e(to) or "this app"}</b> to Rook as you.</div>{note}{hidden}
<label for="user">User name</label>
<input id="user" name="user" autocomplete="username" autocapitalize="none" spellcheck="false" required autofocus>
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button></form></body></html>""".encode("utf-8")

    async def person(self, call, fields):
        """The GUID of the person the posted form proves, else Error: its message is shown on the page.
        A wrong name or password is journaled as a failed login, as on the site."""
        return call.sign_in(fields.get("user", ""), fields.get("password", ""))["guid"]


METHOD = Password()


# ------------------------------------------------------------ the OAuth server

class SignIn:
    """The OAuth endpoints. `answer(call, request)` takes one request to one of its paths and gives
    (status, body, headers): body bytes (a page), a JSON value, or None."""

    def __init__(self, method):
        self.method = method
        self.codes = {}           # code -> what it was given for; each is good once

    async def answer(self, call, request):
        method, url = request["method"], urlsplit(request["url"])
        path, base = url.path, _origin(url, request["headers"])
        form = _fields(request["body"].decode("utf-8", "replace")) if method == "POST" else {}
        if path in (PRM, PRM + DOOR) and method == "GET":
            return 200, {"resource": base + DOOR, "authorization_servers": [base],
                         "bearer_methods_supported": ["header"], "scopes_supported": [SCOPE]}, {}
        if path in (ASM, OIDC) and method == "GET":
            return 200, {"issuer": base, "authorization_endpoint": base + "/authorize",
                         "token_endpoint": base + "/token", "registration_endpoint": base + "/register",
                         "response_types_supported": ["code"],
                         "grant_types_supported": ["authorization_code", "refresh_token"],
                         "code_challenge_methods_supported": ["S256"],
                         "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
                         "scopes_supported": [SCOPE]}, {}
        if path == "/register" and method == "POST":
            return _register(request["body"])
        if path == "/authorize" and method == "GET":
            return await self._authorize(call, _fields(url.query), None)
        if path == "/authorize" and method == "POST":
            return await self._authorize(call, form, form)
        if path == "/token" and method == "POST":
            return await self._token(call, form, request["headers"].get("authorization", ""))
        allowed = "POST" if path in ("/register", "/token") else "GET, POST" if path == "/authorize" else "GET"
        return 405, {"error": "invalid_request", "error_description": f"{path} answers {allowed} only."}, \
            {"Allow": allowed}

    async def _authorize(self, call, q, posted):
        redirect = q.get("redirect_uri", "")
        if not _redirect_ok(redirect):
            return _err("invalid_request", "redirect_uri must be https, or http on a loopback address")
        if q.get("response_type") != "code":
            return _err("unsupported_response_type", "response_type must be code")
        if not q.get("code_challenge") or q.get("code_challenge_method", "S256") != "S256":
            return _err("invalid_request", "PKCE with S256 is required")
        to = urlsplit(redirect).hostname or ""
        hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(q[k])}">' for k in PARAMS if k in q)
        if posted is None:
            return 200, self.method.page(to, hidden, ""), PAGE_HEADERS
        try:
            person = await self.method.person(call, posted)
        except Error as e:
            return 200, self.method.page(to, hidden, e.message["message"]), PAGE_HEADERS
        code = secrets.token_urlsafe(32)
        self.codes[code] = {"challenge": q["code_challenge"], "redirect_uri": redirect, "person": person,
                            "client_id": q.get("client_id", "")}
        out = {"code": code, **({"state": q["state"]} if "state" in q else {})}
        return 302, None, {"Location": redirect + ("&" if "?" in redirect else "?") + urlencode(out)}

    async def _token(self, call, form, auth):
        grant = form.get("grant_type")
        if grant == "authorization_code":
            given = self.codes.pop(form.get("code", ""), None)         # once, right or wrong
            if given is None:
                return _err("invalid_grant", "invalid or already used code")
            if form.get("redirect_uri", given["redirect_uri"]) != given["redirect_uri"]:
                return _err("invalid_grant", "redirect_uri mismatch")
            client_id = _client_id(form, auth)
            if given["client_id"] and client_id and client_id != given["client_id"]:
                return _err("invalid_grant", "client_id mismatch")
            calc = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
            if not hmac.compare_digest(calc.rstrip(b"="), given["challenge"].encode()):
                return _err("invalid_grant", "PKCE verification failed")
            try:
                minted = await call.as_caller(given["person"]).call(
                    "hub", "token.create", {"purpose": "agent"},
                    "A claude.ai connector signed in: its token, for the MCP door.")
            except Error as e:
                return _err("invalid_grant", e.message["message"])
            return _issued(minted["token"])
        if grant == "refresh_token":
            token = form.get("refresh_token", "")
            try:
                acting = call.as_caller(None, token=token).acting() if token else None
            except Error:
                acting = None
            if not acting or not acting["token"] or acting["token"]["purpose"] != "agent":
                return _err("invalid_grant", "not a good agent token of this hub")
            return _issued(token)
        return _err("unsupported_grant_type", f"unsupported grant_type {grant!r}")


def _issued(token):
    return 200, {"access_token": token, "token_type": "Bearer", "expires_in": ACCESS_SECS,
                 "refresh_token": token, "scope": SCOPE}, {"Pragma": "no-cache"}


def _register(body):
    """RFC 7591, just enough, as live: any client may register; nothing is kept (any client id works at
    /authorize). No secret: the sign-in is the trust."""
    try:
        meta = json.loads(body or b"{}")
    except ValueError:
        return _err("invalid_client_metadata", "not JSON")
    uris = meta.get("redirect_uris") if isinstance(meta, dict) else None
    if not (isinstance(uris, list) and uris and all(isinstance(u, str) and _redirect_ok(u) for u in uris)):
        return _err("invalid_redirect_uri", "redirect_uris must be https (or http on loopback)")
    return 201, {"client_id": "rook-" + secrets.token_hex(8), "redirect_uris": uris,
                 "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                 "response_types": ["code"],
                 **({"client_name": str(meta["client_name"])} if meta.get("client_name") else {})}, {}


def _origin(url, headers):
    """The address the request came in on: scheme from X-Forwarded-Proto when a proxy says, host from Host."""
    scheme = headers.get("x-forwarded-proto", "").split(",")[0].strip() or url.scheme
    return f"{scheme}://{url.netloc}"


def _fields(raw):
    """Form or query fields; the first of a repeated one."""
    out = {}
    for k, v in parse_qsl(raw, keep_blank_values=True):
        out.setdefault(k, v)
    return out


def _client_id(form, auth):
    """The client id, from HTTP Basic or the form (claude.ai uses either)."""
    if auth[:6].lower() == "basic ":
        try:
            return unquote(base64.b64decode(auth[6:].strip()).decode("utf-8").partition(":")[0])
        except ValueError:
            pass
    return form.get("client_id", "")


def _err(error, description, status=400):
    return status, {"error": error, "error_description": description}, {}


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _redirect_ok(uri):
    """https callbacks, and http ones on loopback for local clients (as live)."""
    if not uri or any(ord(c) <= 32 or ord(c) == 127 for c in uri) or "\\" in uri or "#" in uri:
        return False
    try:
        u = urlsplit(uri)
        u.port                                     # a bad port raises
    except ValueError:
        return False
    if not u.hostname or u.username is not None or u.password is not None:
        return False
    return u.scheme == "https" or (u.scheme == "http" and _loopback(u.hostname))


# ------------------------------------------------------------ the plugin

def setup(plugin):
    signin = SignIn(METHOD)
    for path in (PRM, PRM + DOOR, ASM, OIDC, "/register", "/authorize", "/token"):
        plugin.http(path)(signin.answer)
