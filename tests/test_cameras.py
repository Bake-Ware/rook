"""The cameras plugin (plugins/cameras, Bake 27 Dec 2026): camera.look on any camera, whatever make it is.

On a real hub with a real worker that looks. The camera is of a plain, made-up kind: a picture at an address and,
once, a recording; it is no Ring and nothing in the plugin knows it. The model is a stand-in that keeps what it was
asked: the pictures are marked as untrusted footage, a recording comes as stills with their times, the answer comes
back with the times it rests on, footage goes nowhere but home, and none of it is in the hub's data."""

import asyncio
import base64
import pathlib
import shutil

import pytest

from camera_rig import Model, Rig, doorstep, ffmpeg, serve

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
        assert installed["caps"] == ["camera.look"]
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
