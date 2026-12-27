"""cast: Google Cast speakers (Google Home, Nest, a Chromecast), the worker part. The driver (hub.py) sends each
call here by the device's route, to any worker on the speaker's band:

    cast.drive {speaker: {host, port, id}, cap: "voice.speak", args: {audio, volume, interrupt, player}}

Why a worker part: a speaker fetches its sound from an address on the home network and tells over a held TLS
connection when it is done; the hub's net.* primitives are one-shot.

Why not pychromecast: worker parts are one file on the standard library, which runs on every Python worker as it is;
pychromecast needs protobuf, zeroconf and casttube installed on each. What is used of the protocol is small: a
4-byte length and one protobuf message of six fields, whose payload is JSON (_pack, _unpack), over TLS with the
speaker's own certificate. Finding speakers is appliance.discover's.

Nothing is kept here between calls, so the next part of a message may go to another worker: what the next one needs
goes back to the driver as `player` (the player open on the speaker, and the volume to put back). A clip is served by
a listener opened for it on the address that reaches the speaker, on a free port, under a random path, and closed
when the clip is over.

What the speaker says (busy, refused, gone halfway) is an answer: {"failed": {code, message, next}} or
{"spoken": false, ...}. An exception means that this worker cannot carry the call, and that nothing was said: no way
to the speaker, or the speaker has no way to this worker. The route then tries the next one."""

import asyncio
import base64
import itertools
import json
import secrets
import socket
import ssl
import struct
import time

from rook_worker import Cap

RECEIVER, MEDIA = "urn:x-cast:com.google.cast.receiver", "urn:x-cast:com.google.cast.media"
CONNECTION, HEARTBEAT = "urn:x-cast:com.google.cast.tp.connection", "urn:x-cast:com.google.cast.tp.heartbeat"
DISCOVERY = "urn:x-cast:com.google.cast.receiver.discovery"
PLAYER = "CC1AD845"         # Google's Default Media Receiver, the app that plays an address
TITLE = "Rook"              # what a screen shows while a line is said, and how a line of ours is known
BEAT, SILENT = 5, 15        # the protocol's heartbeat: a ping every 5 s; a side silent for 15 s is gone
FETCH = 10                  # seconds for the speaker to come for a clip; a firewall drops it without a word
CHECK = "Check it with cast.status, then call again."

_UNVERIFIED = ssl.create_default_context()
_UNVERIFIED.check_hostname = False
_UNVERIFIED.verify_mode = ssl.CERT_NONE          # a speaker's certificate is Google's own, for no host name


class Failed(Exception):
    def __init__(self, code, message, next_step=CHECK):
        super().__init__(message)
        self.answer = {"failed": {"code": code, "message": message, "next": next_step}}


# ------------------------------------------------------------------ the protocol

def _varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def _pack(source, to, namespace, payload):
    """A CastMessage: version 0, from, to, namespace, payload type 0 (text), the payload; its length first."""
    def text(field, value):
        data = value.encode()
        return bytes([field << 3 | 2]) + _varint(len(data)) + data
    body = (b"\x08\x00" + text(2, source) + text(3, to) + text(4, namespace) + b"\x28\x00"
            + text(6, json.dumps(payload)))
    return struct.pack("!I", len(body)) + body


def _unpack(body):
    """(from, namespace, payload) of a CastMessage without its length."""
    at, fields = 0, {}

    def varint():
        nonlocal at
        n = shift = 0
        while True:
            byte = body[at]
            at += 1
            n |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return n
    while at < len(body):
        key = varint()
        if key & 7 == 2:
            size = varint()
            fields[key >> 3] = body[at:at + size]
            at += size
        else:
            varint()
    return fields.get(2, b"").decode(), fields.get(4, b"").decode(), json.loads(fields.get(6) or b"{}")


