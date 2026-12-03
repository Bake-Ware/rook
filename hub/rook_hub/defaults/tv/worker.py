"""tv: LG webOS TVs, the worker part (brief T1). Ported from 0.5's tv plugin (origin/live
rook/plugins/tv/scripts/tv.py, 0.6.0): its SSAP client, its caps' behaviour and their words.

The TV listens on ``ws://<tv>:3000`` (newer firmware: ``wss://<tv>:3001`` with a self-signed
certificate). A client registers with the permission manifest below; the first time, the TV shows an
"allow this device?" prompt and answers with a client key that later registrations present instead.
After that it is JSON request/response by ``id``. Remote buttons go over a second socket the TV hands
out.

Why a worker part. On 0.5 the script ran on the hub and opened the WebSocket over a TCP or TLS stream
from the delegate (net.open), and sent Wake-on-LAN from the delegate's UDP socket. Rook Core's network
primitives (D3) are one-shot (net.http, net.tcp, net.udp): no held connection, no TLS over TCP, no
broadcast. So the SSAP conversation runs here, on the worker that reaches the TV (the appliance's
delegate), and the hub's `tv` driver sends each call to this cap through the device's route (D4):

    tv.drive {appliance: {name, host, port, client_key, mac, learned}, cap: "tv.status", args: {}}

`cap` is one of the TV's caps as the hub serves them on the appliance (tv.status, tv.power.off, ...),
`args` its arguments. A TV that refuses, is off or is not paired is an answer, not a failed call:
``{"failed": {"code", "message", "next", "retry"}}``, which the driver turns into the device call's
error. A failed call (an exception) means this worker could not carry it, so the route may try another.

Nothing of ours bounds a call (Bake, 17 November): no connect or request timeout, no size cap, no
retry count, and no default wait. `wait` (tv.power.on, tv.power.toggle) and `timeout` (tv.pair) are the
caller's own bound when given; not given, pairing waits until the TV answers or the link drops, and power on
keeps waking and asking until the TV is on.
The remote's pointer socket is kept open between presses, as 0.5 kept it, until the TV closes it.
Standard library only."""

import asyncio
import base64
import http.client
import itertools
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse

from rook_worker import Cap

PORT, TLS_PORT = 3000, 3001
WAKE_EVERY = 2.0   # power.on resends Wake-on-LAN and asks again this often while it waits (the caller's wait)

# The permission list the open-source clients send (aiowebostv, Apache-2.0), as 0.5 sent it.
MANIFEST = {
    "appVersion": "1.1",
    "manifestVersion": 1,
    "permissions": [
        "APP_TO_APP", "CLOSE", "CONTROL_AUDIO", "CONTROL_DISPLAY",
        "CONTROL_INPUT_JOYSTICK", "CONTROL_INPUT_MEDIA_PLAYBACK",
        "CONTROL_INPUT_MEDIA_RECORDING", "CONTROL_INPUT_TEXT", "CONTROL_INPUT_TV",
        "CONTROL_MOUSE_AND_KEYBOARD", "CONTROL_POWER", "CONTROL_TV_SCREEN", "LAUNCH",
        "LAUNCH_WEBAPP", "READ_APP_STATUS", "READ_COUNTRY_INFO", "READ_CURRENT_CHANNEL",
        "READ_INPUT_DEVICE_LIST", "READ_INSTALLED_APPS", "READ_LGE_SDX",
        "READ_LGE_TV_INPUT_EVENTS", "READ_NETWORK_STATE", "READ_NOTIFICATIONS",
        "READ_POWER_STATE", "READ_RUNNING_APPS", "READ_SETTINGS", "READ_TV_CHANNEL_LIST",
        "READ_TV_CURRENT_TIME", "READ_UPDATE_INFO", "SEARCH", "TEST_OPEN",
        "TEST_PROTECTED", "TEST_SECURE", "UPDATE_FROM_REMOTE_APP",
        "WRITE_NOTIFICATION_ALERT", "WRITE_NOTIFICATION_TOAST", "WRITE_SETTINGS",
    ],
}

