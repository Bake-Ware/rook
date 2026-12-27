"""voice-android: voice.speak and voice.ask at the hub, over a real hub and a real worker whose worker part is
plugins' own, on a stand-in for Chaquopy and the app's Speaker and Replies (Kotlin, tested on the JVM and proved on
an emulator: the pull request). voice.tts and voice.stt are a stand-in for the speech plugin's."""

import asyncio
import base64
import json
import sys
import types

import pytest

from rook_hub.library import Error
from rook_hub.plugins import DEFAULTS
from test_default_plugins import Rig, until

PHONE = ["voice-android.ask", "voice-android.heard", "voice.drop", "voice.replies", "voice.speak", "voice.stop", "voice.voices"]


class App:
    """The app's side: Bridge, Speaker and Replies as the worker part calls them. A line is said at once unless `hold`."""

    def __init__(self, tv=False):
        self.said, self.lines, self.dropped, self.hold = [], {}, [], False
        self.heard_text, self.fail, self.refuse = None, None, None
        packages = types.SimpleNamespace(hasSystemFeature=lambda name: tv and name == "android.software.leanback")
        self.Bridge = types.SimpleNamespace(context=lambda: types.SimpleNamespace(getPackageManager=lambda: packages),
                                            ask=lambda permission, cap: self.refuse)
        self.Speaker = types.SimpleNamespace(say=self.say, status=self.status, drop=self.drop, stop=self.stop,
                                             voices=lambda: json.dumps({"engine": "e", "voices": [{"name": "a", "locale": "en-GB"},
                                                                                                  {"name": "b", "locale": "de-DE"}]}))
        self.Replies = types.SimpleNamespace(take=lambda id: b"\1\2" * 50, heard=self.heard, since=lambda ms: json.dumps({"replies": []}))

    def java(self):
        java = types.ModuleType("java")
        java.jclass = lambda name: getattr(self, name.rsplit(".", 1)[1])
        return java

    def say(self, say, text, wav, voice, rate, pitch, interrupt, listen_ms):
        id = f"say-{len(self.said)}"
        self.said.append({"say": say, "text": text, "wav": wav, "interrupt": interrupt, "listen_ms": listen_ms})
        self.lines[id] = {"id": id, "state": "speaking" if self.hold else "error" if self.fail else "done",
                          "via": "server" if wav else "device", **({"error": self.fail} if self.fail else {}),
                          **({"reply_state": "waiting" if self.hold else "recorded"} if listen_ms else {})}
        return json.dumps({"id": id, "volume": "8/15", "volume_stream": "media"})

    def status(self, id):
        return json.dumps(self.lines[id])

    def drop(self, say):
        self.dropped.append(say)
        for line, said in zip(self.lines.values(), self.said):
            if said["say"] == say and line["state"] == "speaking":
                line.update(state="stopped", error="its call was stopped")

    def stop(self):
        on = [line for line in self.lines.values() if line["state"] == "speaking"]
        for line in on:
            line.update(state="stopped", error="stopped by voice.stop", **({"reply_state": "skipped"} if "reply_state" in line else {}))
        return json.dumps({"stopped": len(on)})

    def heard(self, id, text):
        self.heard_text = text
        return json.dumps({"reply_state": "received", "reply": {"id": id, "text": text, "via": "voice"}} if text else {"reply_state": "none"})


def part(app):
    saved = sys.modules.pop("java", None)
    if app is not None:
        sys.modules["java"] = app.java()
    try:
        namespace = {}
        exec(compile((DEFAULTS / "voice-android" / "worker.py").read_text(), "voice-android", "exec"), namespace)
        return namespace
    finally:
        sys.modules.pop("java", None)
        if saved is not None:
            sys.modules["java"] = saved


def phone(tmp_path, app, test, tts=None, stt="Yes please."):
    """Run `test(speak, rig)` with a phone linked and the voice server's caps standing in; speak(cap, **args) calls the hub."""
    asked = []

    def make_tts(call, args):
        asked.append(args)
        if tts is not None:
            raise tts
        return {"data": base64.b64encode(b"RIFF" + args["text"].encode()).decode(), "mime": "audio/wav"}

    async def go():
        sys.modules["java"] = app.java()
        try:
            async with Rig(tmp_path) as rig:
                folder = tmp_path / "speech"
                folder.mkdir()
                (folder / "plugin.json").write_text('{"name": "speech", "version": "1", "hub": {"module": "hub.py"}}')
                (folder / "hub.py").write_text("import test_android_voice as t\ndef setup(plugin):\n    for name, f in t.STAND_IN.items():\n"
                                               "        plugin.cap(name, name, {'type': 'object'})(f)\n")
                STAND_IN.update({"voice.tts": make_tts, "voice.stt": lambda call, args: {"text": stt, "had": len(args["audio"]["data"])}})
                got = await rig.hub.call("hub", "plugin.install", {"path": str(folder)}, "a stand-in", user=rig.alice)
                assert got["type"] == "result", got
                await until(lambda: set(PHONE) <= set(rig.announced()))

                async def speak(cap, **args):
                    return await rig.hub.call("hub", cap, args, "a test of speaking", user=rig.alice)
                await test(speak, rig)
        finally:
            sys.modules.pop("java", None)
    asyncio.run(go())
    return asked


STAND_IN = {}


def test_off_the_app_it_announces_nothing_and_on_a_tv_nothing_that_listens():
    assert part(None)["CAPS"] == {}
    assert sorted(part(App())["CAPS"]) == PHONE
    assert sorted(part(App(tv=True))["CAPS"]) == ["voice.drop", "voice.speak", "voice.stop", "voice.voices"]
    for cap in part(App())["CAPS"].values():
        assert "\n" not in cap.description and cap.schema["additionalProperties"] is False


