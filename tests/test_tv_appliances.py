"""TVs and appliances on Rook Core (brief T1), part by part: the tv plugin's worker part (tv.drive)
against a fake LG webOS TV, the tv-roku driver against a fake Roku, and appliance.discover against
fake SSDP and mDNS responders. Ported from 0.5's tests and fakes (origin/live
tests/plugins/test_port_tv.py, test_port_tv_roku.py, test_appliance_discover.py): the same cases,
on Core's code. No real TV is driven; tests/test_appliances.py runs the whole path through a hub."""

import asyncio
import base64
import importlib.util
import json
import pathlib
import socket
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import rook_net
from websockets.asyncio.server import serve

from rook_hub.library import Error

DEFAULTS = pathlib.Path(__file__).parent.parent / "hub" / "rook_hub" / "defaults"


def load(plugin, file):
    spec = importlib.util.spec_from_file_location(f"t1_{plugin.replace('-', '_')}_{file[:-3]}", DEFAULTS / plugin / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TV = load("tv", "worker.py")
ROKU = load("tv-roku", "hub.py")
FIND = load("appliance", "worker.py")

KEY = "k-1234-paired"
APPS = [{"id": "youtube.leanback.v4", "title": "YouTube"},
        {"id": "netflix", "title": "Netflix"},
        {"id": "com.disney.disneyplus-prod", "title": "Disney+"},
        {"id": "amazon", "title": "Prime Video"},
        {"id": "amazon.music", "title": "Amazon Music"},
        {"id": "musichub", "title": "Music Hub"}]
INPUTS = [{"id": "HDMI_1", "label": "HDMI 1", "appId": "com.webos.app.hdmi1", "connected": True}]


# ------------------------------------------------------------------ a fake LG webOS TV (0.5's)

class FakeTV:
    """Answers like a webOS TV's SSAP server; records every request."""

    def __init__(self):
        self.seen = []
        self.buttons = []
        self.pointers = 0
        self.power = "Active"
        self.app = "youtube.leanback.v4"
        self.volume = 10
        self.muted = False
        self.sound = "tv_speaker"
        self.prompt = "accept"      # accept | deny | ignore
        self.fail = {}
        self.port = None
        self.image_uri = None
        self.keys = {KEY}           # the keys it accepts
        self.new_key = "new-key"    # the key it gives when a person accepts its prompt

    def answer(self, uri, payload):
        uri = uri.removeprefix("ssap://")
        self.seen.append((uri, payload))
        if uri in self.fail:
            return {"returnValue": False, "errorText": self.fail[uri]}
        if uri == TV.POWER_STATE:
            return {"returnValue": True, "state": self.power}
        if uri == TV.FOREGROUND_APP:
            return {"returnValue": True, "appId": self.app}
        if uri == TV.GET_VOLUME:
            return {"returnValue": True, "volumeStatus": {"volume": self.volume, "muteStatus": self.muted}}
        if uri == TV.SET_VOLUME:
            self.volume = payload["volume"]
        if uri == TV.VOLUME_UP:
            self.volume += 1
        if uri == TV.VOLUME_DOWN:
            self.volume -= 1
        if uri == TV.SET_MUTE:
            self.muted = payload["mute"]
        if uri == TV.SOUND_OUTPUT:
            return {"returnValue": True, "soundOutput": self.sound}
        if uri == TV.LAUNCH_POINTS:
            return {"returnValue": True, "launchPoints": APPS}
        if uri == TV.INPUTS:
            return {"returnValue": True, "devices": INPUTS}
        if uri == TV.CONNECTION_INFO:
            return {"returnValue": True, "wiredInfo": {"macAddress": "AA:BB:CC:DD:EE:01"},
                    "wifiInfo": {"macAddress": "aa:bb:cc:dd:ee:02"}}
        if uri == TV.SYSTEM_INFO:
            return {"returnValue": True, "modelName": "OLED55C1"}
        if uri == TV.GET_SETTINGS:
            return {"returnValue": True, "settings": {"wolwowlOnOff": "true"}}
        if uri == TV.POINTER_SOCKET:
            return {"returnValue": True, "socketPath": f"ws://127.0.0.1:{self.port}/pointer"}
        if uri == TV.POWER_OFF:
            self.power = "Suspend"
        if uri == TV.CAPTURE:
            return {"returnValue": True, "imageUri": self.image_uri or "https://127.0.0.1:3001/resources/abc/capture.jpg"}
        return {"returnValue": True}

    async def handler(self, ws):
        if ws.request.path == "/pointer":
            self.pointers += 1
            async for raw in ws:
                self.buttons.append(raw)
            return
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] == "register":
                presented = msg["payload"].get("client-key")
                if presented in self.keys:
                    await ws.send(json.dumps({"type": "registered", "id": msg["id"],
                                              "payload": {"client-key": presented}}))
                elif presented:
                    await ws.send(json.dumps({"type": "error", "id": msg["id"], "error": "403 cancelled by user"}))
                else:
                    await ws.send(json.dumps({"type": "response", "id": msg["id"],
                                              "payload": {"pairingType": "PROMPT"}}))
                    if self.prompt == "accept":
                        self.keys.add(self.new_key)
                        await ws.send(json.dumps({"type": "registered", "id": msg["id"],
                                                  "payload": {"client-key": self.new_key}}))
                    elif self.prompt == "deny":
                        await ws.send(json.dumps({"type": "error", "id": msg["id"], "error": "403 User denied access"}))
                continue
            body = self.answer(msg["uri"], msg.get("payload") or {})
            await ws.send(json.dumps({"type": "response", "id": msg["id"], "payload": body}))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def drive(tv, cap, args=None, *, key=KEY, mac=None, learned=None, up=True, timeout=20):
    """Run one TV cap through tv.drive, as a worker runs it for the hub's driver; the result, or
    raises Failed-as-Error so the cases read as 0.5's did."""
    async def body():
        server = None
        if up:
            server = await serve(tv.handler, "127.0.0.1", 0)
            tv.port = server.sockets[0].getsockname()[1]
        else:
            tv.port = free_port()   # nothing listens there
        instance = {"name": "den-tv", "host": "127.0.0.1", "port": tv.port, "client_key": key, "mac": mac,
                    "learned": learned or []}
        try:
            got = await TV.drive({"appliance": instance, "cap": cap, "args": args or {}})
            for slot in list(TV._POINTERS.values()):     # each case leaves no pointer socket open
                await slot.drop()
            TV._POINTERS.clear()
            return got
        finally:
            if server is not None:
                server.close()
                await server.wait_closed()
    got = asyncio.run(asyncio.wait_for(body(), timeout))
    if isinstance(got, dict) and "failed" in got:
        raise Error(got["failed"]["code"], got["failed"]["message"], got["failed"]["next"])
    return got