FOREGROUND_APP = "com.webos.applicationManager/getForegroundAppInfo"
LAUNCH_POINTS = "com.webos.applicationManager/listLaunchPoints"
POWER_STATE = "com.webos.service.tvpower/power/getPowerState"
SCREEN_OFF = "com.webos.service.tvpower/power/turnOffScreen"
SCREEN_ON = "com.webos.service.tvpower/power/turnOnScreen"
GET_VOLUME = "audio/getVolume"
SET_VOLUME = "audio/setVolume"
VOLUME_UP = "audio/volumeUp"
VOLUME_DOWN = "audio/volumeDown"
SET_MUTE = "audio/setMute"
INPUTS = "tv/getExternalInputList"
SWITCH_INPUT = "tv/switchInput"
LAUNCH = "system.launcher/launch"
OPEN_URL = "system.launcher/open"
TOAST = "system.notifications/createToast"
POWER_OFF = "system/turnOff"
CONNECTION_INFO = "com.webos.service.connectionmanager/getinfo"
SYSTEM_INFO = "system/getSystemInfo"
POINTER_SOCKET = "com.webos.service.networkinput/getPointerInputSocket"
SOUND_OUTPUT = "com.webos.service.apiadapter/audio/getSoundOutput"
GET_SETTINGS = "settings/getSystemSettings"
INSERT_TEXT = "com.webos.service.ime/insertText"
ENTER_KEY = "com.webos.service.ime/sendEnterKey"
CAPTURE = "tv/executeOneShot"
MEDIA = {"play": "media.controls/play", "pause": "media.controls/pause",
         "stop": "media.controls/stop", "rewind": "media.controls/rewind",
         "fast_forward": "media.controls/fastForward"}
ON_STATES = ("Active", "Screen Off", "Screen Saver")
BUTTONS = ("HOME", "BACK", "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "MENU", "EXIT",
           "INFO", "RED", "GREEN", "YELLOW", "BLUE", "PLAY", "PAUSE", "STOP",
           "REWIND", "FASTFORWARD", "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP",
           "CHANNELDOWN", "DASH", "ASTERISK", "CC", "QMENU", "1", "2", "3", "4", "5",
           "6", "7", "8", "9", "0")
KEY_NAMES = {"ESCAPE": "BACK", "ESC": "BACK", "BACKSPACE": "BACK", "OK": "ENTER", "SELECT": "ENTER"}

_HOST = re.compile(r"\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._~-]+")
_MAC = re.compile(r"^[0-9a-f]{2}([:-][0-9a-f]{2}){5}$", re.I)
_UNVERIFIED = ssl.create_default_context()
_UNVERIFIED.check_hostname = False
_UNVERIFIED.verify_mode = ssl.CERT_NONE          # a TV's certificate is self-signed


class Failed(Exception):
    """An answer about the TV (refused, off, not paired): returned as {"failed": ...}, never raised out."""

    def __init__(self, message, next_step, code="tv_failed", retry=False):
        super().__init__(message)
        self.message, self.next_step, self.code, self.retry = message, next_step, code, retry


class SSAPError(Exception):
    """The TV refused or could not complete a request."""


class NotPaired(SSAPError):
    """The TV has no key for this client, or rejected the one presented."""


# ------------------------------------------------------------------ a WebSocket client (RFC 6455)

