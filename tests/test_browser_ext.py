"""The browser-ext plugin (cutover brief B4): agents act in a Chrome a person already uses, through the Rook
extension, on the sites the person allowed, until they press Stop.

Without a browser: what the worker part announces and refuses, the extension's manifest (its id, and the
permissions it asks for), the native host program on its own (Chrome's framing on stdin and stdout, the
owner-only file, the secret, a caller hanging up, Stop), and browser-ext.setup through a real hub (the
extension served by the hub part, the host's manifest naming only Rook's extension, and its removal).

With the Chrome installed on this machine (skipped where there is none): a throwaway headless profile
opened by the browser plugin, the extension loaded into it unpacked, linked through the real host from a
real hub and worker; everything an agent does, refused until the person allows a site, allowed once and
always, a password typed from the vault and never seen, the Rook tab group and the badge, and Stop. The
person's own Chrome profile is never opened."""

import asyncio
import base64
import hashlib
import http.server
import json
import os
import pathlib
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import types
import urllib.request

import pytest

from rook_hub import Hub
from rook_worker import Worker
from test_browser_plugin import CHROME, real_chrome
from test_default_plugins import until

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "browser-ext"
SOURCE = (PLUGIN / "worker.py").read_text()
EXTENSION = PLUGIN / "extension"
CAPS = ["browser-ext.click", "browser-ext.close", "browser-ext.eval", "browser-ext.goto", "browser-ext.press",
        "browser-ext.read", "browser-ext.reload", "browser-ext.screenshot", "browser-ext.scroll", "browser-ext.select",
        "browser-ext.sessions", "browser-ext.setup", "browser-ext.snapshot", "browser-ext.tab", "browser-ext.tabs",
        "browser-ext.type", "browser-ext.wait"]


@pytest.fixture(autouse=True)
def no_real_browser_folders(tmp_path, monkeypatch):
    """Where browser-ext.setup and .sessions look for a browser's own folders (~/.config on Linux): a
    throwaway one, so no test reads or writes the person's real browser folders."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def part(data, java=None, hub_url="http://hub"):
    """The worker part, run as a worker runs it: WORKER as the worker gives it, `java` as Chaquopy's."""
    saved = sys.modules.pop("java", None)
    if java is not None:
        sys.modules["java"] = java
    try:
        namespace = {"WORKER": types.SimpleNamespace(config={}, data=pathlib.Path(data), name="box", hub_url=hub_url)}
        exec(compile(SOURCE, "browser-ext", "exec"), namespace)
        return namespace
    finally:
        sys.modules.pop("java", None)
        if saved is not None:
            sys.modules["java"] = saved


def refused(namespace, cap, args):
    with pytest.raises(ValueError) as e:
        asyncio.run(namespace["_caps"]()[cap].handler(args))
    return str(e.value)


# ------------------------------------------------------------------ what it announces and refuses

def test_announced_on_a_desktop_worker_each_cap_with_a_one_line_description_and_a_schema(tmp_path):
    caps = part(tmp_path)["CAPS"]
    assert sorted(caps) == CAPS
    for name, cap in caps.items():
        assert cap.description and "\n" not in cap.description, name
        assert cap.schema["type"] == "object" and cap.schema["additionalProperties"] is False, name
        assert not cap.opens_stream, name           # nothing here outlives its call
    assert part(tmp_path, java=types.ModuleType("java"))["CAPS"] == {}     # not on the Rook Android app


def test_with_no_browser_linked_each_cap_says_what_the_person_does(tmp_path):
    ns = part(tmp_path)
    for cap in ("browser-ext.tabs", "browser-ext.snapshot", "browser-ext.click"):
        said = refused(ns, cap, {"target": "e1"} if cap.endswith("click") else {})
        assert "no browser is linked to this worker" in said and "presses Connect" in said and "browser-ext.setup" in said
    assert asyncio.run(ns["_caps"]()["browser-ext.sessions"].handler({}))["sessions"] == []
    assert "takes no argument colour" in refused(ns, "browser-ext.click", {"target": "e1", "colour": "red"})
    assert "not a modifier" in refused(ns, "browser-ext.press", {"key": "Hyper+A"})
    assert "networkidle" in refused(ns, "browser-ext.goto", {"url": "example.com", "wait": "networkidle"})
    assert "only what shows" in refused(ns, "browser-ext.screenshot", {"full_page": True})
    assert "index (from browser-ext.tabs) or id" in refused(ns, "browser-ext.tab", {})


