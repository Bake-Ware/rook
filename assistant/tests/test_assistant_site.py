"""The Rook Assistant's site parts as core serves any plugin's (briefs HA1, HA5; core's own checks are
tests/test_site_shell.py and tests/test_asset_versions.py, with a sample plugin): the agents plugin's shell
files (the dock, Rookie, chat widgets, setup) then the speech plugin's mic, in that order, served to a
session, each at its version; and in headless Chrome, every address the dock on core's pages and the
first-run wizard load carries a version."""

import asyncio
import json
import pathlib
import re

import yarl

from rook_hub import Hub
from test_asset_versions import FOR_GOOD, SHELF, import_map, text, version, watching
from test_site import ask, browser, login

PLUGINS = pathlib.Path(__file__).resolve().parents[1] / "plugins"
AGENTS, SPEECH = PLUGINS / "agents", PLUGINS / "speech"
VOICE_FILES = ["shell/voice.css", "shell/voice.js"]             # the speech plugin's mic, after the dock (V1)
DOCK_FILES = ["shell/dock.css", "shell/rookie.js", "shell/rookie-map.js", "shell/chat-widgets.js", "shell/dock.js",
              "shell/setup.js"]                                  # setup's views and look steps (HA3), after the dock


def test_the_assistants_shell_files_are_listed_in_order_at_their_versions_and_served(tmp_path):
    asyncio.run(shell_files(tmp_path))