class WebSocket:
    """One client WebSocket over TCP or TLS: text frames out (masked), text or binary frames in."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.closed = False

    @classmethod
    async def connect(cls, host, port, path="/", tls=False):
        reader, writer = await asyncio.open_connection(host, port, ssl=_UNVERIFIED if tls else None,
                                                       server_hostname=host if tls else None)
        key = base64.b64encode(os.urandom(16)).decode()
        writer.write((f"GET {path or '/'} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        await writer.drain()
        head = await reader.readuntil(b"\r\n\r\n")
        line = head.split(b"\r\n", 1)[0]
        status = line.split()
        if len(status) < 2 or status[1] != b"101":
            writer.close()
            raise ConnectionError(f"the TV refused the WebSocket ({line.decode(errors='replace')})")
        return cls(reader, writer)

    async def send(self, text):
        await self._frame(0x1, text.encode("utf-8"))

    async def _frame(self, opcode, payload):
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + n.to_bytes(2, "big")
        else:
            head += bytes([0x80 | 127]) + n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.writer.write(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        await self.writer.drain()

    async def recv(self):
        """The next whole message, as text; ConnectionError once the TV closes."""
        message, kind = b"", None
        while True:
            try:
                b1, b2 = await self.reader.readexactly(2)
                n = b2 & 0x7F
                if n == 126:
                    n = int.from_bytes(await self.reader.readexactly(2), "big")
                elif n == 127:
                    n = int.from_bytes(await self.reader.readexactly(8), "big")
                mask = await self.reader.readexactly(4) if b2 & 0x80 else None
                payload = await self.reader.readexactly(n)
            except (asyncio.IncompleteReadError, OSError):
                self.closed = True
                raise ConnectionError("connection to the TV closed") from None
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = b1 & 0x0F
            if opcode == 0x8:
                self.closed = True
                raise ConnectionError("connection to the TV closed")
            if opcode == 0x9:
                await self._frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                kind, message = opcode, payload
            else:                                  # 0x0: a continuation
                message += payload
            if b1 & 0x80:
                return message.decode("utf-8", errors="replace")

    async def close(self):
        if not self.closed:
            self.closed = True
            try:
                await self._frame(0x8, b"")
            except Exception:
                pass
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except Exception:
            pass


# ------------------------------------------------------------------ one SSAP session

class Session:
    """One registered SSAP connection to one TV, for one call."""

    def __init__(self, tv):
        self.tv = tv
        self.ws = None
        self.ids = itertools.count(1)

    async def _open(self):
        """``ws://host:port``; on the default port, ``wss://:3001`` when refused."""
        try:
            return await WebSocket.connect(self.tv.host, self.tv.port)
        except (OSError, ConnectionError) as e:
            if self.tv.port != PORT:
                raise
            first = e
        try:
            return await WebSocket.connect(self.tv.host, TLS_PORT, tls=True)
        except (OSError, ConnectionError):
            raise first from None

    async def connect(self, client_key, prompt=False, prompt_timeout=None):
        """Open and register; returns the client key in force. Without a key, ``prompt=True`` waits
        (prompt_timeout seconds, the caller's; None: until it is answered) for a person to accept the
        TV's prompt."""
        if not client_key and not prompt:
            raise NotPaired("not paired")
        self.ws = await self._open()
        try:
            payload = {"forcePairing": False, "pairingType": "PROMPT", "manifest": MANIFEST}
            if client_key:
                payload["client-key"] = client_key
            await self.ws.send(json.dumps({"type": "register", "id": "register_0", "payload": payload}))

            async def registered():
                while True:
                    msg = json.loads(await self.ws.recv())
                    if msg.get("id") != "register_0":
                        continue
                    if msg.get("type") == "registered":
                        return (msg.get("payload") or {}).get("client-key") or client_key or ""
                    if msg.get("type") == "error":
                        err = str(msg.get("error") or "registration failed")
                        raise NotPaired(err) if err.startswith("403") or "denied" in err else SSAPError(err)
                    # {"type": "response", "payload": {"pairingType": "PROMPT"}}: waiting for a person
            if prompt and not client_key and prompt_timeout is not None:
                return await asyncio.wait_for(registered(), prompt_timeout)
            return await registered()
        except BaseException:
            await self.close()
            raise

    async def request(self, uri, payload=None):
        mid = str(next(self.ids))
        await self.ws.send(json.dumps({"type": "request", "id": mid, "uri": f"ssap://{uri}", "payload": payload or {}}))
        while True:
            try:
                raw = await self.ws.recv()
            except ConnectionError:
                raise SSAPError("connection to the TV closed") from None
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if str(msg.get("id")) == mid:
                break
        body = msg.get("payload") or {}
        if msg.get("type") == "error":
            raise SSAPError(str(msg.get("error") or body.get("errorText") or "request failed"))
        if body.get("returnValue") is False:
            raise SSAPError(str(body.get("errorText") or "request failed"))
        return body

    async def pointer(self):
        """The TV's pointer-input socket, open (close it)."""
        path = (await self.request(POINTER_SOCKET)).get("socketPath")
        u = urllib.parse.urlsplit(str(path or ""))
        if u.scheme not in ("ws", "wss") or not u.hostname:
            raise SSAPError("the TV gave no input socket")
        return await WebSocket.connect(u.hostname, u.port or (443 if u.scheme == "wss" else 80), u.path or "/",
                                       tls=u.scheme == "wss")

    async def close(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            await ws.close()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


class _Pointer:
    """One TV's pointer-input socket (and the session it came from), kept open between button presses
    as 0.5 kept it: a press on an open socket is one write. It is dropped when the TV closes it
    (standby, a restart), which a reader notices; a press that finds it gone opens another."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.session = None
        self.ws = None
        self.watch = None

    def open(self):
        return self.ws is not None and not self.ws.closed

    def keep(self, session, ws):
        self.session, self.ws = session, ws
        self.watch = asyncio.get_running_loop().create_task(self._watch(ws))

    async def _watch(self, ws):
        try:
            while True:
                await ws.recv()            # the pointer socket says nothing; this ends when the TV closes it
        except Exception:
            pass
        if self.ws is ws:
            await self.drop()

    async def drop(self):
        ws, session, self.ws, self.session = self.ws, self.session, None, None
        for conn in (ws, session):
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass


_POINTERS = {}


def _pointer(tv):
    key = (tv.host, tv.port, tv.key)
    slot = _POINTERS.get(key)
    if slot is None:
        slot = _POINTERS[key] = _Pointer()
    return slot


class _TV:
    def __init__(self, a):
        # The instance the hub's driver sends with the call: {name, host, port, client_key, mac, learned}.
        a = a if isinstance(a, dict) else {}
        self.host = str(a.get("host") or "")
        if not _HOST.fullmatch(self.host):
            raise Failed("tv: this call has no appliance instance (or its host is not a host name)",
                         "Call the TV's caps on the appliance itself (appliance.list names it), not tv.drive.",
                         code="bad_message")
        self.port = int(a.get("port") or PORT)
        self.name = str(a.get("name") or self.host)
        self.key = str(a.get("client_key") or "") or None
        self.macs = _macs(a.get("mac"))
        self.learned = [m for m in map(_mac, a.get("learned") or []) if m]


async def _connect(tv):
    """A registered session (close it), or NotPaired / OSError / ConnectionError."""
    c = Session(tv)
    await c.connect(tv.key)
    return c


def _not_paired(tv):
    return Failed(f"{tv.name} is not paired: run tv.pair while someone is at the TV",
                  "Call tv.pair on the TV while someone is there to accept its prompt with the TV's remote.",
                  code="not_paired")


async def _live(tv):
    try:
        return await _connect(tv)
    except NotPaired:
        raise _not_paired(tv) from None
    except Exception as e:
        raise Failed(f"{tv.name} is off or unreachable ({_why(e)}); tv.power.on switches it on",
                     "Turn it on with tv.power.on, or check that this worker is on the TV's network.",
                     code="device_unreachable", retry=True) from None


async def _req(c, uri, payload=None):
    try:
        return await c.request(uri, payload)
    except SSAPError as e:
        raise Failed(f"{c.tv.name}: {e}", "Check the TV (tv.status), then call again.") from None


async def _try(c, uri, payload=None):
    try:
        return await c.request(uri, payload)
    except Exception:
        return {}


def _why(e):
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


# ------------------------------------------------------------------ apps and inputs

def _norm(text):
    """App names as people say them: case, spaces and punctuation don't count, and ``+`` is "plus"
    (``disney plus`` finds ``Disney+``)."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower().replace("+", "plus"))


async def _apps(c):
    points = await _req(c, LAUNCH_POINTS)
    return {p["id"]: p.get("title") or p["id"] for p in points.get("launchPoints") or [] if p.get("id")}


async def _inputs(c):
    got = await _req(c, INPUTS)
    return [{"id": d.get("id"), "label": d.get("label"), "app": d.get("appId"),
             "connected": bool(d.get("connected"))} for d in got.get("devices") or []]


def _match(apps, app):
    """App ids for ``app``: its id, else the best tier of title matches (same name, then starts with
    it, then contains it)."""
    if app in apps:
        return [app]
    want = _norm(app)
    if not want:
        return []
    names = {k: (_norm(v), _norm(k)) for k, v in apps.items()}
    for test in (lambda t, i: want in (t, i), lambda t, i: t.startswith(want),
                 lambda t, i: want in t or want in i):
        hits = [k for k, (t, i) in names.items() if test(t, i)]
        if hits:
            return hits
    return []


def _title(app_id, apps, inputs):
    if not app_id:
        return None
    if app_id in apps:
        return apps[app_id]
    return next((d["label"] for d in inputs if d.get("app") == app_id and d.get("label")), app_id)


# ------------------------------------------------------------------ MACs for Wake-on-LAN

def _mac(value):
    if isinstance(value, str) and _MAC.match(value.strip()):
        return value.strip().lower().replace("-", ":")
    return None


def _macs(value):
    return list(dict.fromkeys(m for m in map(_mac, str(value or "").split(",")) if m))


def arp_mac(host, table):
    """The MAC in an ARP table (Linux's /proc/net/arp text) for ``host``: it names the interface the
    TV is actually connected by."""
    for line in table.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[0] == host and parts[2] != "0x0":
            mac = _mac(parts[3])
            return mac if mac and mac != "00:00:00:00:00:00" else None
    return None


ARP_TABLE = "/proc/net/arp"


def _arp(tv):
    """What this worker reaches the TV at, from its ARP table (Linux workers)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        with open(ARP_TABLE, encoding="utf-8") as f:
            return arp_mac(tv.host, f.read())
    except OSError:
        return None


def _all_macs(tv):
    return list(dict.fromkeys([*filter(None, [_arp(tv)]), *tv.macs, *tv.learned]))


def magic_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


WOL_PORT = 9
BROADCAST = "255.255.255.255"


def _send_wol(tv, macs):
    """One magic packet per MAC, broadcast and to the TV's address, from this worker's UDP socket;
    the addresses at least one packet left for."""
    sent = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for addr in (BROADCAST, tv.host):
            for mac in macs:
                try:
                    s.sendto(magic_packet(mac), (addr, WOL_PORT))
                except OSError:
                    continue
                if addr not in sent:
                    sent.append(addr)
    return sent


# ------------------------------------------------------------------ the TV's caps

async def status(tv):
    out = {"name": tv.name, "host": tv.host}
    try:
        c = await _connect(tv)
    except NotPaired:
        return {**out, "on": False, "reachable": True, "paired": False}
    except Exception as e:
        macs = _all_macs(tv)
        return {**out, "on": False, "reachable": False, "paired": bool(tv.key), "error": _why(e),
                **({"macs": macs} if macs else {})}
    async with c:
        power = (await _try(c, POWER_STATE)).get("state")
        app_id = (await _try(c, FOREGROUND_APP)).get("appId") or None
        vol = await _try(c, GET_VOLUME)
        vol = vol.get("volumeStatus") or vol
        sound = (await _try(c, SOUND_OUTPUT)).get("soundOutput")
        info = await _try(c, CONNECTION_INFO)
        model = (await _try(c, SYSTEM_INFO)).get("modelName")
        wol = ((await _try(c, GET_SETTINGS, {"category": "network", "keys": ["wolwowlOnOff"]}))
               .get("settings") or {}).get("wolwowlOnOff")
        apps, inputs = {}, []
        if app_id:
            try:
                apps = await _apps(c)
                inputs = await _inputs(c)
            except Exception:
                pass
    seen = [_mac((info.get(k) or {}).get("macAddress")) for k in ("wifiInfo", "wiredInfo")]
    macs = list(dict.fromkeys([*filter(None, [_arp(tv), *seen]), *tv.macs]))
    on = power in ON_STATES if power else bool(app_id)
    out.update(on=on, power=power, reachable=True, paired=True, app_id=app_id,
               app=_title(app_id, apps, inputs), volume=vol.get("volume"),
               muted=vol.get("muteStatus", vol.get("muted")), sound_output=sound, model=model,
               screen="off" if power == "Screen Off" else ("on" if power == "Active" else None),
               wake_on_lan=None if wol is None else str(wol).lower() in ("true", "on", "1"),
               macs=macs or None)
    return {k: v for k, v in out.items() if v is not None}


async def app_list(tv):
    async with await _live(tv) as c:
        apps = await _apps(c)
    return {"items": [{"id": k, "title": v} for k, v in sorted(apps.items(), key=lambda kv: kv[1].lower())]}


async def inputs(tv):
    async with await _live(tv) as c:
        return {"items": await _inputs(c)}


async def notify(tv, text, title=None):
    async with await _live(tv) as c:
        await _req(c, TOAST, {"message": f"{title}: {text}" if title else text})
    return {"ok": True}


async def launch(tv, app, params=None):
    if params is not None and not isinstance(params, dict):
        raise Failed("params must be an object", "Give params as a JSON object, or leave it out.", code="bad_message")
    async with await _live(tv) as c:
        apps = await _apps(c)
        hits = _match(apps, app)
        if len(hits) > 1:
            raise Failed(f"{app!r} matches several apps: " + ", ".join(f"{apps[k]} ({k})" for k in hits),
                         "Call again with one of those ids.", code="ambiguous")
        if not hits:
            if any(_norm(app) in (_norm(d.get("label") or ""), _norm(d.get("id") or ""))
                   for d in await _inputs(c)):
                raise Failed(f"{app!r} is an input, not an app: use tv.set_input",
                             f"Call tv.set_input with input {app!r}.", code="not_found")
            raise Failed(f"no app matches {app!r}; tv.app.list lists them",
                         "Call tv.app.list and use an id or title from there.", code="not_found")
        payload = {"id": hits[0]}
        if params is not None:
            payload["params"] = params
        await _req(c, LAUNCH, payload)
    return {"ok": True, "app_id": hits[0], "app": apps[hits[0]]}


async def set_input(tv, input):
    want = input.lower().replace(" ", "").replace("_", "")
    async with await _live(tv) as c:
        for d in await _inputs(c):
            if any(str(d.get(k) or "").lower().replace(" ", "").replace("_", "") == want for k in ("id", "label")):
                await _req(c, SWITCH_INPUT, {"inputId": d["id"]})
                return {"ok": True, "input": d["id"], "label": d.get("label")}
    raise Failed(f"no input matches {input!r}; tv.inputs lists them",
                 "Call tv.inputs and use an id or label from there.", code="not_found")


async def sound(tv, level=None, step=None, mute=None):
    if level is not None and step is not None:
        raise Failed("give level or step, not both", "Call again with one of them.", code="bad_message")
    if level is None and step is None and mute is None:
        raise Failed("give level, step or mute", "Call again with level (0-100), step (+3, -2) or mute.",
                     code="bad_message")
    if level is not None and not 0 <= level <= 100:
        raise Failed(f"level {level} is not a volume: the TV's run from 0 to 100", "Give a level from 0 to 100.",
                     code="bad_message")
    async with await _live(tv) as c:
        if mute is not None:
            await _req(c, SET_MUTE, {"mute": bool(mute)})
        if level is not None:
            await _req(c, SET_VOLUME, {"volume": level})
        elif step:
            for _ in range(abs(step)):
                await _req(c, VOLUME_UP if step > 0 else VOLUME_DOWN)
        vol = await _req(c, GET_VOLUME)
        vol = vol.get("volumeStatus") or vol
        so = (await _try(c, SOUND_OUTPUT)).get("soundOutput")
    out = {"ok": True, "volume": vol.get("volume"), "muted": vol.get("muteStatus", vol.get("muted"))}
    if so and not str(so).startswith("tv_"):   # tv_external_speaker: both play
        out["note"] = (f"sound goes to {so}: the TV's volume may not change what you hear; "
                       "that device has its own")
    return out


async def media(tv, action):
    async with await _live(tv) as c:
        await _req(c, MEDIA[action])
    return {"ok": True, "action": action}


async def seek(tv, by=None):
    """webOS has no position seek: forward (or blank) is fast-forward, back is rewind."""
    return await media(tv, "rewind" if by is not None and by < 0 else "fast_forward")


async def key(tv, key, mods=None):
    if mods:
        raise Failed("a TV remote has no modifier keys", "Call again without mods.", code="bad_message")
    key = key.upper()
    key = KEY_NAMES.get(key, key)
    if key not in BUTTONS:
        raise Failed(f"unknown button {key!r}; one of {', '.join(BUTTONS)}", "Call again with one of those buttons.",
                     code="bad_message")
    press = f"type:button\nname:{key}\n\n"
    slot = _pointer(tv)
    async with slot.lock:
        if slot.open():
            try:
                await slot.ws.send(press)
                return {"ok": True, "button": key}
            except Exception:
                pass        # the TV closed it (standby, a restart): open another
        await slot.drop()
        c = await _live(tv)
        ws = None
        try:
            ws = await c.pointer()
            await ws.send(press)
        except Exception as e:
            for conn in (ws, c):
                if conn is not None:
                    await conn.close()
            raise Failed(f"{tv.name}: {_why(e)}", "Check the TV (tv.status), then press again.") from None
        slot.keep(c, ws)
    return {"ok": True, "button": key}


async def type_text(tv, text="", enter=False, replace=False, app=None):
    if not text and not enter and not replace:
        raise Failed("give text, enter or replace", "Call again with the text to type.", code="bad_message")
    async with await _live(tv) as c:   # off or unpaired: say so plainly, not as a text-field problem
        front = (await _try(c, FOREGROUND_APP)).get("appId")
        apps = await _apps(c)
        if app is not None and front not in _match(apps, app):
            raise Failed(f"{tv.name}: {_title(front, apps, []) or 'no app'} is in front, not {app!r}; nothing typed",
                         f"Open {app} first (tv.app.launch), then type.", code="wrong_app")
        try:
            if text or replace:
                await _req(c, INSERT_TEXT, {"text": text, "replace": bool(replace)})
            if enter:
                await _req(c, ENTER_KEY)
        except Failed as e:
            raise Failed(f"{e.message}. A text field must be open on the TV: open the app's search "
                         "first (tv.hid.key, or the app's own search screen)",
                         "Open a search box on the TV, then type again.") from None
    return {"ok": True, "typed": len(text), "enter": enter, "app": _title(front, apps, [])}


async def open_url(tv, url):
    if urllib.parse.urlsplit(str(url)).scheme.lower() not in ("http", "https"):
        raise Failed(f"{url!r} is not an http or https URL", "Give an address that starts with http:// or https://.",
                     code="bad_message")
    async with await _live(tv) as c:
        await _req(c, OPEN_URL, {"target": url})
    return {"ok": True}


def _fetch(u):
    """GET the capture from the TV itself, never following a redirect (0.5's rule): (status, body)."""
    port = u.port or (443 if u.scheme == "https" else 80)
    conn = (http.client.HTTPSConnection(u.hostname, port, context=_UNVERIFIED) if u.scheme == "https"
            else http.client.HTTPConnection(u.hostname, port))
    try:
        conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""))
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