class Clock:
    """A clock that a module's sleeps move on, so a wait far past any old default runs in no time."""

    def __init__(self, real):
        self.now, self.real = 0.0, real

    def install(self, monkeypatch, module):
        clock, real = self, self.real

        class Time:
            @staticmethod
            def monotonic():
                return clock.now

        class Loop:
            @staticmethod
            def time():
                return clock.now

        class Shim:
            def __getattr__(self, name):
                return getattr(real, name)

            @staticmethod
            async def sleep(seconds):
                clock.now += seconds
                await real.sleep(0.001)

            @staticmethod
            def get_running_loop():
                return Loop()
        monkeypatch.setattr(module, "asyncio", Shim())
        if hasattr(module, "time"):
            monkeypatch.setattr(module, "time", Time())


def later(seconds, change):
    """Change a fake's state after a while, from a thread the test never waits for."""
    timer = threading.Timer(seconds, change)
    timer.daemon = True
    timer.start()


def sent(tv, uri):
    return [p for u, p in tv.seen if u == uri]


@pytest.fixture
def tv():
    return FakeTV()


# -- pairing

def test_pair_with_the_prompt(tv):
    assert drive(tv, "tv.pair", {}, key=None) == {"paired": True, "settings": {"client_key": "new-key"}}


def test_pair_with_a_key_from_elsewhere(tv):
    assert drive(tv, "tv.pair", {"key": KEY}, key=None)["settings"] == {"client_key": KEY}


def test_pair_refused(tv):
    tv.prompt = "deny"
    with pytest.raises(Error, match="pairing refused"):
        drive(tv, "tv.pair", {}, key=None)


def test_pair_without_a_timeout_waits_until_the_tv_answers_or_the_link_drops(tv):
    """No timeout of ours: nobody at the TV, and the pairing still waits; it ends when the link does."""
    tv.prompt = "ignore"

    async def body():
        server = await serve(tv.handler, "127.0.0.1", 0)
        tv.port = server.sockets[0].getsockname()[1]
        pairing = asyncio.create_task(TV.drive({"appliance": {"host": "127.0.0.1", "port": tv.port, "name": "den-tv"},
                                                "cap": "tv.pair", "args": {}}))
        try:
            await asyncio.sleep(3)
            assert not pairing.done()                   # still waiting for a person, after longer than a bound would be
            for conn in list(server.connections):       # the TV goes away
                await conn.close()
            return await pairing
        finally:
            server.close()
            await server.wait_closed()
    got = asyncio.run(asyncio.wait_for(body(), 20))
    assert got["failed"]["code"] == "device_unreachable", got