async def shell_files(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    hub.auth.create_user("Alice", "correct horse")
    try:
        async with browser() as client, browser() as stranger:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            # The agents plugin's six, in the order its manifest lists them, then the speech plugin's two (V1).
            status, reply = await ask(client, "GET", base + "/api/session")
            assert reply["shell"] == [
                {"plugin": "agents", "kind": "style" if f.endswith(".css") else "script",
                 "url": f"/plugin-files/agents/{f}?v={version(AGENTS / f)}"} for f in DOCK_FILES] + [   # at its version (HA5)
                {"plugin": "speech", "kind": "style" if f.endswith(".css") else "script",
                 "url": f"/plugin-files/speech/{f}?v={version(SPEECH / f)}"} for f in VOICE_FILES]
            for file in DOCK_FILES:
                async with client.get(f"{base}/plugin-files/agents/{file}") as response:
                    assert response.status == 200 and await response.read() == (AGENTS / file).read_bytes()

            # The page's import map names them at their versions; at its version a file may be kept for good,
            # without one it is no-cache, and a stranger gets none.
            signed = import_map(await text(client, base + "/workers"))
            for file in ("dock.css", "rookie.js", "rookie-map.js", "chat-widgets.js", "dock.js"):
                plain = f"/plugin-files/agents/shell/{file}"
                assert signed[plain] == f"{plain}?v={version(AGENTS / 'shell' / file)}", plain
            shell = {part["url"].split("?")[0]: part["url"] for part in reply["shell"]}
            for url, who, cache in [(shell["/plugin-files/agents/shell/dock.js"], client, FOR_GOOD),
                                    ("/plugin-files/agents/shell/dock.js", client, "no-cache")]:
                async with who.get(base + url) as response:
                    assert response.status == 200 and response.headers["Cache-Control"] == cache, url
            async with stranger.get(base + shell["/plugin-files/agents/shell/dock.js"]) as response:
                assert response.status == 401 and response.headers["Cache-Control"] == "no-cache"
    finally:
        await hub.stop_serving()
        hub.close()


def test_the_dock_loads_every_file_at_its_version(tmp_path):
    from chrome import CHROME
    import pytest
    if CHROME is None:
        pytest.skip("no Chrome to load the site with")
    asyncio.run(in_chrome(tmp_path))


async def in_chrome(tmp_path):
    from test_site_dock import Chrome, StandIn
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    hub.auth.create_user("Alice", "correct horse", first=True)
    agent, real = StandIn(hub), hub.call_or_follow

    async def call_or_follow(worker, cap, args, why, **actor):     # the house agent, as the dock test has it
        if worker == "hub" and cap in ("agent.site", "agent.chat.send", "agent.chat.read"):
            return {"type": "result", "id": "-", "result": await agent.answer(cap, args)}
        return await real(worker, cap, args, why, **actor)
    hub.call_or_follow = call_or_follow
    try:
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            async with client.post(base + "/api/plugins", json={"path": str(SHELF)}) as r:
                assert r.status == 200, await r.text()
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
        async with watching(Chrome)() as page:
            page.responses = []
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            # The shell and the dock on core's pages, the Settings page with a plugin's section, and a
            # plugin's page with its component. Every module the shell imports is a request of its own.
            for path in ("/workers", "/jobs", "/data", "/settings", "/settings?section=plugins",
                         "/settings?section=shelf/shelf", "/plugins/shelf/shelf"):
                await page.cmd("Page.navigate", url=base + path)
                await page.until("document.body.classList.contains('dock-open') && !document.querySelector('#dock').hidden")
                await page.until("!!document.querySelector('main.main h1')")
                await asyncio.sleep(1)
            # A terminal's xterm (its modules and its stylesheet), loaded as a terminal loads it, and
            # waited for as the three responses themselves. The pages left above sit in the back-forward
            # cache holding no connection (their dock's read is let go of on pagehide, brief HA7), so
            # nothing stands in front of these requests; tests/test_dock_pagehide.py shows that.
            await page.js("import('/site/terminal.js').then(m => Vue.createApp(m.default, {stream: {moniker: 'none', "
                          "open: false, title: 'none'}}).mount(document.body.appendChild(document.createElement('div')))); true")
            await page.responded("xterm.css", "xterm.mjs", "addon-fit.mjs")
            await asyncio.sleep(1)
            await page.js("true")       # the page's events are read while a command waits: the last ones too
            assert not page.errors, page.errors
        files = [(u, status, cache) for u, status, cache in page.responses if "/site/" in u or "/plugin-files/" in u]
        unversioned = [u for u, _, _ in files if not re.search(r"\?v=[0-9a-f]{12}\Z", u)]
        assert not unversioned, unversioned
        assert all(cache == FOR_GOOD for _, status, cache in files if status == 200), files
        seen = {u.split(base)[1].split("?")[0] for u, _, _ in files}
        for plain in ("/site/style.css", "/site/shell.js", "/site/vendor/vue.global.prod.js", "/site/assets/rook-logo.png",
                      "/site/assets/favicon.png", "/site/pages/workers.js", "/site/pages/workers-graphs.js",
                      "/site/pages/parts.js", "/site/pages/jobs.js", "/site/pages/data.js", "/site/terminal.js",
                      "/site/vendor/rook-scene.js", "/site/pages/settings.js", "/site/sections/hub.js", "/site/sections/plugins.js",
                      "/site/vendor/xterm/xterm.mjs", "/site/vendor/xterm/addon-fit.mjs", "/site/vendor/xterm/xterm.css",
                      "/plugin-files/agents/shell/dock.js", "/plugin-files/agents/shell/dock.css",
                      "/plugin-files/agents/shell/rookie.js", "/plugin-files/agents/shell/rookie-map.js",
                      "/plugin-files/agents/shell/chat-widgets.js", "/plugin-files/shelf/site/shelf.js",
                      "/plugin-files/shelf/site/book-card.js", "/plugin-files/shelf/site/settings.js"):
            assert plain in seen, (plain, sorted(seen))
    finally:
        await hub.stop_serving()


def test_a_new_hubs_first_run_loads_every_file_at_its_version(tmp_path):
    from chrome import CHROME
    import pytest
    if CHROME is None:
        pytest.skip("no Chrome to load the site with")
    asyncio.run(first_run(tmp_path))


async def first_run(tmp_path):
    """A new hub with the assistant from its first start, started open until claimed (`--no-password`),
    and a fresh browser on `/`: the wizard's files and all they load come at their versions, as
    everything else."""
    from test_first_run import Started
    from test_site_dock import Chrome
    data, key = tmp_path / "data", tmp_path / "keys" / "vault.key"
    Hub(data, vault_key_file=key).close()        # its first start, with the assistant installed (conftest.py)
    async with Started(data, key, extra=["--no-password"]) as hub, browser() as stranger:
        base = hub.base
        # Open until claimed, the site signs every visitor in: the page's map has the plugins' files.
        imports = import_map(await text(stranger, base + "/"))
        for file in ("setup.js", "settings-account.js", "dock.js"):
            plain = f"/plugin-files/agents/shell/{file}"
            assert imports[plain] == f"{plain}?v={version(AGENTS / 'shell' / file)}", plain
        async with watching(Chrome)() as page:
            page.responses = []
            await page.cmd("Page.navigate", url=base + "/")
            await page.until("performance.getEntriesByType('resource').some(e => e.name.includes('/plugin-files/agents/shell/setup.js'))")
            await page.until("document.body.classList.contains('setup')")
            await asyncio.sleep(1)
            await page.cmd("Page.navigate", url=base + "/settings?section=agents/your-account")
            await page.until("performance.getEntriesByType('resource').some(e => e.name.includes('settings-account.js'))")
            await asyncio.sleep(1)
            await page.js("true")       # the page's events are read while a command waits: the last ones too
            assert not page.errors, page.errors
    files = [(u, status, cache) for u, status, cache in page.responses if "/site/" in u or "/plugin-files/" in u]
    unversioned = [u for u, _, _ in files if not re.search(r"\?v=[0-9a-f]{12}\Z", u)]
    assert not unversioned, unversioned
    assert all(cache == FOR_GOOD for _, status, cache in files if status == 200), files
    seen = {u.split(base)[1].split("?")[0] for u, _, _ in files}
    for plain in ("/site/shell.js", "/site/style.css", "/site/vendor/vue.global.prod.js", "/site/pages/settings.js",
                  "/plugin-files/agents/shell/setup.js", "/plugin-files/agents/shell/dock.js",
                  "/plugin-files/agents/shell/dock.css", "/plugin-files/agents/shell/settings-account.js"):
        assert plain in seen, (plain, sorted(seen))
