"""The inventory plugin's page (Bake, 18 Dec 2026: "build the UI. Around inventory. Add it under the work
section"): plugins/inventory/site/inventory.js, in the Work segment (P2, PL1).

Through real HTTP on localhost, as the browser asks: installed by hand, the page is in the nav under Work,
its address serves the shell and its file is served to a session only. Then in headless Chrome against
that hub: the list with its search and filters, an item added, a count changed with a reason, a stale
count refused in plain words, an edit, the history, archive and restore.

Every fixture is made up."""

import asyncio
import importlib.util
import json
import pathlib
import re

import pytest
import yarl

from rook_hub import Hub
from test_asset_versions import version
from test_inventory import PLUGIN
from test_site import ask, browser, login

PAGE = PLUGIN / "site" / "inventory.js"
WHY = "a test of the inventory page"


def SCHEMAS_OF():
    """The plugin's cap schemas, from its hub module."""
    spec = importlib.util.spec_from_file_location("inventory_hub_schemas", PLUGIN / "hub.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SCHEMAS


async def served_hub(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "correct horse", first=True)["guid"]
    return hub, f"http://{host}:{port}", alice


def test_the_page_is_under_work_and_served(tmp_path):
    asyncio.run(_nav(tmp_path))


async def _nav(tmp_path):
    hub, base, _ = await served_hub(tmp_path)
    try:
        async with browser() as client, browser() as stranger:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            status, reply = await ask(client, "GET", base + "/api/session")
            [work] = [s for s in reply["nav"] if s["segment"] == "Work"]
            assert "Inventory" not in [p["label"] for p in work["pages"]]

            status, reply = await ask(client, "POST", base + "/api/plugins", {"path": str(PLUGIN)})
            assert status == 200, reply
            assert reply["installed"]["pages"] == [{"segment": "Work", "title": "Inventory", "path": "/plugins/inventory/inventory"}]
            status, reply = await ask(client, "GET", base + "/api/session")
            assert [s["segment"] for s in reply["nav"]] == ["Hub", "Work"]          # no segment of its own
            [work] = [s for s in reply["nav"] if s["segment"] == "Work"]
            assert {"id": "inventory/inventory", "label": "Inventory", "path": "/plugins/inventory/inventory",
                    "script": f"/plugin-files/inventory/site/inventory.js?v={version(PAGE)}", "plugin": "inventory"} in work["pages"]
            status, reply = await ask(client, "GET", base + "/api/plugins")
            [listed] = [p for p in reply["plugins"] if p["name"] == "inventory"]
            assert listed["version"] == "0.2.0" and listed["pages"][0]["path"] == "/plugins/inventory/inventory"

            async with client.get(base + "/plugins/inventory/inventory") as response:
                assert response.status == 200 and "shell.js" in await response.text()
            async with client.get(base + "/plugin-files/inventory/site/inventory.js") as response:
                assert response.status == 200 and response.headers["Content-Type"].startswith("text/javascript")
                assert await response.read() == PAGE.read_bytes()
            async with stranger.get(base + "/plugin-files/inventory/site/inventory.js") as response:
                assert response.status == 401
            async with client.get(base + "/plugin-files/inventory/hub.py") as response:
                assert response.status == 404
    finally:
        await hub.stop_serving()
        hub.close()


def test_the_page_calls_only_the_plugins_caps():
    """Each cap the page calls is one the plugin serves, with arguments its schema takes."""
    text = PAGE.read_text()
    called = set(re.findall(r"call\('hub', 'inventory\.([a-z]+)'", text)) | set(re.findall(r"write\('inventory\.([a-z]+)'", text))
    assert called == {"list", "add", "adjust", "update", "archive", "history"}
    assert called <= set(SCHEMAS_OF())
    for name in ("name", "unit", "tags", "location", "low_at", "note", "expires", "in_use_by"):
        assert name in SCHEMAS_OF()["update"]["properties"] and name in text


# ------------------------------------------------------------------ the page, in headless Chrome

def test_the_inventory_page(tmp_path):
    from chrome import CHROME
    if CHROME is None:
        pytest.skip("no Chrome to drive the page with")
    asyncio.run(_page(tmp_path))


ROWS = "[...document.querySelectorAll('.tbl:not(.history) > .tr')]"
NAMES = f"JSON.stringify({ROWS}.map(r => r.querySelector('.cell-title').textContent))"


def typed(label, value):
    """Set an input, select or textarea by its aria-label, as typing does (Vue reads the event)."""
    return (f"(() => {{ const e = [...document.querySelectorAll('[aria-label=\"{label}\"]')].pop();"
            f" e.value = {json.dumps(value)}; e.dispatchEvent(new Event(e.tagName === 'SELECT' ? 'change' : 'input')); }})()")


def button(text):
    return f"[...document.querySelectorAll('button')].filter(b => b.textContent.trim() === {json.dumps(text)}).pop().click()"


async def _page(tmp_path):
    from chrome import Chrome
    hub, base, alice = await served_hub(tmp_path)

    async def ok(cap, **args):
        reply = await hub.call("hub", cap, args, WHY, user=alice)
        assert reply["type"] == "result", reply
        return hub.joined(reply)
    try:
        assert (await hub.call("hub", "plugin.install", {"path": str(PLUGIN)}, WHY, user=alice))["type"] == "result"
        aa = await ok("inventory.add", name="AA batteries", quantity=12, tags=["parts", "batteries"],
                      location="garage bin 4", low_at=4)
        await ok("inventory.add", name="Rice", quantity=2, unit="kg", tags=["pantry"], location="pantry top shelf",
                 low_at=3, expires="2000-01-01")
        await ok("inventory.add", name="PLA black", quantity=1.5, unit="kg", tags=["filament"], location="shelf",
                 in_use_by="printer")
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            await page.cmd("Page.navigate", url=f"{base}/plugins/inventory/inventory")
            await page.until(f"{ROWS}.length === 3")
            assert json.loads(await page.js(NAMES)) == ["AA batteries", "PLA black", "Rice"]
            rice = await page.js(f"{ROWS}.find(r => r.textContent.includes('Rice')).textContent")
            assert "2 kg" in rice and "low" in rice and "2000-01-01" in rice
            await page.shot("inventory-list.png")

            # Search and each filter narrow the list; cleared, all three are back.
            await page.js(typed("Search the inventory", "bin 4"))
            await page.until(f"{NAMES} === '[\"AA batteries\"]'")
            await page.js(typed("Search the inventory", ""))
            await page.js(typed("Filter by tag", "filament"))
            await page.until(f"{NAMES} === '[\"PLA black\"]'")
            await page.js(typed("Filter by tag", ""))
            await page.js(typed("Filter by in use by", "print"))
            await page.until(f"{NAMES} === '[\"PLA black\"]'")
            await page.js(typed("Filter by in use by", ""))
            await page.js(typed("Filter by location", "pantry"))
            await page.until(f"{NAMES} === '[\"Rice\"]'")
            await page.js(typed("Filter by location", ""))
            await page.js("document.querySelector('[aria-label=\"Low only\"]').click()")
            await page.until(f"{NAMES} === '[\"Rice\"]'")
            await page.js("document.querySelector('[aria-label=\"Low only\"]').click()")
            await page.js(typed("Filter by expiry", "7"))
            await page.until(f"{NAMES} === '[\"Rice\"]'")
            await page.js(typed("Filter by expiry", ""))
            await page.until(f"{ROWS}.length === 3")
            assert "low=1" not in await page.js("location.search")

            # Add an item with every field.
            await page.js(button("+ Add item"))
            await page.until("!!document.querySelector('[aria-label=\"Name\"]')")
            for label, value in (("Name", "Tinned tomatoes"), ("Quantity", "6"), ("Unit", "cans"), ("Tags", "pantry, tins"),
                                 ("Location", "pantry bottom shelf"), ("Low at", "2"), ("Expires", "2099-03-01"),
                                 ("In use by", "soup night"), ("Note", "the chopped kind")):
                await page.js(typed(label, value))
            await page.js("document.querySelector('form button[type=submit]').click()")
            await page.until(f"{ROWS}.length === 4")
            [tins] = [i for i in await ok("inventory.list") if i["name"] == "Tinned tomatoes"]
            assert (tins["quantity"], tins["unit"], tins["tags"], tins["location"], tins["low_at"], tins["expires"],
                    tins["in_use_by"], tins["note"]) == (6, "cans", ["pantry", "tins"], "pantry bottom shelf", 2,
                                                         "2099-03-01", "soup night", "the chopped kind")

            # Open AA batteries and use 3, with a reason.
            await page.js(f"{ROWS}.find(r => r.textContent.includes('AA batteries')).click()")
            await page.until("!!document.querySelector('[aria-label=\"Reason\"]')")
            await page.js(typed("How", "minus"))
            await page.js(typed("Amount", "3"))
            await page.js(typed("Reason", "used 3 for the porch light"))
            await page.js(button("Apply"))
            await page.until(f"{ROWS}.find(r => r.textContent.includes('AA batteries')).textContent.includes('9 pcs')")
            assert (await ok("inventory.get", id=aa["id"]))["changes"][0]["reason"] == "used 3 for the porch light"

            # Someone else counts them meanwhile: the page's next change is refused, plainly, and shows theirs.
            await ok("inventory.adjust", id=aa["id"], set=20, reason="counted the drawer")
            await page.js(typed("How", "minus"))
            await page.js(typed("Amount", "1"))
            await page.js(typed("Reason", "used 1"))
            await page.js(button("Apply"))
            await page.until("!!document.querySelector('.item-detail .callout.bad')")
            said = await page.js("document.querySelector('.item-detail .callout.bad').textContent")
            assert "Someone else changed this item" in said and "revision" not in said
            await page.until(f"{ROWS}.find(r => r.textContent.includes('AA batteries')).textContent.includes('20 pcs')")
            assert (await ok("inventory.get", id=aa["id"]))["quantity"] == 20
            await page.js(typed("How", "set"))
            await page.js(typed("Amount", "19"))
            await page.js(typed("Reason", "counted again"))
            await page.js(button("Apply"))
            await page.until(f"{ROWS}.find(r => r.textContent.includes('AA batteries')).textContent.includes('19 pcs')")

            # Edit: only what changed goes.
            await page.js(button("Edit"))
            await page.until("!!document.querySelector('[aria-label=\"Edit location\"]')")
            await page.js(typed("Edit location", "garage bin 5"))
            await page.js(typed("Edit in use by", "doorbell"))
            await page.js(button("Save"))
            await page.until(f"{ROWS}.find(r => r.textContent.includes('AA batteries')).textContent.includes('garage bin 5')")
            changes = await ok("inventory.history", id=aa["id"])
            assert changes[-1]["op"] == "update" and changes[-1]["data"]["in_use_by"] == "doorbell"
            assert changes[-1]["data"]["tags"] == ["parts", "batteries"] and changes[-1]["data"]["low_at"] == 4

            # History: every change, newest first, with who and why.
            await page.js(button("History"))
            await page.until("document.querySelectorAll('.history .tr').length === 5")
            lines = json.loads(await page.js("JSON.stringify([...document.querySelectorAll('.history .tr')].map(r => r.textContent))"))
            assert "edited" in lines[0] and "counted again" in lines[1] and "counted the drawer" in lines[2]
            assert "used 3 for the porch light" in lines[3] and "person:Alice" in lines[3] and "added with 12" in lines[4]
            await page.shot("inventory-history.png")

            # Archive: gone from the list; shown with the archived ones, and restored.
            await page.js(button("Archive"))
            await page.until(f"{ROWS}.length === 3")
            await page.js("document.querySelector('[aria-label=\"Show archived\"]').click()")
            await page.until(f"{NAMES} === '[\"AA batteries\"]'")
            await page.js(f"{ROWS}[0].click()")
            await page.js(button("Restore"))
            await page.until(f"{ROWS}.length === 0")
            await page.js("document.querySelector('[aria-label=\"Show archived\"]').click()")
            await page.until(f"{ROWS}.length === 4")
            assert not (await ok("inventory.get", id=aa["id"]))["archived"]
            assert page.errors == []
    finally:
        await hub.stop_serving()
        hub.close()