def test_pair_given_no_timeout_puts_no_bound_on_the_prompt(tv, monkeypatch):
    bounds = []
    real = TV.Session.connect

    async def spy(self, client_key, prompt=False, prompt_timeout=None):
        bounds.append(prompt_timeout)
        return await real(self, client_key, prompt, prompt_timeout)
    monkeypatch.setattr(TV.Session, "connect", spy)
    drive(tv, "tv.pair", {}, key=None)
    drive(tv, "tv.pair", {"timeout": 7}, key=None)
    assert bounds == [None, 7]


def test_pair_nobody_answers_within_the_callers_timeout(tv):
    tv.prompt = "ignore"
    with pytest.raises(Error, match="nobody accepted"):
        drive(tv, "tv.pair", {"timeout": 1}, key=None)


def test_no_key_or_a_bad_key_says_pair(tv):
    with pytest.raises(Error, match="not paired: run tv.pair"):
        drive(tv, "tv.app.list", key=None)
    with pytest.raises(Error, match="not paired: run tv.pair"):
        drive(tv, "tv.app.list", key="stale-key")
    assert drive(tv, "tv.status", key=None)["paired"] is False


def test_unreachable_is_an_answer_not_a_failed_call(tv):
    with pytest.raises(Error, match="off or unreachable.*tv.power.on"):
        drive(tv, "tv.app.list", up=False)
    got = drive(tv, "tv.status", up=False)
    assert got["on"] is False and got["reachable"] is False


def test_no_instance_and_wrong_calls():
    with pytest.raises(Error, match="no appliance instance"):
        got = asyncio.run(TV.drive({"appliance": {}, "cap": "tv.status"}))
        raise Error(got["failed"]["code"], got["failed"]["message"], got["failed"]["next"])
    with pytest.raises(ValueError, match="has no TV cap"):
        asyncio.run(TV.drive({"appliance": {"host": "x"}, "cap": "shell.exec"}))
    with pytest.raises(ValueError, match="takes no argument"):
        asyncio.run(TV.drive({"appliance": {"host": "x"}, "cap": "tv.status", "extra": 1}))


# -- reads

def test_status(tv):
    got = drive(tv, "tv.status")
    assert got["on"] is True and got["paired"] and got["reachable"]
    assert got["app"] == "YouTube" and got["volume"] == 10 and got["muted"] is False
    assert got["model"] == "OLED55C1" and got["wake_on_lan"] is True and got["screen"] == "on"
    assert got["macs"] == ["aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"]
    tv.app = "com.webos.app.hdmi1"
    assert drive(tv, "tv.status")["app"] == "HDMI 1"


def test_lists(tv):
    items = drive(tv, "tv.app.list")["items"]
    assert [i["title"] for i in items] == ["Amazon Music", "Disney+", "Music Hub", "Netflix", "Prime Video", "YouTube"]
    assert drive(tv, "tv.inputs")["items"][0]["id"] == "HDMI_1"


# -- writes

def test_launch_by_name(tv):
    assert drive(tv, "tv.app.launch", {"app": "disney plus"})["app_id"] == "com.disney.disneyplus-prod"
    drive(tv, "tv.app.launch", {"app": "YouTube", "params": {"contentTarget": "https://www.youtube.com/tv?v=x"}})
    assert sent(tv, TV.LAUNCH)[-1] == {"id": "youtube.leanback.v4",
                                       "params": {"contentTarget": "https://www.youtube.com/tv?v=x"}}


def test_launch_refusals(tv):
    with pytest.raises(Error, match="matches several apps"):
        drive(tv, "tv.app.launch", {"app": "usic"})
    with pytest.raises(Error, match="is an input, not an app"):
        drive(tv, "tv.app.launch", {"app": "hdmi 1"})
    with pytest.raises(Error, match="no app matches"):
        drive(tv, "tv.app.launch", {"app": "kodi"})
    assert not sent(tv, TV.LAUNCH)


def test_set_input(tv):
    assert drive(tv, "tv.set_input", {"input": "hdmi 1"})["input"] == "HDMI_1"
    assert sent(tv, TV.SWITCH_INPUT) == [{"inputId": "HDMI_1"}]


def test_notification(tv):
    drive(tv, "tv.notification.post", {"text": "Dinner", "title": "Rook"})
    assert sent(tv, TV.TOAST) == [{"message": "Rook: Dinner"}]