class Connection:
    """One connection to one speaker, with what it last said of its volume and its open apps."""

    def __init__(self, speaker, reader, writer):
        self.speaker, self.reader, self.writer = speaker, reader, writer
        self.address = writer.get_extra_info("sockname")[0]       # ours, as the speaker can reach it
        self.ids, self.inbox, self.heard = itertools.count(1), asyncio.Queue(), time.monotonic()
        self.volume, self.apps, self.lost = {}, [], False
        self.tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._beat())]

    @classmethod
    async def open(cls, speaker):
        """Connect and check that it is the speaker meant: addresses move, and another may have this one now."""
        host, port = speaker["host"], speaker["port"]
        try:
            conn = cls(speaker, *await asyncio.wait_for(asyncio.open_connection(host, port, ssl=_UNVERIFIED), SILENT))
        except (OSError, asyncio.TimeoutError) as e:
            raise ConnectionError(f"nothing answers at {host}:{port} ({e or 'no answer'})") from None
        try:
            conn.send("receiver-0", CONNECTION, {"type": "CONNECT"})
            told = str((await conn.ask("receiver-0", DISCOVERY, {"type": "GET_DEVICE_INFO"})).get("deviceId"))
            if told.replace("-", "").lower() != speaker["id"]:
                raise Failed("moved", f"another cast device ({told}) is at {host}:{port} now")
            await conn.ask("receiver-0", RECEIVER, {"type": "GET_STATUS"})
            return conn
        except BaseException as e:
            conn.close()
            if isinstance(e, Failed) and e.answer["failed"]["code"] == "lost":
                raise ConnectionError(f"what is at {host}:{port} does not answer as a cast speaker") from None
            raise

    def send(self, to, namespace, payload):
        self.writer.write(_pack("sender-0", to, namespace, payload))

    async def _read(self):
        try:
            while True:
                size, = struct.unpack("!I", await self.reader.readexactly(4))
                source, namespace, payload = _unpack(await self.reader.readexactly(size))
                self.heard = time.monotonic()
                if payload.get("type") == "PING":
                    self.send(source, HEARTBEAT, {"type": "PONG"})
                elif namespace != HEARTBEAT:
                    self.inbox.put_nowait((source, payload))
        except (asyncio.IncompleteReadError, OSError, ValueError, IndexError):
            self.inbox.put_nowait(None)

    async def _beat(self):
        while time.monotonic() - self.heard < SILENT:
            self.send("receiver-0", HEARTBEAT, {"type": "PING"})
            await asyncio.sleep(BEAT)
        self.inbox.put_nowait(None)

    async def until(self, test):
        """Take what the speaker sends until test(source, payload) says something, and answer that."""
        while True:
            got = None if self.lost else await self.inbox.get()
            if got is None:
                self.lost = True
                raise Failed("lost", "the connection to it broke off")
            source, payload = got
            if payload.get("type") == "RECEIVER_STATUS":
                status = payload.get("status") or {}
                self.volume = status.get("volume") or self.volume
                self.apps = [a for a in status.get("applications") or [] if not a.get("isIdleScreen")]
            if (answer := test(source, payload)) is not None:
                return answer

    async def ask(self, to, namespace, payload):
        number = next(self.ids)
        self.send(to, namespace, {**payload, "requestId": number})
        return await self.until(lambda _, p: p if p.get("requestId") == number else None)

    async def set_volume(self, **volume):
        for name, value in volume.items():                        # the protocol takes one of them at a time
            await self.ask("receiver-0", RECEIVER, {"type": "SET_VOLUME", "volume": {name: value}})

    async def stop_app(self, app):
        await self.ask("receiver-0", RECEIVER, {"type": "STOP", "sessionId": app["sessionId"]})

    async def media(self):
        """(the app in front, what it plays), either None. An app that plays nothing media can tell of has no status."""
        app = self.apps[0] if self.apps else None
        if app is None or MEDIA not in [n["name"] for n in app.get("namespaces") or []]:
            return app, None
        self.send(app["transportId"], CONNECTION, {"type": "CONNECT"})
        status = (await self.ask(app["transportId"], MEDIA, {"type": "GET_STATUS"})).get("status") or [{}]
        return app, status[0]

    async def playing(self):
        """What is on the speaker: {app, state, title?, by?}, or None. state is the app's (playing, paused, buffering,
        idle), or open for an app that does not say."""
        app, status = await self.media()
        if app is None:
            return None
        about = ((status or {}).get("media") or {}).get("metadata") or {}
        found = {"app": app.get("displayName") or app["appId"], "title": about.get("title"),
                 "by": about.get("artist") or about.get("subtitle"),
                 "state": "open" if status is None else str(status.get("playerState") or "idle").lower()}
        return {k: v for k, v in found.items() if v}

    def close(self):
        for task in self.tasks:
            task.cancel()
        self.writer.close()


def _level(volume):
    return round((volume.get("level") or 0) * 100)


def _words(playing):
    title = f" {playing['title']}" if playing.get("title") else ""
    by = f" by {playing['by']}" if playing.get("by") else ""
    return f"{playing['app']} is {playing['state']}{title}{by}"


# ------------------------------------------------------------------ speaking

