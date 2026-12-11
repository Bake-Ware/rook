"""Sign-in for claude.ai connectors (brief O1): the plugin in plugins/signin, against real served hubs,
through the core seam docs/cutover-signin-seam.md writes (Bake chose it, 11 Dec): `Plugin.http`,
`Call.sign_in` and the hub's plugin_paths middleware.

It ships as a default plugin (Bake, 11 Dec 10:59 CT), so a fresh hub has it.
- Absent, failing to load (as a default, at hub start) or failing on a request, it leaves hub start,
  the door and token access exactly as they are.
- No plugin can answer a path core serves: core's routes always answer first.
- Installed, the full connector handshake, as claude.ai makes it, ends in an ordinary agent token the
  door takes, and a stock MCP client signs in by itself.
All names, passwords and addresses here are made up."""

import asyncio
import base64
import hashlib
import json
import pathlib
import re
import shutil
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

import rook_hub.plugins
from rook_hub import Hub, web as hub_web
from rook_hub.plugins import DEFAULTS
from rook_hub.errors import HubError
from test_door import mcp_client, refusal, tool

PLUGIN = DEFAULTS / "signin"
CALLBACK = "https://claude.example/api/mcp/auth_callback"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def served(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a made-up password")
    return hub, f"http://{host}:{port}", alice


def write_plugin(tmp_path, name, code):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps({"name": name, "version": "1", "hub": {"module": "hub.py"}}))
    (folder / "hub.py").write_text(code)
    return folder


def installed(hub):
    return [p["name"] for p in hub.plugins.list()]


def defaults_with(tmp_path, monkeypatch, signin_code=None):
    """The shipped default plugins in a folder of the test's own, with signin left out (None) or its hub
    module replaced by `signin_code`, as the hub's defaults for this test."""
    shipped = tmp_path / "defaults"
    shutil.copytree(DEFAULTS, shipped, ignore=shutil.ignore_patterns("__pycache__"))
    if signin_code is None:
        shutil.rmtree(shipped / "signin")
    else:
        (shipped / "signin" / "hub.py").write_text(signin_code)
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", shipped)


@pytest.fixture
def no_signin(tmp_path, monkeypatch):
    defaults_with(tmp_path, monkeypatch)


# ------------------------------------------------------------------ absent or failing

def test_the_door_without_the_plugin(tmp_path, no_signin):
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            agent = hub.auth.mint("agent", user=alice["guid"])
            async with httpx2.AsyncClient() as http:
                bare = await http.post(base + "/mcp", json=INIT)
                assert bare.status_code == 401 and bare.json()["error"]["data"]["code"] == "token_missing"
                for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server"):
                    assert (await http.get(base + path)).status_code == 404
                assert (await http.post(base + "/token", data={"grant_type": "refresh_token"})).status_code == 404
            async with mcp_client(base + "/mcp", agent) as session:
                failed, workers = await tool(session, "workers")
                assert not failed and workers == {"workers": [], "knocking": []}
            assert "signin" not in installed(hub)
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


FAILS_TO_LOAD = '''
def setup(plugin):
    @plugin.http("/.well-known/oauth-authorization-server")
    async def answer(call, request):
        return 200, {}, {}
    raise RuntimeError("this sign-in plugin cannot load")
'''


def test_a_signin_plugin_that_fails_to_load_is_refused_whole_and_the_door_is_unchanged(tmp_path, no_signin):
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            folder = write_plugin(tmp_path, "failing-signin", FAILS_TO_LOAD)
            with pytest.raises(HubError) as refused:
                hub.plugins.install(folder, {"user": alice["guid"], "token": None})
            assert refused.value.message["code"] == "plugin_load_failed"
            assert "failing-signin" not in installed(hub) and hub.plugins.paths == {}     # nothing of it kept
            agent = hub.auth.mint("agent", user=alice["guid"])
            async with httpx2.AsyncClient(base_url=base) as http:
                assert (await http.get("/.well-known/oauth-authorization-server")).status_code == 404
            async with mcp_client(base + "/mcp", agent) as session:
                assert not (await tool(session, "caps", worker="hub"))[0]
            with pytest.raises(BaseExceptionGroup) as no_token:
                async with mcp_client(base + "/mcp", None):
                    pass
            assert "needs a token" in refusal(no_token.value)
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


