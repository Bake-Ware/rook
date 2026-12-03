"""The Rook remote's Core firmware and the hub's firmware feed (parity brief E1).

The firmware is built for this machine (firmware/host): rookcore and the remote app exactly as the
ESP32-S3 build compiles them, with a stand-in board (a text screen, settings in files, two firmware
slots in files with the bootloader's rollback). It runs as a real process against a real hub over
the real carrier (Telesthete over WebSocket on loopback). No ESP32 is flashed or emulated here; the
pull request says so.

1. Its crypto against Rook's own link vectors (protocol/vectors.json) and Telesthete's frame keys.
2. Knock, approval, link, heartbeat; the remote's caps and events; the key kept across restarts,
   and a 0.5 remote's seed giving the key 0.5 announced.
3. Updates: 0.5's remote.update from a URL, the feed's push of the version the hub wants, the
   device asking from its menu, and a build that cannot reach a hub rolled back.
"""

import asyncio
import base64
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import time

import aiohttp.web
import pytest
from nacl.signing import SigningKey

from rook_hub import Hub

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOST = ROOT / "firmware" / "host"
LAYOUT = "up,down,left,right,ok,back,home,input,vol+,vol-,power"
TEXT = "rook-firmware-kind:{kind}\0rook-firmware-version:{version}\0"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The host build of the firmware, and the vector checker, compiled from this tree."""
    if not (shutil.which("make") and shutil.which("g++") and shutil.which("gcc")):
        pytest.skip("make, g++ and gcc build the firmware for this machine; this one lacks them")
    out = tmp_path_factory.mktemp("firmware-build")
    done = subprocess.run(["make", "-C", str(HOST), f"BUILD={out}", "-j4", f"{out}/rook-remote-host", f"{out}/vectors"],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return out


async def until(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


def image(version, kind="remote-host", size=100_000):
    """A build for the host board: what a real image carries, the marks, in some bytes."""
    return b"ROOKHOST\n" + TEXT.format(kind=kind, version=version).encode() + os.urandom(size)


# ------------------------------------------------------------------------ 1. the crypto

def test_the_crypto_matches_the_link_vectors_and_telesthete(built):
    vectors = json.loads((ROOT / "protocol" / "vectors.json").read_text())["link"]
    got = json.loads(subprocess.run([str(built / "vectors"), "link"], input=(ROOT / "protocol" / "vectors.json").read_text(),
                                    capture_output=True, text=True, check=True).stdout)
    for want, have in zip(vectors["valid"], got):
        assert have["worker_key"] == want["worker_key"] and have["worker_link_key"] == want["worker_link_key"]
        assert have["worker_ephemeral"] == want["worker_ephemeral"]
        assert have["link_signature"] == want["link_signature"]
        assert have["link_open_signature"] == want["link_open"]["signature"]
        assert (have["ee"], have["ss"], have["psk"], have["band_id"]) == (want["ee"], want["ss"], want["psk"], want["band_id"])
        assert have["accept_verifies"] is True and have["tampered_accept_verifies"] is False
    refused = [g for g in got if "refused" in g]
    assert refused and all(g["refused"] for g in refused)

    # A frame body sealed under a Telesthete session key opens with Telesthete's own crypto.
    from telesthete.protocol.crypto import BandCrypto
    psk, epoch, seq, aad = vectors["valid"][0]["psk"], 1733170000123, 987654321, bytes([2, 0, 0])
    plain = b"a heartbeat " * 100
    sealed, opens = subprocess.run([str(built / "vectors"), "seal", psk, str(epoch), str(seq), aad.hex(), plain.hex()],
                                   capture_output=True, text=True, check=True).stdout.split()
    assert opens == "opens"
    crypto = BandCrypto(psk, session=epoch)
    assert bytes.fromhex(sealed) == crypto.encrypt(seq, plain, aad)
    assert crypto.decrypt(seq, bytes.fromhex(sealed), aad) == plain


# ------------------------------------------------------------------------ the rig

class Device:
    """The host build as a process: what it prints, and its buttons on stdin."""

    def __init__(self, built, state, base, name="remote"):
        self.args = [str(built / "rook-remote-host"), "--state", str(state), "--hub", base, "--layout", LAYOUT]
        if name:
            self.args += ["--name", name]
        self.state = state
        self.lines = []

    async def start(self):
        self.state.mkdir(parents=True, exist_ok=True)
        self.process = await asyncio.create_subprocess_exec(*self.args, stdin=asyncio.subprocess.PIPE,
                                                            stdout=asyncio.subprocess.PIPE)
        self.reader = asyncio.create_task(self._read())
        return self

    async def _read(self):
        while line := await self.process.stdout.readline():
            self.lines.append(line.decode(errors="replace").rstrip("\n"))

    async def said(self, text, since=0, timeout=20.0):
        return await until(lambda: next((l for l in self.lines[since:] if text in l), None), timeout)

    def screens(self):
        return [l[len("screen|"):] for l in self.lines if l.startswith("screen|")]

    async def press(self, *names, verb="press"):
        for name in names:
            self.process.stdin.write(f"{verb} {name}\n".encode())
            await self.process.stdin.drain()
            await asyncio.sleep(0.15)

    async def stop(self):
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        self.reader.cancel()


class Rig:
    def __init__(self, tmp_path, built):
        self.tmp_path, self.built = tmp_path, built
        self.events = []

    async def serve(self, port=0):
        self.hub = Hub(self.tmp_path / "hub")
        emit = self.hub.events.emit

        def kept(name, payload, **kw):
            self.events.append((name, payload))
            return emit(name, payload, **kw)
        self.hub.events.emit = kept
        host, self.port = await self.hub.serve("127.0.0.1", port)
        self.base = f"http://{host}:{self.port}"
        return self

    async def stop(self):
        await self.hub.stop_serving()
        self.hub.close()

    async def __aenter__(self):
        await self.serve()
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        return self

    async def __aexit__(self, *exc):
        for device in getattr(self, "devices", []):
            await device.stop()
        if self.hub._runner is not None:
            await self.stop()

    async def device(self, state=None, approve=True):
        device = await Device(self.built, state or self.tmp_path / "remote", self.base).start()
        self.devices = getattr(self, "devices", []) + [device]
        if approve:
            key = (await device.said("; key ")).rsplit(" ", 1)[1]
            await until(lambda: any(p["key"] == key for p in self.hub.list_pending()))
            self.guid = self.hub.approve(key, user=self.alice)["guid"]
            device.key = key
            await device.said("Linked to ")
        return device

    async def call(self, cap, worker=None, **args):
        reply = await self.hub.call(worker or self.guid, cap, args, "a test of the remote's firmware", user=self.alice)
        assert reply["type"] == "result", reply
        return reply["result"]

    async def hub_call(self, cap, **args):
        return await self.call(cap, worker="hub", **args)

    def row(self):
        return next(w for w in self.hub.list_workers() if w["guid"] == self.guid)


# ------------------------------------------------------------------------ 2. link, caps, events, key

def test_the_remote_links_serves_its_caps_and_keeps_its_key(tmp_path, built):
    asyncio.run(link_and_serve(tmp_path, built))


async def link_and_serve(tmp_path, built):
    async with Rig(tmp_path, built) as rig:
        device = await rig.device()
        await until(lambda: rig.row()["online"])
        row = rig.row()
        caps = {c["name"] for c in row["caps"]}
        assert {"remote.state", "remote.display", "remote.ask", "remote.wait", "remote.map", "remote.wifi",
                "remote.update", "firmware.status", "firmware.begin", "firmware.write", "firmware.finish"} <= caps
        assert row["facts"]["form"] == "esp32-host" and row["facts"]["version"] == "1.0.0"
        assert all(c["description"] and isinstance(c["schema"], dict) for c in row["caps"])

        state = await rig.call("remote.state")
        assert state["name"] == "remote" and [b["name"] for b in state["buttons"]] == LAYOUT.split(",")
        assert state["target"] == "office-tv" and state["hub_contact"] is True and "learning" not in state

        shown = await rig.call("remote.display", text="hello rook core")
        assert shown["screen"] == "hello\nrook\ncore" and "hello/rook/core" in device.screens()

        # A button press is an event on the hub's bus, with the 0.5 payload, as the remote's worker.
        await device.press("vol+")
        name, payload = await until(lambda: next((e for e in rig.events if e[0] == "remote.button"), None))
        assert payload["button"] == "vol+" and payload["action"] == "press" and payload["index"] == 8
        assert payload["target"] == "office-tv" and payload["worker"] == rig.guid

        # The device asked its hub which build to run when it linked.
        asked = next(p for n, p in rig.events if n == "firmware.ask")
        assert asked["kind"] == "remote-host" and asked["version"] == "1.0.0"

        # remote.ask: the person steps through the options and picks one.
        task = asyncio.create_task(rig.call("remote.ask", prompt="Lights?", options=["on", "off", "dim"], timeout=0))
        await device.said("Light/s?")
        await device.press("down", "down", "ok")
        assert await task == {"choice": "dim", "index": 2, "button": "ok"}
        assert (await rig.call("remote.ask", prompt="Anyone?", timeout=1)) == {"timeout": True}

        # remote.wait: the next press, narrowed to some buttons.
        task = asyncio.create_task(rig.call("remote.wait", buttons=["power"], timeout=0))
        await asyncio.sleep(0.3)
        await device.press("home", "power")
        got = await task
        assert got["button"] == "power" and got["action"] == "press"

        # remote.map: targets; the menu picks one, and it rides the next press.
        mapped = await rig.call("remote.map", targets=["den-tv", "office-tv"])
        assert mapped["targets"] == ["den-tv", "office-tv"] and mapped["target"] == "office-tv"
        await device.press("input", "up", "ok", "vol-")
        payload = await until(lambda: next((p for n, p in rig.events if n == "remote.button" and p["button"] == "vol-"), None))
        assert payload["target"] == "den-tv"

        wifi = await rig.call("remote.wifi", action="add", ssid="attic", password="pw")
        assert wifi["saved"] == ["attic"]
        assert (await rig.call("remote.wifi", action="forget", ssid="attic"))["saved"] == []

        # Restarted, it is the same worker: the same key and identity, linked with no new approval.
        await device.stop()
        again = await rig.device(approve=False)
        await again.said("Linked to ")
        assert rig.hub.list_pending() == [] and rig.row()["online"]
        assert (await again.said("; key ")).endswith(device.key)

        # A remote moved from 0.5 keeps its seed (NVS rook-remote/seed), so it announces 0.5's key.
        seed = os.urandom(32)
        moved = tmp_path / "moved"
        moved.mkdir()
        (moved / "rook-remote.json").write_text(json.dumps({"seed": seed.hex(), "name": "den-remote"}))
        old = await Device(built, moved, rig.base, name=None).start()
        rig.devices.append(old)
        line = await old.said("; key ")
        assert line.rsplit(" ", 1)[1] == SigningKey(seed).verify_key.encode().hex()
        await until(lambda: any(p["name"] == "den-remote" for p in rig.hub.list_pending()))


# ------------------------------------------------------------------------ 3. updates

def test_updates_from_a_url_from_the_feed_and_back(tmp_path, built):
    asyncio.run(updates(tmp_path, built))


async def updates(tmp_path, built):
    files = aiohttp.web.Application()
    builds = {}

    async def serve_build(request):
        return aiohttp.web.Response(body=builds[request.match_info["name"]])
    files.router.add_get("/{name}", serve_build)
    runner = aiohttp.web.AppRunner(files)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    files_base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    state = tmp_path / "remote"
    try:
        async with Rig(tmp_path, built) as rig:
            device = await rig.device(state)

            # 0.5's way: remote.update {url, sha256}. It downloads, checks, restarts into the new build,
            # and keeps it once it reaches the hub.
            builds["two.bin"] = image("2.0.0")
            wrong = await rig.hub.call(rig.guid, "remote.update", {"url": files_base + "/two.bin", "sha256": "0" * 64},
                                       "a test", user=rig.alice)
            assert wrong["type"] == "result" and wrong["result"]["started"]
            await device.said("update: the build's SHA-256 is")
            assert (await rig.call("firmware.status"))["state"] == "failed"
            mark = len(device.lines)
            sha = hashlib.sha256(builds["two.bin"]).hexdigest()
            assert (await rig.call("remote.update", url=files_base + "/two.bin", sha256=sha))["started"]
            await device.said("Rook remote (host build) 2.0.0 on slot-b", since=mark)
            await device.said("reached the hub; kept", since=mark)
            await until(lambda: rig.row()["online"] and rig.row()["facts"]["version"] == "2.0.0")
            assert not (state / "pending").exists() and (state / "boot").read_text() == "b"

            # The feed: the hub holds a build and says what remote-host devices run (U7). The job on
            # firmware.ask is made, and the device is sent the build over the link at once.
            three = image("3.0.0", size=300_000)
            added = await rig.hub_call("firmware.add", kind="remote-host", data=base64.b64encode(three).decode())
            assert added == {"kind": "remote-host", "version": "3.0.0", "size": len(three),
                             "sha256": hashlib.sha256(three).hexdigest(), "marked": True, "wanted": False}
            plain = base64.b64encode(b"a 0.5 build carries no marks").decode()
            refused = await rig.hub.call("hub", "firmware.add", {"kind": "remote-host", "data": plain}, "a test", user=rig.alice)
            assert refused["type"] == "error" and refused["code"] == "not_a_build"
            taken = await rig.hub_call("firmware.add", kind="remote-host", version="0.8.1", data=plain)
            assert taken["marked"] is False and taken["version"] == "0.8.1"
            assert (await rig.hub_call("firmware.remove", kind="remote-host", version="0.8.1")) == {
                "kind": "remote-host", "removed": "0.8.1"}
            for bad, code in (({"kind": "remote-xiao-esp32s3"}, "wrong_kind"), ({"version": "9.9.9"}, "wrong_version")):
                reply = await rig.hub.call("hub", "firmware.add", dict({"kind": "remote-host", "data": base64.b64encode(three).decode()},
                                           **bad), "a test", user=rig.alice)
                assert reply["type"] == "error" and reply["code"] == code
            mark = len(device.lines)
            wanted = await rig.hub_call("firmware.want", kind="remote-host", version="3.0.0")
            assert wanted["wanted"] == "3.0.0" and wanted["job"] and wanted["offered"] == [rig.row()["moniker"]]
            jobs = (await rig.hub_call("job.list"))["jobs"]
            assert [j["match"]["event"] for j in jobs if j["call"]["cap"] == "firmware.offer"] == ["firmware.ask"]
            await device.said("Rook remote (host build) 3.0.0 on slot-a", since=mark, timeout=60)
            await device.said("reached the hub; kept", since=mark)
            await until(lambda: rig.row()["online"] and rig.row()["facts"]["version"] == "3.0.0")
            listed = await rig.hub_call("firmware.list")
            assert listed["wanted"] == {"remote-host": "3.0.0"}
            assert listed["last"][rig.row()["moniker"]]["state"] in ("sent", "up to date")

            # Asked from its own menu with nothing to take, it is told so on its screen (0.5's remote-update).
            mark = len(device.lines)
            await device.press("input", "up", "ok")       # the menu's last line is Update
            await device.said("screen|Up to/date/3.0.0", since=mark)

            # A build that cannot reach a Rook Core hub in its window is given up: the one before boots.
            await rig.hub_call("setting.set", plugin="firmware", key="trial", value=2)
            await rig.hub_call("firmware.add", kind="remote-host", data=base64.b64encode(image("4.0.0")).decode())
            mark = len(device.lines)
            moniker = rig.row()["moniker"]
            await rig.hub_call("firmware.want", kind="remote-host", version="4.0.0")

            def sent():
                feed = json.loads((tmp_path / "hub" / "plugin-data" / "firmware" / "feed.json").read_text())
                return feed["last"].get(moniker, {}).get("wanted") == "4.0.0" and feed["last"][moniker]["state"] == "sent"
            await until(sent, timeout=60)
            port = rig.port
            await rig.stop()                                 # no hub answers the new build
            await device.said("Rook remote (host build) 4.0.0 on slot-b", since=mark)
            await device.said("no Rook Core hub answered in the trial window", since=mark)
            await device.said("Rook remote (host build) 3.0.0 on slot-a", since=mark)
            assert (state / "boot").read_text() == "a" and not (state / "pending").exists()

            # The hub back, wanting 3.0.0 again: the device links on the build it went back to.
            feed_path = tmp_path / "hub" / "plugin-data" / "firmware" / "feed.json"
            feed = json.loads(feed_path.read_text())
            feed["wanted"]["remote-host"] = "3.0.0"
            feed_path.write_text(json.dumps(feed))
            await rig.serve(port)
            await until(lambda: rig.row()["online"] and rig.row()["facts"]["version"] == "3.0.0", timeout=60)
    finally:
        await runner.cleanup()
