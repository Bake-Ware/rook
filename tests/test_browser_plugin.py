"""The browser plugin (cutover brief B1): a real Chrome or Chromium on a worker, driven over the DevTools
Protocol, its profiles kept in the plugin's data folder and its extensions loaded each time a profile
opens.

Without a browser: where it is announced, what it refuses, the key chords, the store's CRX format (a
made-up CRX: the store's id is kept by writing its key into the manifest, and _metadata is dropped).
With the Chrome or Chromium installed on this machine (skipped where there is none): a headless browser
over the real link from a real hub, driving a local test page; its stream is its log and closing the
stream closes the browser; a profile keeps what a page stored; an extension kept in the profile loads
again at every open; one that asks for user scripts gets Chrome's switch and starts with it active. The
headed run on a real Wayland desktop, Tampermonkey and Claude for Chrome from the store: the pull request
(they need a screen and the network).

Passwords (cutover brief B2): Chrome's offer to save passwords is off in every profile, new or made before
(its Preferences, written before each start); a password typed by vault name (`secret:<name>`) reaches
the page and nowhere else: not a reply, the stream log, the hub's files (its journal), the worker's files
(the profile's Login Data), nor a picture of the field.

Page events (cutover brief B3): what a watch takes for each kind; how events cut addresses. With a real
Chrome: a watch's stream over the real link for a response, an element, a download, across a reload and
until its tab closes, with the matched thing only when cut asked for it; a standing watch as a persistent
job whose events wake another job, paused, un-paused, and kept going across the browser closing."""

import asyncio
import base64
import hashlib
import http.server
import io
import json
import os
import pathlib
import re
import shutil
import sys
import threading
import sqlite3
import types
import zipfile

import pytest

import test_default_plugins
from rook_hub import Hub
from test_default_plugins import DEFAULTS, Rig, until

SOURCE = (DEFAULTS / "browser" / "worker.py").read_text()
CAPS = ["browser.click", "browser.close", "browser.eval", "browser.extension.action", "browser.extension.install",
        "browser.extension.list", "browser.extension.remove", "browser.goto", "browser.open", "browser.press",
        "browser.read", "browser.screenshot", "browser.scroll", "browser.select", "browser.sessions",
        "browser.snapshot", "browser.tab", "browser.tabs", "browser.type", "browser.unwatch", "browser.wait",
        "browser.watch"]
CHROME = next((shutil.which(n) for n in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser",
                                          "chrome") if shutil.which(n)), None)
real_chrome = pytest.mark.skipif(CHROME is None, reason="no Chrome or Chromium on this machine")


def part(data, config=None, java=None):
    """The worker part, run as a worker runs it: WORKER as the worker gives it, `java` as Chaquopy's."""
    saved = sys.modules.pop("java", None)
    if java is not None:
        sys.modules["java"] = java
    try:
        namespace = {"WORKER": types.SimpleNamespace(config=config or {}, data=pathlib.Path(data), name="box",
                                                     hub_url="http://hub")}
        exec(compile(SOURCE, "browser", "exec"), namespace)
        return namespace
    finally:
        sys.modules.pop("java", None)
        if saved is not None:
            sys.modules["java"] = saved


def refused(namespace, cap, args):
    with pytest.raises(ValueError) as e:
        asyncio.run(namespace["_caps"]()[cap].handler(args))
    return str(e.value)


# ------------------------------------------------------------------ where it is announced

def test_announced_where_a_chrome_is_found_each_cap_with_a_one_line_description_and_a_schema(tmp_path, monkeypatch):
    fake = tmp_path / "bin" / "chromium"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent))
    caps = part(tmp_path)["CAPS"]
    assert sorted(caps) == CAPS
    for name, cap in caps.items():
        assert cap.description and "\n" not in cap.description, name
        assert cap.schema["type"] == "object" and cap.schema["additionalProperties"] is False, name
    assert sorted(n for n, c in caps.items() if c.opens_stream) == ["browser.open", "browser.watch"]   # the browser, a watch
    # The worker config names one off PATH.
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert part(tmp_path)["CAPS"] == {}
    assert sorted(part(tmp_path, config={"chrome": str(fake)})["CAPS"]) == CAPS


def test_not_announced_on_the_android_app(tmp_path, monkeypatch):
    fake = tmp_path / "chromium"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert part(tmp_path, java=types.ModuleType("java"))["CAPS"] == {}


# ------------------------------------------------------------------ what it refuses, with no browser

def test_a_cap_on_a_session_that_is_not_open_says_how_to_open_it(tmp_path):
    ns = part(tmp_path)
    said = refused(ns, "browser.snapshot", {"session": "shop"})
    assert "not open on this worker" in said and "browser.open {session: 'shop'}" in said
    assert "takes no argument colour" in refused(ns, "browser.click", {"target": "e1", "colour": "red"})
    assert "names the profile's folder" in refused(ns, "browser.tabs", {"session": "../escape"})
    assert "names the profile's folder" in refused(ns, "browser.tabs", {"session": ".hidden"})


def test_without_a_chrome_open_says_what_to_install(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    ns = part(tmp_path)

    class Stream:
        pass
    with pytest.raises(ValueError) as e:
        asyncio.run(ns["_caps"]()["browser.open"].handler({}, Stream()))
    assert "no Chrome or Chromium is installed" in str(e.value) and "chrome" in str(e.value)


def test_headed_with_no_screen_asks_for_headless_rather_than_hiding_it(tmp_path, monkeypatch):
    fake = tmp_path / "chromium"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    ns = part(tmp_path)
    ns["Path"] = lambda p, _real=pathlib.Path: _real(tmp_path / "no-x" if p == "/tmp/.X11-unix" else p)
    assert ns["_display"]() == (None, None, None)
    with pytest.raises(ValueError) as e:
        asyncio.run(ns["Browser"].start("default", False, None))
    assert "no screen" in str(e.value) and "headless: true" in str(e.value)


def test_a_wayland_socket_is_found_when_the_worker_was_started_outside_the_session(tmp_path, monkeypatch):
    import socket
    run = tmp_path / "run"
    run.mkdir()
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(run / "wayland-0"))
    (run / "wayland-0.lock").write_text("")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    try:
        env, where, platform = part(tmp_path)["_display"]()
    finally:
        listener.close()
    assert (where, platform, env["WAYLAND_DISPLAY"]) == ("wayland-0", "wayland", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":7")
    assert part(tmp_path)["_display"]()[1:] == (":7", "x11")