def test_core_answers_are_the_same_with_the_plugin_installed(tmp_path, no_signin):
    """Every path and method core answers, it answers the same: a plugin is reached only where routing
    found no core route at all (core's 404), never on a 405."""
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            asks = [("PUT", "/mcp"), ("POST", "/"), ("GET", "/nowhere"), ("PATCH", "/api/workers"),
                    ("POST", "/mcp"), ("GET", "/mcp"), ("POST", "/webhook"), ("GET", "/api/session")]
            async with httpx2.AsyncClient(base_url=base) as http:
                before = [(await http.request(m, p)).status_code for m, p in asks]
                hub.plugins.install(PLUGIN, {"user": alice["guid"], "token": None})
                after = [(await http.request(m, p)).status_code for m, p in asks]
            assert before == after and before[:4] == [405, 405, 404, 405]
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


# ------------------------------------------------------------------ installed

def test_the_connector_handshake_ends_in_an_ordinary_door_token(tmp_path):
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            assert hub.plugins.paths["/token"][0] == "signin"                       # a default (O1)
            async with httpx2.AsyncClient(base_url=base) as http:
                # 1. The connector tries the door with no token and is turned away.
                assert (await http.post("/mcp", json=INIT)).status_code == 401
                # 2. Discovery: the door's metadata names this hub as who signs in for it.
                prm = await http.get("/.well-known/oauth-protected-resource/mcp")
                assert prm.status_code == 200 and prm.headers["Cache-Control"] == "no-store"
                assert prm.json()["resource"] == base + "/mcp" and prm.json()["authorization_servers"] == [base]
                assert (await http.get("/.well-known/oauth-protected-resource")).json() == prm.json()
                asm = (await http.get("/.well-known/oauth-authorization-server")).json()
                assert asm["issuer"] == base and asm["code_challenge_methods_supported"] == ["S256"]
                assert (asm["authorization_endpoint"], asm["token_endpoint"], asm["registration_endpoint"]) == (
                    base + "/authorize", base + "/token", base + "/register")
                # 3. Registration: any client, nothing kept.
                reg = await http.post("/register", json={"redirect_uris": [CALLBACK], "client_name": "Claude"})
                assert reg.status_code == 201
                client_id = reg.json()["client_id"]
                assert (await http.post("/register", json={"redirect_uris": ["http://evil.example/cb"]})).json()[
                    "error"] == "invalid_redirect_uri"
                # 4. Authorize: the sign-in page, a wrong password, then the right one.
                verifier, challenge = pkce()
                q = {"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "state": "s-1",
                     "code_challenge": challenge, "code_challenge_method": "S256", "scope": "rook",
                     "resource": base + "/mcp"}
                page = await http.get("/authorize", params=q)
                assert page.status_code == 200 and page.headers["Content-Type"].startswith("text/html")
                assert "claude.example" in page.text and 'name="password"' in page.text
                assert f'name="state" value="s-1"' in page.text
                wrong = await http.post("/authorize", data={**q, "user": "Alice", "password": "not it"})
                assert wrong.status_code == 200 and "No user has that name and password." in wrong.text
                signed = await http.post("/authorize", data={**q, "user": "alice", "password": "a made-up password"})
                assert signed.status_code == 302
                back = urlsplit(signed.headers["Location"])
                assert f"{back.scheme}://{back.netloc}{back.path}" == CALLBACK
                code, state = parse_qs(back.query)["code"][0], parse_qs(back.query)["state"][0]
                assert state == "s-1"
                # 5. Token: the code and the PKCE verifier, with the client id in HTTP Basic.
                basic = "Basic " + base64.b64encode(f"{client_id}:".encode()).decode()
                got = await http.post("/token", headers={"Authorization": basic}, data={
                    "grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
                    "code_verifier": verifier})
                assert got.status_code == 200 and got.headers["Cache-Control"] == "no-store"
                issued = got.json()
                token = issued["access_token"]
                assert issued["token_type"] == "Bearer" and issued["refresh_token"] == token
                again = await http.post("/token", data={"grant_type": "authorization_code", "code": code,
                                                        "redirect_uri": CALLBACK, "code_verifier": verifier})
                assert again.json()["error"] == "invalid_grant"                     # a code is good once
            # 6. What it hands out is an ordinary agent token of Alice's: the door takes it.
            record = hub.auth.verify(token)
            assert record["purpose"] == "agent" and record["owner"] == alice["guid"]
            async with mcp_client(base + "/mcp", token) as session:
                failed, workers = await tool(session, "workers")
                assert not failed and "workers" in workers
                failed, journal = await tool(session, "journal", cap="token.create")
            minted = journal["entries"][0]
            assert not failed and "claude.ai connector signed in" in minted["why"]
            assert minted["user"] == alice["moniker"] and minted["token"] is None   # Alice herself, signing in
            # 7. A refresh hands the same token back while it is good; revoked, it is refused everywhere.
            async with httpx2.AsyncClient(base_url=base) as http:
                fresh = await http.post("/token", data={"grant_type": "refresh_token", "refresh_token": token})
                assert fresh.json()["access_token"] == token
                assert (await http.post("/token", data={"grant_type": "refresh_token",
                                                        "refresh_token": "not.a.token"})).json()["error"] == "invalid_grant"
                hub.auth.revoke_token(record["guid"], user=alice["guid"])
                assert (await http.post("/token", data={"grant_type": "refresh_token",
                                                        "refresh_token": token})).json()["error"] == "invalid_grant"
                assert (await http.post("/mcp", json=INIT, headers={"Authorization": f"Bearer {token}"})).status_code == 401
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