def test_sound(tv):
    assert drive(tv, "tv.sound.set", {"level": 30})["volume"] == 30
    assert drive(tv, "tv.sound.set", {"step": -2})["volume"] == 28
    assert drive(tv, "tv.sound.set", {"mute": True})["muted"] is True
    tv.sound = "external_arc"
    assert "external_arc" in drive(tv, "tv.sound.set", {"step": 1})["note"]
    with pytest.raises(Error, match="level or step"):
        drive(tv, "tv.sound.set", {"level": 3, "step": 1})
    with pytest.raises(Error, match="give level, step or mute"):
        drive(tv, "tv.sound.set", {})
    with pytest.raises(Error, match="not a volume"):
        drive(tv, "tv.sound.set", {"level": 101})


def test_media(tv):
    assert drive(tv, "tv.media.play")["action"] == "play"
    drive(tv, "tv.media.seek", {"by": -10})
    drive(tv, "tv.media.seek")
    assert [u for u, _ in tv.seen if u.startswith("media.controls")] == \
        ["media.controls/play", "media.controls/rewind", "media.controls/fastForward"]


def test_buttons_and_the_pointer_socket_kept_open(tv):
    async def body():
        server = await serve(tv.handler, "127.0.0.1", 0)
        tv.port = server.sockets[0].getsockname()[1]
        instance = {"host": "127.0.0.1", "port": tv.port, "client_key": KEY, "name": "den-tv"}
        try:
            for key in ("enter", "escape", "HOME"):
                got = await TV.drive({"appliance": instance, "cap": "tv.hid.key", "args": {"key": key}})
                assert got["ok"], got
            await asyncio.sleep(0.2)
            assert tv.pointers == 1              # one pointer socket for the three presses (0.5's keep-open)
            for slot in list(TV._POINTERS.values()):
                await slot.drop()
            TV._POINTERS.clear()
        finally:
            server.close()
            await server.wait_closed()
    asyncio.run(asyncio.wait_for(body(), 20))
    assert tv.buttons == ["type:button\nname:ENTER\n\n", "type:button\nname:BACK\n\n", "type:button\nname:HOME\n\n"]
    with pytest.raises(Error, match="no modifier keys"):
        drive(tv, "tv.hid.key", {"key": "a", "mods": ["ctrl"]})
    with pytest.raises(Error, match="unknown button"):
        drive(tv, "tv.hid.key", {"key": "f13"})
    with pytest.raises(Error, match="unknown button"):
        drive(tv, "tv.hid.key", {"key": "HOME\nname:POWER"})


def test_a_pointer_socket_the_tv_closed_is_opened_again(tv):
    async def body():
        server = await serve(tv.handler, "127.0.0.1", 0)
        tv.port = server.sockets[0].getsockname()[1]
        instance = {"host": "127.0.0.1", "port": tv.port, "client_key": KEY, "name": "den-tv"}
        try:
            await TV.drive({"appliance": instance, "cap": "tv.hid.key", "args": {"key": "up"}})
            for conn in list(server.connections):          # the TV goes to standby: it closes every socket
                await conn.close()
            await asyncio.sleep(0.2)
            got = await TV.drive({"appliance": instance, "cap": "tv.hid.key", "args": {"key": "down"}})
            assert got == {"ok": True, "button": "DOWN"}, got
            await asyncio.sleep(0.2)
            for slot in list(TV._POINTERS.values()):
                await slot.drop()
            TV._POINTERS.clear()
        finally:
            server.close()
            await server.wait_closed()
    asyncio.run(asyncio.wait_for(body(), 20))
    assert tv.pointers == 2 and tv.buttons[-1] == "type:button\nname:DOWN\n\n"


def test_type(tv):
    got = drive(tv, "tv.hid.type", {"text": "cats", "enter": True, "app": "youtube"})
    assert got == {"ok": True, "typed": 4, "enter": True, "app": "YouTube"}
    assert sent(tv, TV.INSERT_TEXT) == [{"text": "cats", "replace": False}]
    assert sent(tv, TV.ENTER_KEY) == [{}]
    with pytest.raises(Error, match="YouTube is in front, not 'netflix'; nothing typed"):
        drive(tv, "tv.hid.type", {"text": "x", "app": "netflix"})
    tv.fail[TV.INSERT_TEXT] = "no text input"
    with pytest.raises(Error, match="A text field must be open"):
        drive(tv, "tv.hid.type", {"text": "x"})


