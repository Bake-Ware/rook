"""A worker's config on its card on the Workers page (brief AP9, part 3): what the hub holds for it, by
plugin, each value changed or taken out and new ones added through config.set, a vault reference shown as
the reference and never the secret; and a plugin's declared settings (plugin.json `worker_config`),
offered by name with their line, one declared secret going to the vault with the config holding only its
reference. The manifest's declaration is checked at install and listed by plugin.list. The page itself
runs in headless Chrome, at a desktop's width and a phone's, where Chrome is installed."""

import asyncio
import json

import pytest
import yarl
from nacl.signing import SigningKey

from helpers import eventually, link_fields
from memory_link import link_pair
from rook_hub import Hub
from rook_hub.plugins import read_manifest
from rook_protocol import decode, encode
from test_site import ask, browser, login

KEY = "sk-proxy-7d1f0c2a"          # what is typed for the declared secret: never in the config, journal or page
DECLARED = {"endpoint": "an Anthropic-compatible messages API to send each turn to",
            "endpoint_key": {"line": "the endpoint's key, where it wants one", "secret": True},
            "model": "the model when the agent names none (opus)"}


def plugin(folder, declared=DECLARED):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.json").write_text(json.dumps({"name": "tinker", "version": "1.0.0",
                                                    "worker": {"python": {"module": "worker.py"}},
                                                    "worker_config": declared}))
    (folder / "worker.py").write_text("CAPS = {}\n")
    return folder


# ------------------------------------------------------------------- the declaration

def test_a_manifest_declares_the_settings_its_worker_part_reads(tmp_path):
    from rook_hub.plugins import worker_config
    assert worker_config(read_manifest(plugin(tmp_path / "ok"))) == {
        "endpoint": {"line": DECLARED["endpoint"], "secret": False},
        "endpoint_key": {"line": "the endpoint's key, where it wants one", "secret": True},
        "model": {"line": DECLARED["model"], "secret": False}}
    # A malformed declaration refuses nothing: the plugin's manifest reads as before, and what is not well
    # formed is offered as nothing (the well-formed entries beside it still are).
    for n, bad in enumerate(([1], "model", {"model": 3}, {"model": {"line": "x", "secret": "yes"}},
                             {"model": {"line": "x", "other": 1}}, {"model": {"secret": True}})):
        manifest = read_manifest(plugin(tmp_path / f"bad{n}", bad))
        assert manifest["name"] == "tinker" and worker_config(manifest) == {}
    mixed = read_manifest(plugin(tmp_path / "mixed", {"model": "the model", "broken": 3}))
    assert worker_config(mixed) == {"model": {"line": "the model", "secret": False}}


def test_a_plugin_with_a_malformed_declaration_installs_as_before(tmp_path):
    hub = Hub(tmp_path / "hub")
    try:
        alice = hub.auth.create_user("Alice", "correct horse", first=True)
        hub.plugins.install(plugin(tmp_path / "tinker", {"model": 3}), {"user": alice["guid"], "token": None})
        assert {p["name"]: p["worker_config"] for p in hub.plugins.list()}["tinker"] == {}
    finally:
        hub.close()


def test_plugin_list_gives_each_plugins_declared_settings(tmp_path):
    hub = Hub(tmp_path / "hub")
    try:
        alice = hub.auth.create_user("Alice", "correct horse", first=True)
        hub.plugins.install(plugin(tmp_path / "tinker"), {"user": alice["guid"], "token": None})
        listed = {p["name"]: p for p in hub.plugins.list()}
        assert listed["tinker"]["worker_config"] == {
            "endpoint": {"line": DECLARED["endpoint"], "secret": False},
            "endpoint_key": {"line": "the endpoint's key, where it wants one", "secret": True},
            "model": {"line": DECLARED["model"], "secret": False}}
        assert listed["shell"]["worker_config"] == {}            # declares none
    finally:
        hub.close()


# ------------------------------------------------------------------ the page

class Box:
    """An approved worker that loaded tinker's worker part and keeps the config the hub sends it."""

    def __init__(self, hub, owner):
        self.hub = hub
        signing_key = SigningKey.generate()
        self.key = signing_key.verify_key.encode().hex()
        hub.knock({"type": "knock", "protocol": 1, "name": "forge", "key": self.key, "macs": [], "caps": [],
                   **link_fields(signing_key)})
        record = hub.approve(self.key, user=owner)
        self.guid, self.moniker = record["guid"], record["moniker"]
        self.config = None

    def heartbeat(self, version=None):
        return encode({"type": "heartbeat", "protocol": 1, "identity": {"name": "forge", "key": self.key},
                       "facts": {"os": "linux", "arch": "x86_64", "hostname": "forge", "form": "python", "version": "0.1.0",
                                 "macs": []}, "band": {"gateway_mac": None}, "health": {}, "caps": [],
                       "plugins": [{"name": "tinker", "version": "1.0.0"}],
                       **({"config_version": version} if version else {})})

    async def connect(self):
        hub_end, self.link = link_pair(self.key)
        self.serving = asyncio.create_task(self.hub.serve_link(hub_end))
        self.answering = asyncio.create_task(self._answer())
        await self.link.send(self.heartbeat())
        await eventually(lambda: self.hub.get_worker(self.guid)["online"])

    async def _answer(self):
        while True:
            try:
                message = decode(await self.link.recv())
            except EOFError:
                return
            if message["type"] == "config":
                self.config = message["values"]
                await self.link.send(self.heartbeat(message["version"]))

    async def stop(self):
        self.link.close()
        await self.serving