def test_key_chords_become_page_key_events(tmp_path):
    chord = part(tmp_path)["_chord"]
    assert chord("Enter") == dict(key="Enter", code="Enter", vk=13, text="\r", ctrl=False, alt=False, shift=False, meta=False)
    assert chord("Control+A") == dict(key="a", code="KeyA", vk=65, text="", ctrl=True, alt=False, shift=False, meta=False)
    assert chord("Shift+Tab")["shift"] and chord("Shift+Tab")["key"] == "Tab"
    assert chord("x")["text"] == "x" and chord("esc")["key"] == "Escape"


# ------------------------------------------------------------------ the extension's manifest

def test_the_extension_has_rooks_fixed_id_and_asks_for_no_more_than_it_uses():
    manifest = json.loads((EXTENSION / "manifest.json").read_text())
    key = base64.b64decode(manifest["key"])
    ident = "".join("abcdefghijklmnop"[b >> 4] + "abcdefghijklmnop"[b & 15] for b in hashlib.sha256(key).digest()[:16])
    assert ident == part("/tmp")["EXTENSION_ID"]          # the host's manifest names this id, and only it
    assert manifest["manifest_version"] == 3
    # No debugger (Chrome's banner on every window, and the page's full control), no cookies, no history,
    # no web requests, no "tabs" (URLs and titles of tabs on sites the extension may not reach).
    assert sorted(manifest["permissions"]) == ["nativeMessaging", "scripting", "storage", "tabGroups", "userScripts"]
    assert manifest["host_permissions"] == ["<all_urls>"]
    assert "content_scripts" not in manifest and "externally_connectable" not in manifest
    assert "web_accessible_resources" not in manifest            # no page can load anything of it
    for name in ("background.js", "page.js", "popup.html", "popup.js", "options.html", "options.js", "ui.js"):
        assert (EXTENSION / name).is_file(), name


def test_allow_every_site_is_on_unless_the_person_turned_it_off():
    """Bake, 19 Dec 2026: agents act on every site. The switch's default is the stored choices' default,
    so an install that never set it (a new one, or one updated from 0.1.0) has it on."""
    background = (EXTENSION / "background.js").read_text()
    assert "const LOCAL = {on: false, name: 'chrome', sites: [], everywhere: true};" in background
    for page in ("popup.html", "options.html"):
        assert '<input id="everywhere" type="checkbox">' in (EXTENSION / page).read_text(), page


# ------------------------------------------------------------------ the native host on its own

def frame(message):
    data = json.dumps(message).encode()
    return struct.pack("=I", len(data)) + data


def unframe(pipe):
    size = struct.unpack("=I", pipe.read(4))[0]
    return json.loads(pipe.read(size))


