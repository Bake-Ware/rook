"""Headless Chrome over the DevTools protocol, as /home/bake/rook/.git/core-briefs/site-render-check.py
drives it, for the tests that look at the site in a real browser. Skipped where Chrome is not installed
(pytestmark). With ROOK_DOCK_SHOTS set to a folder, Chrome.shot leaves screenshots there.

It came out of the dock's test (now the Rookie repo's tests/test_site_dock.py) when the house agent left core."""

import asyncio
import base64
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import urllib.request

import pytest
import websockets

from helpers import eventually

CHROME = shutil.which("google-chrome-stable") or shutil.which("google-chrome") or shutil.which("chromium")
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome to drive the site with")


# Chrome's own work on the internet, off: on a new profile (each test's) it otherwise fetches its
# components, optimization-guide models, a spelling dictionary and more while the test runs, and
# on a busy machine that held a page's script back past the test's waits (brief HA6). Tests reach
# no network but the hub's: everything but loopback goes to a proxy that is not there (port 9) and
# fails at once; Chrome never sends loopback to a proxy.
QUIET = ["--proxy-server=http://127.0.0.1:9",
         "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-default-apps",
         "--disable-extensions", "--disable-client-side-phishing-detection", "--metrics-recording-only",
         "--no-default-browser-check", "--disable-features=OptimizationGuideModelDownloading,OptimizationHintsFetching,"
         "OptimizationTargetPrediction,OptimizationHints,Translate,MediaRouter"]


class Chrome:
    """Headless Chrome with one page, driven over the DevTools protocol."""

    def __init__(self, flags=()):
        self.profile = tempfile.mkdtemp(prefix="dock-chrome.")
        self.proc = subprocess.Popen([CHROME, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.profile}",
                                      "--window-size=1360,850", "--no-first-run", "--enable-unsafe-swiftshader", *QUIET,
                                      *flags, "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.n, self.errors = 0, []

    async def __aenter__(self):
        port_file = pathlib.Path(self.profile) / "DevToolsActivePort"
        await eventually(port_file.exists, timeout=30)
        await eventually(lambda: len(port_file.read_text().split()) >= 1, timeout=30)
        port = int(port_file.read_text().split()[0])
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
        self.ws = await websockets.connect([t for t in targets if t["type"] == "page"][0]["webSocketDebuggerUrl"],
                                           max_size=50_000_000)
        for domain in ("Network", "Runtime", "Page"):
            await self.cmd(domain + ".enable")
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()
        self.proc.terminate()
        self.proc.wait()
        shutil.rmtree(self.profile, ignore_errors=True)

    async def cmd(self, method, **params):
        self.n += 1
        mine = self.n
        await self.ws.send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            message = json.loads(await self.ws.recv())
            if message.get("id") == mine:
                return message.get("result", message)
            if message.get("method") == "Runtime.exceptionThrown":
                details = message["params"]["exceptionDetails"]
                self.errors.append(details.get("exception", {}).get("description", details.get("text", "")))
            if message.get("method") == "Runtime.consoleAPICalled" and message["params"]["type"] == "error":
                self.errors.append(str(message["params"]["args"][0].get("value", "")))

    async def js(self, expression):
        reply = await self.cmd("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in reply, reply
        return reply["result"].get("value")

    async def until(self, expression, timeout=20):
        """Wait until `expression` is truthy in the page (one that throws is not yet); its value. A look
        the page's own navigation cut off (DevTools answers an error, "Execution context was destroyed",
        not a result: the dock opening a page does that) is not yet either."""
        start = time.monotonic()
        while time.monotonic() - start < timeout:
            reply = await self.cmd("Runtime.evaluate", returnByValue=True, awaitPromise=True,
                                   expression=f"(() => {{ try {{ return ({expression}); }} catch (e) {{ return false; }} }})()")
            assert "exceptionDetails" not in reply, reply
            value = reply["result"].get("value") if "result" in reply else None
            if value:
                return value
            await asyncio.sleep(0.1)
        state = await self.js("JSON.stringify({at: location.pathname, body: document.body.className, "
                              "rookie: [...document.querySelectorAll('.rookie')].map(r => r.className)})")
        raise AssertionError(f"never true in the page: {expression} (the page: {state}; errors: {self.errors})")

    async def shot(self, name):
        folder = os.environ.get("ROOK_DOCK_SHOTS")
        if folder:
            data = (await self.cmd("Page.captureScreenshot", format="png"))["data"]
            (pathlib.Path(folder) / name).write_bytes(base64.b64decode(data))


async def screen(page, metrics):
    """The page's screen becomes `metrics`, and the test goes on once the page has its width: a page
    loaded before that (on a busy machine) reads the screen it had, a phone's or a wide one."""
    await page.cmd("Emulation.setDeviceMetricsOverride", **metrics)
    await page.until(f"screen.width === {metrics['width']}")
