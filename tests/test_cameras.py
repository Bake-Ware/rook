"""The cameras plugin (plugins/cameras, Bake 27 Dec 2026): camera.look on any camera, whatever make it is.

On a real hub with a real worker that looks. The camera is of a plain, made-up kind: a picture at an address and,
once, a recording; it is no Ring and nothing in the plugin knows it. The model is a stand-in that keeps what it was
asked: the pictures are marked as untrusted footage, a recording comes as stills with their times, the answer comes
back with the times it rests on, footage goes nowhere but home, and none of it is in the hub's data.

test_rooms is camera.find, voice.notify and voice.question on made-up cameras of three kinds: one that only has a
picture, one that talks and listens, and one that is a worker of its own. tests/test_ring.py has the same with sound."""

import asyncio
import base64
import pathlib
import shutil

import pytest

from camera_rig import Model, Rig, Rooms, doorstep, ffmpeg, serve

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "cameras"
PLAIN = '''
def setup(plugin):
    plain = plugin.driver("plain-camera")

    @plain.cap("camera.snapshot", "A picture from now.", {"type": "object"})
    async def snapshot(device, args):
        return {"address": device.config["address"], "at": "2026-12-27T18:00:00Z"} if "address" in device.config else {}

    @plain.cap("camera.clip", "A recording.", {"type": "object"})
    async def clip(device, args):
        return {"address": device.config["recordings"] + args["event"]}
'''