def test_keys_and_chords(tmp_path):
    chord = part(tmp_path)["_chord"]
    assert chord("Enter") == (0, "Enter", "Enter", 13, "\r")
    assert chord("Control+A") == (2, "a", "KeyA", 65, "")
    assert chord("Shift+a") == (8, "A", "KeyA", 65, "A")
    assert chord("ctrl+shift+Tab")[:4] == (10, "Tab", "Tab", 9)
    assert chord("esc")[1] == "Escape" and chord("PageDown")[3] == 34 and chord("F5")[3] == 116
    assert chord("+") == (0, "+", "", 0, "+") and chord("Control++")[:2] == (2, "+")
    with pytest.raises(ValueError, match="not a modifier"):
        chord("Hyper+A")
    with pytest.raises(ValueError, match="not a key"):
        chord("Banana")


def test_addresses_and_cutting(tmp_path):
    ns = part(tmp_path)
    assert ns["_url"]("example.com/a") == "https://example.com/a"
    assert ns["_url"]("localhost:8000/x") == "http://localhost:8000/x"
    assert ns["_url"]("127.0.0.1:9/") == "http://127.0.0.1:9/"
    assert ns["_url"]("chrome://extensions") == "chrome://extensions"
    assert ns["_url"]("about:blank") == "about:blank"
    text = "\n".join(f"line {i}" for i in range(100))
    part_, after = ns["_cut"](text, 0, 50)
    assert part_.endswith("\n") and after == len(part_)
    assert ns["_cut"](text, 0, 0) == (text, None)
    assert ns["_cut"](text, after, 0)[0] == text[after:]


# ------------------------------------------------------------------ the store's CRX

def _field(number, data):
    def varint(n):
        out = b""
        while True:
            out += bytes([(n & 0x7F) | (0x80 if n > 0x7F else 0)])
            n >>= 7
            if not n:
                return out
    return varint(number << 3 | 2) + varint(len(data)) + data


def made_up_crx(files, key=b"a made-up public key", other=b"the store's own key"):
    """A CRX3 as the store sends one: two key proofs, the signed header naming the extension's id."""
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    crx_id = hashlib.sha256(key).digest()[:16]
    header = (_field(2, _field(1, other) + _field(2, b"sig")) + _field(2, _field(1, key) + _field(2, b"sig"))
              + _field(10000, _field(1, crx_id)))
    return b"Cr24" + (3).to_bytes(4, "little") + len(header).to_bytes(4, "little") + header + blob.getvalue()


def test_a_store_crx_unpacks_keeping_its_id(tmp_path):
    ns = part(tmp_path)
    key = b"a made-up public key"
    crx = made_up_crx({"manifest.json": '{\n  "manifest_version": 3, "name": "__MSG_n__", "version": "2.1",\n'
                                        '  "default_locale": "en", "permissions": ["userScripts"]\n}',
                       "_locales/en/messages.json": '{"n": {"message": "Made Up"}}',
                       "_metadata/verified_contents.json": "[]", "bg.js": ""})
    ident, got, blob = ns["_crx"](crx)
    assert ident == ns["_ext_id"](key) and got == key
    folder = tmp_path / "ext"
    folder.mkdir()
    ns["_unzip"](blob, folder)
    ns["_with_key"](folder, key)
    ns["_settle"](folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    assert base64.b64decode(manifest["key"]) == key and manifest["version"] == "2.1"
    assert ns["_folder_id"](folder) == ident                       # Chrome's id for it is the store's
    assert not (folder / "_metadata").exists() and (folder / "_locales").exists()
    assert ns["_ext_name"](folder, manifest) == "Made Up" and ns["_wants_user_scripts"](manifest)
    with pytest.raises(ValueError, match="not a CRX"):
        ns["_crx"](b"PK\x03\x04 a zip")


def test_a_keyless_extension_is_named_by_its_folder_as_chrome_names_it(tmp_path):
    ns = part(tmp_path)
    folder = tmp_path / "ext"
    folder.mkdir()
    (folder / "manifest.json").write_text('{"manifest_version": 3, "name": "x", "version": "1"}')
    path = str(folder.resolve()).encode()
    assert ns["_folder_id"](folder) == "".join("abcdefghijklmnop"[b >> 4] + "abcdefghijklmnop"[b & 15]
                                               for b in hashlib.sha256(path).digest()[:16])


def test_store_ids_and_addresses(tmp_path):
    store_id = part(tmp_path)["_store_id"]
    tm = "dhdgffkkebhmkfjojejmpbldmpobfkfo"
    assert store_id(tm) == tm
    assert store_id(f"https://chromewebstore.google.com/detail/tampermonkey/{tm}") == tm
    assert store_id(f"https://chrome.google.com/webstore/detail/{tm}?hl=en") == tm
    with pytest.raises(ValueError, match="not a Chrome Web Store id"):
        store_id(f"https://example.com/{tm}")


def test_a_zip_entry_outside_its_folder_is_refused(tmp_path):
    ns = part(tmp_path)
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        z.writestr("../evil.js", "")
    (tmp_path / "in").mkdir()
    with pytest.raises(ValueError, match="outside its folder"):
        ns["_unzip"](blob.getvalue(), tmp_path / "in")
    assert not (tmp_path / "evil.js").exists()


# ------------------------------------------------------------------ a real Chrome

PAGE = """<!doctype html><title>Rook test page</title><h1>Test form</h1><p>Some text to read.</p>
<form action="/done.html"><label for="n">Name</label><input id="n" name="n">
<label>Password <input type="password" name="p"></label>
<select name="c"><option value="r">Red</option><option value="g">Green</option></select>
<button>Send</button></form><a href="/done.html" target="_blank">Open in new tab</a>
<script>localStorage.visits = String(Number(localStorage.visits || 0) + 1)</script>"""


@pytest.fixture
def site(tmp_path):
    """A local test page server: its address."""
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text(PAGE)
    (root / "done.html").write_text("<!doctype html><title>Done</title><main><h1>Thanks</h1><p>Received.</p></main>")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def extension(folder, manifest, **files):
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(dict({"manifest_version": 3, "version": "1.0"}, **manifest)))
    for name, text in files.items():
        (folder / name).write_text(text)
    return folder