async def capture(tv, quality=None):
    """What the TV shows, as a JPEG (960x540 on a CX): the TV writes a capture and hands back its
    address on the TV itself, which is fetched from there (never a redirect) and nowhere else. The
    remote's pointer is not in it. `quality` is accepted for the shared cap; the TV sets its own."""
    async with await _live(tv) as c:
        got = await _req(c, CAPTURE, {"path": "/tmp/capture.jpg", "method": "DISPLAY", "format": "JPG"})
    uri = str(got.get("imageUri") or "")
    u = urllib.parse.urlsplit(uri)
    if u.scheme not in ("http", "https") or (u.hostname or "").lower() != tv.host.strip("[]").lower():
        raise Failed(f"{tv.name}: the TV gave no capture address of its own ({uri!r})",
                     "Check the TV (tv.status), then call again.")
    try:
        code, data = await asyncio.to_thread(_fetch, u)
    except Exception as e:
        raise Failed(f"{tv.name}: could not fetch the capture ({_why(e)})", "Call again.", retry=True) from None
    if code != 200:
        raise Failed(f"{tv.name}: could not fetch the capture (HTTP {code})", "Call again.", retry=True)
    if not data.startswith(b"\xff\xd8"):
        raise Failed(f"{tv.name}: the capture is not a JPEG", "Call again; protected video may not be captured.")
    return {"data": base64.b64encode(data).decode("ascii"), "mime": "image/jpeg", "name": "tv.jpg"}


