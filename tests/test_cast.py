"""The cast plugin (plugins/cast, Bake 27 Dec 2026): Google Cast speakers as devices on a floating route.

On a real hub with two real workers on one band, against stand-in speakers that talk the real protocol (TLS, a
length, a CastMessage, JSON) and fetch the clip over HTTP as a real one does. No real speaker is touched:
appliance.discover is a stand-in too, that answers with the stand-ins alone."""

import asyncio
import base64
import contextlib
import importlib.util
import json
import pathlib
import ssl
import struct
import subprocess
import urllib.request

import pytest

from helpers import eventually
from memory_link import connector
from rook_hub import Hub, bands, devices
from rook_worker import Worker

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "cast"
WHY = "a test of the cast plugin"
HOME = "9e:00:00:00:00:01"
CAPS = ["cast.status", "media.pause", "media.play", "media.stop", "sound.set", "voice.drop", "voice.speak"]
spec = importlib.util.spec_from_file_location("cast_worker", PLUGIN / "worker.py")
WIRE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(WIRE)
SPOTIFY = {"appId": "CC32E753", "displayName": "Spotify", "sessionId": "music", "transportId": "music",
           "namespaces": [{"name": WIRE.MEDIA}]}


class Speaker:
    """A cast speaker: its volume, the app on it and what that plays; `heard` is every clip that sounded, with the
    volume it had. A clip sounds for `lasts` seconds."""

    def __init__(self, id, tls, lasts=0.05):
        self.id, self.tls, self.lasts = id, tls, lasts
        self.level, self.muted, self.app, self.media = 0.42, False, None, None
        self.heard, self.asked, self.urls, self.links, self.count = [], [], [], set(), 0
        self.deaf = 0               # so many clips it does not come for (a firewall)
        self.playing = None

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0, ssl=self.tls)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.off()

    def off(self):
        self.server.close()
        for writer in self.links:
            writer.transport.abort()

    def play(self, app, state="PLAYING", **about):
        self.app, self.count = app, self.count + 1
        self.media = {"mediaSessionId": self.count, "playerState": state, "media": {"metadata": about}}

    def status(self):
        apps = [self.app] if self.app else [{"appId": "E8C28D3C", "displayName": "Backdrop", "isIdleScreen": True,
                                             "sessionId": "idle", "transportId": "idle"}]
        return {"type": "RECEIVER_STATUS", "status": {"applications": apps, "volume": {
            "controlType": "master", "level": self.level, "muted": self.muted}}}

    def tell(self, source, namespace, payload, number=0, only=None):
        for writer in [only] if only else self.links:
            writer.write(WIRE._pack(source, "*", namespace, {**payload, "requestId": number}))

    def tell_media(self, number=0, only=None):
        if self.app:
            self.tell(self.app["transportId"], WIRE.MEDIA, {"type": "MEDIA_STATUS", "status": [self.media] if self.media else []},
                      number, only)

    async def serve(self, reader, writer):
        self.links.add(writer)
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            while True:
                size, = struct.unpack("!I", await reader.readexactly(4))
                _, namespace, asked = WIRE._unpack(await reader.readexactly(size))
                self.asked.append(asked["type"])
                await self.answer(namespace, asked, writer)
        self.links.discard(writer)

    async def answer(self, namespace, asked, writer):
        kind, number = asked["type"], asked.get("requestId")
        if kind == "GET_DEVICE_INFO":
            self.tell("receiver-0", namespace, {"type": "DEVICE_INFO", "deviceId": self.id}, number, writer)
        elif namespace == WIRE.MEDIA and kind == "LOAD":
            self.playing = asyncio.create_task(self.sound(asked, number, writer))
        elif namespace == WIRE.MEDIA:
            if kind != "GET_STATUS":
                self.media["playerState"] = {"PLAY": "PLAYING", "PAUSE": "PAUSED"}[kind]
            self.tell_media(number, writer)
        elif namespace == WIRE.RECEIVER:
            if kind == "SET_VOLUME":
                self.level = asked["volume"].get("level", self.level)
                self.muted = asked["volume"].get("muted", self.muted)
            elif kind == "STOP":
                assert asked["sessionId"] == self.app["sessionId"]
                self.close()
            elif kind == "LAUNCH":
                self.count += 1
                self.app, self.media = {"appId": asked["appId"], "displayName": "Default Media Receiver", "sessionId": f"s{self.count}",
                                        "transportId": f"s{self.count}", "namespaces": [{"name": WIRE.MEDIA}]}, None
            self.tell("receiver-0", namespace, self.status(), number, writer)
            self.tell("receiver-0", namespace, self.status())

    def close(self):
        self.app = self.media = None
        if self.playing:
            self.playing.cancel()

    async def sound(self, asked, number, writer):
        url = asked["media"]["contentId"]
        self.urls.append(url)
        if self.deaf:
            self.deaf -= 1
            return
        clip = await asyncio.to_thread(lambda: urllib.request.urlopen(url).read())
        self.play(self.app, **asked["media"]["metadata"])
        self.tell_media(number, writer)
        await asyncio.sleep(self.lasts)
        self.heard.append((clip.decode(), round(self.level * 100)))
        self.media = {**self.media, "playerState": "IDLE", "idleReason": "FINISHED"}
        self.tell_media()


