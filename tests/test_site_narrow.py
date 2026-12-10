"""The hub's site at phone width (brief AP10): at 760 CSS px and under the sidebar is out of the way,
reached by one control (#nav-open) in a top bar that names the page, and it slides over the page when
open; choosing a page closes it. Every core page fits in one column: nothing is wider than the screen
and the page area never scrolls sideways (a table that cannot fit scrolls inside its own box). The
dock's control (#dock-phone) still works and nothing covers it. A wide screen is as it was: the
sidebar a column, no top bar.

In headless Chrome with the dock's stand-in agent (test_site_dock); skipped where Chrome is not
installed. With ROOK_DOCK_SHOTS set to a folder, the test leaves screenshots there."""

import asyncio
import json
import os

import yarl
from nacl.signing import SigningKey

from helpers import link_fields
from rook_hub import Hub, records
from test_phone_layout import screen
from test_site import browser, login
from test_site_dock import Chrome, StandIn, pytestmark  # noqa: F401  (skipped without Chrome)
from test_site_pages import Box, job
from test_site_plugins import SHELF

PHONE = {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True, "screenWidth": 390, "screenHeight": 844}
WIDE = {"width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False, "screenWidth": 1280, "screenHeight": 800}
BOX = "(s => { const e = document.querySelector(s); return e ? JSON.parse(JSON.stringify(e.getBoundingClientRect())) : null; })"
SHOWN = "(s => { const e = document.querySelector(s); return !!e && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0; })"

# What is wider than the screen: the page area's own sideways scroll, and each element that reaches past
# the screen's right edge and is not inside a box of the page that scrolls or clips it.
WIDER = """(() => {
  const W = innerWidth, main = document.querySelector('main.main'), out = [];
  if (document.documentElement.scrollWidth > W) out.push('the document: ' + document.documentElement.scrollWidth);
  if (main && main.scrollWidth > main.clientWidth) out.push('the page area: ' + main.scrollWidth + ' > ' + main.clientWidth);
  for (const e of document.querySelectorAll('main.main *')) {
    const r = e.getBoundingClientRect();
    if (!r.width || r.right <= W + 0.5 || getComputedStyle(e).position === 'fixed') continue;
    let p = e.parentElement, held = false;
    for (; p && p !== main; p = p.parentElement)
      if (getComputedStyle(p).overflowX !== 'visible' && p.getBoundingClientRect().right <= W + 0.5) { held = true; break; }
    if (!held) out.push((e.className && e.className.baseVal === undefined ? e.tagName.toLowerCase() + '.' + String(e.className).split(' ').join('.') : e.tagName.toLowerCase())
                        + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  return out.slice(0, 12);
})()"""

# What sits on top of the middle of `s`: true when it is `s` itself (or inside it).
UNCOVERED = """(s => { const e = document.querySelector(s), r = e.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !!top && e.contains(top); })"""
APART = """((a, b) => { const r = document.querySelector(a).getBoundingClientRect(), q = document.querySelector(b).getBoundingClientRect();
  return r.right <= q.left || q.right <= r.left || r.bottom <= q.top || q.bottom <= r.top; })"""


async def seeded(tmp_path):
    """A hub with something on every page: a worker online with caps, a knock waiting, a chain of
    jobs that ran, two secrets, a token, a file, the journal those made, and a plugin's page (the
    sample plugin shelf's, in the Library segment)."""
    hub = Hub(tmp_path / "hub", vault_key=os.urandom(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "correct horse", first=True)
    hub.auth.create_user("Bob", "battery staple")
    a = {"user": alice["guid"], "token": None}
    box = Box(hub, "desk-with-a-long-name", alice["guid"])
    await box.connect()
    hub.plugins.install(SHELF, a)
    knock = SigningKey.generate()
    hub.knock({"type": "knock", "protocol": 1, "name": "porch-light", "key": knock.verify_key.encode().hex(),
               "macs": ["24:6f:28:aa:bb:cc"], "caps": [{"name": "gpio.write", "description": "Set a pin.", "schema": {},
                                                       "returns": "result"}], **link_fields(knock)})
    first = (await hub.call("hub", "job.create", job("light the porch when the door opens", "door.open", {},
                                                     box.moniker, "demo.echo", {"text": "on"}), "seed", **a))["result"]["job"]
    await hub.call("hub", "job.create", job("then say it failed", "job.success", {"job_moniker": first["moniker"]},
                                            box.moniker, "demo.fail"), "seed", **a)
    hub.events.emit("door.open", {"door": "front"}, **a)
    await hub.call("hub", "secret.create", {"scope": "hub", "name": "deploy-key-for-the-long-named-server", "value": "x" * 40}, "seed", **a)
    await hub.call("hub", "secret.create", {"scope": f"worker:{box.moniker}", "name": "root-password", "value": "pw"}, "seed", **a)
    hub.auth.mint("agent", user=alice["guid"])
    records.store_blob(hub, b"%PDF-1.4 a manual", "application/pdf", "the-lamp-manual-with-a-long-file-name.pdf", "the vendor manual", **a)
    await hub.call(box.guid, "demo.echo", {"text": "a call with a long why"}, "a why that is a long sentence " * 4, **a)
    return hub, f"http://{host}:{port}", box


def test_every_core_page_fits_a_phone_and_a_wide_screen_is_as_it_was(tmp_path):
    asyncio.run(narrow(tmp_path))


async def narrow(tmp_path):
    hub, base, box = await seeded(tmp_path)
    agent = StandIn(hub)
    real = hub.call_or_follow

    async def call_or_follow(worker, cap, args, why, **actor):
        if worker == "hub" and cap in ("agent.site", "agent.chat.send", "agent.chat.read"):
            return {"type": "result", "id": "-", "result": await agent.answer(cap, args)}
        return await real(worker, cap, args, why, **actor)
    hub.call_or_follow = call_or_follow
    wider = {}
    try:
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
            async with client.get(base + "/api/session") as response:
                pages = [p for s in (await response.json())["nav"] for p in s["pages"]]
            async with client.get(base + "/api/settings") as response:
                sections = [s["id"] for s in (await response.json())["sections"]]
        assert [p["id"] for p in pages] == ["workers", "auth", "secrets", "jobs", "data", "settings", "knowledge/knowledge", "tasks/tasks", "tasks/projects",
                                         "shelf/shelf"]
        assert {"hub", "plugins", "phone"} <= set(sections), sections

        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            await screen(page, PHONE)

            async def loaded(path):
                at = "location.pathname + location.search" if "?" in path else "location.pathname"   # Settings adds its section
                await page.until(f"{at} === {json.dumps(path)} && "
                                 "!!document.querySelector('main.main h1') && !!document.querySelector('#dock-phone') && "
                                 "!document.querySelector('#dock').hidden")
                await asyncio.sleep(0.4)                 # the page's own reads come in

            async def fits(name):
                await page.shot(f"narrow-{name.replace('/', '-')}.png")
                found = await page.js(WIDER)
                if found:
                    wider[name] = found

            # The phone opens on the chat; "Pages" goes to the pages, and stays so from page to page.
            await page.cmd("Page.navigate", url=base + "/workers")
            await loaded("/workers")
            await page.until("document.body.classList.contains('dock-open')")
            await page.js("document.querySelector('#dock-phone').click(); true")
            await page.until("!document.body.classList.contains('dock-open')")

            # 1. For each page: the one control opens the navigation over the page, a page is chosen
            #    there, the navigation closes, the page's title shows, the page fits, and the dock's
            #    control is clear of the navigation's and not covered.
            for here, there in zip(pages, pages[1:] + pages[:1]):
                assert await page.js(f"{SHOWN}('#nav-open') && {SHOWN}('.phone-bar')"), here
                assert await page.js(f"{BOX}('.sidebar').right") <= 0, here           # out of the way
                assert await page.js("document.querySelector('.phone-bar .phone-title').textContent") == here["label"]
                assert await page.js(f"{UNCOVERED}('#nav-open') && {UNCOVERED}('#dock-phone') && {APART}('#nav-open', '#dock-phone')"), here
                await fits(here["id"])
                await page.js("document.querySelector('#nav-open').click(); true")
                await page.until(f"document.body.classList.contains('nav-open') && {BOX}('.sidebar').left === 0")
                side = await page.js(f"{BOX}('.sidebar')")
                assert side["width"] <= PHONE["width"] - 40 and side["height"] == PHONE["height"], side   # over the page, the page's edge still seen
                assert await page.js("document.querySelector('#nav-open').getAttribute('aria-expanded')") == "true"
                link = f".sidebar .nav a[href={json.dumps(there['path'])}]"
                assert await page.js(f"{UNCOVERED}({json.dumps(link)})"), there
                await page.shot(f"narrow-{here['id'].replace('/', '-')}-nav.png")
                await page.js(f"document.querySelector({json.dumps(link)}).click(); true")
                await loaded(there["path"])
                assert not await page.js("document.body.classList.contains('nav-open') || document.body.classList.contains('dock-open')")

            # The navigation closes without choosing a page too: its scrim, and Escape.
            await page.js("document.querySelector('#nav-open').click(); true")
            await page.until("document.body.classList.contains('nav-open')")
            await page.js("document.querySelector('.nav-scrim').click(); true")
            await page.until(f"!document.body.classList.contains('nav-open') && {BOX}('.sidebar').right <= 0")
            await page.js("document.querySelector('#nav-open').click(); true")
            await page.until("document.body.classList.contains('nav-open')")
            await page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'})); true")
            await page.until("!document.body.classList.contains('nav-open')")

            # 2. Each Settings section, and the pages' own parts opened: a worker's detail, the new-job
            #    form, a job's drawer, the journal and the records, the tokens.
            for section in sections:
                await page.cmd("Page.navigate", url=f"{base}/settings?section={section}")
                await loaded(f"/settings?section={section}")
                await fits("settings-" + section)
            button = "[...document.querySelectorAll({0!r})].find(b => {1}.test(b.textContent))".format
            for path, opening, name in (
                    ("/workers", ("document.querySelector('.wrow')", "scroll .wrow"), "workers-open"),
                    ("/workers", button(".seg button", "/grid/i"), "workers-grid"),
                    ("/jobs", button(".btn", "/new job/i"), "jobs-new"),
                    ("/jobs", button(".tbl .tr.click", "/light the porch/"), "jobs-job"),
                    ("/jobs", (button(".tbl .tr.click", "/light the porch/"), "document.querySelector('[style*=grid-template-columns].tr.click, .run-step')"), "jobs-drawer"),
                    ("/data", button(".tabs button", "/journal/i"), "data-journal"),
                    ("/data", button(".tabs button", "/records/i"), "data-records"),
                    ("/auth", button(".tabs button", "/tokens/i"), "auth-tokens")):
                await page.cmd("Page.navigate", url=base + path)
                await loaded(path)
                for step in (opening if isinstance(opening, tuple) else (opening,)):
                    if step.startswith("scroll "):            # for the screenshot
                        await page.js(f"document.querySelector({json.dumps(step[7:])}).scrollIntoView(); true")
                        continue
                    await page.until(f"!!({step})")
                    await page.js(f"({step}).click(); true")
                    await asyncio.sleep(0.5)
                await fits(name)
                if name == "jobs-drawer":
                    drawer = await page.js(f"{BOX}('.drawer')")
                    assert drawer and drawer["left"] >= 0 and drawer["right"] <= PHONE["width"], drawer

            # 3. The chat is as it was: the dock's control over it says Pages, and the top bar is under it.
            await page.js("document.querySelector('#dock-phone').click(); true")
            await page.until("document.body.classList.contains('dock-open')")
            assert await page.js("document.querySelector('#dock-phone').textContent") == "Pages"
            assert await page.js(f"{UNCOVERED}('#dock-phone') && !{UNCOVERED}('#nav-open')")
            await page.shot("narrow-chat.png")

            # 4. A wide screen: the sidebar is a column beside the page, as before, and no top bar.
            await screen(page, WIDE)
            for p in pages:
                await page.cmd("Page.navigate", url=base + p["path"])
                await page.until(f"location.pathname === {json.dumps(p['path'])} && !!document.querySelector('main.main h1')")
                side, main = await page.js(f"{BOX}('.sidebar')"), await page.js(f"{BOX}('main.main')")
                assert (side["left"], side["top"], side["width"], side["height"]) == (0, 0, 184, WIDE["height"]), (p, side)
                assert main["left"] == 184, (p, main)
                assert not await page.js(f"{SHOWN}('.phone-bar') || {SHOWN}('#nav-open') || {SHOWN}('.nav-scrim')"), p
            await page.shot("wide-workers.png")

            assert [e for e in page.errors if "WebGL" not in e] == []
        assert wider == {}, json.dumps(wider, indent=1)
    finally:
        await box.stop()
        await hub.stop_serving()
        hub.close()


def test_in_the_app_this_phone_and_the_phones_card_fit_the_frame(tmp_path):
    asyncio.run(in_the_app(tmp_path))


async def in_the_app(tmp_path):
    """AP9's section for a phone (Settings > This phone) and the phone's card on the Workers page, in the
    app (AP9's stand-in for the app's rookApp) at 390 wide: inside the frame, nothing wider than the screen."""
    from test_phone_settings import stand_in_app, started
    hub, phone = await started(tmp_path)
    agent = StandIn(hub)                     # the dock's stand-in agent: setup done, so the pages show
    real = hub.call_or_follow

    async def call_or_follow(worker, cap, args, why, **actor):
        if worker == "hub" and cap in ("agent.site", "agent.chat.send", "agent.chat.read"):
            return {"type": "result", "id": "-", "result": await agent.answer(cap, args)}
        return await real(worker, cap, args, why, **actor)
    hub.call_or_follow = call_or_follow
    try:
        async with browser() as client:
            assert (await login(client, hub.base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(hub.base))["rook_session"].value
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=hub.base)
            await screen(page, PHONE)
            await page.cmd("Page.addScriptToEvaluateOnNewDocument", source=stand_in_app(phone.guid, phone.moniker))
            await page.cmd("Page.navigate", url=hub.base + "/settings")
            await page.until("document.body.classList.contains('dock-open') && !document.querySelector('#dock').hidden")
            await page.js("document.querySelector('#dock-phone').click(); true")      # the app opens on the chat: to the pages
            await page.until("!document.body.classList.contains('dock-open')")
            await page.until("!!document.querySelector('.phone-set .ps-row[data-access=texts]')")
            assert not await page.js("document.body.classList.contains('setup')")
            assert await page.js("document.querySelector('.tabs .on').textContent") == "This phone"
            assert await page.js(f"{SHOWN}('#nav-open')")
            await asyncio.sleep(0.5)
            await page.shot("narrow-app-this-phone.png")
            assert await page.js(WIDER) == []
            await page.cmd("Page.navigate", url=hub.base + "/workers?worker=" + phone.moniker)
            await page.until("!!document.querySelector('.wdetail .phone-set .ps-row[data-access=texts]')")
            await page.js("document.querySelector('.wdetail').scrollIntoView(); true")
            await asyncio.sleep(0.5)
            await page.shot("narrow-app-workers-phone-card.png")
            assert await page.js(WIDER) == []
            assert [e for e in page.errors if "WebGL" not in e] == []
    finally:
        await phone.stop()
        await hub.stop_serving()
        hub.close()
