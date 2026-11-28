"""A phone's settings (brief AP9): the site knows when it is open in the Rook app and which worker the phone
is (site/rook-app.js), and Settings > This phone, a phone's card on the Workers page and the dock's
[[open: phone]] are one section (site/sections/phone-settings.js) built on cap calls: the unlock PIN into
the vault with the config holding only the reference, and what Rook may do on the phone through the
access-android plugin's caps.

Here, against a hub on localhost with a stand-in for the app's worker (access.list, access.ask and
phone.unlock answered as the app answers them; it keeps the config the hub sends it): through HTTP as the
page calls the hub, and, where Chrome is installed, the page itself in headless Chrome, with a stand-in for
the app's rookApp object (PageBridge.kt) or without one, as an ordinary browser. On the emulator: the
pull request."""

import asyncio
import json
import types

import pytest
import yarl
from nacl.signing import SigningKey

from helpers import eventually, link_fields
from memory_link import link_pair
from rook_hub import Hub
from rook_protocol import decode, encode
from test_android_plugins import part
from test_site import ask, browser, login

PIN = "40719"
PIN_SECRET = "unlock-pin"
ENTRIES = [("notifications", "Notifications", True), ("texts", "Texts", False), ("location", "Location", False),
           ("location_always", "Location all the time", False)]


class Phone:
    """An approved worker answering as the Rook app's does: access.list and access.ask (the access-android
    plugin), and phone.unlock with no pin unlocking with the config's unlock_pin, as the phone plugin does."""

    def __init__(self, hub, owner, name="pixel"):
        self.hub, self.name = hub, name
        signing_key = SigningKey.generate()
        self.key = signing_key.verify_key.encode().hex()
        hub.knock({"type": "knock", "protocol": 1, "name": name, "key": self.key, "macs": [], "caps": [],
                   **link_fields(signing_key)})
        record = hub.approve(self.key, user=owner)
        self.guid, self.moniker = record["guid"], record["moniker"]
        self.given = {name: given for name, _, given in ENTRIES}
        self.config, self.asked, self.unlocked_with = {}, [], None

    async def connect(self):
        hub_end, self.link = link_pair(self.key)
        self.serving = asyncio.create_task(self.hub.serve_link(hub_end))
        self.answering = asyncio.create_task(self._answer())
        caps = [{"name": n, "description": n, "returns": "result", "schema": {}} for n in ("access.list", "access.ask", "phone.unlock")]
        await self.link.send(encode({
            "type": "heartbeat", "protocol": 1, "identity": {"name": self.name, "key": self.key},
            "facts": {"os": "android", "arch": "arm64", "hostname": self.name, "form": "phone", "version": "0.1.0",
                      "macs": []}, "band": {"gateway_mac": None}, "health": {}, "caps": caps}))
        await eventually(lambda: self.hub.get_worker(self.guid)["online"])

    def entry(self, name):
        label = next(label for n, label, _ in ENTRIES if n == name)
        out = {"name": name, "label": label, "for": "what " + name + " is for", "given": self.given[name]}
        return {**out, "needs": "location"} if name == "location_always" else out

    async def _answer(self):
        while True:
            try:
                message = decode(await self.link.recv())
            except EOFError:
                return
            if message["type"] == "config":
                self.config = message["values"]
            if message["type"] != "call":
                continue
            cap, args = message["cap"], message.get("args") or {}
            if cap == "access.list":
                result = {"access": [self.entry(n) for n, _, _ in ENTRIES],
                          "app": {"version": "0.1.0", "code": 1, "android": "15", "sdk": 35, "unlocked": True}}
            elif cap == "access.ask":
                self.asked.append(args["name"])
                self.given[args["name"]] = True          # the person allowed it on the phone
                result = self.entry(args["name"])
            else:
                pin = args.get("pin") or (self.config.get("phone") or {}).get("unlock_pin")
                if not pin:
                    await self.link.send(encode({"type": "error", "id": message["id"], "code": "cap_failed",
                                                 "message": "phone.unlock failed: no PIN was given",
                                                 "next": "Set unlock_pin in its config."}))
                    continue
                self.unlocked_with = pin
                result = {"unlocked": True, "pin": "saved" if "pin" not in args else "given", "taps_ok": True}
            await self.link.send(encode({"type": "result", "id": message["id"], "result": result}))

    async def stop(self):
        self.link.close()
        await self.serving


