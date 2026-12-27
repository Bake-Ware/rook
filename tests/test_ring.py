"""The ring plugin (plugins/ring, Bake 27 Dec 2026): Ring's cameras as devices.

test_driver has a stand-in for the bridge's door: pairing, the cameras as devices, each cap as one request with the
key, what was in the way, and the events, which come in signed or not at all.

test_ring runs everything for real but Ring itself: the bridge and ring-client-api against bridge/test/standin.mjs,
with the sign-in, a token that is replaced each time, live calls over WebRTC, and the plugin `cameras` on top beside
a plain camera that is no Ring. It needs node, ffmpeg and the bridge's packages (plugins/ring/README.md)."""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import io
import json
import math
import os
import pathlib
import shutil
import signal
import socket
import stat
import subprocess
import time
import urllib.error
import urllib.request
import wave

import pytest

from camera_rig import Model, Rig, doorstep, ffmpeg, serve
from helpers import eventually
from rook_hub import devices
from test_cameras import PLAIN

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "ring"
MODULES = pathlib.Path(os.environ.get("RING_NODE_MODULES") or PLUGIN / "bridge" / "node_modules")
CAMERA = ["camera.clip", "camera.events", "camera.live", "camera.snapshot", "camera.status"]


def tone(seconds=2.0, rate=24000):
    """A WAV like voice.tts gives: 24 kHz, mono, 16 bits."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(b"".join(int(12000 * math.sin(n * 440 * 2 * math.pi / rate)).to_bytes(2, "little", signed=True)
                               for n in range(int(seconds * rate))))
    return out.getvalue()


SPEECH = f'''
def setup(plugin):
    @plugin.cap("voice.tts", "Speech.", {{"type": "object"}})
    def tts(call, args):
        return {{"data": {base64.b64encode(tone()).decode()!r}, "mime": "audio/wav", "said": args}}
'''


def post(url, body, **headers):
    """(status, answer) of a POST."""
    request = urllib.request.Request(url, body if isinstance(body, bytes) else json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def heard_events(rig):
    """Every camera event on the bus from now on."""
    seen, emit = [], rig.hub.events.emit

    def watched(name, payload, **more):
        if name.startswith("camera."):
            seen.append((name, payload))
        return emit(name, payload, **more)
    rig.hub.events.emit = watched
    return seen


def test_driver(tmp_path):
    asyncio.run(driver(tmp_path))


async def driver(tmp_path):
    key_file, seen, answers = tmp_path / "door.key", [], {}

    def door(method, path, headers, body):
        seen.append((method, path, body))
        if headers["X-Rook-Key"] != key_file.read_text():
            return 401, "application/json", b'{"code": "no_key", "why": "The key is missing or wrong."}'
        status, said = answers.get(path, (200, {}))
        return status, "application/json", said if isinstance(said, bytes) else json.dumps(said).encode()
    port = serve(door)

    async with Rig.up(tmp_path) as rig:
        installed = await rig.install(PLUGIN)
        assert sorted(installed["drivers"]) == ["ring", "ring-doorbell", "ring-speaker"] and installed["caps"] == ["ring.add", "ring.clear", "ring.pair"]
        await rig.plugin(tmp_path / "speech", "speech", SPEECH)

        assert await rig.call("hub", "ring.pair", worker=rig.box, file=str(key_file)) == {
            "paired": True, "key": "secret:ring-door", "file": str(key_file)}
        key = key_file.read_text()
        assert len(key) == 64 and stat.S_IMODE(key_file.stat().st_mode) == 0o600
        await rig.refused("hub", "ring.pair", "pair_failed", worker=rig.box, file=str(tmp_path / "nowhere" / "door.key"))
        await rig.call("hub", "ring.pair", worker=rig.box, file=str(key_file))
        assert (key := key_file.read_text())

        def camera(number, name, speaker=True):
            return {"camera": number, "name": name, "model": "Cam", "battery_powered": False, "speaker": speaker,
                    "doorbell": number == "101"}
        answers["/cameras"] = 200, {"cameras": [camera("101", "Front Door"), camera("104", "Old", False)]}
        front, old = (await rig.call("hub", "ring.add", worker=rig.box, port=port))["added"]
        assert front["name"] == "Front Door" and old["name"] == "Old"
        answers["/cameras"] = 200, {"cameras": [camera("101", "Front Door"), camera("104", "Old", False), camera("105", "New")]}
        again = await rig.call("hub", "ring.add", worker=rig.box, port=port)
        assert [c["name"] for c in again["added"]] == ["New"] and {c["name"] for c in again["there_already"]} == {"Front Door", "Old"}
        front, old = front["moniker"], old["moniker"]

        # a camera without a speaker does not offer to speak; a doorbell is a kind of its own
        def shown(moniker):
            record = devices.record(rig.hub, devices.find(rig.hub, moniker))
            return record["driver"], [c["name"] for c in record["caps"]]
        assert shown(front) == ("ring-doorbell", [*CAMERA, "voice.speak"]) and shown(old) == ("ring", CAMERA)
        assert shown(again["added"][0]["moniker"]) == ("ring-speaker", [*CAMERA, "voice.speak"])

        # each cap is one request, with its arguments as they are; a file says on which machine it is
        answers["/cameras/101/clip"] = 200, {"path": "/x/7.mp4", "address": "http://home/7"}
        assert await rig.call(front, "camera.clip", event="7") == {"path": "/x/7.mp4", "address": "http://home/7", "worker": rig.box}
        assert seen[-1] == ("POST", "/cameras/101/clip", b'{"event": "7"}')
        answers["/cameras/101/speak"] = 200, {"spoken": True, "seconds": 2.0}
        assert await rig.call(front, "voice.speak", text=" Hello. ") == {"spoken": True, "seconds": 2.0, "via": "server"}
        assert seen[-1] == ("POST", "/cameras/101/speak", tone())
        await rig.refused(front, "voice.speak", "bad_message", text=" ")

        # what was in the way, with what to do next
        answers["/cameras/101/snapshot"] = 409, {"code": "not_signed_in", "why": "Nobody has signed in."}
        assert "Nobody" in await rig.refused(front, "camera.snapshot", "not_signed_in")
        for strange in (b"<html>", b"[1]", b""):
            answers["/cameras/101/snapshot"] = 200, strange
            await rig.refused(front, "camera.snapshot", "ring_failed")
        key_file.write_text("another")
        assert key not in await rig.refused(front, "camera.status", "no_key")
        key_file.write_text(key)

        # events: signed with the key, once each, and only for a camera that is a device
        events = heard_events(rig)

        def tell(kind="motion", camera="101", event="9", sent=None, sign=key):
            body = json.dumps({"camera": camera, "kind": kind, "event": event, "at": "2026-12-27T18:00:00.000Z", "saw": "human",
                               "sent": sent or time.time()}).encode()
            return asyncio.to_thread(post, f"{rig.url}/ring/event", body,
                                     **{"X-Rook-Signature": hmac.new(sign.encode(), body, hashlib.sha256).hexdigest()})
        assert (await tell())[0] == (await tell())[0] == (await tell("doorbell"))[0] == 200
        expected = {"camera": front, "name": "Front Door", "event": "9", "at": "2026-12-27T18:00:00.000Z", "saw": "human"}
        assert events == [("camera.motion", expected), ("camera.doorbell", expected)]
        assert (await tell(event="10", sign="wrong"))[0] == 404 and (await tell("explosion"))[0] == 404
        assert (await tell(event="10", sent=time.time() - 3600))[0] == 409 and (await tell(camera="999"))[0] == 409
        assert (await asyncio.to_thread(post, f"{rig.url}/ring/event", b"{}"))[0] == 404 and len(events) == 2

        assert key.encode() not in rig.kept(tmp_path)


# ---------------------------------------------------------------- the real bridge

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    """The stand-in Ring and the real bridge, as programs."""

    def __init__(self, tmp_path, hub):
        self.folder, self.state, self.ring = tmp_path / "bridge", tmp_path / "state", tmp_path / "ring"
        shutil.copytree(PLUGIN / "bridge", self.folder, ignore=shutil.ignore_patterns("node_modules", "state", "cache"))
        (self.folder / "node_modules").symlink_to(MODULES.resolve())
        self.state.mkdir(mode=0o700)
        self.standin = subprocess.Popen(["node", "test/standin.mjs", str(self.ring)], cwd=self.folder, stdout=subprocess.PIPE, text=True)
        self.ring_url = f"http://127.0.0.1:{int(self.standin.stdout.readline())}"
        self.port = free_port()
        self.url, self.log = f"http://127.0.0.1:{self.port}", tmp_path / "bridge.log"
        self.env = {**os.environ, "RING_STANDIN": self.ring_url, "RING_STATE": str(self.state), "RING_CACHE": str(tmp_path / "cache"),
                    "RING_PORT": str(self.port), "RING_ADDRESS": self.url, "RING_HUB": hub}
        self.program = None

    async def start(self):
        with self.log.open("a") as log:
            self.program = subprocess.Popen(["node", "--import", "./test/hooks.mjs", "server.mjs"], cwd=self.folder, env=self.env,
                                            stdout=log, stderr=log)
        await eventually(self.answers, timeout=20)

    def answers(self):
        with contextlib.suppress(OSError):
            return json.load(urllib.request.urlopen(f"{self.url}/signed-in")) is not None

    def signed_in(self):
        return json.load(urllib.request.urlopen(f"{self.url}/signed-in"))["signed_in"]

    def kill(self, program=None):
        program = program or self.program
        if program and program.poll() is None:
            program.send_signal(signal.SIGKILL)
            program.wait()

    def control(self):
        return json.load(urllib.request.urlopen(f"{self.ring_url}/control"))

    def sign_in(self, origin=None, **fields):
        return post(f"{self.url}/sign-in", {"email": "someone@example.com", "password": "not a real password", **fields},
                    Origin=origin or self.url)


@pytest.mark.skipif(not (shutil.which("node") and shutil.which("ffmpeg") and MODULES.is_dir()),
                    reason="needs node, ffmpeg and the bridge's packages (plugins/ring/README.md)")
def test_ring(tmp_path):
    asyncio.run(whole(tmp_path))


async def whole(tmp_path):
    ring = tmp_path / "ring"
    ring.mkdir()
    doorstep(ring / "7001.mp4")
    shutil.copy(ring / "7001.mp4", ring / "live.mp4")
    ffmpeg("-ss", "6", "-i", ring / "live.mp4", "-frames:v", "1", ring / "still.jpg")

    def event(number, kind, ago, **more):
        at = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - ago))
        return {"ding_id_str": number, "doorbot_id": 101, "kind": kind, "created_at": at, "recording_status": "ready",
                "cv_properties": {}, **more}
    (ring / "events.json").write_text(json.dumps([
        event("7001", "motion", 600, cv_properties={"person_detected": True}), event("7000", "ding", 3600, recording_status="none"),
        event("6999", "on_demand", 7200), event("6998", "motion", 3 * 86400)]))
    model = Model()

    async with Rig.up(tmp_path) as rig:
        bridge = Bridge(tmp_path, rig.url)
        try:
            await rig.install(PLUGIN.parent / "cameras")
            await rig.install(PLUGIN)
            await rig.plugin(tmp_path / "speech", "speech", SPEECH)
            await rig.serves("cameras.look")
            await bridge.start()

            # without the key, and before the sign-in, there is nothing to be had
            assert post(f"{bridge.url}/cameras/101/status", {})[0] == 401
            await rig.call("hub", "ring.pair", worker=rig.box, file=str(bridge.state / "door.key"))
            assert "signed in" in await rig.refused("hub", "ring.add", "not_signed_in", worker=rig.box, port=bridge.port)

            # the sign-in: a wrong password, the code asked for, a wrong code, the right one; only from the bridge's own page
            assert (await asyncio.to_thread(bridge.sign_in, password="wrong"))[0] == 403
            assert (await asyncio.to_thread(bridge.sign_in, origin="http://elsewhere.example", code="246810"))[0] == 403
            assert (await asyncio.to_thread(bridge.sign_in))[1] == {"need": "code", "why": "Please enter the code sent to +1xxxxxxxx12 via sms"}
            assert "Invalid" in (await asyncio.to_thread(bridge.sign_in, code="1"))[1]["why"]
            assert not bridge.signed_in()
            assert await asyncio.to_thread(bridge.sign_in, code="246810") == (200, {}) and bridge.signed_in()

            # the token: replaced each time it is used, its file whole and private; a killed bridge comes back signed in
            token = bridge.state / "token.json"
            before = token.read_text()
            assert stat.S_IMODE(token.stat().st_mode) == 0o600
            for _ in range(2):
                bridge.kill()
                await bridge.start()
                await eventually(bridge.signed_in, timeout=20)
                assert token.read_text() != before
                before = token.read_text()
            assert bridge.control()["tokens"]["refused"] == 0
            everything = b"".join(f.read_bytes() for f in (*bridge.state.iterdir(), bridge.log))
            assert b"not a real password" not in everything and sorted(f.name for f in bridge.state.iterdir()) == ["door.key", "token.json"]

            added = {c["name"]: c for c in (await rig.call("hub", "ring.add", worker=rig.box, port=bridge.port))["added"]}
            assert list(added) == ["Front Door", "Living Room", "Kitchen", "Old Camera"]
            front, living, old = (added[name]["moniker"] for name in ("Front Door", "Living Room", "Old Camera"))
            await rig.refused(old, "voice.speak", "unknown_cap", text="Hello")

            # what Ring knows of it, without waking it
            state = await rig.call(front, "camera.status")
            assert (state["battery"], state["battery_powered"], state["signal"], state["online"], state["doorbell"]) == (76, True, -58, True, True)
            found = await rig.call(front, "camera.events")
            assert [(e["event"], e["kind"], e["recorded"], e["saw"]) for e in found["events"]] == [
                ("7001", "motion", True, "human"), ("7000", "doorbell", False, None), ("6999", "live", True, None)]
            older = await rig.call(front, "camera.events", since="2026-01-01", kind="motion")
            assert [e["event"] for e in older["events"]] == ["7001", "6998"]
            await rig.refused(front, "camera.events", "bad_time", since="yesterday")
            asked = bridge.control()["asked"]
            assert not [a for a in asked if "snapshots" in a or "signalsocket" in a]

            # a recording: fetched once, without its sound, by path and by address
            clip = await rig.call(front, "camera.clip", event="7001")
            assert clip == await rig.call(front, "camera.clip", event="7001") and clip["worker"] == rig.box
            assert len([a for a in bridge.control()["asked"] if a.endswith("7001.mp4")]) == 1
            assert urllib.request.urlopen(clip["address"]).read() == pathlib.Path(clip["path"]).read_bytes()
            streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", clip["path"]],
                                     capture_output=True, text=True).stdout.split()
            assert streams == ["video"]
            await rig.refused(front, "camera.clip", "no_clip", event="7999")
            await rig.refused(front, "camera.clip", "no_event", event="../../door")
            for wrong in (clip["address"][:-1], clip["address"].replace("clips/101-7001.mp4", "live/101.ts")):
                with pytest.raises(urllib.error.HTTPError, match="401"):
                    urllib.request.urlopen(wrong)

            # looking, on a Ring camera and on one that is none
            for name, value in (("eyes", rig.box), ("model_url", model.url), ("model", "a-model")):
                await rig.call("hub", "setting.set", plugin="cameras", key=name, value=value)
            said = await rig.call("hub", "camera.look", camera=front, event="7001", question="Was a package left?")
            assert said["answer"] == "A person set down a box." and len(said["looked_at"]) >= 14
            assert (await rig.call("hub", "camera.look", camera=front, question="Anybody there?"))["looked_at"] == ["now"]
            still = (ring / "still.jpg").read_bytes()
            await rig.plugin(tmp_path / "plain", "plain", PLAIN)
            shed = (await rig.call("hub", "device.add", name="Shed", driver="plain-camera", route="direct", config={
                "address": f"http://127.0.0.1:{serve(lambda *_: (200, 'image/jpeg', still))}/"}))["added"]["moniker"]
            assert (await rig.call("hub", "camera.look", camera=shed, question="Anybody there?"))["answer"]

            # speech out: a call of its own, heard whole by the camera, and hung up
            said = await rig.call(living, "voice.speak", text="Dinner is ready.")
            assert said["spoken"] is True and said["seconds"] == 2.0 and said["via"] == "server"
            call = bridge.control()["calls"][-1]
            assert call["camera"] == 102 and call["open"] is False
            heard = urllib.request.urlopen(f"{bridge.ring_url}/control/heard/102").read()
            loud = sum(byte & 0x7F < 0x60 for byte in heard) / 8000             # mu-law: seconds that are not silence
            assert 1.7 < loud < 2.3, loud

            # the live picture: while somebody has it open, and without sound
            address = (await rig.call(living, "camera.live"))["address"]
            assert len(bridge.control()["calls"]) == 1
            shown = await asyncio.to_thread(subprocess.run, [
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width", "-of", "csv=p=0", address], capture_output=True, text=True)
            assert "video,640" in shown.stdout and "audio" not in shown.stdout, shown
            await eventually(lambda: [c["open"] for c in bridge.control()["calls"]] == [False, False], timeout=10)

            # motion and the doorbell reach the bus (the library drops what comes in its first two seconds)
            events = heard_events(rig)
            for kind in ("motion", "doorbell"):
                post(f"{bridge.ring_url}/control/push", {"camera": 101, "kind": kind, "event": f"80{len(kind)}"})
            await eventually(lambda: len(events) == 2, timeout=10)
            assert [(name, e["camera"], e["name"], e["event"], e["saw"]) for name, e in events] == [
                ("camera.motion", front, "Front Door", "806", "human"), ("camera.doorbell", front, "Front Door", "808", None)]

            # the cache goes with one call; at Ring everything stays, and nothing there was ever changed
            assert (await rig.call("hub", "ring.clear", worker=rig.box, port=bridge.port))["files"] == 2
            assert not pathlib.Path(clip["path"]).exists()
            assert (await rig.call(front, "camera.clip", event="7001"))["path"] == clip["path"]
            writes = {a.split("/")[-1] for a in bridge.control()["asked"] if not a.startswith("GET")}
            assert writes == {"token", "session", "device", "subscribe", "motions_subscribe", "signalsocket"} - (
                set() if any(a.endswith("/session") for a in bridge.control()["asked"]) else {"session"})

            kept = rig.kept(tmp_path)
            assert base64.b64encode(still)[200:400] not in kept and still[200:400] not in kept
        finally:
            bridge.kill()
            bridge.kill(bridge.standin)