def test_speak_has_the_voice_server_make_it_and_the_phone_say_it(tmp_path):
    app = App()

    async def test(speak, rig):
        reply = await speak("voice.speak", text="Rook can talk now.", voice="sojourn", interrupt=True)
        assert reply["result"] == {"spoken": True, "via": "server", "volume": "8/15", "volume_stream": "media"}
    asked = phone(tmp_path, app, test)
    assert asked == [{"text": "Rook can talk now.", "voice": "sojourn"}]
    assert [(s["text"], s["wav"], s["interrupt"], s["listen_ms"]) for s in app.said] == [
        ("Rook can talk now.", b"RIFFRook can talk now.", True, 0)]


def test_long_text_goes_in_parts_of_one_message_and_only_the_first_interrupts(tmp_path):
    app, text = App(), " ".join(f"This is sentence number {n}, and it is not short." for n in range(20))

    async def test(speak, rig):
        assert (await speak("voice.speak", text=text, interrupt=True))["result"]["spoken"] is True
    phone(tmp_path, app, test)
    assert " ".join(s["text"] for s in app.said) == text and len(app.said) > 3
    assert all(len(s["text"]) <= 280 and s["text"].endswith(".") for s in app.said)
    assert len({s["say"] for s in app.said}) == 1
    assert [s["interrupt"] for s in app.said] == [True] + [False] * (len(app.said) - 1)


def test_a_volume_goes_on_with_every_part_and_a_phone_refuses_it(tmp_path):
    app, sent = App(), []

    async def test(speak, rig):
        real = rig.hub.call

        async def call(worker, cap, args, *rest, **more):
            if cap == "voice.speak" and worker != "hub":
                sent.append(args.get("volume"))
            return await real(worker, cap, args, *rest, **more)
        rig.hub.call = call
        reply = await speak("voice.speak", text="This is not a short sentence at all. " * 10, volume=0)
        assert reply["type"] == "error" and "takes no argument volume" in reply["message"]
        await speak("voice.speak", text="Hello.")
    phone(tmp_path, app, test)
    assert set(sent[:-1]) == {0} and sent[-1] is None and [s["text"] for s in app.said] == ["Hello."]


def test_without_the_voice_server_the_phone_says_it_itself_and_the_reply_says_why(tmp_path):
    app = App()

    async def test(speak, rig):
        said = (await speak("voice.speak", text="Hello.", voice="sojourn"))["result"]
        assert said["spoken"] is True and said["via"] == "device" and "Cannot reach the voice server" in said["note"]
    phone(tmp_path, app, test, tts=Error("engine_unreachable", "Cannot reach the voice server.", "Check it."))
    assert app.said[0]["wav"] is None


def test_what_was_not_said_is_said_to_be_so(tmp_path):
    app = App()

    async def test(speak, rig):
        app.fail = "the phone could not play it (1, -19)"
        reply = await speak("voice.speak", text="Hello.")
        assert reply["type"] == "error" and "the phone could not play it" in reply["message"]
        app.fail, app.hold = None, True
        waiting = asyncio.create_task(speak("voice.speak", text="Hello again."))
        await until(lambda: len(app.said) == 2)
        assert (await rig.ok("voice.stop")) == {"stopped": 1}
        assert (await waiting)["result"] | {"spoken": False, "stopped_by": "stopped by voice.stop"} == (await waiting)["result"]
        assert (await speak("voice.speak", text=" "))["type"] == "error"
    phone(tmp_path, app, test)


def test_a_stopped_call_stops_the_phone(tmp_path):
    app = App()

    async def test(speak, rig):
        app.hold = True
        call = asyncio.create_task(speak("voice.speak", text="Something long."))
        await until(lambda: app.said)
        call.cancel()
        await until(lambda: app.dropped == [app.said[0]["say"]])
    phone(tmp_path, app, test)


def test_wait_false_answers_at_once_and_it_is_said(tmp_path):
    app = App()

    async def test(speak, rig):
        assert (await speak("voice.speak", text="Hello.", wait=False))["result"] == {"spoken": False, "state": "queued"}
        await until(lambda: app.said)
    phone(tmp_path, app, test)


def test_ask_listens_after_the_last_part_and_the_answer_comes_back_written_down(tmp_path):
    app, text = App(), "Shall I? " * 60

    async def test(speak, rig):
        got = (await speak("voice.ask", text=text, reply_timeout=5))["result"]
        assert got["spoken"] is True and got["reply_state"] == "received" and got["reply"]["text"] == "Yes please."
    phone(tmp_path, app, test)
    assert [s["listen_ms"] for s in app.said] == [0] * (len(app.said) - 1) + [5000] and len(app.said) > 1
    assert app.heard_text == "Yes please."


def test_ask_without_the_microphone_says_so_before_it_speaks(tmp_path):
    app = App()

    async def test(speak, rig):
        app.refuse = "voice.ask needs the permission android.permission.RECORD_AUDIO, and it was refused."
        reply = await speak("voice.ask", text="Shall I?")
        assert reply["type"] == "error" and "RECORD_AUDIO" in reply["message"]
    phone(tmp_path, app, test)
    assert app.said == []


def test_the_phones_voices_by_locale():
    caps = part(App())["CAPS"]
    assert [v["name"] for v in asyncio.run(caps["voice.voices"].handler({"locale": "en_gb"}))["voices"]] == ["a"]
    with pytest.raises(ValueError, match="rate must be a number above 0"):
        asyncio.run(caps["voice.speak"].handler({"text": "x", "rate": 0}))