class Clip:
    """One sound at one address for as long as it is needed."""

    def __init__(self, audio, address):
        self.audio, self.address, self.path, self.fetched = audio, address, f"/{secrets.token_urlsafe(24)}.wav", False

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._answer, self.address, 0)
        self.url = f"http://{self.address}:{self.server.sockets[0].getsockname()[1]}{self.path}"
        return self

    async def __aexit__(self, *exc):
        self.server.close()

    async def _answer(self, reader, writer):
        try:
            method, path, _ = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0].decode("latin-1").split(" ")
            right = path == self.path and method in ("GET", "HEAD")
            self.fetched = self.fetched or right
            writer.write((f"HTTP/1.1 {'200 OK' if right else '404 Not Found'}\r\nContent-Type: audio/wav\r\n"
                          f"Content-Length: {len(self.audio) if right else 0}\r\nConnection: close\r\n\r\n").encode())
            if right and method == "GET":
                writer.write(self.audio)
            await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()


async def begin(conn, args):
    """Open the player. Answers (the player, a note), or (None, why not) when something is playing and the caller did
    not say interrupt."""
    playing, note = await conn.playing(), None
    if playing and playing["state"] not in ("idle", "paused") and not args.get("interrupt"):
        return None, (f"{_words(playing)} on it, so nothing was said. With interrupt: true it is said anyway; that ends "
                      "what is playing, and Rook cannot bring it back")
    if playing:
        await conn.stop_app(conn.apps[0])
        note = None if playing["state"] == "idle" else f"this ended what was on it: {_words(playing)}"
    player = {}
    if args.get("volume") is not None:
        muted = bool(conn.volume.get("muted"))
        player["before"] = {"level": conn.volume.get("level") or 0, **({"muted": True} if muted else {})}
        await conn.set_volume(level=args["volume"] / 100, **({"muted": False} if muted else {}))
        player["ours"] = _level(conn.volume)
    number = next(conn.ids)
    conn.send("receiver-0", RECEIVER, {"type": "LAUNCH", "appId": PLAYER, "requestId": number})

    def opened(_, payload):
        if payload.get("type") == "LAUNCH_ERROR":
            return payload
        return next((a for a in conn.apps if a["appId"] == PLAYER and a.get("transportId")
                     and MEDIA in [n["name"] for n in a.get("namespaces") or []]), None)
    try:
        app = await conn.until(opened)
        if "sessionId" not in app:
            raise Failed("cast_failed", f"it did not open its player ({app.get('reason')})")
    except BaseException:
        await _clear(conn, player)
        raise
    return {**player, "session": app["sessionId"]}, note


async def play(conn, player, audio):
    """Play one clip to its end: the reply to voice.speak."""
    app, now = await conn.media()
    if app is None or app["sessionId"] != player["session"]:
        return {"spoken": False, "stopped_by": f"{app.get('displayName')} was started on it" if app
                else "someone stopped it at the speaker"}
    last, asked, started, number = (now or {}).get("mediaSessionId"), time.monotonic(), None, next(conn.ids)

    def over(source, payload):
        nonlocal started
        kind = payload.get("type")
        if kind == "RECEIVER_STATUS" and app["sessionId"] not in [a["sessionId"] for a in conn.apps] \
                or kind == "CLOSE" and source == app["transportId"]:
            return "GONE"
        if kind in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST") and payload.get("requestId") == number:
            return "ERROR"
        for status in (payload.get("status") or []) if kind == "MEDIA_STATUS" else []:
            if status.get("mediaSessionId") == last:
                continue                                           # the part before this one
            if status.get("playerState") == "PLAYING":
                started = started or time.monotonic()
            if status.get("playerState") == "IDLE" and status.get("idleReason"):
                return status["idleReason"]

    async with Clip(audio, conn.address) as clip:
        conn.send(app["transportId"], MEDIA, {
            "type": "LOAD", "requestId": number, "autoplay": True,
            "media": {"contentId": clip.url, "contentType": "audio/wav", "streamType": "BUFFERED",
                      "metadata": {"metadataType": 0, "title": TITLE}}})
        try:
            ended = await asyncio.wait_for(conn.until(over), FETCH)
        except asyncio.TimeoutError:
            ended = await conn.until(over) if clip.fetched else "ERROR"
    if ended == "ERROR" and not clip.fetched:
        raise ConnectionError(f"the speaker could not fetch the sound from {socket.gethostname()} ({conn.address}): a "
                              "firewall or a network of its own may be in the way")
    if ended == "ERROR":
        raise Failed("cast_failed", "it fetched the sound and could not play it")
    out = {"spoken": ended == "FINISHED", "volume": _level(conn.volume)}
    if started:
        out["started_after"] = round(started - asked, 2)
    if ended == "GONE" and conn.apps:
        out["stopped_by"] = f"{conn.apps[0].get('displayName')} was started on it"
    elif ended != "FINISHED":
        out["stopped_by"] = "someone stopped it at the speaker"
    if conn.volume.get("muted") or not out["volume"]:
        out["warning"] = "the speaker is muted or at volume 0, so nobody heard it; volume sets one for this message"
    return out