@real_chrome
def test_a_real_browser_over_the_real_link(tmp_path, site):
    asyncio.run(asyncio.wait_for(real_browser(tmp_path, site), 120))


async def real_browser(tmp_path, site):
    async with Rig(tmp_path) as rig:
        await until(lambda: "browser.open" in rig.announced(), timeout=20)
        opened = await rig.call("browser.open", session="t1", headless=True, url=site + "/index.html")
        assert opened["type"] == "stream_open", opened
        stream = opened["stream"]
        assert "Rook test page" in opened["description"] and "closing it closes the browser" in opened["description"]

        snap = await rig.ok("browser.snapshot", session="t1")
        assert snap["title"] == "Rook test page" and snap["refs"] == 5
        lines = snap["snapshot"].splitlines()
        assert lines[:3] == ["# Test form", "Some text to read.", '[e1] textbox "Name"']
        assert '[e2] password "Password"' in lines and '[e4] button "Send"' in lines
        await rig.ok("browser.type", session="t1", target="e1", text="Ada")
        await rig.ok("browser.type", session="t1", target="e2", text="not-a-real-password")
        assert (await rig.ok("browser.select", session="t1", target="e3", option="Green"))["selected"] == ["g"]
        again = (await rig.ok("browser.snapshot", session="t1"))["snapshot"]
        assert '[e1] textbox "Name" value="Ada"' in again and '[e2] password "Password" value="***"' in again

        # A click that opens a tab makes it current; a submit waits for the page it loads.
        popped = await rig.ok("browser.click", session="t1", target="text=Open in new tab")
        assert popped["title"] == "Done" and popped["tab"] == 1
        await rig.ok("browser.tab", session="t1", index=0)
        sent = await rig.ok("browser.click", session="t1", target="text=Send", snapshot=True)
        assert sent["title"] == "Done" and "n=Ada" in sent["url"] and "Received." in sent["snapshot"]
        assert (await rig.ok("browser.goto", session="t1", url="back"))["title"] == "Rook test page"
        assert (await rig.ok("browser.read", session="t1", max_chars=9))["next_offset"] == 9
        assert (await rig.ok("browser.eval", session="t1", js="() => 6 * 7"))["value"] == 42
        assert (await rig.ok("browser.eval", session="t1", js="fetch('/done.html').then(r => r.status)"))["value"] == 200
        assert (await rig.ok("browser.wait", session="t1", text="Test form"))["waited"] >= 0
        assert "not yet after 0.3 s" in (await rig.refused("browser.wait", session="t1", text="never", timeout=0.3))["message"]
        assert "matches 0 elements" in (await rig.refused("browser.click", session="t1", target="text=Nothing"))["message"]
        shot = await rig.ok("browser.screenshot", session="t1")
        assert shot["mime"] == "image/png" and "data" not in shot
        assert pathlib.Path(shot["path"]).read_bytes()[:4] == b"\x89PNG"
        listed = (await rig.ok("browser.sessions"))["sessions"]
        assert listed == [{"session": "t1", "open": True, "extensions": 0, "url": listed[0]["url"], "tabs": 2,
                           "headless": True}]

        # The stream is the browser's log: what was done, never what was typed.
        log = await rig.output(stream, "click [e4]")
        assert "type 3 characters into e1" in log and "not-a-real-password" not in log and "Ada" not in log

        # Closing the stream closes the browser: its Chrome ends, and its caps say it is not open.
        chrome = [line.split()[0] for line in os.popen("pgrep -af -- --user-data-dir=").read().splitlines()
                  if str(tmp_path) in line and "--type=" not in line]
        assert len(chrome) == 1, chrome
        await rig.hub.streams.close(stream, "done", user=rig.alice)
        await until(lambda: gone(int(chrome[0])), timeout=20)
        assert "not open on this worker" in (await rig.refused("browser.tabs", session="t1"))["message"]
        assert (await rig.ok("browser.sessions"))["sessions"][0]["open"] is False

        # The profile is kept: the page's own storage is there the next time it opens.
        reopened = await rig.call("browser.open", session="t1", headless=True, url=site + "/index.html")
        assert reopened["type"] == "stream_open"
        assert (await rig.ok("browser.eval", session="t1", js="localStorage.visits"))["value"] == "2"   # 1 at first, back came from the cache
        assert (await rig.ok("browser.close", session="t1"))["closed"] == ["t1"]
        await until(lambda: closed(rig, reopened["stream"]), timeout=20)


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:                                       # a zombie no one has reaped yet counts as gone
        return pathlib.Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].startswith("Z")
    except OSError:
        return True


def closed(rig, stream):
    with rig.hub._lock:
        return rig.hub.streams._row(stream)["closed_at"] is not None


@real_chrome
def test_extensions_kept_in_the_profile_load_at_every_open(tmp_path, site):
    asyncio.run(asyncio.wait_for(extensions(tmp_path, site), 180))