def test_the_handshake_refuses_what_live_refuses(tmp_path):
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            assert hub.plugins.paths["/token"][0] == "signin"                       # a default (O1)
            verifier, challenge = pkce()
            q = {"response_type": "code", "client_id": "c", "redirect_uri": CALLBACK, "code_challenge": challenge}
            async with httpx2.AsyncClient(base_url=base) as http:
                async def authorize(**changes):
                    return await http.post("/authorize", data={**q, **changes, "user": "Alice",
                                                               "password": "a made-up password"})
                assert (await authorize(redirect_uri="http://claude.example/cb")).json()["error"] == "invalid_request"
                assert (await authorize(response_type="token")).json()["error"] == "unsupported_response_type"
                assert (await authorize(code_challenge="")).json()["error"] == "invalid_request"
                assert (await authorize(code_challenge_method="plain")).json()["error"] == "invalid_request"

                async def code():
                    return parse_qs(urlsplit((await authorize()).headers["Location"]).query)["code"][0]

                async def token(**form):
                    return (await http.post("/token", data={"grant_type": "authorization_code", **form})).json()
                assert (await token(code=await code(), code_verifier="wrong"))["error"] == "invalid_grant"
                assert (await token(code=await code(), code_verifier=verifier,
                                    redirect_uri="https://other.example/cb"))["error"] == "invalid_grant"
                assert (await token(code=await code(), code_verifier=verifier, client_id="d"))["error"] == "invalid_grant"
                assert (await token(code=await code(), code_verifier=verifier))["token_type"] == "Bearer"
                assert (await http.post("/token", data={"grant_type": "password"})).json()["error"] == \
                    "unsupported_grant_type"
                # A session token is not a connector's token, even though it is Alice's.
                session = hub.auth.mint("session", user=alice["guid"])
                assert (await http.post("/token", data={"grant_type": "refresh_token",
                                                        "refresh_token": session})).json()["error"] == "invalid_grant"
                # The addresses are the one the request came in on, as a proxy names it.
                behind = await http.get("/.well-known/oauth-protected-resource/mcp",
                                        headers={"Host": "rook.example", "X-Forwarded-Proto": "https"})
                assert behind.json() == {"resource": "https://rook.example/mcp",
                                         "authorization_servers": ["https://rook.example"],
                                         "bearer_methods_supported": ["header"], "scopes_supported": ["rook"]}
                assert (await http.get("/token")).status_code == 405
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