def held(hub, guid):
    with hub._lock:
        return json.loads(hub._db.execute("SELECT body FROM records WHERE type = 'config' AND json_extract(body, '$.worker') = ?",
                                          (guid,)).fetchone()[0])["values"]


def journal_text(hub):
    with hub._lock:
        return "\n".join(" ".join(str(v) for v in row) for row in hub._db.execute("SELECT * FROM journal"))


def test_a_workers_config_on_its_card_at_a_desktops_width_and_a_phones(tmp_path):
    from test_site_dock import CHROME
    if CHROME is None:
        pytest.skip("no Chrome to drive the page with")
    asyncio.run(card(tmp_path))


async def card(tmp_path):
    from test_site_dock import Chrome
    hub = Hub(tmp_path / "hub", vault_key=bytes(range(32)))
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse", first=True)
    hub.plugins.install(plugin(tmp_path / "tinker"), {"user": alice["guid"], "token": None})
    box = Box(hub, alice["guid"])
    await box.connect()
    try:
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
            # Set before the page opens: a value outside any section, and one in another plugin's.
            await ask(client, "POST", base + "/api/call", {"worker": "hub", "cap": "config.set", "why": "a test", "args": {
                "worker": box.moniker, "set": {"region": "attic", "shell": {"timeout_note": "none", "lines": 40}}}})
        tinker = "document.querySelector('.wconf [data-plugin=tinker]')"
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            await page.cmd("Emulation.setDeviceMetricsOverride", width=1360, height=1400, deviceScaleFactor=1, mobile=False)
            await page.cmd("Page.navigate", url=f"{base}/workers?worker={box.moniker}")
            await page.until(f"!!{tinker}")

            # The plugin's declared settings are offered by name, each with its line; what is set is shown.
            offered = json.loads(await page.js(f"JSON.stringify([...{tinker}.querySelectorAll('[data-offer]')].map(r => [r.dataset.offer, r.querySelector('.wc-line').textContent]))"))
            assert [name for name, _ in offered] == ["endpoint", "endpoint_key", "model"]
            assert offered[2][1].startswith("the model when the agent names none")
            assert await page.js("document.querySelector('.wconf [data-plugin=shell] [data-setting=lines]').textContent.includes('40')")
            assert await page.js("document.querySelector('.wconf [data-plugin=\"\"] [data-setting=region]').textContent.includes('attic')")

            async def offer(name, text):
                row = f"{tinker}.querySelector('[data-offer={name}]')"
                await page.js(f"(() => {{ const i = {row}.querySelector('input'); i.value = {json.dumps(text)}; i.dispatchEvent(new Event('input')); }})()")
                await page.js(f"{row}.querySelector('button').click()")
                await page.until(f"!!{tinker}.querySelector('[data-setting={name}]')")

            # The engine's model and endpoint, by name.
            await offer("model", "inkling-2-mini")
            await offer("endpoint", "http://192.168.1.64:1234")
            await eventually(lambda: (box.config or {}).get("tinker") == {"model": "inkling-2-mini", "endpoint": "http://192.168.1.64:1234"})
            # The key, declared secret: a masked field, into the vault; the config holds the reference.
            assert await page.js(f"{tinker}.querySelector('[data-offer=endpoint_key] input').type") == "password"
            await offer("endpoint_key", KEY)
            assert held(hub, box.guid)["tinker"]["endpoint_key"] == "secret:tinker-endpoint_key"
            await eventually(lambda: box.config["tinker"].get("endpoint_key") == KEY)     # the worker alone gets it
            shown = await page.js(f"{tinker}.querySelector('[data-setting=endpoint_key]').textContent")
            assert "secret:tinker-endpoint_key" in shown and KEY not in await page.js("document.body.innerHTML")
            assert KEY not in journal_text(hub)
            await page.until("document.querySelector('.wconf > p.note').textContent.includes('Sent to the worker')")

            # Change a value; a JSON one keeps its type; take one out; add a new one by name.
            row = f"{tinker}.querySelector('[data-setting=model]')"
            await page.js(f"[...{row}.querySelectorAll('button')].find(b => b.textContent === 'Change').click()")
            await page.until(f"!!{row}.querySelector('input')")
            await page.js(f"(() => {{ const i = {row}.querySelector('input'); i.value = 'opus'; i.dispatchEvent(new Event('input')); }})()")
            await page.js(f"[...{row}.querySelectorAll('button')].find(b => b.textContent === 'Save').click()")
            await eventually(lambda: held(hub, box.guid)["tinker"]["model"] == "opus")
            await page.js("(() => { const f = document.querySelector('.wconf .wc-add'); const set = (n, v) => { const i = f.querySelector(`input[aria-label=${n}]`); i.value = v; i.dispatchEvent(new Event('input')); };"
                          " set('Plugin', 'tinker'); set('Name', 'max_turns'); set('Value', '12'); })()")
            await page.until("!document.querySelector('.wconf .wc-add button[type=submit]').disabled")
            await page.js("document.querySelector('.wconf .wc-add button[type=submit]').click()")
            await eventually(lambda: held(hub, box.guid)["tinker"].get("max_turns") == 12)
            endpoint = f"{tinker}.querySelector('[data-setting=endpoint]')"
            await page.until(f"![...{endpoint}.querySelectorAll('button')].find(b => b.textContent === 'Take out').disabled")
            await page.js(f"[...{endpoint}.querySelectorAll('button')].find(b => b.textContent === 'Take out').click()")
            await eventually(lambda: "endpoint" not in held(hub, box.guid)["tinker"])
            await page.until(f"!!{tinker}.querySelector('[data-offer=endpoint]')")      # offered again
            assert held(hub, box.guid) == {"region": "attic", "shell": {"timeout_note": "none", "lines": 40},
                                           "tinker": {"model": "opus", "endpoint_key": "secret:tinker-endpoint_key", "max_turns": 12}}
            loose = "document.querySelector('.wconf [data-plugin=\"\"] [data-setting=region]')"
            await page.until(f"![...{loose}.querySelectorAll('button')].find(b => b.textContent === 'Take out').disabled")
            await page.js(f"[...{loose}.querySelectorAll('button')].find(b => b.textContent === 'Take out').click()")
            await eventually(lambda: "region" not in held(hub, box.guid))

            # A phone's width: one column, nothing scrolls sideways.
            await page.cmd("Emulation.setDeviceMetricsOverride", width=412, height=900, deviceScaleFactor=1, mobile=True)
            await page.cmd("Page.navigate", url=f"{base}/workers?worker={box.moniker}")
            await page.until(f"!!{tinker}")
            assert await page.js("document.querySelector('.wconf > p.note').textContent.includes('has applied')")
            assert await page.js("document.documentElement.scrollWidth") <= 412
            assert await page.js("[...document.querySelectorAll('.wconf .wc-row')].every(r => r.scrollWidth <= r.clientWidth + 1)")
            assert page.errors == []
    finally:
        await box.stop()
        await hub.stop_serving()
        hub.close()


