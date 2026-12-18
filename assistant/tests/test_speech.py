"""Speech, the built-in voice plugin (ship brief V1): off until its engine is set, then speech to text,
text to speech and the voices through the voice server, called as any client calls it. A real served
hub, through the MCP door with an agent token, and a stand-in voice server with the real one's three
endpoints and its limits (30 s of audio and 700 characters at once, 503 "busy" while it works for
someone else). The real voice server is in the pull request's proof. The chat dock's mic, in a real
browser with a fake microphone, is at the end: tapped to start and tapped again to send (ship brief
V2), with real mouse and key presses."""

import array
import asyncio
import base64
import io
import json
import math
import pathlib
import wave

import aiohttp
import pytest
import yarl
from aiohttp import web

from test_house_agent import WHY, Rig

RATE = 16000


class VoiceServer:
    """The voice server's HTTP side (origin/castling services/voice: transcribe_api.py, pianobar_tts.py,
    server.py /health and /voices), with its limits, and what it was sent."""

    def __init__(self):
        self.transcribed, self.spoken, self.busy = [], [], 0
        self.ms_per_char = 1                          # how long the audio it makes is

    async def start(self):
        app = web.Application()
        async def health(request):
            return web.json_response({"ok": True, "version": "2.0.0", "protocol": 2})

        async def voices(request):
            return web.json_response({"voices": ["af_heart", "sojourn"], "default": "sojourn",
                                      "catalog": [{"id": "af_heart", "engine": "kokoro", "label": "Heart (US female)"}]})
        app.router.add_get("/health", health)
        app.router.add_get("/voices", voices)
        app.router.add_post("/api/transcribe", self.transcribe)
        app.router.add_post("/api/voice", self.voice)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        return self

    async def transcribe(self, request):
        assert request.content_type == "audio/l16"
        pcm = await request.read()
        if len(pcm) > 30 * RATE * 2:
            raise web.HTTPRequestEntityTooLarge(max_size=30 * RATE * 2, actual_size=len(pcm))
        self.transcribed.append(len(pcm))
        loud = max(array.array("h", pcm[: len(pcm) // 2 * 2]) or [0])
        return web.json_response({"text": f"piece {len(self.transcribed)}" if loud > 1000 else "",
                                  "seconds": round(len(pcm) / (2 * RATE), 2)})

    async def voice(self, request):
        body = await request.json()
        assert set(body) <= {"text", "voice"} and 0 < len(body["text"]) <= 700, body
        if self.busy:
            self.busy -= 1
            return web.json_response({"detail": "Voice engine is busy."}, status=503)
        self.spoken.append(body)
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(bytes(2 * 24 * self.ms_per_char * len(body["text"])))       # a millisecond a character, or more
        return web.Response(body=out.getvalue(), content_type="audio/wav")

    async def stop(self):
        await self.runner.cleanup()


def tone(seconds, rate=RATE, channels=1):
    """A loud 440 Hz tone, 16-bit PCM."""
    n = int(seconds * rate)
    one = array.array("h", (int(12000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(n)))
    if channels == 1:
        return one.tobytes()
    return array.array("h", (s for s in one for _ in range(channels))).tobytes()


def as_wav(pcm, rate, channels):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def run(tmp_path, body):
    async def main():
        server = await VoiceServer().start()
        try:
            async with Rig(tmp_path) as rig:
                await body(rig, server)
        finally:
            await server.stop()
    asyncio.run(main())


async def refused(rig, cap, **args):
    failed, reply = await rig.tool("call", worker="hub", cap=cap, args=args, why=WHY)
    assert failed, reply
    return reply


def test_speech_is_off_until_its_engine_is_set(tmp_path):
    async def body(rig, server):
        # Installed by default, with its settings at the door.
        settings = {s["key"]: s for s in (await rig.ok("hub", "setting.list", plugin="speech"))["settings"]}
        assert settings["engine"]["where"] == "hub" and settings["engine"]["value"] is None
        assert settings["voice"]["where"] == "person"
        # Off: it says so in 0.5's words, and every cap says how to turn it on.
        assert await rig.ok("hub", "speech.status") == {"engine": "", "ready": False, "voice": "",
                                                        "reason": "setting not set: engine"}
        for cap, args in (("voice.stt", {"audio": {"data": base64.b64encode(tone(1)).decode(), "mime": "audio/L16"}}),
                          ("voice.tts", {"text": "Hello."}), ("speech.voices", {})):
            reply = await refused(rig, cap, **args)
            assert "setting not set: engine" in reply and "setting.set {plugin: speech, key: engine" in reply, reply
        assert server.transcribed == [] and server.spoken == []

        # The house agent's way on: setting.set through the door. Off again with null.
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url + "/")
        status = await rig.ok("hub", "speech.status")
        assert status == {"engine": server.url, "ready": True, "voice": "", "server": {"ok": True, "version": "2.0.0"}}
        assert (await rig.ok("hub", "speech.voices"))["default"] == "sojourn"
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=None)
        assert (await rig.ok("hub", "speech.status"))["ready"] is False

        # An address that answers nothing says so.
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value="http://127.0.0.1:9")
        assert (await rig.ok("hub", "speech.status"))["server"]["ok"] is False
        assert "Cannot reach the voice server" in await refused(rig, "voice.tts", text="Hello.")
    run(tmp_path, body)


def test_speech_to_text_in_the_voice_servers_pieces(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url)
        # 70 s held: three pieces of at most 30 s, one after another, their texts joined.
        pcm = tone(70)
        got = await rig.ok("hub", "voice.stt", audio={"data": base64.b64encode(pcm).decode(), "mime": "audio/L16"})
        assert got == {"text": "piece 1 piece 2 piece 3", "seconds": 70.0}
        assert server.transcribed == [30 * RATE * 2, 30 * RATE * 2, 10 * RATE * 2]
        # A WAV at another rate and in stereo is made 16 kHz mono first.
        data = as_wav(tone(2, rate=48000, channels=2), 48000, 2)
        got = await rig.ok("hub", "voice.stt", audio={"data": base64.b64encode(data).decode(), "mime": "audio/wav"})
        assert got["seconds"] == 2.0 and server.transcribed[-1] == 2 * RATE * 2
        # Quiet: an empty text with the reason, as 0.5's engine answered.
        got = await rig.ok("hub", "voice.stt", audio={"data": base64.b64encode(bytes(RATE * 2)).decode()})
        assert got == {"text": "", "seconds": 1.0, "reason": "no_speech"}
        assert "not base64" in await refused(rig, "voice.stt", audio={"data": "%%%"})
    run(tmp_path, body)


def test_text_to_speech_in_sentence_chunks_and_your_voice(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url)
        text = " ".join(f"This is sentence number {n} of a long answer." for n in range(40))    # about 1,800 characters
        server.busy = 2                                   # busy for someone else twice: asked again
        got = await rig.ok("hub", "voice.tts", text=text)
        assert got["mime"] == "audio/wav" and len(server.spoken) > 5
        assert all(len(b["text"]) <= 300 and "voice" not in b for b in server.spoken)
        assert " ".join(b["text"] for b in server.spoken) == text
        with wave.open(io.BytesIO(base64.b64decode(got["data"]))) as w:
            assert w.getframerate() == 24000 and w.getnframes() == 24 * sum(len(b["text"]) for b in server.spoken)
        assert got["seconds"] == round(sum(len(b["text"]) for b in server.spoken) / 1000, 2)
        # Your voice: the person's own setting, unless the call names one.
        await rig.ok("hub", "setting.set", plugin="speech", key="voice", value="af_heart")
        assert (await rig.ok("hub", "speech.status"))["voice"] == "af_heart"
        await rig.ok("hub", "voice.tts", text="Hello.")
        assert server.spoken[-1] == {"text": "Hello.", "voice": "af_heart"}
        await rig.ok("hub", "voice.tts", text="Hello.", voice="sojourn")
        assert server.spoken[-1] == {"text": "Hello.", "voice": "sojourn"}
    run(tmp_path, body)


# ------------------------------------------------------------------ the mic in the chat dock

from test_site_dock import CHROME, Chrome                       # noqa: E402
from test_site import browser, login                            # noqa: E402


class MicChrome(Chrome):
    """Chrome with a fake microphone that plays `wav`, and replies allowed to play aloud."""

    def __init__(self, wav):
        super().__init__(["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                          f"--use-file-for-fake-audio-capture={wav}", "--autoplay-policy=no-user-gesture-required"])


MIC = "document.querySelector('#dock-mic')"
HUSH = "document.querySelector('#dock-hush')"


async def tap(page):
    """A real press and release on the mic, as a tap or a click is."""
    at = json.loads(await page.js(f"JSON.stringify((() => {{ const r = {MIC}.getBoundingClientRect(); "
                                  "return [r.x + r.width / 2, r.y + r.height / 2]; })())"))
    for kind in ("mousePressed", "mouseReleased"):
        await page.cmd("Input.dispatchMouseEvent", type=kind, x=at[0], y=at[1], button="left", clickCount=1)


KEYS = {" ": {"key": " ", "code": "Space", "windowsVirtualKeyCode": 32, "text": " "},
        "Enter": {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "text": "\r"}}


async def press(page, key, repeats=0):
    """A real key press on the focused mic; held down for `repeats` auto-repeats before it is let go."""
    await page.js(f"{MIC}.focus(); true")
    await page.cmd("Input.dispatchKeyEvent", type="keyDown", **KEYS[key])
    for _ in range(repeats):
        await page.cmd("Input.dispatchKeyEvent", type="keyDown", autoRepeat=True, **KEYS[key])
    await page.cmd("Input.dispatchKeyEvent", type="keyUp", **{k: v for k, v in KEYS[key].items() if k != "text"})


def mine(text):
    return f"[...document.querySelectorAll('#dock-log .msg.me .text')].filter(t => t.textContent === {json.dumps(text)}).length"


async def signed_in(page, rig):
    async with browser() as client:
        assert (await login(client, rig.url, "Alice", "a password"))[0] == 200
        cookie = client.cookie_jar.filter_cookies(yarl.URL(rig.url))["rook_session"].value
    await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=rig.url)
    await page.cmd("Page.navigate", url=rig.url + "/workers")
    await page.until("[...document.querySelectorAll('#dock-log .msg.them .text')].some(t => t.textContent.startsWith('echo 1:'))")


@pytest.mark.skipif(CHROME is None, reason="no Chrome to drive the dock with")
def test_talking_to_the_house_agent_with_the_mic_in_the_dock(tmp_path):
    wav = tmp_path / "question.wav"
    wav.write_bytes(as_wav(tone(3, rate=48000), 48000, 1))

    async def body(rig, server):
        async with browser() as client:
            assert (await login(client, rig.url, "Alice", "a password"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(rig.url))["rook_session"].value
        async with MicChrome(wav) as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=rig.url)
            await page.cmd("Page.navigate", url=rig.url + "/workers")
            await page.until("[...document.querySelectorAll('#dock-log .msg.them .text')].some(t => t.textContent.startsWith('echo 1:'))")
            # Off: the dock has no mic.
            await page.until(f"{MIC} && {MIC}.hidden && window.rookVoice")
            # Turned on (as the house agent turns it on): the mic shows after the next reply.
            await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url)
            await page.type("Is voice on?")
            await page.until(f"!{MIC}.hidden")
            assert server.spoken == []                    # a typed message's reply is not read aloud

            # Tap, speak, tap: what was heard is the person's message, sent to the agent with
            # 0.5's note that it was spoken; the reply is shown and read aloud.
            await tap(page)
            await page.until(f"{MIC}.dataset.state === 'listening'")
            await asyncio.sleep(1.5)
            await tap(page)
            await page.until("[...document.querySelectorAll('#dock-log .msg.me .text')].some(t => t.textContent === 'piece 1')")
            await page.until("[...document.querySelectorAll('#dock-log .msg.them .text')].some(t => t.textContent.startsWith('echo 3:'))")
            await page.until("window.rookVoice.t.audio > 0 && window.rookVoice.clips.length > 0")
            sent = [e["data"]["text"] for e in (await rig.events())["events"] if e["type"] == "input"][-1]
            assert sent.endswith("\npiece 1") and "(Spoken, in a voice session.) Your reply is read aloud" in sent
            assert server.transcribed and server.spoken and "echo 3:" in server.spoken[0]["text"]

            # Typed again: its reply is not read aloud.
            spoken = len(server.spoken)
            await page.type("And typed")
            await page.until("[...document.querySelectorAll('#dock-log .msg.them .text')].some(t => t.textContent.startsWith('echo 4:'))")
            await asyncio.sleep(0.5)
            assert len(server.spoken) == spoken
            await page.shot("dock-mic.png")

            # Off again: the mic goes with the next reply.
            await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=None)
            await page.type("Turned off")
            await page.until(f"{MIC}.hidden")
            assert [e for e in page.errors if "WebGL" not in e] == []
    run(tmp_path, body)