async def extensions(tmp_path, site):
    ns = part(tmp_path / "data")
    caps = ns["CAPS"]
    content = extension(tmp_path / "src" / "content", {
        "name": "Rook test content script",
        "content_scripts": [{"matches": ["http://127.0.0.1/*"], "js": ["cs.js"]}]},
        **{"cs.js": "document.documentElement.setAttribute('data-cs', 'ran')"})
    scripts = extension(tmp_path / "src" / "scripts", {
        "name": "Rook test user scripts", "permissions": ["userScripts"], "host_permissions": ["http://127.0.0.1/*"],
        "background": {"service_worker": "bg.js"}},
        **{"bg.js": """
async function register() {
  if (!chrome.userScripts) return;
  await chrome.userScripts.unregister();
  await chrome.userScripts.register([{id: 'rook', matches: ['http://127.0.0.1/*'],
    js: [{code: "document.documentElement.setAttribute('data-us', 'ran')"}]}]);
}
chrome.runtime.onInstalled.addListener(register);
chrome.runtime.onStartup.addListener(register);"""})

    class Stream:
        def __init__(self):
            self.open, self.sent, self.input = True, [], asyncio.Queue()

        async def send(self, data):
            self.sent.append(data)

        async def read(self):
            return await self.input.get()

        async def close(self, exit_code=None):
            if self.open:
                self.open = False
                self.input.put_nowait(None)

    async def call(cap, **args):
        return await caps[cap].handler(dict(args, session="ext"))

    # Installed while the profile is closed: kept, loaded when it opens.
    first = await call("browser.extension.install", path=str(content))
    assert first["loaded"] is False and first["name"] == "Rook test content script"
    for round_ in range(2):          # and again after a restart, with the same ids
        stream = Stream()
        await caps["browser.open"].handler({"session": "ext", "headless": True}, stream)
        if round_ == 0:
            second = await call("browser.extension.install", path=str(scripts))
            assert second["loaded"] is True and second["user_scripts"] is True
        listed = {e["name"]: e for e in (await call("browser.extension.list"))["extensions"]}
        assert listed["Rook test content script"]["id"] == first["id"] and listed["Rook test content script"]["loaded"]
        assert listed["Rook test user scripts"]["loaded"] and listed["Rook test user scripts"]["user_scripts"]
        await asyncio.sleep(1)       # the user scripts extension's worker registers its script
        await call("browser.goto", url=site + "/index.html")
        await call("browser.wait", js="document.documentElement.getAttribute('data-cs') === 'ran'", timeout=20)
        await call("browser.wait", js="document.documentElement.getAttribute('data-us') === 'ran'", timeout=20)
        await stream.close()                       # its stream closing closes the browser
        await until(lambda: "ext" not in ns["_browsers"], timeout=20)

    removed = await call("browser.extension.remove", id=first["id"])
    assert removed["removed"] == first["id"]
    assert [e["name"] for e in (await call("browser.extension.list"))["extensions"]] == ["Rook test user scripts"]


# ------------------------------------------------------------------ passwords (cutover brief B2)

def test_every_profile_gets_chromes_offer_to_save_passwords_off_before_it_starts(tmp_path):
    no_passwords = part(tmp_path)["_no_passwords"]
    prefs = tmp_path / "chrome" / "Default" / "Preferences"
    no_passwords(tmp_path / "chrome")                       # a new profile: Chrome has written nothing yet
    assert json.loads(prefs.read_text()) == {"credentials_enable_service": False,
                                             "profile": {"password_manager_leak_detection": False}}
    # One made before (by 0.1.0, or turned on in the window since): Chrome's other settings stay as they were.
    prefs.write_text(json.dumps({"credentials_enable_service": True, "homepage": "about:blank",
                                 "profile": {"name": "Person 1", "password_manager_leak_detection": True}}))
    no_passwords(tmp_path / "chrome")
    assert json.loads(prefs.read_text()) == {"credentials_enable_service": False, "homepage": "about:blank",
                                             "profile": {"name": "Person 1", "password_manager_leak_detection": False}}
    prefs.write_text("{not json")                           # one Chrome could not read either
    no_passwords(tmp_path / "chrome")
    assert json.loads(prefs.read_text())["credentials_enable_service"] is False
    assert sorted(p.name for p in prefs.parent.iterdir()) == ["Preferences"]


LOGIN = """<!doctype html><title>Sign in</title><h1>Sign in</h1>
<form method="post" action="/signed-in"><label>Email <input name="user" autocomplete="username"></label>
<label>Password <input id="pw" type="password" name="pass"></label>
<label><input type="checkbox" onclick="pw.type = this.checked ? 'text' : 'password'"> Show password</label>
<button>Sign in</button></form>"""


@pytest.fixture
def login_site(tmp_path):
    """A local sign-in page that keeps what was posted to it: (its address, the posts)."""
    posts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self._send(LOGIN if self.path == "/" else "<!doctype html><title>Welcome</title><p>Signed in.</p>")

        def do_POST(self):
            posts.append(self.rfile.read(int(self.headers.get("content-length", 0))).decode())
            self.send_response(303)
            self.send_header("Location", "/welcome")
            self.end_headers()

        def _send(self, text):
            body = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", posts
    server.shutdown()


def holding(folder, value):
    """Every file under `folder` with `value` in it (as UTF-8 or as UTF-16, as Chrome keeps some text)."""
    wanted = (value.encode(), value.encode("utf-16-le"))
    return [str(p) for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
            and any(w in p.read_bytes() for w in wanted)]


@real_chrome
def test_a_password_typed_by_vault_name_reaches_the_page_and_nothing_else(tmp_path, login_site, monkeypatch):
    monkeypatch.setattr(test_default_plugins, "Hub", lambda data: Hub(data, vault_key_file=tmp_path / "keys" / "vault.key"))
    asyncio.run(asyncio.wait_for(vault_sign_in(tmp_path, *login_site), 120))