def test_open_url_and_screen(tv):
    drive(tv, "tv.app.open_url", {"url": "https://example.com"})
    with pytest.raises(Error, match="not an http or https URL"):
        drive(tv, "tv.app.open_url", {"url": "file:///etc/passwd"})
    drive(tv, "tv.screen.off")
    drive(tv, "tv.screen.on")
    assert [u for u, _ in tv.seen if "turn" in u] == [TV.SCREEN_OFF, TV.SCREEN_ON]


class Capture(BaseHTTPRequestHandler):
    """The TV's own web server, where it leaves the capture."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.fetched.append(self.path)
        if self.path.startswith("/moved"):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.body)))
        self.end_headers()
        self.wfile.write(self.server.body)


@pytest.fixture
def web():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Capture)
    srv.fetched, srv.body = [], b"\xff\xd8\xff\xe0 fake jpeg"
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_screen_capture(tv, web):
    port = web.server_address[1]
    tv.image_uri = f"http://127.0.0.1:{port}/resources/abc/capture.jpg"
    got = drive(tv, "tv.screen.capture")
    assert base64.b64decode(got["data"]) == web.body and got["mime"] == "image/jpeg" and got["name"] == "tv.jpg"
    assert sent(tv, TV.CAPTURE) == [{"path": "/tmp/capture.jpg", "method": "DISPLAY", "format": "JPG"}]
    assert web.fetched == ["/resources/abc/capture.jpg"]
    tv.image_uri = "http://169.254.169.254/latest/meta-data"     # only ever the TV itself
    with pytest.raises(Error, match="no capture address of its own"):
        drive(tv, "tv.screen.capture")
    tv.image_uri = f"http://127.0.0.1:{port}/moved"               # never a redirect
    with pytest.raises(Error, match="HTTP 302"):
        drive(tv, "tv.screen.capture")
    tv.image_uri, web.body = f"http://127.0.0.1:{port}/x.jpg", b"<html>"
    with pytest.raises(Error, match="not a JPEG"):
        drive(tv, "tv.screen.capture")


def test_power_off(tv):
    assert drive(tv, "tv.power.off") == {"ok": True}
    assert sent(tv, TV.POWER_OFF) == [{}]
    tv.seen.clear()
    assert drive(tv, "tv.power.off")["already_off"]          # network standby
    assert not sent(tv, TV.POWER_OFF)
    assert drive(tv, "tv.power.off", up=False)["already_off"]


def test_power_toggle(tv):
    got = drive(tv, "tv.power.toggle")
    assert got["ok"] and got["on"] is False and tv.power == "Suspend"      # it was on: off
    with pytest.raises(Error, match="MAC address unknown"):                # nothing answers: on needs a MAC
        drive(tv, "tv.power.toggle", {"wait": 0}, up=False)


@pytest.fixture
def wol(monkeypatch, tmp_path):
    """A UDP listener where Wake-on-LAN goes (in place of port 9), and an ARP table of the test's."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(2)
    monkeypatch.setattr(TV, "WOL_PORT", sock.getsockname()[1])
    monkeypatch.setattr(TV, "BROADCAST", "127.0.0.1")         # nothing leaves this machine
    table = tmp_path / "arp"
    table.write_text("IP address       HW type     Flags       HW address            Mask     Device\n")
    monkeypatch.setattr(TV, "ARP_TABLE", str(table))
    yield sock, table
    sock.close()


def test_power_on(tv, wol):
    sock, table = wol
    assert drive(tv, "tv.power.on")["already_on"]
    with pytest.raises(Error, match="MAC address unknown"):
        drive(tv, "tv.power.on", {"wait": 0}, up=False)
    got = drive(tv, "tv.power.on", {"wait": 0}, up=False, mac="AA:BB:CC:DD:EE:FF")
    assert got["macs"] == ["aa:bb:cc:dd:ee:ff"] and "127.0.0.1" in got["sent_to"]
    data, _ = sock.recvfrom(1024)
    assert data == b"\xff" * 6 + bytes.fromhex("aabbccddeeff") * 16
    tv.power = "Suspend"
    with pytest.raises(Error, match="did not come on within 1 s"):        # a wait the caller gave is theirs
        drive(tv, "tv.power.on", {"wait": 1}, mac="AA:BB:CC:DD:EE:FF")


def test_power_on_without_a_wait_keeps_waking_until_the_tv_is_on(tv, wol, monkeypatch):
    """No wait of ours: it keeps sending Wake-on-LAN and asking until the TV answers as on."""
    sock, table = wol
    monkeypatch.setattr(TV, "WAKE_EVERY", 0.2)
    tv.power = "Suspend"
    later(3, lambda: setattr(tv, "power", "Active"))
    got = drive(tv, "tv.power.on", {}, mac="AA:BB:CC:DD:EE:FF")
    assert got["ok"] and got["on"] is True and got["waited"] >= 2.5, got
    packets = 0
    sock.settimeout(0.2)
    try:
        while sock.recvfrom(1024):
            packets += 1
    except OSError:
        pass
    assert packets > 3                                                   # woken again and again meanwhile
    tv.power = "Suspend"
    later(2, lambda: setattr(tv, "power", "Active"))
    got = drive(tv, "tv.power.toggle", {}, mac="AA:BB:CC:DD:EE:FF")     # the toggle's on is the same
    assert got["on"] is True and got["waited"] >= 1.5, got