async def started(tmp_path):
    hub = Hub(tmp_path / "hub", vault_key=bytes(range(32)))
    host, port = await hub.serve("127.0.0.1", 0)
    hub.base = f"http://{host}:{port}"
    owner = hub.auth.create_user("Alice", "correct horse", first=True)
    phone = Phone(hub, owner["guid"])
    await phone.connect()
    return hub, phone


async def call(client, hub, worker, cap, args):
    return await ask(client, "POST", hub.base + "/api/call", {"worker": worker, "cap": cap, "args": args,
                                                              "why": "Phone settings: a test"})


def journal_text(hub):
    with hub._lock:
        return "\n".join(" ".join(str(v) for v in row) for row in hub._db.execute("SELECT * FROM journal"))


# ------------------------------------------------------------------ the PIN, as the section saves it

def test_the_pin_goes_into_the_vault_and_the_config_holds_only_the_reference(tmp_path):
    asyncio.run(pin_saved(tmp_path))


async def pin_saved(tmp_path):
    hub, phone = await started(tmp_path)
    try:
        async with browser() as client:
            assert (await login(client, hub.base, "Alice", "correct horse"))[0] == 200
            # What Save does (phone-settings.js savePin): the digits to the vault, the reference to the config.
            status, reply = await call(client, hub, "hub", "secret.set",
                                       {"scope": "worker:" + phone.guid, "name": PIN_SECRET, "value": PIN})
            assert status == 200 and PIN not in json.dumps(reply)
            status, reply = await call(client, hub, "hub", "config.set",
                                       {"worker": phone.moniker, "set": {"phone": {"unlock_pin": "secret:" + PIN_SECRET}}})
            assert status == 200 and reply["result"]["sent"] and PIN not in json.dumps(reply)
            status, reply = await call(client, hub, "hub", "config.get", {"worker": phone.moniker})
            assert reply["result"]["config"]["values"] == {"phone": {"unlock_pin": "secret:unlock-pin"}}
            # The worker alone gets the digits (CF2), held in its memory: phone.unlock with no pin then unlocks.
            await eventually(lambda: phone.config == {"phone": {"unlock_pin": PIN}})
            status, reply = await call(client, hub, phone.moniker, "phone.unlock", {})
            assert reply["result"]["unlocked"] and phone.unlocked_with == PIN and PIN not in json.dumps(reply)
            # Never in the journal, the config record, or the hub's log of anything.
            assert PIN not in journal_text(hub)
            with hub._lock:
                assert not hub._db.execute("SELECT 1 FROM records WHERE body LIKE ?", (f"%{PIN}%",)).fetchone()
            # What Remove does (removePin): the reference out of the config, the secret out of the vault.
            await call(client, hub, "hub", "config.set", {"worker": phone.moniker, "unset": ["phone"]})
            status, reply = await call(client, hub, "hub", "secret.delete", {"scope": "worker:" + phone.guid, "name": PIN_SECRET})
            assert status == 200
            assert (await call(client, hub, "hub", "config.get", {"worker": phone.moniker}))[1]["result"]["config"]["values"] == {}
            assert (await call(client, hub, "hub", "secret.list", {}))[1]["result"]["secrets"] == []
            await eventually(lambda: phone.config == {})
            status, reply = await call(client, hub, phone.moniker, "phone.unlock", {})
            assert reply["type"] == "error"
    finally:
        await phone.stop()
        await hub.stop_serving()
        hub.close()


# -------------------------------------------------------- the hub decides, not the page

def test_the_section_for_a_worker_the_person_may_not_act_on_is_refused_by_the_hub(tmp_path):
    asyncio.run(refused(tmp_path))