class HomeWorker(Worker):
    def heartbeat(self):
        return dict(super().heartbeat(), band={"gateway_mac": HOME})


@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    folder = tmp_path_factory.mktemp("tls")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=cast", "-keyout",
                    folder / "key", "-out", folder / "crt"], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "crt", folder / "key")
    return context


class Rig:
    """A hub with the plugin, workers x and y on one band, and the speakers jr and office as devices."""

    def __init__(self, tmp_path, tls):
        self.tmp, self.jr, self.office = tmp_path, Speaker("aa11", tls), Speaker("bb22", tls)

    async def __aenter__(self):
        await self.jr.__aenter__()
        await self.office.__aenter__()
        self.hub = Hub(self.tmp / "hub", vault_key=bytes(32))
        host, port = await self.hub.serve("127.0.0.1", 0)
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        self.net = self.tmp / "network.json"            # what appliance.discover finds
        self.network(self.jr, self.office)
        find = self.tmp / "appliance"
        find.mkdir()
        (find / "plugin.json").write_text('{"name": "appliance", "version": "9.0.0", "worker": {"python": {"module": "worker.py"}}}')
        (find / "worker.py").write_text("import json, pathlib\nfrom rook_worker import Cap\nasync def discover(args):\n"
                                        f"    return json.loads(pathlib.Path({str(self.net)!r}).read_text())\n"
                                        "CAPS = {'appliance.discover': Cap('A stand-in.', {'type': 'object'}, discover)}\n")
        mine = self.tmp / "cast"                        # the plugin, less patient with a firewall
        (mine / "skills").mkdir(parents=True)
        for name in ("plugin.json", "hub.py", "worker.py", "skills/cast.md"):
            text = (PLUGIN / name).read_text()
            (mine / name).write_text(text.replace("\nFETCH = 10 ", "\nFETCH = 0.5 "))
        await self.ok("hub", "plugin.install", path=str(find))
        await self.ok("hub", "plugin.install", path=str(mine))
        band = bands.create(self.hub, "Home", HOME, user=self.alice)
        self.workers, self.tasks = [], []
        for name in "xy":
            worker = HomeWorker(self.tmp / name, f"http://{host}:{port}", connector(self.hub), name=name, macs=[], knock_every=0.02)
            self.workers.append(worker)
            self.tasks.append(asyncio.create_task(worker.run()))
            await eventually(lambda: any(k["key"] == worker.key for k in self.hub.list_pending()))
            self.hub.approve(worker.key, user=self.alice)
            await eventually(lambda: worker.identity and {"cast.drive", "appliance.discover"} <= {
                c["name"] for c in self.hub.get_worker(worker.identity["guid"])["caps"] or []}, timeout=20)
        added = [(await self.ok("hub", "device.add", name=name, driver="cast", route="floating", band=band["moniker"],
                                config=config))["added"]
                 for name, config in (("jr-room-speaker", {"id": "AA-11", "note": "A child's room."}), ("office-display", {"id": "bb22"}))]
        assert [c["name"] for c in added[0]["caps"]] == CAPS
        self.room, self.desk = (a["moniker"] for a in added)
        return self

    async def __aexit__(self, *exc):
        for worker in self.workers:
            worker.stop()
        await asyncio.gather(*self.tasks)
        await self.hub.stop_serving()
        self.hub.close()
        self.jr.off()
        self.office.off()

    def network(self, *speakers):
        self.net.write_text(json.dumps({"items": [{"host": "127.0.0.1", "mdns": [
            {"service": "_googlecast._tcp", "port": s.port, "txt": {"id": s.id}}]} for s in speakers]}))

    async def call(self, target, cap, **args):
        return await self.hub.call(target, cap, args, WHY, user=self.alice)

    async def ok(self, target, cap, **args):
        reply = await self.call(target, cap, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def refused(self, target, cap, code, **args):
        reply = await self.call(target, cap, **args)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply["message"]

    def say(self, target, text, **args):
        return self.ok(target, "voice.speak", text=text, audio=base64.b64encode(text.encode()).decode(), **args)


def run(tmp_path, tls, test):
    async def go():
        async with Rig(tmp_path, tls) as rig:
            await asyncio.wait_for(test(rig), 60)
    asyncio.run(go())


def test_it_says_a_line_and_leaves_the_speaker_as_it_was(tmp_path, tls):
    async def test(rig):
        said = await rig.say(rig.room, "Dinner!", volume=20)
        assert said["spoken"] is True and said["volume"] == 20 and said["carried_by"] and said["started_after"] >= 0
        assert "player" not in said and "note" not in said and "warning" not in said
        assert rig.jr.heard == [("Dinner!", 20)] and rig.jr.level == 0.42 and rig.jr.app is None
        assert rig.office.asked == []                                       # the other one was left alone
        with pytest.raises(OSError):                                        # the clip's address is gone
            await asyncio.to_thread(urllib.request.urlopen, rig.jr.urls[0])

        # without volume it is not touched; a muted speaker is said to be; volume unmutes for the message
        assert (await rig.say(rig.room, "Again"))["volume"] == 42 and rig.jr.asked.count("SET_VOLUME") == 2
        rig.jr.muted = True
        assert "muted" in (await rig.say(rig.room, "Unheard"))["warning"]
        assert "warning" not in await rig.say(rig.room, "Heard", volume=30)
        assert rig.jr.muted is True and rig.jr.level == 0.42 and rig.jr.heard[-1] == ("Heard", 30)

        # somebody turned it while it spoke: that stays
        rig.jr.muted, rig.jr.lasts = False, 0.5
        saying = asyncio.create_task(rig.say(rig.room, "Long", volume=20))
        await eventually(lambda: rig.jr.media)
        await rig.ok(rig.room, "sound.set", level=60)
        await saying
        assert rig.jr.level == 0.6
    run(tmp_path, tls, test)


def test_what_is_playing_is_not_ended_unless_asked(tmp_path, tls):
    async def test(rig):
        rig.office.play(SPOTIFY, title="Blue", artist="Joni")
        assert (await rig.ok(rig.desk, "cast.status"))["playing"] == {"app": "Spotify", "state": "playing", "title": "Blue", "by": "Joni"}
        said = await rig.say(rig.desk, "Hello", volume=50)
        assert said["spoken"] is False and "Spotify is playing Blue by Joni" in said["note"] and "interrupt: true" in said["note"]
        assert rig.office.app is SPOTIFY and rig.office.level == 0.42 and rig.office.heard == []
        assert not {"LAUNCH", "STOP", "SET_VOLUME"} & set(rig.office.asked)

        said = await rig.say(rig.desk, "Hello", interrupt=True)
        assert said["spoken"] is True and "ended what was on it: Spotify is playing Blue" in said["note"]
        rig.office.play(SPOTIFY, "PAUSED")                                  # paused is not playing, but it ends too
        said = await rig.say(rig.desk, "Bye")
        assert said["spoken"] is True and "Spotify is paused" in said["note"]
        rig.office.app = dict(SPOTIFY, displayName="Meet", namespaces=[])    # an app that does not say what it does
        assert "Meet is open" in (await rig.say(rig.desk, "Hush"))["note"]
    run(tmp_path, tls, test)


def test_messages_wait_their_turn_and_can_be_cut(tmp_path, tls):
    async def test(rig):
        rig.jr.lasts = 0.3
        said = await asyncio.gather(rig.say(rig.room, "A1", say="a", volume=20), rig.say(rig.room, "B1", say="b"),
                                    rig.say(rig.room, "A2", say="a", volume=20), rig.say(rig.desk, "Office"))
        assert all(s["spoken"] for s in said)
        assert rig.jr.heard == [("A1", 20), ("A2", 20), ("B1", 42)] and rig.jr.asked.count("LAUNCH") == 2   # one player a message
        assert rig.office.heard == [("Office", 42)]

        # interrupt cuts what Rook is saying, and what of it waits
        first = [asyncio.create_task(rig.say(rig.room, text, say="c", volume=20)) for text in ("C1", "C2")]
        await eventually(lambda: rig.jr.media)
        assert (await rig.say(rig.room, "Now", interrupt=True))["spoken"] is True
        assert [(await f)["stopped_by"] for f in first] == ["another message interrupted it"] * 2
        assert rig.jr.heard[3:] == [("Now", 42)] and rig.jr.level == 0.42

        # voice.drop, for a call that was stopped; and somebody stops it at the speaker, or starts music
        line = asyncio.create_task(rig.say(rig.room, "D", say="d", volume=20))
        await eventually(lambda: rig.jr.media)
        await rig.ok(rig.room, "voice.drop", say="d")
        assert (await line)["spoken"] is False
        lines = [asyncio.create_task(rig.say(rig.room, text, say="e", volume=20)) for text in ("E1", "E2")]
        await eventually(lambda: rig.jr.media)
        assert (await rig.ok(rig.room, "media.stop"))["ok"]
        assert "at the speaker" in (await lines[0])["stopped_by"] and "at the speaker" in (await lines[1])["stopped_by"]
        line = asyncio.create_task(rig.say(rig.room, "F", volume=20))
        await eventually(lambda: rig.jr.media)
        rig.jr.close()
        rig.jr.play(SPOTIFY)
        rig.jr.tell("receiver-0", WIRE.RECEIVER, rig.jr.status())
        assert "Spotify was started" in (await line)["stopped_by"]
        assert rig.jr.app is SPOTIFY and rig.jr.level == 0.42 and len(rig.jr.heard) == 4
    run(tmp_path, tls, test)


def test_another_worker_carries_it_when_one_cannot(tmp_path, tls):
    async def test(rig):
        def carried():
            row = devices.find(rig.hub, rig.room)
            return next((w.name for w in rig.workers if w.identity["guid"] == row["last_worker"]), None)
        await rig.ok(rig.room, "cast.status")
        assert carried() == "x"
        rig.jr.deaf = 1                                                     # the speaker cannot reach x
        said = await rig.say(rig.room, "Hello", volume=20)
        assert said["spoken"] is True and carried() == "y"
        assert rig.jr.heard == [("Hello", 20)] and rig.jr.level == 0.42 and rig.jr.app is None

        rig.jr.deaf = 1                                                     # halfway through a message, y drops out
        saying = [asyncio.create_task(rig.say(rig.room, text, say="m", volume=20)) for text in ("One", "Two")]
        assert all([(await s)["spoken"] for s in saying])
        assert rig.jr.heard[1:] == [("One", 20), ("Two", 20)] and rig.jr.level == 0.42 and rig.jr.app is None

        rig.jr.deaf = 2                                                     # none can: it says so, and leaves nothing behind
        message = await rig.refused(rig.room, "voice.speak", "device_unreachable", text="No", audio="AAAA", volume=20)
        assert "could not fetch the sound" in message and "firewall" in message
        assert rig.jr.level == 0.42 and rig.jr.app is None

        rig.workers[0].stop()                                               # one is gone altogether
        await eventually(lambda: not rig.hub.get_worker(rig.workers[0].identity["guid"])["online"])
        assert (await rig.say(rig.room, "Still here"))["spoken"] is True
    run(tmp_path, tls, test)


def test_a_speaker_is_found_by_its_id_and_an_unreachable_one_is_said_to_be(tmp_path, tls):
    async def test(rig):
        shown = await rig.ok(rig.room, "cast.status")
        assert shown == {"name": "jr-room-speaker", "reachable": True, "volume": 42, "muted": False, "playing": None,
                         "note": "A child's room."}
        # the two have swapped addresses: each is still itself
        await rig.ok(rig.desk, "cast.status")
        rig.jr.id, rig.office.id = rig.office.id, rig.jr.id
        rig.network(rig.jr, rig.office)
        await rig.say(rig.room, "For the child")
        assert rig.office.heard == [("For the child", 42)] and rig.jr.heard == []

        rig.office.off()                                                    # Jr's speaker, as it now is
        shown = await rig.ok(rig.room, "cast.status")
        assert shown["reachable"] is False and shown["error"] and shown["note"] == "A child's room."
        await rig.refused(rig.room, "voice.speak", "device_unreachable", text="Hi", audio="AAAA")
        rig.network(rig.jr)
        assert "not on the network" in await rig.refused(rig.room, "voice.speak", "device_unreachable", text="Hi", audio="AAAA")

        for moniker, reachable in ((rig.desk, True), (rig.room, False)):    # the status poll (D6)
            await devices.poll(rig.hub, devices.find(rig.hub, moniker))
            assert devices.record(rig.hub, devices.find(rig.hub, moniker))["reachable"] is reachable
    run(tmp_path, tls, test)


def test_the_other_caps_and_what_is_refused(tmp_path, tls):
    async def test(rig):
        assert await rig.ok(rig.room, "sound.set", level=30) == {"volume": 30, "muted": False}
        assert await rig.ok(rig.room, "sound.set", step=-5, mute=True) == {"volume": 25, "muted": True}
        await rig.refused(rig.room, "media.pause", "nothing_playing")
        rig.jr.play(SPOTIFY)
        assert (await rig.ok(rig.room, "media.pause"))["playing"]["state"] == "paused"
        assert (await rig.ok(rig.room, "media.play"))["playing"]["state"] == "playing"
        assert await rig.ok(rig.room, "media.stop") == {"ok": True, "stopped": "Spotify"}
        await rig.refused(rig.room, "media.stop", "nothing_playing")
        assert "voice.tts" in (await rig.call(rig.room, "voice.speak", text="Hi"))["next"]
        for args in ({"level": 101}, {"level": "3"}, {"loud": True}, {}):
            await rig.refused(rig.room, "sound.set", "bad_message", **args)
        await rig.refused(rig.room, "voice.speak", "bad_message", text="Hi", audio="not base64!")
        big = "x" * 2_000_000                                               # a clip well over a megabyte
        await rig.ok(rig.room, "sound.set", mute=False)
        assert (await rig.say(rig.room, big))["spoken"] is True and rig.jr.heard[-1][0] == big
    run(tmp_path, tls, test)


def test_the_hubs_voice_speak_speaks_there(tmp_path, tls):
    """voice.speak on worker hub (voice-android), as an agent calls it, with a stand-in for the speech plugin's voice.tts."""
    async def test(rig):
        speech = rig.tmp / "speech"
        speech.mkdir()
        (speech / "plugin.json").write_text('{"name": "speech", "version": "1", "hub": {"module": "hub.py"}}')
        (speech / "hub.py").write_text(
            "import base64\nfrom rook_hub.library import Error\ndef tts(call, args):\n"
            "    if args['text'] == 'No voice.':\n        raise Error('voice_down', 'The voice server is off.', 'Start it.')\n"
            "    return {'data': base64.b64encode(args['text'].encode()).decode()}\n"
            "def setup(plugin):\n    plugin.cap('voice.tts', 'A stand-in.', {'type': 'object'})(tts)\n")
        await rig.ok("hub", "plugin.install", path=str(speech))
        long = " ".join(f"This is sentence number {n} of a rather long message." for n in range(14))
        said = await rig.ok("hub", "voice.speak", text=long, worker=rig.room, volume=20)
        assert said["spoken"] is True and said["volume"] == 20 and said["carried_by"]
        assert " ".join(text for text, _ in rig.jr.heard) == long and len(rig.jr.heard) == 3
        assert {volume for _, volume in rig.jr.heard} == {20} and rig.jr.level == 0.42 and rig.jr.asked.count("LAUNCH") == 1

        rig.office.play(SPOTIFY, title="Blue")
        said = await rig.ok("hub", "voice.speak", text=long, worker=rig.desk)
        assert said["spoken"] is False and "Spotify is playing Blue" in said["note"] and "stopped_by" not in said
        assert (await rig.ok("hub", "voice.speak", text="Now.", worker=rig.desk, interrupt=True))["spoken"] is True
        await rig.refused("hub", "voice.speak", "no_audio", text="No voice.", worker=rig.room)
        await rig.refused("hub", "voice.speak", "which_phone", text="To nobody.")        # never a speaker unasked
    run(tmp_path, tls, test)
