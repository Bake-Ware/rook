"""plugin.search and the list of plugin repositories (PL4, Bake 28 Dec 2026): an agent finds a plugin in
the repositories the hub knows and adds it, through the MCP door with a real MCP client. The repositories
are archives served on this machine, as a GitHub repository's address gives one (archive_url)."""

import asyncio
import io
import json
import tarfile
import zipfile

import pytest
import yarl
from aiohttp import web

from rook_hub import Hub
from helpers import eventually
from rook_hub.plugin_repos import DEFAULT, archive_url, repos
from test_door import mcp_client, tool
from test_site import browser, login


def plugin(name, version="1.0.0", description=None):
    return {"plugin.json": json.dumps({"name": name, "version": version, "hub": {"module": "hub.py"},
                                       **({"description": description} if description else {})}),
            "hub.py": "def setup(plugin):\n"
                      f"    @plugin.cap('{name}.hello', 'Say hello.', {{'type': 'object'}})\n"
                      f"    def hello(call, args):\n        return '{name} {version}'\n"}


def targz(files, link=None):
    """A repository's archive as GitHub makes one: everything under one top folder."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, text in files.items():
            info = tarfile.TarInfo(f"shop-abc123/{path}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
        if link:
            info = tarfile.TarInfo(f"shop-abc123/{link}")
            info.type, info.linkname = tarfile.SYMTYPE, "README.md"
            tar.addfile(info)
    return out.getvalue()


def within(folder, files):
    return {f"{folder}/{name}": text for name, text in files.items()}


def test_an_agent_finds_a_plugin_and_adds_it(tmp_path):
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as z:
        for name, text in plugin("weather", description="The forecast, by town.").items():
            z.writestr(name, text)
    shelf = {**within("plugins/pantry", plugin("pantry", description="Counts of things on hand: food and parts.")),
             **within("garden", plugin("garden", description="Beds, and when each was watered.")),
             **within("tests/plugins/pretend", plugin("pretend")),              # a test's own: not offered
             "plugins/broken/plugin.json": "{", "plugins/list/plugin.json": "[]", "README.md": "A shop."}
    served = {"/shop.tar.gz": targz(shelf, link="LINK.md"), "/weather.zip": zipped.getvalue()}

    async def body():
        async def serve(request):
            return web.Response(body=served[request.path]) if request.path in served else web.Response(status=404)
        app = web.Application()
        app.router.add_get("/{file}", serve)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        base = "http://127.0.0.1:%d" % runner.addresses[0][1]
        hub = Hub(tmp_path / "hub")
        host, port = await hub.serve("127.0.0.1", 0)
        alice = hub.auth.create_user("Alice", "a password")
        try:
            async with mcp_client(f"http://{host}:{port}/mcp", hub.auth.mint("agent", user=alice["guid"])) as door:
                async def call(cap, **args):
                    return await tool(door, "call", worker="hub", cap=cap, args=args, why="add a plugin")

                async def ok(cap, **args):
                    failed, reply = await call(cap, **args)
                    assert not failed, reply
                    return reply

                async def repos():
                    [found] = [s for s in (await ok("setting.list"))["settings"] if s["key"] == "plugin_repos"]
                    return found["value"]

                # The list starts as Rook's own, and is a person's to add to.
                assert await repos() == list(DEFAULT)
                shop, weather, gone = base + "/shop.tar.gz", base + "/weather.zip", base + "/gone.zip"
                assert (await ok("setting.set", key="plugin_repos", value=[shop, weather, gone, shop]))["value"] == [
                    shop, weather, gone]                                        # named twice, kept once

                # Every plugin of every repository; the one out of reach is named and hides none.
                everything = await ok("plugin.search")
                assert [(p["name"], p["install"]) for p in everything["plugins"]] == [
                    ("garden", {"url": shop, "folder": "garden"}), ("pantry", {"url": shop, "folder": "plugins/pantry"}),
                    ("weather", {"url": weather})]
                assert everything["repos"] == [shop, weather, gone]
                [failed] = everything["failed"]
                assert failed["repo"] == gone and "404" in failed["message"]

                # The agent looks for one, adds it with the args it was given, and uses it.
                [found] = (await ok("plugin.search", text="FOOD hand"))["plugins"]
                assert (found["name"], found["version"], found["installed"]) == ("pantry", "1.0.0", None)
                added = await ok("plugin.install", **found["install"])
                assert (added["installed"]["name"], added["installed"]["caps"]) == ("pantry", ["pantry.hello"])
                assert await ok("pantry.hello") == "pantry 1.0.0"
                [weather_found] = (await ok("plugin.search", text="forecast"))["plugins"]
                await ok("plugin.install", **weather_found["install"])
                assert await ok("weather.hello") == "weather 1.0.0"
                assert (await ok("plugin.search", text="no such thing"))["plugins"] == []

                # A newer one in the repository is found at once, beside the version installed here.
                served["/shop.tar.gz"] = targz(within("plugins/pantry", plugin("pantry", "1.1.0")))
                [newer] = (await ok("plugin.search", text="pantry"))["plugins"]
                assert (newer["version"], newer["installed"]) == ("1.1.0", "1.0.0")
                await ok("plugin.install", **newer["install"])
                assert await ok("pantry.hello") == "pantry 1.1.0"

                # What goes wrong says what to do.
                failed, refused = await call("plugin.install", url=shop, folder="plugins/nothing")
                assert failed and refused.startswith("plugin_archive_bad") and "plugins/pantry" in refused
                failed, refused = await call("plugin.install", url=shop, folder="../plugins/pantry")
                assert failed and refused.startswith("plugin_archive_bad")
                failed, refused = await call("plugin.install", path=str(tmp_path), folder="x")
                assert failed and refused.startswith("bad_message")
                for wrong in ("https://example.com/one", ["not a url"], [1]):
                    failed, refused = await call("setting.set", key="plugin_repos", value=wrong)
                    assert failed and refused.startswith("bad_message")
                assert await repos() == [shop, weather, gone]

                assert (await ok("setting.set", key="plugin_repos", value=[]))["value"] == []
                assert await ok("plugin.search") == {"plugins": [], "repos": []}
                assert (await ok("setting.set", key="plugin_repos", value=None))["value"] == list(DEFAULT)
        finally:
            await hub.stop_serving()
            hub.close()
            await runner.cleanup()
    asyncio.run(body())


@pytest.mark.parametrize("url, archive", [
    ("https://github.com/Bake-Ware/rook-plugins", "https://github.com/Bake-Ware/rook-plugins/archive/HEAD.tar.gz"),
    ("https://github.com/Bake-Ware/rook-plugins.git", "https://github.com/Bake-Ware/rook-plugins/archive/HEAD.tar.gz"),
    ("https://github.com/Bake-Ware/rook-plugins/", "https://github.com/Bake-Ware/rook-plugins/archive/HEAD.tar.gz"),
    ("https://github.com/a/b/tree/some/branch", "https://github.com/a/b/archive/some/branch.tar.gz"),
    ("https://github.com/a/b/archive/refs/heads/main.zip", "https://github.com/a/b/archive/refs/heads/main.zip"),
    ("https://example.com/plugins.zip", "https://example.com/plugins.zip")])
def test_a_github_address_gives_its_archive(url, archive):
    assert archive_url(url) == archive


def test_the_repositories_on_the_settings_page(tmp_path):
    """Settings > Plugins shows the list, one a line; a person adds a repository of their own, and goes
    back to Rook's."""
    from chrome import CHROME, Chrome
    if CHROME is None:
        pytest.skip("no Chrome to drive the page with")
    mine = "https://github.com/alice/plugins"

    async def body():
        hub = Hub(tmp_path / "hub")
        host, port = await hub.serve("127.0.0.1", 0)
        base = f"http://{host}:{port}"
        hub.auth.create_user("Alice", "correct horse")
        box, button = "document.querySelector('textarea[name=plugin-repos]')", "document.querySelector('form:has([name=plugin-repos]) %s')"
        try:
            async with browser() as client:
                assert (await login(client, base, "Alice", "correct horse"))[0] == 200
                cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
            async with Chrome() as page:
                await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
                await page.cmd("Page.navigate", url=f"{base}/settings?section=plugins")
                await page.until(f"{box} && {box}.value === {json.dumps(DEFAULT[0])}")
                assert await page.js((button % "[type=submit]") + ".disabled")      # nothing to save yet
                await page.js(f"{box}.value += {json.dumps(chr(10) + '  ' + mine + chr(10))}; {box}.dispatchEvent(new Event('input'))")
                await page.until("!" + (button % "[type=submit]") + ".disabled")
                await page.js((button % "[type=submit]") + ".click()")
                await eventually(lambda: repos(hub) == [DEFAULT[0], mine])
                await page.until(f"{box}.value === {json.dumps(DEFAULT[0] + chr(10) + mine)}")
                await page.shot("plugin-repos.png")
                await page.js((button % "[type=button]") + ".click()")
                await eventually(lambda: repos(hub) == [DEFAULT[0]])
        finally:
            await hub.stop_serving()
            hub.close()
    asyncio.run(body())