def test_a_stock_mcp_client_signs_in_by_itself(tmp_path):
    """The MCP Python SDK's own OAuth client finds the sign-in from the door's 401, registers, signs in
    (a person typing at the page, played by the browser below) and talks to the door, as any client
    following the MCP spec does."""
    class Memory:
        tokens = client = None

        async def get_tokens(self):
            return self.tokens

        async def set_tokens(self, tokens):
            self.tokens = tokens

        async def get_client_info(self):
            return self.client

        async def set_client_info(self, client):
            self.client = client

    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            assert hub.plugins.paths["/token"][0] == "signin"                       # a default (O1)
            back = {}

            async def browser(url):              # the person: opens the page, types their name and password
                async with httpx2.AsyncClient() as http:
                    page = await http.get(url)
                    assert 'name="password"' in page.text
                    fields = dict(parse_qs(urlsplit(url).query, keep_blank_values=True))
                    signed = await http.post(base + "/authorize", data={
                        **{k: v[0] for k, v in fields.items()}, "user": "Alice", "password": "a made-up password"})
                    assert signed.status_code == 302, signed.text
                    back.update({k: v[0] for k, v in parse_qs(urlsplit(signed.headers["Location"]).query).items()})

            async def callback():
                return AuthorizationCodeResult(code=back["code"], state=back.get("state"))

            store = Memory()
            auth = OAuthClientProvider(base + "/mcp", OAuthClientMetadata(
                redirect_uris=["http://127.0.0.1:9/callback"], client_name="stock client",
                grant_types=["authorization_code", "refresh_token"], response_types=["code"]),
                store, redirect_handler=browser, callback_handler=callback)
            async with httpx2.AsyncClient(auth=auth) as http:
                async with streamable_http_client(base + "/mcp", http_client=http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        failed, workers = await tool(session, "workers")
                        assert not failed and "knocking" in workers
            record = hub.auth.verify(store.tokens.access_token)
            assert record["purpose"] == "agent" and record["owner"] == alice["guid"]
            assert store.client.client_id.startswith("rook-")
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


BROKEN = '''
def setup(plugin):
    @plugin.http("/.well-known/oauth-authorization-server")
    async def answer(call, request):
        raise RuntimeError("this sign-in plugin is broken")

    @plugin.http("/mcp")                      # a core path: core's route answers first, always
    async def door(call, request):
        return 200, {"taken": True}, {}
'''


def test_a_broken_signin_plugin_costs_only_its_own_paths(tmp_path, no_signin):
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            folder = write_plugin(tmp_path, "broken-signin", BROKEN)
            hub.plugins.install(folder, {"user": alice["guid"], "token": None})
            async with httpx2.AsyncClient(base_url=base) as http:
                assert (await http.get("/.well-known/oauth-authorization-server")).status_code == 500
                assert (await http.post("/mcp", json=INIT)).status_code == 401      # the door, not the plugin
            agent = hub.auth.mint("agent", user=alice["guid"])
            async with mcp_client(base + "/mcp", agent) as session:
                assert not (await tool(session, "workers"))[0]
            # A second plugin may not take a path the first answers (PL1); nothing of it is kept.
            with pytest.raises(HubError) as taken:
                hub.plugins.install(PLUGIN, {"user": alice["guid"], "token": None})
            assert taken.value.message["code"] == "path_taken" and "signin" not in installed(hub)
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


# ------------------------------------------------------------------ a broken default (Bake, 11 Dec 10:59 CT)

DOES_NOT_LOAD = "def setup(plugin):\n    raise RuntimeError('this default sign-in plugin is broken')\n"


async def door_as_today(hub, base, alice):
    """The door and token access as on a hub with no sign-in: a token works, none is refused, the OAuth
    paths are not answered."""
    assert hub.plugins.paths == {}
    agent = hub.auth.mint("agent", user=alice["guid"])
    async with mcp_client(base + "/mcp", agent) as session:
        failed, workers = await tool(session, "workers")
        assert not failed and workers == {"workers": [], "knocking": []}
    async with httpx2.AsyncClient(base_url=base) as http:
        bare = await http.post("/mcp", json=INIT)
        assert bare.status_code == 401 and bare.json()["error"]["data"]["code"] == "token_missing"
        assert (await http.get("/.well-known/oauth-authorization-server")).status_code == 404
        assert (await http.post("/token", data={"grant_type": "refresh_token", "refresh_token": agent})).status_code == 404


def test_a_broken_default_signin_does_not_stop_hub_start(tmp_path, monkeypatch, caplog):
    """The default signin cannot be installed (its setup raises): the hub starts, logs it, serves, links
    nothing less, and the door and token access are as today."""
    defaults_with(tmp_path, monkeypatch, DOES_NOT_LOAD)

    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            assert "Plugin signin 0.1.0 was not installed" in caplog.text
            assert "signin" not in installed(hub) and "shell" in installed(hub)      # the other defaults are there
            await door_as_today(hub, base, alice)
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())