def test_the_card_changes_nothing_the_hub_refuses(tmp_path):
    asyncio.run(refused(tmp_path))


async def refused(tmp_path):
    """The card is cap calls as the person signed in: with nobody signed in, the hub refuses each one."""
    hub = Hub(tmp_path / "hub", vault_key=bytes(range(32)))
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse", first=True)
    box = Box(hub, alice["guid"])
    await box.connect()
    try:
        async with browser() as client:
            for cap, args in (("config.get", {"worker": box.moniker}),
                              ("config.set", {"worker": box.moniker, "set": {"tinker": {"model": "x"}}}),
                              ("secret.set", {"scope": "worker:" + box.guid, "name": "tinker-endpoint_key", "value": KEY})):
                status, _ = await ask(client, "POST", base + "/api/call", {"worker": "hub", "cap": cap, "args": args, "why": "a test"})
                assert status == 401, cap
        assert held(hub, box.guid) == {}
    finally:
        await box.stop()
        await hub.stop_serving()
        hub.close()


def test_the_engine_offers_its_settings_by_name():
    """agents-claude-code declares every setting its worker part reads (its DEFAULTS), the four a person sets
    first leading (endpoint, endpoint_key, model, permission_mode), and the key as one for the vault."""
    from rook_hub.plugins import DEFAULTS, worker_config
    from test_android_plugins import part
    folder = DEFAULTS / "agents-claude-code"
    declared = worker_config(read_manifest(folder))
    assert list(declared)[:4] == ["endpoint", "endpoint_key", "model", "permission_mode"]
    assert set(declared) == set(part("agents-claude-code")["DEFAULTS"])
    assert declared["endpoint_key"]["secret"] and not declared["model"]["secret"]
    assert all(spec["line"] for spec in declared.values())