async def vault_sign_in(tmp_path, site, posts):
    password, other = "made-up-Pw-4417-a", "made-up-Pw-9925-b"     # throwaway values, the same length
    async with Rig(tmp_path) as rig:
        await until(lambda: "browser.open" in rig.announced(), timeout=20)
        for name, value in (("site-pw", password), ("other-pw", other)):     # as a person adds them on Secrets
            made = await rig.hub.call("hub", "secret.create", {"scope": f"worker:{rig.guid}", "name": name,
                                                               "value": value}, "a throwaway secret", user=rig.alice)
            assert made["type"] == "result", made
        replies = []

        async def ok(cap, **args):
            replies.append(await rig.ok(cap, **args))
            return replies[-1]
        opened = await rig.call("browser.open", session="signin", headless=True, url=site + "/")
        assert opened["type"] == "stream_open", opened
        snap = (await ok("browser.snapshot", session="signin"))["snapshot"]
        assert '[e1] textbox "Email"' in snap and '[e2] password "Password"' in snap and '[e4] button "Sign in"' in snap

        # A name the vault does not have is refused at the hub: nothing reaches the worker.
        missing = await rig.refused("browser.type", session="signin", target="e2", text="secret:no-such-pw")
        assert missing["code"] == "unknown_secret"

        # A picture of the field is the same whichever password is in it: Chrome draws dots.
        async def picture(target, text):
            await ok("browser.type", session="signin", target=target, text=text)
            await ok("browser.eval", session="signin", js="document.activeElement.blur()")
            shot = await ok("browser.screenshot", session="signin", target=target, path=str(tmp_path / "shot.png"))
            return pathlib.Path(shot["path"]).read_bytes()
        assert await picture("e2", "secret:other-pw") == await picture("e2", "secret:site-pw")
        assert await picture("e1", "ada@example.test") != await picture("e1", "bob@example.test")   # it does see text

        # A page that shows the password as text ("Show password") still gets *** in a snapshot.
        await ok("browser.click", session="signin", target="text=Show password")
        assert (await ok("browser.eval", session="signin", js="pw.type"))["value"] == "text"
        assert '[e2] textbox "Password" value="***"' in (await ok("browser.snapshot", session="signin"))["snapshot"]
        await ok("browser.click", session="signin", target="text=Show password")

        # Signed in: the page got the vault's value.
        done = await ok("browser.type", session="signin", target="e2", text="secret:site-pw", submit=True, snapshot=True)
        assert done["title"] == "Welcome" and "Signed in." in done["snapshot"]
        assert posts[-1] == f"user=bob%40example.test&pass={password}"

        log = await rig.output(opened["stream"], "type a secret into e2 and Enter")
        assert "type 16 characters into e1" in log and log.count("type a secret into e2") == 3
        assert (await ok("browser.close", session="signin"))["closed"] == ["signin"]
        await until(lambda: closed(rig, opened["stream"]), timeout=20)
        await until(lambda: not [line for line in os.popen("pgrep -af -- --user-data-dir=").read().splitlines()
                                 if str(tmp_path) in line], timeout=20)      # Chrome has written its files and gone

        # Nowhere else: the replies, the stream log, the hub's files (its journal and stream recordings),
        # the worker's files (the profile: Login Data, Preferences, sessions, cache).
        for value in (password, other):
            assert value not in json.dumps(replies) and value not in log
            assert holding(tmp_path / "hub", value) == [] and holding(tmp_path / "box", value) == []
        profile = next((tmp_path / "box").rglob("profiles/signin/chrome"))
        assert json.loads((profile / "Default" / "Preferences").read_text())["credentials_enable_service"] is False
        logins = sqlite3.connect(f"file:{profile / 'Default' / 'Login Data'}?mode=ro", uri=True)
        try:
            assert logins.execute("SELECT count(*) FROM logins").fetchone() == (0,)
            assert logins.execute("SELECT count(*) FROM stats").fetchone() == (0,)    # not even the username
        finally:
            logins.close()


# ------------------------------------------------------------------ page events (cutover brief B3)

def test_a_watch_takes_what_its_kind_needs_and_nothing_else(tmp_path):
    ns = part(tmp_path)
    run = lambda args: asyncio.run(ns["watch"](args, None))       # noqa: E731
    for args, said in (({"on": "page"}, "on must be one of response, websocket, element, console, error, navigate, "
                                        "tab, dialog, download, js"),
                       ({"on": "console", "target": "#x"}, "browser.watch takes no argument target; it takes session, "
                                                           "on, label, cut, page, text, level, tab"),
                       ({"on": "download", "tab": 1}, "takes no argument tab"),
                       ({"on": "element", "tab": 0, "page": "x.example"}, "take tab or page, not both"),
                       ({"on": "element", "page": " "}, "page must not be blank"),
                       # A page does not open a browser: one-off browser.watch still needs it open (brief B5).
                       ({"on": "element", "page": "x.example"}, "the browser 'default' is not open"),
                       ({"on": "element"}, "the browser 'default' is not open")):
        with pytest.raises(ValueError, match=re.escape(said)):
            run(args)
    found = ns["_pattern"]({"url": "*/api/export*"}, "url")
    assert found.search("https://shop.example/api/export?id=3") and not found.search("https://shop.example/api/other")
    assert ns["_pattern"]({"text": "new*message"}, "text").search("a new chat message") is not None
    assert ns["_pattern"]({}, "text") is None
    bare = ns["_bare"]
    assert bare("https://ann:pw@shop.example:8443/a/b?token=x#frag") == "https://shop.example:8443/a/b"
    assert bare("wss://chat.example/socket?key=zzz") == "wss://chat.example/socket"
    assert bare("data:text/html,<p>private</p>") == "data:" and bare("about:blank") == "about:blank"
    # How a watch's page is matched to a tab (brief B5): no fragment, a bare origin with its "/".
    key = ns["_page_key"]
    assert key("https://chat.example") == "https://chat.example/" and key("https://a.example/x#top") == "https://a.example/x"
    assert key("https://chat.example/app/inbox?u=1").startswith(key(ns["_url"]("chat.example")))
    assert all(ns["_blank"](u) for u in ("about:blank", "", "chrome://newtab/", "chrome-error://chromewebdata/"))
    assert not ns["_blank"]("https://chat.example/")


WATCH_PAGE = """<!doctype html><title>Watch page</title><h1>Build</h1>
<div id="status" class="build-status">passing</div><ul id="msgs"></ul>
<button onclick="fetch('/export.json?token=made-up-token').then(r => r.text()).then(() => document.title = 'exported')">Export</button>
<a href="/report.csv" download>Download report</a>
<script>
window.say = (t) => { const li = document.createElement('li'); li.className = 'msg'; li.textContent = t; msgs.append(li); };
window.red = () => { localStorage.red = '1'; paint(); };
function paint() { if (localStorage.red) document.getElementById('status').textContent = 'failed'; }
paint();
</script>"""
BODY = "made-up-body-7731"


@pytest.fixture
def watch_site(tmp_path):
    root = tmp_path / "watch-site"
    root.mkdir()
    (root / "index.html").write_text(WATCH_PAGE)
    (root / "export.json").write_text(json.dumps({"rows": 42, "note": BODY}))
    (root / "report.csv").write_text("a,b\n1,2\n")
    (root / "other.html").write_text("<!doctype html><title>Other</title><p>Someone is using this tab.</p>")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def downloads_into(tmp_path, session):
    """The test profile downloads into a folder of the test's own, never the person's Downloads."""
    folder = tmp_path / "downloads"
    folder.mkdir(exist_ok=True)
    prefs = tmp_path / "box" / "plugins" / "browser" / "profiles" / session / "chrome" / "Default" / "Preferences"
    prefs.parent.mkdir(parents=True, exist_ok=True)
    prefs.write_text(json.dumps({"download": {"default_directory": str(folder), "prompt_for_download": False}}))
    return folder


async def events(rig, stream, until_text):
    return [json.loads(line) for line in (await rig.output(stream, until_text, timeout=20)).splitlines()]