def test_a_default_signin_that_stops_loading_does_not_stop_the_next_start(tmp_path, caplog):
    """The default signin was installed and worked; at the next start its installed code fails to load (a bad
    copy on disk): the hub starts, logs it, and the door and token access are as today."""
    async def first():
        hub, base, alice = await served(tmp_path)
        assert hub.plugins.paths["/token"][0] == "signin"
        await hub.stop_serving()
        hub.close()
        return alice

    async def second(alice):
        hub = Hub(tmp_path / "hub")
        host, port = await hub.serve("127.0.0.1", 0)
        try:
            assert "Plugin signin was not loaded" in caplog.text
            await door_as_today(hub, f"http://{host}:{port}", alice)
        finally:
            await hub.stop_serving()

    alice = asyncio.run(first())
    copy = next((tmp_path / "hub" / "plugins").glob("signin.*"))
    (copy / "hub.py").write_text(DOES_NOT_LOAD)
    asyncio.run(second(alice))


# ------------------------------------------------------------------ no plugin answers a path core serves

def core_paths(hub):
    """A path for each route core serves, taken from the hub's own router, so a new core route is covered
    when it is added: plain paths as they are, a dynamic one with each part filled in, a static folder with
    a file name under it."""
    paths = set()
    for resource in hub_web.app(hub).router.resources():
        info = resource.get_info()
        if "path" in info:
            paths.add(info["path"])
        elif "formatter" in info:
            paths.add(re.sub(r"\{[^}]*\}", "x", info["formatter"]))
        elif "prefix" in info:
            paths.add(info["prefix"].rstrip("/") + "/x.js")
    return sorted(paths)


GRABBY = '''
import json

PATHS = json.loads({paths!r})


def setup(plugin):
    async def answer(call, request):
        return 299, {{"grabbed": request["url"]}}, {{}}
    for path in PATHS:
        plugin.http(path)(answer)
'''


def test_no_plugin_answers_a_path_core_serves(tmp_path, no_signin):
    """A plugin that declares every path core serves, /mcp first, is installed, and is never asked: for every
    such path and every method, core's route answers (its result, its 404 or its 405), as it does with no
    plugin. Enforcement is the hub's plugin_paths middleware: it hands a request to a plugin only when
    routing found no core route at all, so the plugin's declaration is inert, not refused."""
    async def scenario():
        hub, base, alice = await served(tmp_path)
        try:
            paths = core_paths(hub)
            assert {"/mcp", "/knock", "/webhook", "/", "/api/call", "/api/login", "/plugins/x/x"} <= set(paths)
            methods = ("GET", "POST", "PUT", "DELETE")
            async with httpx2.AsyncClient(base_url=base, timeout=30) as http:
                async def statuses():
                    out = {}
                    for path in paths:
                        if path in ("/link", "/band"):      # the workers' carriers: asked once, below
                            continue
                        for method in methods:
                            out[(method, path)] = (await http.request(method, path)).status_code
                    return out
                before = await statuses()
                folder = write_plugin(tmp_path, "grabby", GRABBY.format(paths=json.dumps(paths)))
                hub.plugins.install(folder, {"user": alice["guid"], "token": None})
                assert set(hub.plugins.paths) == set(paths)                 # declared, and inert
                after = await statuses()
                carriers = [(await http.get(p)).status_code for p in ("/link", "/band") if p in paths]
            assert 299 not in after.values() and 299 not in carriers
            assert after == before
            assert after[("POST", "/mcp")] == 400 and after[("PUT", "/mcp")] == 405
        finally:
            await hub.stop_serving()
    asyncio.run(scenario())