async def screen_on(tv):
    async with await _live(tv) as c:
        await _req(c, SCREEN_ON, {"standbyMode": "active"})
    return {"ok": True, "screen": "on"}


async def screen_off(tv):
    async with await _live(tv) as c:
        await _req(c, SCREEN_OFF, {"standbyMode": "active"})
    return {"ok": True, "screen": "off"}


async def power_off(tv, force=False):
    """``force`` is accepted for the contract; a TV has only one way off."""
    try:
        c = await _connect(tv)
    except NotPaired:
        raise _not_paired(tv) from None
    except Exception:
        return {"ok": True, "already_off": True}
    async with c:
        power = (await _try(c, POWER_STATE)).get("state")
        if power and power not in ON_STATES:
            # Answering from network standby: already off. Never send "off" then.
            return {"ok": True, "already_off": True}
        try:
            await c.request(POWER_OFF)
        except SSAPError as e:
            if "closed" not in str(e):   # the TV often drops the connection as it goes off, before it answers
                raise Failed(f"{tv.name}: {e}", "Check the TV (tv.status), then call again.") from None
    return {"ok": True}


async def _on(tv):
    async with await _connect(tv) as c:
        return (await c.request(POWER_STATE)).get("state") in ON_STATES


async def power_on(tv, wait=None):
    """Wake-on-LAN, then wait for the TV to answer as on, resending meanwhile: until it is on when
    ``wait`` is None, up to ``wait`` seconds (the caller's) when given; 0 only sends."""
    try:
        if await _on(tv):
            return {"ok": True, "on": True, "already_on": True}
    except NotPaired:
        raise _not_paired(tv) from None
    except Exception:
        pass
    macs = _all_macs(tv)
    if not macs:
        raise Failed(f"{tv.name}: MAC address unknown; set the instance's mac, or run tv.status "
                     "once while the TV is on", "Call tv.status while the TV is on, so its MACs are learned.",
                     code="no_mac")
    sent = await asyncio.to_thread(_send_wol, tv, macs)
    out = {"macs": macs, "sent_to": sent}
    if wait == 0:
        return {"ok": bool(sent), **out}
    start = time.monotonic()
    end = None if wait is None else start + wait     # None: no end of ours

    def going():
        return end is None or time.monotonic() < end
    while going():
        try:
            check = _on(tv)
            if await (check if end is None else asyncio.wait_for(check, max(0.1, end - time.monotonic()))):
                return {"ok": True, "on": True, "waited": round(time.monotonic() - start, 1), **out}
        except NotPaired:
            raise Failed(f"{tv.name} came on but is not paired: run tv.pair",
                         "Call tv.pair while someone is at the TV.", code="not_paired") from None
        except Exception:
            pass
        await asyncio.sleep(WAKE_EVERY if end is None else min(WAKE_EVERY, max(0.0, end - time.monotonic())))
        if going():
            await asyncio.to_thread(_send_wol, tv, macs)
    raise Failed(f"{tv.name} did not come on within {wait} s (Wake-on-LAN sent to {', '.join(macs)}): "
                 "check the TV's Turn on via Wi-Fi (Mobile TV On) setting under Settings > General > "
                 "Devices > TV Management; some TVs only wake from a short standby",
                 "Check that setting on the TV, or wait longer (wait).", code="not_on", retry=True)