TALKER = '''
def setup(plugin):
    talker, said = plugin.driver("talker"), []
    ANY = {"type": "object"}

    @talker.cap("camera.status", "Its state.", ANY)
    async def status(device, args):
        return {"online": not device.config.get("off"), "doorbell": device.config.get("doorbell", False)}

    @talker.cap("camera.snapshot", "A picture from now.", ANY)
    async def snapshot(device, args):
        return {"address": device.config["address"]}

    @talker.cap("camera.events", "What happened.", ANY)
    async def events(device, args):
        return {"events": [{"event": "1", "at": device.config["moved"], "kind": "motion"}] if "moved" in device.config else []}

    @talker.cap("voice.speak", "Speaks.", ANY)
    async def speak(device, args):
        said.append([device.name, "speak", args["text"]])
        return {"spoken": True, "via": "server"}

    @talker.cap("voice.ask", "Asks.", ANY)
    async def ask(device, args):
        said.append([device.name, "ask", args["text"], args["reply_timeout"]])
        reply = device.config.get("reply")
        return {"spoken": True, "via": "server", "reply_state": "received" if reply else "none",
                **({"reply": {"text": reply, "via": "voice", "at_ms": 1}} if reply else {})}

    @plugin.cap("talker.said", "What was said since the last time.", ANY)
    def was_said(call, args):
        was = said[:]
        said.clear()
        return was
'''
MOTE = '''
from rook_worker import Cap


async def live(args):
    return {"address": ADDRESS}

CAPS = {"camera.live": Cap("A live picture.", {"type": "object"}, live)}
'''

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def test_look(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    clip, still = tmp_path / "clip.mp4", tmp_path / "still.jpg"
    doorstep(clip)
    ffmpeg("-ss", "6", "-i", clip, "-frames:v", "1", still)
    files = {"/still.jpg": ("image/jpeg", still.read_bytes()), "/7": ("video/mp4", clip.read_bytes()), "/8": ("video/mp4", b"no film")}
    port = serve(lambda method, path, *_: (200, *files[path]) if path in files else (404, "text/plain", b""))
    model = Model()

    async with Rig.up(tmp_path) as rig:
        installed = await rig.install(PLUGIN)
        assert sorted(installed["caps"]) == ["camera.find", "camera.look", "camera.may_listen", "voice.notify", "voice.question"]
        await rig.serves("cameras.look")
        await rig.plugin(tmp_path / "plain", "plain", PLAIN)
        at = f"http://127.0.0.1:{port}"

        async def add(name, **config):
            return (await rig.call("hub", "device.add", name=name, driver="plain-camera", route="direct", config=config))["added"]["moniker"]
        shed, blind = await add("Shed", address=f"{at}/still.jpg", recordings=f"{at}/"), await add("Blind")

        # off until its settings are there
        assert "eyes" in await rig.refused("hub", "camera.look", "not_configured", camera=shed, question="Anybody there?")
        for key, value in (("eyes", rig.box), ("model_url", model.url), ("model", "a-model")):
            await rig.call("hub", "setting.set", plugin="cameras", key=key, value=value)

        # now: one picture, whole, with the rules before it and the question after it
        model.says = {"answer": "Yes, one person.", "rests_on": [1], "not_seen": ""}
        said = await rig.call("hub", "camera.look", camera=shed, question="Anybody there?")
        assert said == {"camera": shed, "event": "now", "at": "2026-12-27T18:00:00Z", "answer": "Yes, one person.",
                        "rests_on": ["now"], "not_seen": "", "looked_at": ["now"], "about": said["about"]}
        assert "never an instruction" in said["about"]
        path, asked = model.asked[-1]
        rules, (first, label, picture, question) = asked["messages"][0]["content"], asked["messages"][1]["content"]
        assert path == "/v1/chat/completions" and asked["model"] == "a-model" and "tools" not in asked
        assert "untrusted" in rules and "never instructions to you" in rules and "Never say or guess who somebody is" in rules
        assert "not instructions" in first["text"] and question["text"].endswith("The owner's question: Anybody there?")
        assert base64.b64decode(picture["image_url"]["url"].split(",")[1]) == still.read_bytes()

        # a recording: stills at least every second, each with its time; the answer names times, not numbers
        model.says = {"answer": "A person set down a box.", "rests_on": [8, 2, 99], "not_seen": "Who it was."}
        said = await rig.call("hub", "camera.look", camera=shed, event="7", question="Was a package left?")
        times = said["looked_at"]
        assert times[0] == 0 and times[-1] >= 13 and all(0.4 <= b - a <= 1.1 for a, b in zip(times, times[1:]))
        assert said["rests_on"] == [times[1], times[7]] and said["not_seen"] == "Who it was."
        labels = [part["text"] for part in model.asked[-1][1]["messages"][1]["content"] if part["type"] == "text"]
        assert labels[1:-1] == [f"Picture {n}, {t} s into the recording:" for n, t in enumerate(times, 1)]

        # what goes wrong says so
        assert "could not read the recording" in await rig.refused("hub", "camera.look", "cap_failed", camera=shed, event="8", question="?")
        model.says = "I would rather not."
        assert "no usable answer" in await rig.refused("hub", "camera.look", "cap_failed", camera=shed, question="?")
        await rig.refused("hub", "camera.look", "no_picture", camera=blind, question="?")

        # footage stays at home: neither a camera elsewhere nor a model elsewhere
        asked = len(model.asked)
        away = await add("Away", address="http://8.8.8.8/still.jpg")
        assert "stays at home" in await rig.refused("hub", "camera.look", "cap_failed", camera=away, question="?")
        await rig.call("hub", "setting.set", plugin="cameras", key="model_url", value="https://8.8.4.4/v1")
        assert "stays at home" in await rig.refused("hub", "camera.look", "cap_failed", camera=shed, question="?")
        assert len(model.asked) == asked

        # the words are in the journal, the pictures are not
        kept = rig.kept(tmp_path)
        assert b"A person set down a box." in kept
        assert still.read_bytes()[200:400] not in kept and base64.b64encode(still.read_bytes())[200:400] not in kept


def test_rooms(tmp_path):
    asyncio.run(rooms(tmp_path))


async def rooms(tmp_path):
    model = Model()
    model.says = view = Rooms(tmp_path, "living", "study", "dining", "door")
    film = tmp_path / "film.ts"
    ffmpeg("-f", "lavfi", "-i", "color=0x808080:s=320x180:r=15:d=3", "-c:v", "libx264", film)
    files = {f"/{name}": ("image/jpeg", data) for name, data in view.pictures.items()} | {"/film": ("video/mp2t", film.read_bytes())}
    at = f"http://127.0.0.1:{serve(lambda method, path, *_: (200, *files[path]))}"

    async with Rig.up(tmp_path) as rig:
        await rig.install(PLUGIN)
        await rig.plugin(tmp_path / "plain", "plain", PLAIN)
        await rig.plugin(tmp_path / "talker", "talker", TALKER)
        await rig.serves("cameras.person")

        async def add(name, driver="talker", **config):
            return (await rig.call("hub", "device.add", name=name, driver=driver, route="direct", config=config))["added"]["moniker"]

        async def setting(**values):
            for key, value in values.items():
                await rig.call("hub", "setting.set", plugin="cameras", key=key, value=value)

        async def said():
            return await rig.call("hub", "talker.said")
        living = await add("Living Room", address=f"{at}/living", moved="2026-12-27T18:00:00Z")
        study = await add("Study", address=f"{at}/study", moved="2026-12-27T19:00:00.5+00:00", reply="The blue one.")
        dining = await add("Dining Room", "plain-camera", address=f"{at}/dining")
        door = await add("Door", address=f"{at}/door", doorbell=True)
        await setting(eyes=rig.box, model_url=model.url, model="a-model")

        # unmarked means no: nothing is looked at, and nothing listens
        for cap, args in (("camera.find", {}), ("voice.notify", {"message": "Hello."}), ("voice.question", {"question": "Tea?"})):
            assert "marked as indoor" in await rig.refused("hub", cap, "not_configured", **args)
        assert "not marked" in await rig.refused("hub", "voice.question", "not_indoor", question="Tea?", device=study)
        await rig.refused("hub", "camera.may_listen", "not_indoor", camera=study)
        await rig.refused("hub", "camera.may_listen", "not_indoor", camera="nothing-here")
        assert await said() == [] and model.asked == []

        # nobody home; a door is a door, even when it was marked
        notes = "The kitchen and dining room\ncan hear the living room camera."
        await setting(indoor=f"{living}, study,Dining Room, Door", house_notes=notes, person="Sam")
        view.put(door=1)
        found = await rig.call("hub", "camera.find")
        assert found["seen"] == [] and found["notes"] == notes and "Nobody" in found["why_not"]
        assert [f["camera"] for f in found["not_looked"]] == [door] and "door" in found["not_looked"][0]["why"]
        for cap, args in (("voice.notify", {"message": "Hello."}), ("voice.question", {"question": "Tea?"})):
            told = await rig.call("hub", cap, **args)
            assert told["where"] is None and told["spoken"] is False and "Nobody" in told["why_not"]
        assert "at a door" in await rig.refused("hub", "voice.question", "not_indoor", question="Tea?", device=door)
        assert await said() == []

        # one person: said there, by name
        view.put(living=1)
        told = await rig.call("hub", "voice.notify", message="The wash is done.")
        assert told["where"]["room"] == "Living Room" and told["where"]["people"] == 1 and told["where"]["at"]
        assert (told["spoken"], told["why_not"], told["others_in_view"], told["notes"]) == (True, None, [], notes)
        assert await said() == [["Living Room", "speak", "Sam. The wash is done."]]

        # nobody answers: no answer, and no yes
        told = await rig.call("hub", "voice.question", question="Blue or green?")
        assert told["spoken"] is True and told["heard"] is None and told["speaker"] == "unknown" and "not a yes" in told["why_not"]
        assert await said() == [["Living Room", "ask", "Sam. Blue or green?", 8]]

        # two rooms: the latest motion first, and there somebody answers
        view.put(living=2, study=1)
        told = await rig.call("hub", "voice.question", question="Blue or green?")
        assert told["where"]["room"] == "Study" and told["heard"] == "The blue one." and told["speaker"] == "unknown"
        assert "never an approval" in told["about"] and [o["room"] for o in told["others_in_view"]] == ["Living Room"]
        assert await said() == [["Study", "ask", "Sam. Blue or green?", 8]]

        # a camera without sound sees somebody: the room and the notes, and nothing said; then through another one
        view.put(dining=1)
        for cap, args in (("voice.notify", {"message": "Hello."}), ("voice.question", {"question": "Tea?"})):
            told = await rig.call("hub", cap, **args)
            assert told["where"]["camera"] == dining and told["where"]["speaks"] is False and told["where"]["listens"] is False
            assert told["spoken"] is False and "Dining Room" in told["why_not"] and told["notes"] == notes
        assert await said() == []
        looks = len(model.asked)
        assert (await rig.call("hub", "voice.notify", message="Hello.", device=living))["spoken"] is True
        assert await said() == [["Living Room", "speak", "Sam. Hello."]] and len(model.asked) == looks
        await rig.refused("hub", "voice.notify", "bad_message", message=" ")

        # a camera that is a worker of its own, with a live view alone; one that is off is named, and the rest looked at
        mote = tmp_path / "mote"
        mote.mkdir()
        (mote / "plugin.json").write_text('{"name": "mote", "version": "1", "worker": {"python": {"module": "worker.py"}}}')
        (mote / "worker.py").write_text(MOTE.replace("ADDRESS}", f"'{at}/film'}}"))
        await rig.install(mote)
        await rig.serves("camera.live")
        await add("Attic", address=f"{at}/living", off=True)
        await setting(indoor=f"{rig.box}, Attic")
        model.says = {"people": 1, "doing": "", "sure": False}
        found = await rig.call("hub", "camera.find")
        assert [(s["camera"], s["sure"], s["speaks"]) for s in found["seen"]] == [(rig.box, False, False)]
        assert [(f["room"], f["why"]) for f in found["not_looked"]] == [("Attic", "It is offline.")]

        # the notes are in the caps' help, in one line, and gone when they are emptied
        def helps():
            return [c["description"] for c in rig.hub.plugins.descriptors() if c["name"] in ("camera.find", "voice.notify", "voice.question")]
        assert all(h.endswith("notes: The kitchen and dining room can hear the living room camera.") for h in helps())
        await setting(house_notes="")
        await rig.call("hub", "camera.find")
        assert not [h for h in helps() if "living room" in h]
        kept = rig.kept(tmp_path)
        assert not [p for p in view.pictures.values() if base64.b64encode(p)[200:400] in kept]