async def refused(tmp_path):
    """Every read and change the section makes is a call as the person signed in: with no session, a
    revoked user's session, or a token that is not a person's, the hub refuses each one, whatever the page
    would show. (On core, W6, every signed-in person may act on every worker: the owner is a fact.)"""
    hub, phone = await started(tmp_path)
    try:
        bob = hub.auth.create_user("Bob", "battery staple")
        reads = [("hub", "config.get", {"worker": phone.moniker}), (phone.moniker, "access.list", {}),
                 (phone.moniker, "access.ask", {"name": "texts"}),
                 ("hub", "secret.set", {"scope": "worker:" + phone.guid, "name": PIN_SECRET, "value": PIN}),
                 ("hub", "config.set", {"worker": phone.moniker, "set": {"phone": {"unlock_pin": "secret:x"}}})]
        async with browser() as client:                       # nobody signed in
            for worker, cap, args in reads:
                status, reply = await call(client, hub, worker, cap, args)
                assert status == 401, (cap, reply)
        async with browser() as client:                       # Bob, signed in, then revoked
            assert (await login(client, hub.base, "Bob", "battery staple"))[0] == 200
            assert (await call(client, hub, phone.moniker, "access.list", {}))[0] == 200
            hub.auth.revoke_user(bob["guid"], user=hub.auth.list_users()[0]["guid"])
            for worker, cap, args in reads:
                status, reply = await call(client, hub, worker, cap, args)
                assert status == 401, (cap, reply)
        assert phone.asked == [] and phone.given["texts"] is False
        assert (await asyncio.to_thread(lambda: hub.vault.list({}, {"user": hub.auth.list_users()[0]["guid"], "token": None})))["secrets"] == []
    finally:
        await phone.stop()
        await hub.stop_serving()
        hub.close()


# ----------------------------------------------------------------- access-android off and on the app

def test_off_the_app_access_android_announces_nothing():
    assert part("access-android")["CAPS"] == {}


def stand_in_java(listed, asked):
    """Chaquopy's `java` with Access answering as the app's does (JSON text)."""
    java = types.ModuleType("java")
    access = types.SimpleNamespace(list=lambda: json.dumps(listed), ask=lambda name, cap: json.dumps(asked(name, cap)))
    java.jclass = lambda name: access if name == "systems.bake.rook.core.worker.Access" else pytest.fail(name)
    return java


def test_on_the_app_access_list_and_ask_say_what_android_says():
    listed = {"access": [{"name": "texts", "label": "Texts", "for": "sms", "given": False}], "app": {"version": "0.1.0"}}
    calls = []

    def asked(name, cap):
        calls.append((name, cap))
        return {"error": "there is nothing called nope to ask for on this phone; access.list names each one"} \
            if name == "nope" else {"name": name, "label": "Texts", "for": "sms", "given": True}
    caps = part("access-android", stand_in_java(listed, asked))["CAPS"]
    assert sorted(caps) == ["access.ask", "access.list"]
    assert asyncio.run(caps["access.list"].handler({})) == listed
    assert asyncio.run(caps["access.ask"].handler({"name": "texts"}))["given"] is True
    assert calls == [("texts", "access.ask")]
    with pytest.raises(ValueError, match="nothing called nope"):
        asyncio.run(caps["access.ask"].handler({"name": "nope"}))
    with pytest.raises(ValueError, match="takes no argument extra"):
        asyncio.run(caps["access.list"].handler({"extra": 1}))
    with pytest.raises(ValueError, match="needs name"):
        asyncio.run(caps["access.ask"].handler({}))


# -------------------------------------------------------------- the page, in headless Chrome

def stand_in_app(guid, moniker):
    """The object PageBridge.kt gives the hub's pages, as a page sees it."""
    told = json.dumps({"app": "rook", "version": "0.1.0", "hub": "http://phone.example", "state": "linked",
                       "said": "linked as " + moniker, "worker": {"guid": guid, "moniker": moniker}})
    return ("window.rookApp = (() => { const heard = []; return { addEventListener: (t, f) => heard.push(f), "
            f"postMessage: m => {{ if (m === 'hello') setTimeout(() => heard.forEach(f => f({{data: {json.dumps(told)}}})), 30); }} }}; }})();")


def test_the_page_in_the_app_and_in_an_ordinary_browser(tmp_path):
    from test_site_dock import CHROME
    if CHROME is None:
        pytest.skip("no Chrome to drive the page with")
    asyncio.run(page_in_and_out(tmp_path))