@real_chrome
def test_page_events_over_the_real_link(tmp_path, watch_site):
    asyncio.run(asyncio.wait_for(page_events(tmp_path, watch_site), 120))


async def page_events(tmp_path, site):
    async with Rig(tmp_path) as rig:
        await until(lambda: "browser.watch" in rig.announced(), timeout=20)
        folder = downloads_into(tmp_path, "w")
        opened = await rig.call("browser.open", session="w", headless=True, url=site + "/index.html")
        assert opened["type"] == "stream_open", opened

        assert "takes no argument target" in (await rig.refused("browser.watch", session="w", on="console",
                                                                target="#x"))["message"]
        assert "js fails in the page now" in (await rig.refused("browser.watch", session="w", on="js",
                                                                js="no_such_thing.x"))["message"]

        async def watch(**args):
            reply = await rig.call("browser.watch", session="w", **args)
            assert reply["type"] == "stream_open", reply
            return reply["stream"]
        plain = await watch(on="response", url="*/export.json")
        cut = await watch(on="response", url="*/export.json", cut=100)
        chat = await watch(on="element", target=".msg", label="chat")
        done = await watch(on="download", cut=40)

        await rig.ok("browser.click", session="w", target="text=Export")
        await rig.ok("browser.eval", session="w", js="say('hello there')")
        await rig.ok("browser.click", session="w", target="text=Download report")

        # Small by default: what fired, where, when; no body, no query string (it held a token).
        first, event = (await events(rig, plain, '"status": 200'))[:2]
        assert first == {"watching": first["watching"], "on": "response", "session": "w", "tab": 0}
        assert event == {"watch": first["watching"], "on": "response", "session": "w", "tab": 0,
                         "url": site + "/index.html", "at": event["at"], "request": site + "/export.json",
                         "method": "GET", "status": 200}
        # The matched thing only when asked for: the body, cut.
        assert BODY in (await events(rig, cut, BODY))[1]["cut"]
        said = (await events(rig, chat, "appeared"))[1]
        assert said["label"] == "chat" and said["state"] == "appeared" and "cut" not in said
        got = (await events(rig, done, "completed"))[1]
        assert got["state"] == "completed" and got["cut"] == "report.csv" and got["download"] == site + "/report.csv"
        assert (folder / "report.csv").read_text() == "a,b\n1,2\n"

        # A reload keeps the watch; what was there before is not new, a message after it is.
        await rig.ok("browser.goto", session="w", url="reload")
        await rig.ok("browser.eval", session="w", js="say('after the reload')")
        lines = await events(rig, chat, "appeared\"}\n{")
        assert [line.get("state") for line in lines[1:]] == ["appeared", "appeared"]

        # browser.unwatch by label: its stream's last line says so, and it closes.
        assert (await rig.ok("browser.unwatch", session="w", watch="chat"))["ended"] == [lines[0]["watching"]]
        assert (await events(rig, chat, "browser.unwatch"))[-1]["ended"] == "browser.unwatch"
        await until(lambda: closed(rig, chat), timeout=20)

        # A watch on a tab ends when the tab closes; the rest end with the browser.
        await rig.ok("browser.goto", session="w", url=site + "/index.html", new_tab=True)
        errors = await watch(on="error")
        await rig.ok("browser.close", session="w", tab=1)
        lines = await events(rig, errors, "ended")
        assert lines[-1] == {"ended": "its tab closed", "watch": lines[0]["watching"], "fired": 0}
        await rig.ok("browser.close", session="w")
        assert (await events(rig, plain, "ended"))[-1]["ended"] == "browser.close"
        await until(lambda: all(closed(rig, s) for s in (plain, cut, done, errors, opened["stream"])), timeout=20)

        # The body went only where it was asked for: the one stream that cut it, nowhere in the journal.
        with rig.hub._lock:
            journal = json.dumps([dict(r) for r in rig.hub._db.execute("SELECT * FROM journal")])
        assert BODY not in journal and "made-up-token" not in journal
        assert BODY not in await rig.output(plain, "ended") and "made-up-token" not in await rig.output(cut, "ended")


@real_chrome
def test_a_standing_watch_is_a_persistent_job_that_wakes_another(tmp_path, watch_site):
    asyncio.run(asyncio.wait_for(standing_watch(tmp_path, watch_site), 240))


def watch_streams(rig, label):
    """The worker watch streams labelled `label`: (moniker, open), oldest first."""
    with rig.hub._lock:
        return [(r["moniker"], r["closed_at"] is None) for r in rig.hub._db.execute(
            "SELECT * FROM streams WHERE title LIKE ? ORDER BY opened_at", (f"Watch w% '{label}' on browser%",))]


def browser_streams(rig, session):
    """The browser.open streams of `session`: (title, description, open), oldest first."""
    with rig.hub._lock:
        return [(r["title"], r["description"], r["closed_at"] is None) for r in rig.hub._db.execute(
            "SELECT * FROM streams WHERE cap = 'browser.open' AND (title = ? OR title LIKE ?) ORDER BY opened_at",
            (f"Browser {session}", f"Browser {session}, for %"))]


def fired(rig, name):
    with rig.hub._lock:
        rows = [json.loads(r["result"]) for r in rig.hub._db.execute("SELECT result FROM journal WHERE kind = 'event'")]
    return [e["payload"] for e in rows if e.get("event") == name]


