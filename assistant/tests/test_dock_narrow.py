"""The Rook Assistant's dock on core's site at phone width (brief AP10, the dock's part of core's
tests/test_site_narrow.py, which checks core's pages without it): the phone opens on the chat; "Pages"
goes to the pages and stays so from page to page; on every core page the dock's control (#dock-phone)
is not covered and clear of the top bar's (#nav-open); choosing a page in the navigation does not open
the chat; and the chat is as it was, its control saying "Pages" over the top bar. In the app, a page
opens once the chat is put aside.

In headless Chrome with the dock's stand-in agent (test_site_dock); skipped where Chrome is not installed.
With ROOK_DOCK_SHOTS set to a folder, the test leaves screenshots there."""

import asyncio
import json

import yarl

from chrome import screen
from test_site import browser, login
from test_site_dock import Chrome, StandIn, pytestmark  # noqa: F401  (skipped without Chrome)
from test_site_narrow import APART, PHONE, SHOWN, UNCOVERED, seeded


def stand_in(hub):
    agent, real = StandIn(hub), hub.call_or_follow

    async def call_or_follow(worker, cap, args, why, **actor):
        if worker == "hub" and cap in ("agent.site", "agent.chat.send", "agent.chat.read"):
            return {"type": "result", "id": "-", "result": await agent.answer(cap, args)}
        return await real(worker, cap, args, why, **actor)
    hub.call_or_follow = call_or_follow
    return agent


def test_the_dock_at_phone_width_on_every_core_page(tmp_path):
    asyncio.run(narrow(tmp_path))


async def narrow(tmp_path):
    hub, base, box = await seeded(tmp_path)
    stand_in(hub)
    try:
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
            async with client.get(base + "/api/session") as response:
                pages = [p for s in (await response.json())["nav"] for p in s["pages"]]

        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            await screen(page, PHONE)

            async def loaded(path):
                await page.until(f"location.pathname === {json.dumps(path)} && "
                                 "!!document.querySelector('main.main h1') && !!document.querySelector('#dock-phone') && "
                                 "!document.querySelector('#dock').hidden")
                await asyncio.sleep(0.4)                 # the page's own reads come in

            # The phone opens on the chat; "Pages" goes to the pages, and stays so from page to page.
            await page.cmd("Page.navigate", url=base + "/workers")
            await loaded("/workers")
            await page.until("document.body.classList.contains('dock-open')")
            await page.js("document.querySelector('#dock-phone').click(); true")
            await page.until("!document.body.classList.contains('dock-open')")

            # For each page: the dock's control is clear of the navigation's and not covered, and a page
            # chosen in the navigation does not open the chat.
            for here, there in zip(pages, pages[1:] + pages[:1]):
                assert await page.js(f"{UNCOVERED}('#nav-open') && {UNCOVERED}('#dock-phone') && {APART}('#nav-open', '#dock-phone')"), here
                await page.js("document.querySelector('#nav-open').click(); true")
                await page.until("document.body.classList.contains('nav-open')")
                link = f".sidebar .nav a[href={json.dumps(there['path'])}]"
                await page.js(f"document.querySelector({json.dumps(link)}).click(); true")
                await loaded(there["path"])
                assert not await page.js("document.body.classList.contains('nav-open') || document.body.classList.contains('dock-open')")

            # The chat is as it was: the dock's control over it says Pages, and the top bar is under it.
            await page.js("document.querySelector('#dock-phone').click(); true")
            await page.until("document.body.classList.contains('dock-open')")
            assert await page.js("document.querySelector('#dock-phone').textContent") == "Pages"
            assert await page.js(f"{UNCOVERED}('#dock-phone') && !{UNCOVERED}('#nav-open')")
            await page.shot("narrow-chat.png")
            assert [e for e in page.errors if "WebGL" not in e] == []
    finally:
        await box.stop()
        await hub.stop_serving()
        hub.close()


def test_in_the_app_the_chat_comes_first_then_this_phone(tmp_path):
    asyncio.run(in_the_app(tmp_path))


async def in_the_app(tmp_path):
    """The app (AP9's stand-in for the app's rookApp) at 390 wide: it opens on the chat, and Settings > This
    phone shows once the chat is put aside (core's tests/test_site_narrow.py checks the page fits)."""
    from test_phone_settings import stand_in_app, started
    hub, phone = await started(tmp_path)
    stand_in(hub)                            # the dock's stand-in agent: setup done, so the pages show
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
            assert [e for e in page.errors if "WebGL" not in e] == []
    finally:
        await phone.stop()
        await hub.stop_serving()
        hub.close()