def test_power_on_without_a_wait_outlasts_any_default(tv, wol, monkeypatch):
    """A TV that takes 300 s (on a clock the waits move) is still waited for: no 20 s of ours."""
    Clock(asyncio).install(monkeypatch, TV)
    asks = []
    answer = tv.answer

    def slow(uri, payload):
        if uri.removeprefix("ssap://") == TV.POWER_STATE:
            asks.append(1)
            if len(asks) > 150:                 # 150 asks, WAKE_EVERY (2 s) apart: 300 s
                tv.power = "Active"
        return answer(uri, payload)
    tv.answer = slow
    tv.power = "Suspend"
    for cap in ("tv.power.on", "tv.power.toggle"):
        tv.power, asks[:] = "Suspend", []
        got = drive(tv, cap, {}, mac="AA:BB:CC:DD:EE:FF", timeout=120)
        assert got["on"] is True and got["waited"] >= 290, (cap, got)


def test_power_on_with_learned_macs_and_the_arp_table(tv, wol):
    sock, table = wol
    got = drive(tv, "tv.power.on", {"wait": 0}, up=False, learned=["aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"])
    assert got["macs"] == ["aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"]
    table.write_text(table.read_text() + "127.0.0.1        0x1         0x2         a4:b1:c2:d3:e4:f5     *        eth0\n")
    got = drive(tv, "tv.power.on", {"wait": 0}, up=False, learned=["aa:bb:cc:dd:ee:02"])
    if TV.sys.platform.startswith("linux"):
        assert got["macs"] == ["a4:b1:c2:d3:e4:f5", "aa:bb:cc:dd:ee:02"]     # the interface it is reached at first


def test_arp_table():
    table = ("IP address       HW type     Flags       HW address            Mask     Device\n"
             "192.168.1.20     0x1         0x2         a4:b1:c2:d3:e4:f5     *        eth0\n"
             "192.168.1.21     0x1         0x0         00:00:00:00:00:00     *        eth0\n")
    assert TV.arp_mac("192.168.1.20", table) == "a4:b1:c2:d3:e4:f5"
    assert TV.arp_mac("192.168.1.21", table) is None


def test_a_tv_on_tls_only_is_reached_on_3001(tv, tmp_path, monkeypatch):
    """Newer firmware closes 3000 and serves wss on 3001 with a self-signed certificate (0.5's fallback)."""
    cert, key = tmp_path / "tv.crt", tmp_path / "tv.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=lgwebostv",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)

    async def body():
        server = await serve(tv.handler, "127.0.0.1", 0, ssl=context)
        tv.port = server.sockets[0].getsockname()[1]
        closed = free_port()
        monkeypatch.setattr(TV, "PORT", closed)
        monkeypatch.setattr(TV, "TLS_PORT", tv.port)
        try:
            return await TV.drive({"appliance": {"host": "127.0.0.1", "port": closed, "client_key": KEY},
                                   "cap": "tv.status"})
        finally:
            server.close()
            await server.wait_closed()
    got = asyncio.run(asyncio.wait_for(body(), 20))
    assert got["on"] is True and got["model"] == "OLED55C1"


# ------------------------------------------------------------------ a fake Roku (0.5's)

class FakeRoku(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = self.server
        s.seen.append(("GET", self.path))
        if s.refuse:
            return self.reply(403)
        if self.path == "/query/device-info":
            return self.reply(200, (f"<device-info><power-mode>{s.power}</power-mode><is-tv>true</is-tv>"
                                    "<user-device-name>Den Roku</user-device-name>"
                                    "<friendly-model-name>Roku TV</friendly-model-name></device-info>").encode())
        if self.path == "/query/apps":
            return self.reply(200, b'<apps><app id="837">YouTube</app><app id="12">Netflix</app>'
                                   b'<app id="13">Prime Video</app><app id="2213">Roku Media Player</app></apps>')
        if self.path == "/query/active-app":
            return self.reply(200, b'<active-app><app id="837">YouTube</app></active-app>')
        if self.path == "/query/media-player":
            return self.reply(200, f'<player state="{s.player}"/>'.encode())
        return self.reply(404)

    def do_POST(self):
        s = self.server
        s.seen.append(("POST", self.path))
        if s.refuse:
            return self.reply(403)
        if self.path == "/keypress/PowerOn":
            if s.slow:                                  # it takes its time coming on
                later(s.slow, lambda: setattr(s, "power", "PowerOn"))
            else:
                s.power = "PowerOn"
        if self.path == "/keypress/PowerOff":
            s.power = "Ready"
        if self.path == "/keypress/Play":
            s.player = "pause" if s.player == "play" else "play"
        return self.reply(200)


@pytest.fixture
def roku():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeRoku)
    srv.seen, srv.power, srv.player, srv.refuse, srv.slow = [], "PowerOn", "play", False, 0
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