def test_the_host_links_a_caller_with_its_secret_and_ends_with_the_browser(tmp_path):
    ns = part(tmp_path)
    script = tmp_path / "host.py"
    script.write_text(ns["_host_source"]())
    host = subprocess.Popen([sys.executable, str(script), "chrome-extension://x/"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE)
    try:
        # Not linked until the extension says hello: no file, nothing to call.
        assert asyncio.run(ns["_linked"]()) == []
        host.stdin.write(frame({"type": "hello", "name": "laptop", "version": "0.1.0"}))
        host.stdin.flush()
        hosts = tmp_path / "hosts"
        deadline = time.monotonic() + 10
        while not list(hosts.glob("*.json")):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        (file,) = hosts.glob("*.json")
        assert stat.S_IMODE(file.stat().st_mode) == 0o600 and stat.S_IMODE(hosts.stat().st_mode) == 0o700
        listed = asyncio.run(ns["_caps"]()["browser-ext.sessions"].handler({}))["sessions"]
        assert [s["session"] for s in listed] == ["laptop"] and listed[0]["version"] == "0.1.0"

        # A call goes to the browser as one framed message, and its reply comes back to the caller.
        async def call():
            return await ns["_caps"]()["browser-ext.tabs"].handler({"session": "laptop"})

        async def browser_side():
            message = await asyncio.to_thread(unframe, host.stdout)
            assert message == {"type": "call", "id": 1, "cap": "tabs", "args": {}}
            host.stdin.write(frame({"type": "reply", "id": 1, "ok": True, "result": {"tabs": []}}))
            host.stdin.flush()

        async def both():
            got, _ = await asyncio.gather(call(), browser_side())
            return got
        assert asyncio.run(both()) == {"session": "laptop", "tabs": []}

        # A refusal from the browser is the call's error, as said.
        async def refusal():
            async def browser():
                message = await asyncio.to_thread(unframe, host.stdout)
                host.stdin.write(frame({"type": "reply", "id": message["id"], "ok": False, "error": "not allowed here"}))
                host.stdin.flush()
            task = asyncio.ensure_future(browser())
            with pytest.raises(ValueError, match="not allowed here"):
                await call()
            await task
        asyncio.run(refusal())

        # An extension older than browser-ext.reload: the person is told the one click it takes, once.
        async def old_reload():
            async def browser():
                message = await asyncio.to_thread(unframe, host.stdout)
                assert message["cap"] == "reload"
                host.stdin.write(frame({"type": "reply", "id": message["id"], "ok": False,
                                        "error": "this extension (0.1.0) has no reload: update it"}))
                host.stdin.flush()
            task = asyncio.ensure_future(browser())
            with pytest.raises(ValueError, match="reload arrow on Rook's card"):
                await ns["_caps"]()["browser-ext.reload"].handler({"session": "laptop"})
            await task
        asyncio.run(old_reload())

        # Wrong secret: the host hangs up and sends the browser nothing.
        info = json.loads(file.read_text())
        with socket.create_connection(("127.0.0.1", info["port"])) as s:
            s.sendall(b"0" * 64 + b"\n" + json.dumps({"cap": "tabs", "args": {}}).encode() + b"\n")
            assert s.recv(100) == b""

        # A caller that hangs up (a stopped call) cancels the call in the browser.
        with socket.create_connection(("127.0.0.1", info["port"])) as s:
            s.sendall(info["secret"].encode() + b"\n" + json.dumps({"cap": "wait", "args": {"text": "x"}}).encode() + b"\n")
            asked = unframe(host.stdout)
            assert asked["cap"] == "wait"
        assert unframe(host.stdout) == {"type": "cancel", "id": asked["id"]}

        # Stop (Chrome closes the host's stdin): a call waiting hears so, the file goes, the host ends.
        async def stopped():
            async def browser():
                await asyncio.to_thread(unframe, host.stdout)
                host.stdin.close()
            task = asyncio.ensure_future(browser())
            with pytest.raises(ValueError, match="pressed Stop"):
                await call()
            await task
        asyncio.run(stopped())
        assert host.wait(10) == 0
        assert not file.exists()
        assert "no browser is linked" in refused(ns, "browser-ext.tabs", {})
    finally:
        host.kill()


# ------------------------------------------------------------------ setup, through a real hub

class Rig:
    """A served hub (with a vault) on a new data directory, one real worker, and browser-ext installed."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    async def __aenter__(self):
        self.hub = Hub(self.tmp_path / "hub", vault_key=os.urandom(32))
        host, port = await self.hub.serve("127.0.0.1", 0)
        self.url = f"http://{host}:{port}"
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        self.worker = Worker(self.tmp_path / "box", self.url, name="box", macs=[], knock_every=0.02)
        self.task = asyncio.create_task(self.worker.run())
        await until(lambda: any(p["key"] == self.worker.key for p in self.hub.list_pending()))
        self.guid = self.hub.approve(self.worker.key, user=self.alice)["guid"]
        installed = await self.hub.call("hub", "plugin.install", {"path": str(PLUGIN)}, "install browser-ext",
                                        user=self.alice)
        assert installed["type"] == "result", installed
        await until(lambda: "browser-ext.setup" in self.announced(), timeout=20)
        return self

    async def __aexit__(self, *exc):
        self.worker.stop()
        await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), 5)
        await self.hub.stop_serving()
        self.hub.close()

    def announced(self):
        return [c["name"] for c in self.hub.get_worker(self.guid)["caps"] or []]

    async def call(self, cap, **args):
        return await self.hub.call(self.guid, cap, args, "a test of browser-ext", user=self.alice)

    async def ok(self, cap, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def refused(self, cap, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "error" and reply["message"], reply
        return reply["message"]

    def data(self):
        return next((self.tmp_path / "box").rglob("plugin-data/browser-ext"), None) or \
            next(p for p in (self.tmp_path / "box").rglob("browser-ext") if p.is_dir())


def test_setup_unpacks_the_hubs_extension_and_writes_a_host_only_rooks_extension_may_start(tmp_path):
    asyncio.run(asyncio.wait_for(setup_through_a_hub(tmp_path), 60))


async def setup_through_a_hub(tmp_path):
    async with Rig(tmp_path) as rig:
        # The hub part serves the extension, to anyone (it is public code), for GET only.
        served = await asyncio.to_thread(lambda: urllib.request.urlopen(rig.url + "/browser-ext/extension.zip").read())
        assert served[:2] == b"PK"
        request = urllib.request.Request(rig.url + "/browser-ext/extension.zip", data=b"x", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            await asyncio.to_thread(urllib.request.urlopen, request)
        assert e.value.code == 405

        profile = tmp_path / "throwaway-profile"
        done = await rig.ok("browser-ext.setup", dir=str(profile))
        folder = pathlib.Path(done["extension"])
        assert json.loads((folder / "manifest.json").read_text()) == json.loads((EXTENSION / "manifest.json").read_text())
        assert done["id"] == "dgkmnkaojnliakocpkhdcgimnfcmhnef" and "Load unpacked" in done["next"]
        manifest = json.loads((profile / "NativeMessagingHosts" / "rook.browser_ext.json").read_text())
        assert manifest["allowed_origins"] == ["chrome-extension://dgkmnkaojnliakocpkhdcgimnfcmhnef/"]
        assert manifest["type"] == "stdio" and manifest["name"] == "rook.browser_ext"
        program = pathlib.Path(manifest["path"])
        assert program.read_text().startswith("#!" + sys.executable) and os.access(program, os.X_OK)
        assert stat.S_IMODE(program.stat().st_mode) == 0o700

        # Without dir: the browser's usual place (here XDG_CONFIG_HOME is a throwaway folder).
        usual = await rig.ok("browser-ext.setup")
        assert usual["host"] == str(tmp_path / "config" / "google-chrome" / "NativeMessagingHosts" / "rook.browser_ext.json")
        assert (await rig.ok("browser-ext.sessions"))["set_up"] == {"chrome": True, "chromium": False, "edge": False,
                                                                    "brave": False}
        await rig.ok("browser-ext.setup", remove=True)
        assert (await rig.ok("browser-ext.sessions"))["set_up"]["chrome"] is False

        undone = await rig.ok("browser-ext.setup", dir=str(profile), remove=True)
        assert undone["removed"] == [str(profile / "NativeMessagingHosts" / "rook.browser_ext.json")]
        assert not (profile / "NativeMessagingHosts" / "rook.browser_ext.json").exists()
        assert "takes no argument" in await rig.refused("browser-ext.setup", folder="x")


# ------------------------------------------------------------------ a real Chrome, a throwaway profile

ID = "dgkmnkaojnliakocpkhdcgimnfcmhnef"
PASSWORD = "made-up-horse-battery-9"          # a throwaway vault entry for a local test page
PAGE = """<!doctype html><title>Rook test page</title><h1>Test form</h1><p>Some text to read.</p>
<form onsubmit="event.preventDefault(); location.href = '/done.html?n=' + encodeURIComponent(this.n.value)">
<label for="n">Name</label><input id="n" name="n">
<label>Password <input type="password" name="p" autocomplete="current-password"></label>
<select name="c"><option value="r">Red</option><option value="g">Green</option></select>
<button>Send</button></form>
<button onclick="this.textContent = 'Counted'">Count</button>
<button onclick="document.getElementById('check').textContent =
  document.querySelector('[name=p]').value === '%s' ? 'password matches' : 'password differs'">Check</button>
<p id="check"></p>
<a href="/done.html" target="_blank">Open in new tab</a>
<a href="ELSEWHERE/other.html">Elsewhere</a>
<div style="height: 3000px"></div><p>The end.</p>""" % PASSWORD


@pytest.fixture
def sites(tmp_path):
    """A local test page server, reached as two sites: http://127.0.0.1:<port> and http://localhost:<port>."""
    root = tmp_path / "site"
    root.mkdir()

    class Pages(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def end_headers(self):
            if self.path.startswith("/csp.html"):          # a page whose policy forbids every script of its own
                self.send_header("Content-Security-Policy", "script-src 'none'")
            super().end_headers()

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    port = server.server_address[1]
    a, b = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
    (root / "index.html").write_text(PAGE.replace("ELSEWHERE", b))
    (root / "done.html").write_text("<!doctype html><title>Done</title><main><h1>Thanks</h1><p>Received.</p></main>")
    (root / "other.html").write_text("<!doctype html><title>Other site</title><h1>Somewhere else</h1><button>Here</button>")
    (root / "csp.html").write_text("<!doctype html><title>Strict page</title><h1>No scripts of its own</h1>")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield a, b
    server.shutdown()


class DevTools:
    """Chrome's own DevTools endpoint for the throwaway profile (its DevToolsActivePort file): the test's
    hands for what only a person does in the browser's own frame, such as clicking in the toolbar popup."""

    def __init__(self, profile):
        port, path = (profile / "DevToolsActivePort").read_text().split()[:2]
        self.url, self.ids, self.socket, self.events = f"ws://127.0.0.1:{port}{path}", 0, None, []

    async def __aenter__(self):
        import websockets
        self.socket = await websockets.connect(self.url, max_size=None)
        return self

    async def __aexit__(self, *exc):
        await self.socket.close()

    async def send(self, method, params=None, session=None):
        self.ids += 1
        await self.socket.send(json.dumps({"id": self.ids, "method": method, "params": params or {},
                                           **({"sessionId": session} if session else {})}))
        while True:
            message = json.loads(await self.socket.recv())
            if message.get("id") == self.ids:
                assert "error" not in message, message
                return message["result"]
            if "method" in message:
                self.events.append(message)

    async def page(self, url_start):
        """A session on the first page target whose address starts with `url_start`, waiting for it."""
        await until_async(lambda: self.targets(url_start), timeout=10)
        target = (await self.targets(url_start))[0]
        return (await self.send("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}))["sessionId"]

    async def targets(self, url_start):
        return [t for t in (await self.send("Target.getTargets"))["targetInfos"]
                if t["type"] == "page" and t["url"].startswith(url_start)]

    async def run(self, session, js):
        answer = await self.send("Runtime.evaluate", {"expression": js, "awaitPromise": True, "returnByValue": True,
                                                      "userGesture": True}, session)
        assert "exceptionDetails" not in answer, answer
        return answer["result"].get("value")


async def until_async(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not await check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


@real_chrome
def test_agents_act_in_a_persons_browser_only_where_and_while_the_person_lets_them(tmp_path, sites):
    asyncio.run(asyncio.wait_for(persons_browser(tmp_path, *sites), 240))


async def persons_browser(tmp_path, a, b):
    async with Rig(tmp_path) as rig:
        await until(lambda: "browser.open" in rig.announced(), timeout=20)
        rig.hub.vault.create({"scope": "hub", "name": "site-password", "value": PASSWORD}, {"user": rig.alice, "token": None})

        # The "person's browser": a throwaway headless profile of the browser plugin's, with the extension
        # loaded unpacked as a person loads it, and the host written into that profile's folder.
        profile = tmp_path / "box" / "plugins" / "browser" / "profiles" / "person" / "chrome"
        done = await rig.ok("browser-ext.setup", dir=str(profile))
        await rig.ok("browser.extension.install", session="person", path=done["extension"])
        opened = await rig.call("browser.open", session="person", headless=True, url=a + "/index.html")
        assert opened["type"] == "stream_open", opened

        async def as_person(cap, **args):          # what the person does in their own window
            return await rig.ok(cap, session="person", **args)

        async def options(js):
            return (await as_person("browser.eval", js=js, max_chars=0))["value"]

        # Not linked until the person presses Connect.
        assert "no browser is linked" in await rig.refused("browser-ext.tabs")
        await as_person("browser.goto", url=f"chrome-extension://{ID}/options.html", new_tab=True)
        await as_person("browser.wait", target="#connect", timeout=10)
        await as_person("browser.click", target="#connect")
        await until_async(lambda: linked(rig), timeout=15)
        assert (await rig.ok("browser-ext.sessions"))["sessions"][0]["session"] == "chrome"
        assert await options("chrome.action.getBadgeText({})") == "ON"

        # "Allow every site" is on from the start (nobody set it): the open test page is drivable as it is.
        assert await options("document.querySelector('#everywhere').checked") is True
        (listed,) = (await rig.ok("browser-ext.tabs"))["tabs"]
        assert listed["url"] == a + "/index.html" and listed["allowed"] == "always"

        # The person turns it off: nothing is drivable until they allow a site, and the refusal says how.
        await as_person("browser.click", target="#everywhere")
        async def narrowed():
            return (await rig.ok("browser-ext.tabs"))["tabs"] == []
        await until_async(narrowed, timeout=5)
        said = await rig.refused("browser-ext.goto", url=a + "/index.html", new_tab=True)
        assert f"{a} is not on the sites the person allowed" in said and '"Allow this tab"' in said
        assert '"Allow every site" is off' in said
        assert "no tab is picked" in await rig.refused("browser-ext.snapshot")

        # The person allows the first site, always, on the options page.
        await as_person("browser.type", target="#site", text=a)
        await as_person("browser.click", target="#allow")
        (listed,) = (await rig.ok("browser-ext.tabs"))["tabs"]
        assert listed["url"] == a + "/index.html" and listed["allowed"] == "always" and not listed["current"]
        await rig.ok("browser-ext.tab", index=0)
        await rig.ok("browser-ext.snapshot")

        # The extension's own scripts in that page cannot reach its store (the allowed sites): a page that
        # took over its tab could not allow itself more.
        async with DevTools(profile) as devtools:
            page = await devtools.page(a + "/index.html")
            await devtools.send("Runtime.enable", session=page)        # it names every context the page has
            (rook,) = [e["params"]["context"] for e in devtools.events if e["method"] == "Runtime.executionContextCreated"
                       and e["params"]["context"].get("name") == "Rook"]
            tried = await devtools.send("Runtime.evaluate", {
                "expression": "chrome.storage.local.get(null).then(() => 'read', e => e.message)", "contextId": rook["id"],
                "awaitPromise": True, "returnByValue": True}, page)
            assert tried["result"]["value"] == "Access to storage is not allowed from this context."

        snap = await rig.ok("browser-ext.snapshot")
        assert snap["title"] == "Rook test page" and snap["session"] == "chrome"
        lines = snap["snapshot"].splitlines()
        assert lines[:3] == ["# Test form", "Some text to read.", '[e1] textbox "Name"']
        assert '[e2] password "Password"' in lines and '[e4] button "Send"' in lines
        await rig.ok("browser-ext.type", target="e1", text="Ada")
        await rig.ok("browser-ext.type", target="e2", text="secret:site-password")        # from the vault, by name
        assert (await rig.ok("browser-ext.select", target="e3", option="Green"))["selected"] == ["g"]
        again = (await rig.ok("browser-ext.snapshot"))["snapshot"]
        assert '[e1] textbox "Name" value="Ada"' in again and '[e2] password "Password" value="***"' in again
        # A page's "show password" turns the field into text: it still reads as ***.
        await rig.ok("browser-ext.eval", js="document.querySelector('[name=p]').type = 'text'")
        assert '[e2] textbox "Password" value="***"' in (await rig.ok("browser-ext.snapshot"))["snapshot"]
        assert (await rig.ok("browser-ext.eval", js="document.querySelector('[name=p]').value"))["value"] == "***"
        await rig.ok("browser-ext.eval", js="document.querySelector('[name=p]').type = 'password'")
        await rig.ok("browser-ext.click", target="text=Check")
        assert "password matches" in (await rig.ok("browser-ext.read"))["text"]       # typed right, never seen
        assert (await rig.ok("browser-ext.eval", js="document.querySelector('[name=p]').value"))["value"] == "***"
        assert (await rig.ok("browser-ext.eval", js="() => 6 * 7"))["value"] == 42
        assert (await rig.ok("browser-ext.eval", js="const x = await Promise.resolve(2); return x * 3"))["value"] == 6
        assert "boom" in await rig.refused("browser-ext.eval", js="() => { throw new Error('boom') }")
        assert "does not compile" in await rig.refused("browser-ext.eval", js="(((")
        await rig.ok("browser-ext.click", target="text=Count")
        assert "Counted" in (await rig.ok("browser-ext.read"))["text"]
        assert (await rig.ok("browser-ext.wait", text="Counted"))["waited"] >= 0
        assert "not yet after 0.3 s" in await rig.refused("browser-ext.wait", text="never there", timeout=0.3)
        assert "matches 0 elements" in await rig.refused("browser-ext.click", target="text=Nothing")
        scrolled = await rig.ok("browser-ext.scroll", to="bottom")
        assert scrolled["y"] > 1000

        # Enter in a field submits its form, as a keyboard would; the load is waited for.
        sent = await rig.ok("browser-ext.press", target="e1", key="Enter", snapshot=True)
        assert sent["title"] == "Done" and sent["url"].endswith("/done.html?n=Ada") and sent["done"] == "submitted the form"
        assert "Received." in sent["snapshot"]
        assert (await rig.ok("browser-ext.goto", url="reload"))["title"] == "Done"
        # Back is Chrome's own, and it skips every page nobody gave a real click or key: here, all of them, so
        # it lands on the profile's first blank page. It answers, saying the tab is somewhere agents may not act.
        went = await rig.ok("browser-ext.goto", url="back")
        assert "a page agents may not see" in went["note"]
        assert (await rig.ok("browser-ext.goto", url=a + "/index.html"))["title"] == "Rook test page"

        # A click that opens a tab on an allowed site makes it the agents' tab.
        popped = await rig.ok("browser-ext.click", target="text=Open in new tab")
        assert popped["title"] == "Done" and "now the agents' tab" in popped["note"]
        listed = (await rig.ok("browser-ext.tabs"))["tabs"]
        assert len(listed) == 2, [(t["url"], t["title"]) for t in listed]
        assert [t["title"] for t in (await rig.ok("browser-ext.close", tab=1))["tabs"]] == ["Rook test page"]
        await rig.ok("browser-ext.tab", index=0)

        # What the person sees: the tab sits in the orange Rook group; the badge says ON.
        groups = await options("chrome.tabGroups.query({}).then(g => g.map(x => [x.title, x.color]))")
        assert groups == [["Rook", "orange"]]

        # A screenshot needs the tab in front; then it is saved on the worker.
        assert "not the one showing" in await rig.refused("browser-ext.screenshot")
        await rig.ok("browser-ext.tab", index=0, front=True)
        shot = await rig.ok("browser-ext.screenshot")
        assert shot["mime"] == "image/png" and "data" not in shot
        assert pathlib.Path(shot["path"]).read_bytes()[:4] == b"\x89PNG"
        part_ = await rig.ok("browser-ext.screenshot", target="text=Check", data=True, path=str(tmp_path / "check.png"))
        assert base64.b64decode(part_["data"])[:4] == b"\x89PNG" and part_["bytes"] < shot["bytes"]

        # A page that forbids its own scripts still answers eval (Chrome runs it as a user script).
        await rig.ok("browser-ext.goto", url=a + "/csp.html")
        assert (await rig.ok("browser-ext.eval", js="document.title"))["value"] == "Strict page"

        # Off the allowed site: the click goes, the reply says where the tab is, and nothing more is done there.
        await rig.ok("browser-ext.goto", url=a + "/index.html")
        away = await rig.ok("browser-ext.click", target="text=Elsewhere")
        assert away["url"] == b + "/other.html" and "not on the sites the person allowed" in away["note"]
        assert "not on the sites the person allowed" in await rig.refused("browser-ext.snapshot")
        assert "not on the sites" in await rig.refused("browser-ext.goto", url=b + "/index.html")
        assert (await rig.ok("browser-ext.goto", url=a + "/index.html"))["title"] == "Rook test page"   # back home

        # The person allows one tab once, from the toolbar popup, on the second site.
        await as_person("browser.goto", url=b + "/other.html", new_tab=True)
        async with DevTools(profile) as devtools:
            # The person clicks the toolbar on the tab in front of them: wait until Chrome has it in front.
            options_page = await devtools.page(f"chrome-extension://{ID}/options.html")
            await until_async(lambda: devtools.run(options_page, "chrome.tabs.query({active: true}).then(t => "
                                                                 f"t.some(x => x.url === {json.dumps(b + '/other.html')}))"))
            await as_person("browser.extension.action", id=ID)
            popup = await devtools.page(f"chrome-extension://{ID}/popup.html")
            await until_async(lambda: devtools.run(popup, "!!document.querySelector('#here button.primary')"))
            assert await devtools.run(popup, "document.querySelector('#here button.primary').textContent") == "Allow this tab"
            await devtools.run(popup, "document.querySelector('#here button.primary').click()")
        async def granted():
            return len((await rig.ok("browser-ext.tabs"))["tabs"]) == 2
        await until_async(granted, timeout=5)
        listed = (await rig.ok("browser-ext.tabs"))["tabs"]
        assert [(t["url"], t["allowed"], t["current"]) for t in listed] == [
            (a + "/index.html", "always", False), (b + "/other.html", "once", True)]
        assert "Somewhere else" in (await rig.ok("browser-ext.snapshot"))["snapshot"]
        assert (await rig.ok("browser-ext.goto", url=b + "/done.html"))["title"] == "Done"       # same site: still allowed
        assert "allowed once for" in await rig.refused("browser-ext.goto", url="http://127.0.0.2:9/")
        # The person takes that tab to another site and back: the once is spent.
        await as_person("browser.goto", url=a + "/done.html")
        await as_person("browser.goto", url=b + "/other.html")
        assert [t["allowed"] for t in (await rig.ok("browser-ext.tabs"))["tabs"]] == ["always"]
        assert "not on the sites" in await rig.refused("browser-ext.snapshot")

        # What the person sees was done: cap and site, never what was typed.
        await as_person("browser.goto", url=f"chrome-extension://{ID}/options.html")
        state = await options("chrome.runtime.sendMessage({ui: 'status'})")
        caps = [e["cap"] for e in state["log"]]
        assert "type" in caps and "click" in caps and "eval" in caps
        assert {e["site"] for e in state["log"] if e["cap"] == "type"} == {a}
        assert "Ada" not in json.dumps(state) and PASSWORD not in json.dumps(state)

        # "Allow every site" on again: the second site, never allowed always, is reachable.
        assert state["everywhere"] is False
        assert "not on the sites" in await rig.refused("browser-ext.goto", url=b + "/other.html")
        await as_person("browser.click", target="#everywhere")
        async def widened():
            return (await options("chrome.runtime.sendMessage({ui: 'status'})"))["everywhere"] is True
        await until_async(widened, timeout=5)
        assert (await rig.ok("browser-ext.goto", url=b + "/other.html"))["title"] == "Other site"
        assert "Somewhere else" in (await rig.ok("browser-ext.snapshot"))["snapshot"]

        # browser-ext.reload: the extension reloads itself and links again, the person's switch kept.
        tabs_before = len((await rig.ok("browser-ext.tabs"))["tabs"])
        # Developer mode on, as in any browser a person loaded Rook into unpacked: with it off (only this
        # test's way of loading it), Chrome drops an unpacked extension that reloads.
        async with DevTools(profile) as devtools:
            made = await devtools.send("Target.createTarget", {"url": "chrome://extensions"})
            page = (await devtools.send("Target.attachToTarget", {"targetId": made["targetId"], "flatten": True}))["sessionId"]
            await until_async(lambda: devtools.run(page, "!!(chrome.developerPrivate)"))
            await devtools.run(page, "chrome.developerPrivate.updateProfileConfiguration({inDeveloperMode: true})")
            await devtools.send("Target.closeTarget", {"targetId": made["targetId"]})
        again = await rig.ok("browser-ext.reload")
        assert again["reloaded"] and again["version"] == again["was"], again
        assert len((await rig.ok("browser-ext.tabs"))["tabs"]) == tabs_before
        await as_person("browser.goto", url=f"chrome-extension://{ID}/options.html", new_tab=True)
        await as_person("browser.wait", target="#stop", timeout=10)
        assert (await options("chrome.runtime.sendMessage({ui: 'status'})"))["everywhere"] is True

        # Stop: one click cuts every agent off at once; the group comes apart, the badge goes.
        await as_person("browser.click", target="#stop")
        await until_async(lambda: unlinked(rig), timeout=15)
        assert "no browser is linked" in await rig.refused("browser-ext.snapshot")
        async def taken_apart():         # the link is cut first; the group and badge follow
            return await options("Promise.all([chrome.tabGroups.query({}), chrome.action.getBadgeText({})])"
                                 ".then(([g, b]) => g.length === 0 && b === '')")
        await until_async(taken_apart, timeout=5)
        assert not list((tmp_path / "box" / "plugins" / "browser-ext" / "hosts").glob("*.json"))

        # The journal has every call, with who made it; never the password, and never the typed name in
        # the call that typed it.
        with rig.hub._lock:
            rows = rig.hub._db.execute("SELECT cap, user, result FROM journal WHERE cap LIKE 'browser-ext.%'").fetchall()
        assert all(r["user"] == rig.alice for r in rows)
        assert not any(PASSWORD in r["result"] for r in rows)
        assert not any("Ada" in r["result"] for r in rows if r["cap"] == "browser-ext.type")
        await as_person("browser.close")


async def linked(rig):
    return bool((await rig.ok("browser-ext.sessions"))["sessions"])


async def unlinked(rig):
    return not (await rig.ok("browser-ext.sessions"))["sessions"]