async def power_toggle(tv, wait=None):
    """One button for both: off when the TV answers as on, else on."""
    try:
        on = await _on(tv)
    except NotPaired:
        raise _not_paired(tv) from None
    except Exception:
        on = False
    if on:
        return {**(await power_off(tv)), "on": False}
    return await power_on(tv, wait)


async def pair(tv, key=None, timeout=None):
    """Without ``key`` the TV shows its prompt and this waits for a person to accept or refuse it: until
    the TV answers or the link drops, or `timeout` seconds when the caller gives one; with one, check a key paired elsewhere. Either way the result's ``settings.client_key`` is
    what onboarding keeps in the vault as the appliance's client_key."""
    c = Session(tv)
    try:
        got = await c.connect(key, prompt=key is None, prompt_timeout=timeout)
    except NotPaired as e:
        raise Failed(f"{tv.name}: pairing refused ({e})", "Pair again and accept the prompt on the TV.",
                     code="not_paired") from None
    except asyncio.TimeoutError:
        raise Failed(f"{tv.name}: nobody accepted the prompt in time",
                     "Pair again while someone is at the TV with its remote.", code="not_paired") from None
    except Exception as e:
        raise Failed(f"{tv.name} is off or unreachable ({_why(e)})", "Turn the TV on, then pair again.",
                     code="device_unreachable", retry=True) from None
    await c.close()
    return {"paired": True, "settings": {"client_key": got}}