async def page_in_and_out(tmp_path):
    from test_site_dock import Chrome
    hub, phone = await started(tmp_path)
    try:
        async with browser() as client:
            assert (await login(client, hub.base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(hub.base))["rook_session"].value
        phone_width = {"width": 412, "height": 900, "deviceScaleFactor": 1, "mobile": True, "screenWidth": 412, "screenHeight": 900}
        tabs = "JSON.stringify([...document.querySelectorAll('.tabs button')].map(b => b.textContent))"

        # An ordinary browser: the module answers no, and there is no This phone.
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=hub.base)
            await page.cmd("Page.navigate", url=hub.base + "/settings")
            await page.until("document.querySelectorAll('.tabs button').length > 0")
            assert "This phone" not in json.loads(await page.js(tabs))
            said = await page.js("import('/site/rook-app.js').then(async m => JSON.stringify([m.inApp(), await m.heard(), m.isThisPhone('%s')]))" % phone.guid)
            assert json.loads(said) == [False, None, False]

        # In the app: This phone first, the page opens on it, it names this phone, and the PIN and access work.
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=hub.base)
            await page.cmd("Emulation.setDeviceMetricsOverride", **phone_width)
            await page.cmd("Page.addScriptToEvaluateOnNewDocument", source=stand_in_app(phone.guid, phone.moniker))
            await page.cmd("Page.navigate", url=hub.base + "/settings")
            await page.until("!!document.querySelector('.phone-set .ps-row[data-access=texts]')")
            assert json.loads(await page.js(tabs))[0] == "This phone"
            assert await page.js("document.querySelector('.tabs .on').textContent") == "This phone"
            said = json.loads(await page.js("import('/site/rook-app.js').then(async m => JSON.stringify([m.inApp(), (await m.heard()).worker, m.isThisPhone('%s')]))" % phone.moniker))
            assert said == [True, {"guid": phone.guid, "moniker": phone.moniker}, True]
            assert phone.moniker in await page.js("document.querySelector('.phone-set').textContent")
            assert await page.js("document.documentElement.scrollWidth") <= 412     # no sideways scrolling

            # Save, typed into the masked numeric field.
            await page.js("(() => { const i = document.querySelector('.ps-pin input'); i.value = '%s'; i.dispatchEvent(new Event('input')); "
                          "return [i.type, i.inputMode]; })()" % PIN)
            assert await page.js("[document.querySelector('.ps-pin input').type, document.querySelector('.ps-pin input').inputMode]") == ["password", "numeric"]
            await page.js("document.querySelector('.ps-pin button[type=submit]').click()")
            await eventually(lambda: phone.config == {"phone": {"unlock_pin": PIN}})
            await page.until("[...document.querySelectorAll('.phone-set .badge')].some(b => b.textContent === 'set')")
            assert PIN not in await page.js("document.body.innerHTML")
            with hub._lock:
                record = hub._db.execute("SELECT body FROM records WHERE type = 'config'").fetchone()[0]
            assert json.loads(record)["values"] == {"phone": {"unlock_pin": "secret:unlock-pin"}}
            assert PIN not in journal_text(hub)

            # A permission's button asks on the phone; the row then says what the phone says.
            row = "document.querySelector('.ps-row[data-access=texts]')"
            assert await page.js(row + ".querySelector('.badge').textContent") == "not given"
            await page.js(row + ".querySelector('button').click()")
            await page.until(row + ".querySelector('.badge').textContent === 'given'")
            assert phone.asked == ["texts"]
            assert "Needs Location first" in await page.js("document.querySelector('.ps-row[data-access=location_always]').textContent")

            # Remove.
            await page.js("document.querySelector('.ps-pin button.danger').click()")
            await eventually(lambda: phone.config == {})
            await page.until("[...document.querySelectorAll('.phone-set .badge')].some(b => b.textContent === 'not set')")

            # The Workers page: the phone's own row says it is this phone, and its card has the same section.
            await page.cmd("Page.navigate", url=hub.base + "/workers?worker=" + phone.moniker)
            await page.until("[...document.querySelectorAll('.wrow .badge')].some(b => b.textContent === 'this phone')")
            await page.until("!!document.querySelector('.wdetail .phone-set .ps-row[data-access=texts]')")
            assert page.errors == []
    finally:
        await phone.stop()
        await hub.stop_serving()
        hub.close()
