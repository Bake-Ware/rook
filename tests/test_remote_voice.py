"""Remote voice (cutover brief G6): a remote's utterance heard on the hub, answered by the house agent, and
both shown on the remote's screen, as live's remote-voice plugin did.

A real served hub with the stand-in engine as the house agent's (test_house_agent's Rig), through the MCP
door with an agent token. The remotes are real workers over the real carrier that send live's voice
events (remote.voice.part, then remote.voice) with real ATVV frames (IMA ADPCM, encoded here from a
tone) and record what they are shown: one serves remote.display only, as Rook Core's firmware does, one
remote.chat too, as live's firmware-remote does. The voice server is test_speech's stand-in, with the
real one's 30 s limit. A job on remote.voice calls hub remote-voice.hear with no arguments, as Rook
Core's jobs call (live's job, as the cutover import brings it over).
"""

import array
import asyncio
import base64
import importlib.util
import json
import math
import pathlib
import sqlite3
import struct

from rook_worker import Cap, Worker

from test_house_agent import WHY, Rig
from test_speech import VoiceServer

PLUGIN = pathlib.Path(__file__).parents[1] / "hub" / "rook_hub" / "defaults" / "remote-voice"
spec = importlib.util.spec_from_file_location("remote_voice_under_test", PLUGIN / "hub.py")
voice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(voice)

FRAME_SAMPLES = 256


def tone(seconds, rate, loud=12000):
    return [int(loud * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(seconds * rate))]