async def standing_watch(tmp_path, site):
    """Brief B5: a standing watch opens its browser from a cold start, goes to its page and fires; the browser
    closing brings it back; pausing leaves no watch behind (and the browser open); un-paused it watches its
    own tab again; deleted it ends for good."""
    async with Rig(tmp_path) as rig:
        hub = rig.hub
        await until(lambda: "browser.watch" in rig.announced(), timeout=20)

        async def hub_cap(cap, **args):
            reply = await hub.call("hub", cap, args, "a test", user=rig.alice)
            assert reply["type"] == "result", reply
            return reply["result"]
        assert (await rig.ok("browser.sessions"))["sessions"] == []         # a cold start: no browser, no profile

        # The watch, made as a persistent job (headless: this test has no one to show a window to); and the
        # job its events wake.
        keep = (await hub_cap("job.create", title="CI goes red", match={"event": "persistent"},
                              call={"worker": "hub", "cap": "browser.watch.keep",
                                    "args": {"worker": rig.guid, "session": "ci", "label": "ci-red", "headless": True,
                                             "page": site + "/index.html", "on": "element",
                                             "target": ".build-status", "text": "failed"}}))["job"]
        told = (await hub_cap("job.create", title="Say when CI goes red",
                              match={"event": "browser.watch.fired", "payload": {"label": "ci-red"}},
                              call={"worker": "hub", "cap": "event.emit", "args": {"name": "ci.went.red"}}))["job"]
        await until(lambda: [open_ for _, open_ in watch_streams(rig, "ci-red")] == [True], timeout=30)
        listed = {j["moniker"]: j for j in (await hub_cap("job.list"))["jobs"]}[keep["moniker"]]
        assert listed["plugin"] == "browser" and listed["running"]["since"]      # the Jobs page shows it, and since when

        # It opened the browser, as browser.open, on the Streams list saying which watch and job opened it.
        [(title, description, open_)] = browser_streams(rig, "ci")
        assert open_ and title == f"Browser ci, for standing watch 'ci-red', job {keep['moniker']}"
        assert f"Opened for standing watch 'ci-red', job {keep['moniker']}." in description and "headless" in description
        # It went to the page, in the browser's one tab, before the watch began: the page loading is no event.
        tabs = (await rig.ok("browser.tabs", session="ci"))["tabs"]
        assert [t["url"] for t in tabs] == [site + "/index.html"] and tabs[0]["current"]
        first = json.loads((await rig.output(watch_streams(rig, "ci-red")[0][0], "watching")).splitlines()[0])
        assert first["page"] == "the blank tab" and first["tab"] == 0 and first["present"] == 1
        assert fired(rig, "browser.watch.fired") == []

        await rig.ok("browser.eval", session="ci", js="red()")
        await until(lambda: len(fired(rig, "ci.went.red")) == 1, timeout=20)
        event = fired(rig, "browser.watch.fired")[0]
        assert event["label"] == "ci-red" and event["state"] == "appeared" and event["worker"] == rig.guid
        assert "cut" not in event and event["url"] == site + "/index.html"

        # Still red after a reload: nothing new. Green, then red again: once more.
        await rig.ok("browser.goto", session="ci", url="reload")
        await rig.ok("browser.eval", session="ci", js="localStorage.clear()")
        await rig.ok("browser.goto", session="ci", url="reload")
        await rig.ok("browser.eval", session="ci", js="red()")
        await until(lambda: len(fired(rig, "ci.went.red")) == 2, timeout=20)
        assert len(fired(rig, "browser.watch.fired")) == 2

        # The browser closes: the run ends as a failure (the restart pause applies), and the next run opens
        # it again, on the page, and watches.
        fails = lambda: [p for p in fired(rig, "job.fail") if p["job"] == keep["guid"]]      # noqa: E731
        await rig.ok("browser.eval", session="ci", js="localStorage.clear()")
        await rig.ok("browser.close", session="ci")
        await until(lambda: len(fails()) == 1, timeout=20)
        said = fails()[-1]["result"]
        assert said["code"] == "watch_ended" and "ended: browser.close" in said["message"]
        await until(lambda: [o for _, _, o in browser_streams(rig, "ci")] == [False, True], timeout=30)
        await until(lambda: [open_ for _, open_ in watch_streams(rig, "ci-red")] == [False, True], timeout=30)
        assert [t["url"] for t in (await rig.ok("browser.tabs", session="ci"))["tabs"]] == [site + "/index.html"]
        await rig.ok("browser.eval", session="ci", js="red()")
        await until(lambda: len(fired(rig, "ci.went.red")) == 3, timeout=20)

        # Paused: the watch ends on the worker and none is left; the browser stays open (a person may use it).
        await hub_cap("job.pause", job=keep["moniker"])
        await until(lambda: not any(open_ for _, open_ in watch_streams(rig, "ci-red")), timeout=20)
        assert '"ended": "browser.unwatch"' in await rig.output(watch_streams(rig, "ci-red")[-1][0], "ended")
        assert "has no watch 'ci-red'; its watches: none" in (await rig.refused("browser.unwatch", session="ci",
                                                                                 watch="ci-red"))["message"]
        assert [o for _, _, o in browser_streams(rig, "ci")] == [False, True]
        await asyncio.sleep(1.5)                    # more than the restart pause: nothing starts it again
        assert len(watch_streams(rig, "ci-red")) == 2 and len(browser_streams(rig, "ci")) == 2

        # Un-paused: the browser is open, so it is not opened again; the watch takes its own tab again.
        await hub_cap("job.unpause", job=keep["moniker"])
        await until(lambda: [open_ for _, open_ in watch_streams(rig, "ci-red")][-1:] == [True], timeout=20)
        first = json.loads((await rig.output(watch_streams(rig, "ci-red")[-1][0], "watching")).splitlines()[0])
        assert first["page"] == "its tab" and len(browser_streams(rig, "ci")) == 2

        # Deleted: the watch ends for good; the browser is left open, and closed by hand.
        await hub_cap("job.delete", job=keep["moniker"])
        await until(lambda: not any(open_ for _, open_ in watch_streams(rig, "ci-red")), timeout=20)
        await hub_cap("job.delete", job=told["moniker"])
        assert browser_streams(rig, "ci")[-1][2]
        await rig.ok("browser.close", session="ci")
        await until(lambda: not any(o for _, _, o in browser_streams(rig, "ci")), timeout=20)


@real_chrome
def test_a_standing_watch_never_takes_a_tab_in_use(tmp_path, watch_site):
    asyncio.run(asyncio.wait_for(tab_in_use(tmp_path, watch_site), 120))