# The TV's caps as the hub serves them on the appliance, each to its function and how its args map.
OPS = {
    "tv.status": lambda tv, a: status(tv),
    "tv.app.list": lambda tv, a: app_list(tv),
    "tv.inputs": lambda tv, a: inputs(tv),
    "tv.notification.post": lambda tv, a: notify(tv, a["text"], a.get("title")),
    "tv.app.launch": lambda tv, a: launch(tv, a["app"], a.get("params")),
    "tv.set_input": lambda tv, a: set_input(tv, a["input"]),
    "tv.sound.set": lambda tv, a: sound(tv, a.get("level"), a.get("step"), a.get("mute")),
    "tv.media.play": lambda tv, a: media(tv, "play"),
    "tv.media.pause": lambda tv, a: media(tv, "pause"),
    "tv.media.stop": lambda tv, a: media(tv, "stop"),
    "tv.media.seek": lambda tv, a: seek(tv, a.get("by")),
    "tv.hid.key": lambda tv, a: key(tv, a["key"], a.get("mods")),
    "tv.hid.type": lambda tv, a: type_text(tv, a.get("text", ""), a.get("enter", False), a.get("replace", False),
                                           a.get("app")),
    "tv.app.open_url": lambda tv, a: open_url(tv, a["url"]),
    "tv.screen.capture": lambda tv, a: capture(tv, a.get("quality")),
    "tv.screen.on": lambda tv, a: screen_on(tv),
    "tv.screen.off": lambda tv, a: screen_off(tv),
    "tv.power.off": lambda tv, a: power_off(tv, a.get("force", False)),
    "tv.power.on": lambda tv, a: power_on(tv, a.get("wait")),
    "tv.power.toggle": lambda tv, a: power_toggle(tv, a.get("wait")),
    "tv.pair": lambda tv, a: pair(tv, a.get("key"), a.get("timeout")),
}