class Device:
    """A device as the hub hands one to a driver (library.Device): its config and net.http, here run
    by rook_net itself, as the hub runs it for a device on a direct route (D4)."""

    def __init__(self, port, name="den-roku"):
        self.guid, self.moniker, self.name = "g-1", "red-den-roku", name
        self.config = {"host": "127.0.0.1", "port": port}

    async def http(self, url, method="GET", headers=None, body=None, wait=None):
        try:
            return await asyncio.to_thread(rook_net.http, {"url": url, "method": method, "headers": headers or {}})
        except Exception as e:
            raise Error("device_unreachable", f"The hub could not reach {self.name}: {e}", "Check it.") from None


def roku_cap(server, cap, **args):
    handler = ROKU.CAPS[cap][0]
    return asyncio.run(handler(ROKU._Roku(Device(server.server_address[1] if server else free_port())), args))


def test_roku_status_and_lists(roku):
    got = roku_cap(roku, "tv-roku.status")
    assert got["on"] is True and got["app"] == "YouTube" and got["player"] == "play" and got["is_tv"] is True
    assert got["device_name"] == "Den Roku" and got["model"] == "Roku TV"
    assert [i["title"] for i in roku_cap(roku, "tv-roku.app.list")["items"]] == \
        ["Netflix", "Prime Video", "Roku Media Player", "YouTube"]
    off = roku_cap(None, "tv-roku.status")
    assert off["reachable"] is False and off["on"] is False


def test_roku_launch_keys_and_typing(roku):
    assert roku_cap(roku, "tv-roku.app.launch", app="prime video", params={"contentId": "x y"})["app_id"] == "13"
    assert ("POST", "/launch/13?contentId=x+y") in roku.seen
    with pytest.raises(Error, match="no channel matches"):
        roku_cap(roku, "tv-roku.app.launch", app="kodi")
    roku_cap(roku, "tv-roku.hid.key", key="ok")
    roku_cap(roku, "tv-roku.hid.key", key="InputHDMI2")
    roku_cap(roku, "tv-roku.hid.type", text="a b", enter=True)
    posts = [p for m, p in roku.seen if m == "POST" and p.startswith("/keypress/")]
    assert posts == ["/keypress/Select", "/keypress/InputHDMI2", "/keypress/Lit_a", "/keypress/Lit_%20",
                     "/keypress/Lit_b", "/keypress/Enter"]
    with pytest.raises(Error, match="not a key name"):
        roku_cap(roku, "tv-roku.hid.key", key="Home/../x")


def test_roku_sound_media_power(roku):
    assert roku_cap(roku, "tv-roku.sound.set", step=-2)["stepped"] == -2
    with pytest.raises(Error, match="no volume level"):
        roku_cap(roku, "tv-roku.sound.set", level=10)
    assert roku_cap(roku, "tv-roku.media.play")["unchanged"] is True
    assert roku_cap(roku, "tv-roku.media.pause") == {"ok": True, "state": "pause"} and roku.player == "pause"
    assert roku_cap(roku, "tv-roku.power.off") == {"ok": True} and roku.power == "Ready"
    assert roku_cap(roku, "tv-roku.power.off")["already_off"] is True
    assert roku_cap(roku, "tv-roku.power.on", wait=5)["on"] is True and roku.power == "PowerOn"


def test_roku_power_on_without_a_wait_waits_until_it_is_on(roku):
    """No wait of ours: a Roku slow to come on is waited for; a wait the caller gives is theirs."""
    roku.power, roku.slow = "Ready", 3.0
    got = roku_cap(roku, "tv-roku.power.on")
    assert got["on"] is True and got["waited"] >= 2.5, got
    roku.power, roku.slow = "Ready", 30.0
    with pytest.raises(Error, match="did not come on within 1 s"):
        roku_cap(roku, "tv-roku.power.on", wait=1)
    assert roku_cap(roku, "tv-roku.power.on", wait=0) == {"ok": True}    # 0 only sends