def atvv(pcm, first_seq=0, made=None):
    """16-bit samples as ATVV 0.4 frames, as a Bluetooth remote sends them: a head of sequence (2 bytes),
    remote id (1), the predictor (2, big-endian) and step index (1), then 256 samples of IMA ADPCM, the
    high nibble of each byte first. `made` gets the samples a decoder must give back."""
    out, pred, index = b"", 0, 0
    made = [] if made is None else made
    for f in range(len(pcm) // FRAME_SAMPLES):
        head = struct.pack(">HBhB", (first_seq + f) % 65536, 1, pred, index)
        nibbles = []
        for s in pcm[f * FRAME_SAMPLES:(f + 1) * FRAME_SAMPLES]:
            step, diff, n = voice.STEPS[index], s - pred, 0
            if diff < 0:
                n, diff = 8, -diff
            delta = step >> 3
            if diff >= step:
                n, diff, delta = n | 4, diff - step, delta + step
            if diff >= step >> 1:
                n, diff, delta = n | 2, diff - (step >> 1), delta + (step >> 1)
            if diff >= step >> 2:
                n, delta = n | 1, delta + (step >> 2)
            pred = max(-32768, min(32767, pred - delta if n & 8 else pred + delta))
            index = max(0, min(88, index + voice.INDEX[n & 7]))
            nibbles.append(n)
            made.append(pred)
        out += head + bytes((nibbles[i] << 4) | nibbles[i + 1] for i in range(0, FRAME_SAMPLES, 2))
    return out


# ------------------------------------------------------------------------ the audio, on its own

def test_frames_decode_to_the_samples_they_were_made_from_and_junk_or_a_lost_frame_costs_only_itself():
    pcm, made = tone(1, 8000), []
    raw = atvv(pcm, made=made)
    got, info = voice.decode(raw)
    assert info["frames"] == len(raw) // 134 == len(pcm) // 256 and info["skipped"] == 0
    assert got == made and 11000 < info["peak"] < 13500             # exactly what the encoder meant
    assert max(abs(a - b) for a, b in zip(got[64:], pcm[64:])) < 1500  # and the tone, once ADPCM has caught up

    lost = raw[:10 * 134] + raw[11 * 134:]                   # one frame lost on the way
    got, info = voice.decode(b"junk!" + lost)                # and junk before the first
    assert info["frames"] == len(raw) // 134 - 1 and info["skipped"] == 5
    assert got[:10 * 256] == made[:10 * 256] and got[10 * 256:] == made[11 * 256:]   # each frame has its own state

    assert voice.to_16k([0, 10, 20]) == [0, 5, 10, 15, 20, 20]


# ------------------------------------------------------------------------ on a real hub

class Remote:
    """A stand-in remote: a worker that serves remote.display (and with `chat`, remote.chat), records
    what it is shown, and speaks as live's firmware-remote does."""

    def __init__(self, rig, name, chat=False):
        self.rig, self.name, self.shown = rig, name, []
        text = {"type": "string"}
        caps = {"remote.display": Cap("Show text on the remote's screen.", {
            "type": "object", "required": ["text"], "properties": {"text": text, "seconds": {"type": "integer"}}},
            self._display)}
        if chat:
            caps["remote.chat"] = Cap("One more line of the conversation on the screen.", {
                "type": "object", "required": ["who", "text"], "properties": {"who": text, "text": text}}, self._chat)
        self.worker = Worker(rig.tmp_path / name, rig.url, name=name, macs=[], knock_every=0.02, caps=caps)

    async def _display(self, args):
        self.shown.append(("display", args["text"], args.get("seconds")))
        return {"shown": True}

    async def _chat(self, args):
        self.shown.append(("chat", args["who"], args["text"]))
        return {"shown": True}

    async def __aenter__(self):
        self.task = asyncio.create_task(self.worker.run())
        async with asyncio.timeout(20):
            while not any(k["key"] == self.worker.key for k in (await self.rig.tool("workers"))[1]["knocking"]):
                await asyncio.sleep(0.02)
            self.moniker = (await self.rig.ok("hub", "worker.approve", key=self.worker.key))["approved"]["moniker"]
            while "remote.display" not in {c["name"] for c in self.rig.hub.get_worker(self.moniker)["caps"] or []}:
                await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *exc):
        self.worker.stop()
        await asyncio.gather(self.task, return_exceptions=True)

    async def speak(self, pcm, uid, codec="adpcm8k", piece=1800, send=True):
        """What live's remote sends: the frames in remote.voice.part events of about `piece` bytes, then
        remote.voice. send=False leaves the parts out (they did not arrive)."""
        raw = atvv(pcm)
        parts = [raw[at:at + piece] for at in range(0, len(raw), piece)]
        for seq, data in enumerate(parts):
            if send:
                await self.worker.emit("remote.voice.part", {"id": uid, "seq": seq, "data": base64.b64encode(data).decode()})
        await self.worker.emit("remote.voice", {"id": uid, "parts": len(parts), "bytes": len(raw), "codec": codec,
                                                "worker": self.name, "ms": 1000})

    async def until(self, n):
        async with asyncio.timeout(30):
            while len(self.shown) < n:
                await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)                 # nothing more comes
        return self.shown


class Server(VoiceServer):
    """test_speech's voice server, keeping the key each request came with; a test may stop it early."""

    keys = ()

    async def transcribe(self, request):
        self.keys = [*self.keys, request.headers.get("Authorization")]
        return await super().transcribe(request)

    async def stop(self):
        if self.runner is not None:
            await super().stop()
            self.runner = None


def run(tmp_path, body):
    async def main():
        server = await Server().start()
        try:
            async with Rig(tmp_path) as rig:
                # the remotes get the stand-in engine too, as every Python worker does: the house agent's is box's
                await rig.ok("hub", "setting.set", plugin="agents", key="worker", value=rig.moniker)
                made = await rig.ok("hub", "job.create", title="remote-voice", match={"event": "remote.voice"},
                                    call={"worker": "hub", "cap": "remote-voice.hear", "args": {}})
                rig.job = made["job"]["moniker"]
                await body(rig, server)
        finally:
            await server.stop()
    asyncio.run(main())