@pytest.mark.skipif(CHROME is None, reason="no Chrome to drive the dock with")
def test_the_mic_is_a_toggle_tap_to_start_tap_to_send_and_a_tap_cuts_into_a_reading(tmp_path):
    wav = tmp_path / "question.wav"
    wav.write_bytes(as_wav(tone(3, rate=48000), 48000, 1))

    async def body(rig, server):
        server.ms_per_char = 40                       # replies long enough to tap into while they are read
        await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url)
        async with MicChrome(wav) as page:
            await signed_in(page, rig)
            await page.until(f"!{MIC}.hidden")
            assert await page.js(f"[{MIC}.getAttribute('aria-pressed'), {MIC}.getAttribute('aria-label')].join()") == "false,Tap to talk"

            # Start: one tap, and the mic plainly records, until it is tapped again; nothing ends it
            # meanwhile, and nothing is sent.
            await tap(page)
            await page.until(f"{MIC}.dataset.state === 'listening'")
            assert await page.js(f"[{MIC}.getAttribute('aria-pressed'), {MIC}.getAttribute('aria-label')].join()") == "true,Recording: tap to send"
            await asyncio.sleep(3)
            assert await page.js(f"{MIC}.dataset.state") == "listening" and server.transcribed == []

            # Stop and send: the next tap.
            await tap(page)
            await page.until(mine("piece 1"))
            assert len(server.transcribed) == 1 and server.transcribed[0] >= 2.5 * RATE * 2     # the whole 3 s and more, near enough
            await page.until(f"{MIC}.dataset.state === '' && {MIC}.getAttribute('aria-pressed') === 'false'")

            # Its reply is read aloud; a tap while it is read stops the reading and starts recording.
            await page.until(f"!{HUSH}.hidden && window.rookVoice.audio && !window.rookVoice.audio.paused")
            reading = await page.js("window.rookVoice.gen")
            await tap(page)
            await page.until(f"{MIC}.dataset.state === 'listening' && {HUSH}.hidden && !window.rookVoice.audio")
            assert await page.js("window.rookVoice.gen") > reading
            await asyncio.sleep(1)
            await tap(page)
            await page.until(mine("piece 2"))

            # Stop still ends a reading, and the mic stays as it was.
            await page.until(f"!{HUSH}.hidden && !!window.rookVoice.audio")
            await page.js(f"{HUSH}.click(); true")
            await page.until(f"{HUSH}.hidden && !window.rookVoice.audio")
            assert await page.js(f"{MIC}.dataset.state") == ""

            # The keyboard on the focused mic: Space starts, the next Space sends; so does Enter. A
            # key held down (auto-repeat) is one press.
            await press(page, " ")
            await page.until(f"{MIC}.dataset.state === 'listening'")
            await asyncio.sleep(1)
            await press(page, " ")
            await page.until(mine("piece 3"))
            await press(page, "Enter", repeats=5)
            await page.until(f"{MIC}.dataset.state === 'listening'")
            await asyncio.sleep(1)
            assert await page.js(f"{MIC}.dataset.state") == "listening"
            await press(page, "Enter")
            await page.until(mine("piece 4"))
            assert len(server.transcribed) == 4
            await page.shot("dock-mic-toggle.png")
            assert [e for e in page.errors if "WebGL" not in e] == []
    run(tmp_path, body)