def test_roku_power_on_without_a_wait_outlasts_any_default(roku, monkeypatch):
    """A Roku that takes 300 s (on a clock the waits move) is still waited for: no 15 s of ours."""
    Clock(asyncio).install(monkeypatch, ROKU)
    roku.power, roku.slow = "Ready", 30.0
    polls = []
    power = ROKU._power

    async def counted(r):
        polls.append(1)
        if len(polls) > 300:                    # 300 asks, 1 s apart
            roku.power = "PowerOn"
        return await power(r)
    monkeypatch.setattr(ROKU, "_power", counted)
    got = roku_cap(roku, "tv-roku.power.on")
    assert got["on"] is True and got["waited"] >= 290, got


def test_roku_refusing_ecp_says_how_to_allow_it(roku):
    roku.refuse = True
    with pytest.raises(Error, match="refused ECP \\(403\\).*Control by mobile apps"):
        roku_cap(roku, "tv-roku.app.list")


# ------------------------------------------------------------------ appliance.discover (0.5's fakes)

def responder(answers):
    """A UDP socket on 127.0.0.1 that answers any datagram with each of `answers(data)`."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))

    def run():
        while True:
            try:
                data, by = sock.recvfrom(65536)
            except OSError:
                return
            for answer in answers(data):
                sock.sendto(answer, by)
    threading.Thread(target=run, daemon=True).start()
    return sock


def test_ssdp_search():
    lg = (b"HTTP/1.1 200 OK\r\nST: urn:lge-com:service:webos-second-screen:1\r\n"
          b"SERVER: WebOS/4.1.0 UPnP/1.0\r\nLOCATION: http://127.0.0.1:1754/\r\n\r\n")
    roku = b"HTTP/1.1 200 OK\r\nST: roku:ecp\r\nLOCATION: http://127.0.0.1:8060/\r\n\r\n"
    bye = b"NOTIFY * HTTP/1.1\r\nNT: roku:ecp\r\nNTS: ssdp:byebye\r\n\r\n"
    sock = responder(lambda data: [lg, roku, roku, bye] if data.startswith(b"M-SEARCH") else [])
    try:
        found = FIND.ssdp_search(0.5, to=sock.getsockname())
    finally:
        sock.close()
    assert sorted(r["st"] for r in found) == ["roku:ecp", "urn:lge-com:service:webos-second-screen:1"]
    assert all(r["host"] == "127.0.0.1" for r in found)
    assert next(r for r in found if r["st"] == "roku:ecp")["location"] == "http://127.0.0.1:8060/"


def _name(name):
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"


def _rr(name, rtype, data):
    return _name(name) + __import__("struct").pack("!HHIH", rtype, 1, 120, len(data)) + data


def test_mdns_browse():
    import struct
    types = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0) + \
        _rr("_services._dns-sd._udp.local", 12, _name("_googlecast._tcp.local"))
    inst = "Den TV._googlecast._tcp.local"
    answer = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 3) + \
        _rr("_googlecast._tcp.local", 12, _name(inst)) + \
        _rr(inst, 33, struct.pack("!HHH", 0, 0, 8009) + _name("den.local")) + \
        _rr("den.local", 1, socket.inet_aton("127.0.0.1")) + \
        _rr(inst, 16, b"\x07fn=Den!\x05md=TV")

    def answers(data):
        return [types] if b"_services" in data else [answer]
    sock = responder(answers)
    try:
        found = FIND.mdns_browse(1.0, to=sock.getsockname())
    finally:
        sock.close()
    assert found == [{"host": "127.0.0.1", "service": "_googlecast._tcp", "name": "Den TV", "port": 8009,
                      "txt": {"fn": "Den!", "md": "TV"}}]


def test_discover_groups_by_address_and_says_what_it_is(monkeypatch):
    monkeypatch.setattr(FIND, "ssdp_search", lambda t: [{"host": "10.0.0.5", "st": "roku:ecp"}])
    monkeypatch.setattr(FIND, "mdns_browse", lambda t: [{"host": "10.0.0.5", "service": "_airplay._tcp", "name": "x"}])
    got = asyncio.run(FIND.discover({"timeout": 0.1}))
    assert got == {"items": [{"host": "10.0.0.5", "ssdp": [{"st": "roku:ecp"}],
                              "mdns": [{"service": "_airplay._tcp", "name": "x"}]}], "note": FIND.NOTE}
    with pytest.raises(ValueError, match="takes no argument"):
        asyncio.run(FIND.discover({"wait": 1}))