def runs(rig, outcome):
    """The remote-voice job's runs that ended in `outcome` (job.success or job.fail), oldest first: their results."""
    db = sqlite3.connect(rig.hub.state_dir / "hub.db")
    try:
        rows = db.execute("SELECT result FROM journal WHERE kind = 'event' ORDER BY id").fetchall()
    finally:
        db.close()
    return [json.loads(r[0])["payload"]["result"] for r in rows if json.loads(r[0])["event"] == outcome]


def test_a_remote_is_heard_and_the_house_agent_answers_on_its_screen(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_url", value=server.url)
        async with Remote(rig, "lounge-remote") as remote:              # Rook Core's firmware: remote.display
            await remote.speak(tone(1.5, 8000), "0badc0de")
            shown = await remote.until(2)
        heard, answer = shown
        assert heard == ("display", "> piece 1", 60)                    # what was heard, then the answer
        assert answer[0] == "display" and answer[1].startswith("echo 1: piece 1") and answer[2] == 120
        assert server.transcribed == [46 * 256 * 2 * 2] and server.keys == [None]   # 46 frames, made 16 kHz
        result = runs(rig, "job.success")[-1]["result"]
        assert result["heard"] == "piece 1" and result["reply"] == answer[1]
        assert result["audio"]["rate"] == 8000 and result["audio"]["frames"] == 46 and result["audio"]["skipped"] == 0
        assert result["audio"]["parts"] == result["audio"]["of"] == 4 and result["audio"]["heard_by"] == "voice server"
        said = await rig.events()                                       # in the job owner's conversation
        assert [e["data"]["text"] for e in said["events"] if e["type"] == "input"] == ["piece 1"]
        data = rig.hub.state_dir / "plugin-data" / "remote-voice"
        assert {"last.raw", "last.wav", "last.json"} <= {p.name for p in data.iterdir()}
    run(tmp_path, body)


def test_through_a_worker_on_the_voice_servers_network_with_its_key_from_the_vault(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "secret.create", scope="hub", name="voice-key", value="made-up-voice-key")
        for key, value in (("voice_url", server.url), ("voice_via", "box"), ("voice_token", "voice-key")):
            await rig.ok("hub", "setting.set", plugin="remote-voice", key=key, value=value)
        async with Remote(rig, "bedroom-remote", chat=True) as remote:   # live's firmware: remote.chat
            await remote.speak(tone(1, 16000), "00c0ffee", codec="adpcm16k")
            shown = await remote.until(2)
        assert shown[0] == ("chat", "you", "piece 1")
        assert shown[1][:2] == ("chat", "agent") and shown[1][2].startswith("echo 1: piece 1")
        assert server.keys == ["Bearer made-up-voice-key"]               # asked by box, with the key
        assert runs(rig, "job.success")[-1]["result"]["audio"]["rate"] == 16000
        db = sqlite3.connect(rig.hub.state_dir / "hub.db")
        try:
            journal = " ".join(r[0] for r in db.execute("SELECT coalesce(why, '') || result FROM journal"))
        finally:
            db.close()
        assert "made-up-voice-key" not in journal and "asks the voice server" in journal
    run(tmp_path, body)


def test_without_a_voice_server_the_speech_plugin_hears_it_and_says_so_when_it_cannot(tmp_path):
    async def body(rig, server):
        async with Remote(rig, "lounge-remote") as remote:
            await remote.speak(tone(1, 8000), "00000001")
            assert await remote.until(1) == [("display", "The hub has no speech-to-text yet", 8)]
            assert runs(rig, "job.fail")[-1]["code"] == "not_configured"
            await rig.ok("hub", "setting.set", plugin="speech", key="engine", value=server.url)
            await remote.speak(tone(1, 8000), "00000002")
            shown = await remote.until(3)
        assert shown[1] == ("display", "> piece 1", 60) and shown[2][1].startswith("echo 1: piece 1")
        assert runs(rig, "job.success")[-1]["result"]["audio"]["heard_by"] == "voice.stt"
    run(tmp_path, body)


def test_what_went_wrong_is_said_on_the_remotes_screen(tmp_path):
    async def body(rig, server):
        async with Remote(rig, "lounge-remote") as remote:
            await remote.speak(tone(1, 8000), "0000000a", send=False)          # the parts never arrived
            assert (await remote.until(1))[-1] == ("display", "The audio didn't arrive", 6)
            assert runs(rig, "job.fail")[-1]["code"] == "no_audio"
            await remote.speak([0] * 400, "0000000b")                         # less than a quarter second
            assert (await remote.until(2))[-1] == ("display", "Heard nothing", 6)
            await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_url", value=server.url)
            await remote.speak(tone(1, 8000, loud=200), "0000000c")             # heard, but no words in it
            assert (await remote.until(3))[-1] == ("display", "Didn't catch that", 6)
            await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_token", value="not-a-secret-here")
            await remote.speak(tone(1, 8000), "0000000d")                     # a key that is not in the vault
            assert (await remote.until(4))[-1] == ("display", "The voice server didn't answer", 8)
            failed = runs(rig, "job.fail")[-1]
            assert failed["code"] == "voice_failed" and "names no hub secret" in failed["message"]
            assert "not-a-secret-here" not in failed["message"]
            await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_token", value=None)
            await server.stop()                                               # the voice server is down
            await remote.speak(tone(1, 8000), "0000000e")
            assert (await remote.until(5))[-1] == ("display", "The voice server didn't answer", 8)
            assert runs(rig, "job.fail")[-1]["code"] == "voice_failed"
        assert len(server.transcribed) == 1                                   # only the quiet one reached it
    run(tmp_path, body)


def test_two_remotes_at_once_each_get_their_own_answer_and_a_long_one_goes_in_30_s_pieces(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_url", value=server.url)
        async with Remote(rig, "lounge-remote") as one, Remote(rig, "bedroom-remote") as two:
            await asyncio.gather(one.speak(tone(31, 8000), "0000aaaa"), two.speak(tone(1, 8000), "0000bbbb"))
            long, short = await one.until(2), await two.until(2)
        assert len(server.transcribed) == 3 and max(server.transcribed) == 30 * 16000 * 2   # the voice server's 30 s
        assert long[0][1].count("piece") == 2 and short[0][1].count("piece") == 1
        assert long[1][1].startswith("echo") and short[1][1].startswith("echo")
        assert sorted(r["result"]["audio"]["seconds"] for r in runs(rig, "job.success")[-2:]) == [0.99, 30.98]
    run(tmp_path, body)


def test_called_by_hand_it_hears_the_newest_utterance_or_the_event_it_is_given(tmp_path):
    async def body(rig, server):
        await rig.ok("hub", "job.pause", job=rig.job)              # no job: called by hand, as live's argument
        await rig.ok("hub", "setting.set", plugin="remote-voice", key="voice_url", value=server.url)
        async with Remote(rig, "lounge-remote") as remote:
            await remote.speak(tone(1, 8000), "1234abcd")
            await asyncio.sleep(0.5)
            got = await rig.ok("hub", "remote-voice.hear")                # the newest not heard yet
            assert got["heard"] == "piece 1" and got["reply"].startswith("echo 1: piece 1")
            failed, reply = await rig.tool("call", worker="hub", cap="remote-voice.hear", args={}, why=WHY)
            assert failed and "no_utterance" in reply                     # each utterance is heard once
            event = {"name": "remote.voice", "payload": {"id": "1234abcd", "parts": 3, "codec": "adpcm8k",
                                                         "worker": "lounge-remote"}}
            got = await rig.ok("hub", "remote-voice.hear", event=event)    # live's argument: that one again
            assert got["heard"] == "piece 2"
            assert [s[1] for s in await remote.until(4)][::2] == ["> piece 1", "> piece 2"]
    run(tmp_path, body)