async def tab_in_use(tmp_path, site):
    """Brief B5: a browser someone opened on another page keeps its stream and its current tab; the standing
    watch's page opens in a new tab behind it. A tab already at the page is watched as it is."""
    async with Rig(tmp_path) as rig:
        hub = rig.hub
        await until(lambda: "browser.watch" in rig.announced(), timeout=20)

        async def hub_cap(cap, **args):
            reply = await hub.call("hub", cap, args, "a test", user=rig.alice)
            assert reply["type"] == "result", reply
            return reply["result"]
        opened = await rig.call("browser.open", session="t", headless=True, url=site + "/other.html")
        assert opened["type"] == "stream_open", opened
        keep = (await hub_cap("job.create", title="Messages", match={"event": "persistent"},
                              call={"worker": "hub", "cap": "browser.watch.keep",
                                    "args": {"worker": rig.guid, "session": "t", "label": "msgs",
                                             "page": site + "/index.html", "on": "element", "target": ".msg"}}))["job"]
        await until(lambda: [open_ for _, open_ in watch_streams(rig, "msgs")] == [True], timeout=30)
        first = json.loads((await rig.output(watch_streams(rig, "msgs")[0][0], "watching")).splitlines()[0])
        assert first["page"] == "a new tab" and first["tab"] == 1
        tabs = (await rig.ok("browser.tabs", session="t"))["tabs"]
        assert [(t["url"], t["current"]) for t in tabs] == [(site + "/other.html", True), (site + "/index.html", False)]
        assert browser_streams(rig, "t") == [("Browser t", opened["description"], True)]     # not opened again, not taken

        # Events come from its tab, though another is current.
        await rig.ok("browser.tab", session="t", index=1)
        await rig.ok("browser.eval", session="t", js="say('hello')")
        await rig.ok("browser.tab", session="t", index=0)
        await until(lambda: len(fired(rig, "browser.watch.fired")) == 1, timeout=20)
        assert fired(rig, "browser.watch.fired")[0]["tab"] == 1

        # Its tab closed: the next run finds no tab of its own or at the page, and makes one again behind.
        await rig.ok("browser.close", session="t", tab=1)
        await until(lambda: [open_ for _, open_ in watch_streams(rig, "msgs")] == [False, True], timeout=30)
        tabs = (await rig.ok("browser.tabs", session="t"))["tabs"]
        assert [(t["url"], t["current"]) for t in tabs] == [(site + "/other.html", True), (site + "/index.html", False)]
        await hub_cap("job.delete", job=keep["moniker"])

        # A one-off watch given page finds the tab already at it, and loads nothing.
        found = await rig.call("browser.watch", session="t", on="error", page=site + "/index.html")
        assert json.loads((await rig.output(found["stream"], "watching")).splitlines()[0])["page"] == "found open"
        assert len((await rig.ok("browser.tabs", session="t"))["tabs"]) == 2
        await rig.ok("browser.close", session="t")
        await until(lambda: closed(rig, found["stream"]), timeout=20)


def test_a_standing_watch_opens_the_browser_only_when_it_is_not_open():
    """Brief B5, the hub part alone: browser.sessions first; browser.open only for a session not open, with
    the job's headless and what opened it; its refusal (no screen) is the run's; a watch that ends by
    itself fails the run."""
    namespace = {}
    exec(compile((DEFAULTS / "browser" / "hub.py").read_text(), "browser-hub", "exec"), namespace)
    caps = {}

    class Plugin:
        def skill(self, *a):
            pass

        def cap(self, name, description, schema):
            return lambda handler: caps.setdefault(name, handler)
    namespace["setup"](Plugin())

    class Call:
        def __init__(self, open_, refuse=None):
            self.open, self.refuse, self.calls, self.emitted = open_, refuse, [], []

        def acting(self):
            return {"token": None, "job": "brave-red-fox"}

        async def call(self, worker, cap, args, why):
            self.calls.append((cap, args))
            if cap == "browser.sessions":
                return {"sessions": [{"session": "ci", "open": self.open}], "chrome": "chrome"}
            if cap == "browser.open" and self.refuse:
                raise namespace["Error"]("cap_failed", self.refuse, "")
            if cap == "browser.watch":
                return {"stream": "s1", "title": "", "description": ""}
            return {"stream": "b1", "title": "", "description": ""}

        async def read(self, stream, position, wait):
            return {"open": False, "entries": []}

        def emit(self, *a):
            self.emitted.append(a)

    args = {"worker": "desk", "session": "ci", "page": "ci.example/builds", "on": "element", "target": ".x"}
    cold = Call(open_=False)
    with pytest.raises(namespace["Error"]) as e:
        asyncio.run(caps["browser.watch.keep"](cold, dict(args, headless=True)))
    assert e.value.message["code"] == "watch_ended"
    assert cold.calls == [
        ("browser.sessions", {}),
        ("browser.open", {"session": "ci", "headless": True, "opened_for": "standing watch 'brave-red-fox', job brave-red-fox"}),
        ("browser.watch", {"session": "ci", "page": "ci.example/builds", "on": "element", "target": ".x",
                           "label": "brave-red-fox"})]
    warm = Call(open_=True)
    with pytest.raises(namespace["Error"]):
        asyncio.run(caps["browser.watch.keep"](warm, dict(args, label="ci")))
    assert [cap for cap, _ in warm.calls] == ["browser.sessions", "browser.watch"]
    no_screen = "this worker has no screen to show a browser on"
    dark = Call(open_=False, refuse=no_screen)
    with pytest.raises(namespace["Error"], match=no_screen):
        asyncio.run(caps["browser.watch.keep"](dark, args))
    assert [cap for cap, _ in dark.calls] == ["browser.sessions", "browser.open"]
    assert "headless" not in dark.calls[1][1]

    # Stopped (paused, deleted) while the worker is still starting the watch: once it has, it is ended there
    # by its label, so no watch is left behind.
    class Slow(Call):
        def __init__(self):
            super().__init__(open_=True)
            self.gate, self.later_ = asyncio.Event(), []

        async def call(self, worker, cap, args, why):
            if cap == "browser.watch":
                self.calls.append((cap, args))
                await self.gate.wait()
                return {"stream": "s1", "title": "", "description": ""}
            return await super().call(worker, cap, args, why)

        def later(self, key, fn):
            self.later_.append(asyncio.ensure_future(fn()))

    async def stop_while_starting():
        slow = Slow()
        run = asyncio.ensure_future(caps["browser.watch.keep"](slow, dict(args, label="ci")))
        while not any(cap == "browser.watch" for cap, _ in slow.calls):
            await asyncio.sleep(0)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        assert [cap for cap, _ in slow.calls][-1] == "browser.watch"        # not ended before it exists
        slow.gate.set()
        await asyncio.gather(*slow.later_)
        assert slow.calls[-1] == ("browser.unwatch", {"watch": "ci", "session": "ci"})
    asyncio.run(stop_while_starting())