async def drive(args):
    extra = sorted(set(args) - {"appliance", "cap", "args"})
    if extra:
        raise ValueError(f"tv.drive takes no argument {', '.join(extra)}; it takes appliance, cap and args")
    cap, given = args.get("cap"), args.get("args") or {}
    if cap not in OPS:
        raise ValueError(f"tv.drive has no TV cap {cap!r}; it carries {', '.join(OPS)}")
    if not isinstance(given, dict):
        raise ValueError("tv.drive's args must be an object: the TV cap's arguments")
    try:
        return await OPS[cap](_TV(args.get("appliance")), given)
    except Failed as e:
        return {"failed": {"code": e.code, "message": e.message, "next": e.next_step, "retry": e.retry}}
    except KeyError as e:
        return {"failed": {"code": "bad_message", "message": f"{cap} needs argument {e.args[0]}",
                           "next": f"Call {cap} again with the arguments in its schema (caps tool).", "retry": False}}


CAPS = {
    "tv.drive": Cap(
        "Carry one call for an LG webOS TV appliance this worker reaches (the hub's tv driver sends it; call the "
        "TV itself, not this).",
        {"type": "object", "required": ["appliance", "cap"], "additionalProperties": False, "properties": {
            "appliance": {"type": "object", "description": "The TV: {name, host, port, client_key, mac, learned}."},
            "cap": {"type": "string", "description": "One of the TV's caps (tv.status, tv.power.off, ...)."},
            "args": {"type": "object", "description": "That cap's arguments."}}},
        drive),
}