async def end(conn, player):
    """Close the player and put the volume back, unless someone changed it meanwhile."""
    if player.get("session") in [a["sessionId"] for a in conn.apps]:
        await conn.stop_app({"sessionId": player["session"]})
    if player.get("before") and _level(conn.volume) == player["ours"]:
        await conn.set_volume(**player["before"])
    return {}


async def speak(conn, args):
    """Say one part. With `player` the message is under way; else open one. A part that was said answers its player,
    for the next part or for `end`; one that was not leaves no player of its own behind."""
    try:
        audio = base64.b64decode(args["audio"], validate=True)
    except ValueError:
        raise Failed("bad_message", "audio is not base64", "Give a WAV as base64, as voice.tts answers it.") from None
    player, note = args.get("player"), None
    if player is None:
        player, note = await begin(conn, args)
        if player is None:
            return {"spoken": False, "via": "server", "carried_by": socket.gethostname(), "note": note}
    said = {}
    try:
        said = await play(conn, player, audio)
    finally:
        if not said.get("spoken") and args.get("player") is None:
            await _clear(conn, player)
    return {**said, "via": "server", "carried_by": socket.gethostname(), **({"note": note} if note else {}),
            **({"player": player} if said["spoken"] else {})}


async def _clear(conn, player):
    """end, whatever went wrong before it: over a new connection when this one broke."""
    try:
        if not conn.lost:
            return await end(conn, player)
        conn = await Connection.open(conn.speaker)
        try:
            await end(conn, player)
        finally:
            conn.close()
    except (Failed, OSError):
        pass                                                       # the speaker is gone; what went wrong is told


async def hush(conn, args):
    """Cut off a line of ours, whichever worker carries it: that one sees the player close."""
    playing = await conn.playing()
    if playing and conn.apps[0]["appId"] == PLAYER and (playing.get("title") == TITLE or playing["state"] == "idle"):
        await conn.stop_app(conn.apps[0])
    return {}


# ------------------------------------------------------------------ the other caps

async def status(conn, args):
    return {"reachable": True, "volume": _level(conn.volume), "muted": bool(conn.volume.get("muted")),
            "playing": await conn.playing()}


async def sound(conn, args):
    if args.get("level") is not None or args.get("step"):
        level = args["level"] if args.get("level") is not None else _level(conn.volume) + args["step"]
        await conn.set_volume(level=min(max(level, 0), 100) / 100)
    if args.get("mute") is not None:
        await conn.set_volume(muted=args["mute"])
    return {"volume": _level(conn.volume), "muted": bool(conn.volume.get("muted"))}


def media(do):
    async def handler(conn, args):
        app, now = await conn.media()
        if app is None or do != "STOP" and not (now or {}).get("mediaSessionId"):
            raise Failed("nothing_playing", f"nothing is on it to {do.lower()}", "cast.status says what it plays.")
        if do == "STOP":
            await conn.stop_app(app)
            return {"ok": True, "stopped": app.get("displayName")}
        answer = await conn.ask(app["transportId"], MEDIA, {"type": do, "mediaSessionId": now["mediaSessionId"]})
        if answer.get("type") != "MEDIA_STATUS":
            raise Failed("cast_failed", f"{app.get('displayName')} refused to {do.lower()} ({answer.get('type')})")
        return {"ok": True, "playing": await conn.playing()}
    return handler


DOES = {"voice.speak": speak, "end": end, "hush": hush, "cast.status": status, "sound.set": sound,
        "media.play": media("PLAY"), "media.pause": media("PAUSE"), "media.stop": media("STOP")}


async def drive(args):
    try:
        conn = await Connection.open(args["speaker"])
        try:
            return await DOES[args["cap"]](conn, args["args"])
        finally:
            conn.close()
    except Failed as e:
        return e.answer


CAPS = {
    "cast.drive": Cap(
        "Carry one call to a Google Cast speaker on this worker's network; not for calling by hand: call the speaker's "
        "own caps on its moniker.",
        {"type": "object", "required": ["speaker", "cap", "args"], "additionalProperties": False, "properties": {
            "speaker": {"type": "object"}, "cap": {"type": "string"}, "args": {"type": "object"}}},
        drive),
}
