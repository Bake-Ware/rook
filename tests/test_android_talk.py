"""The TV's voice call (android/worker/src/main/python/rook_talk.py) against a stand-in for Bake's voice server that
speaks its page's protocol: it hears a voice in what comes up the line, and answers with what it heard. The button,
the microphone and the speaker (Talk.kt) are proved on an emulator, in the pull request."""

import array
import asyncio
import importlib.util
import json
import struct
import threading
import time
from pathlib import Path

from websockets.asyncio.server import serve

spec = importlib.util.spec_from_file_location("rook_talk", Path(__file__).parents[1] / "android/worker/src/main/python/rook_talk.py")
rook_talk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rook_talk)


def loud(pcm):
    return max(map(abs, array.array("h", pcm)), default=0) > 1000


class VoiceServer:
    """What server.py of the voice playground does on /ws, without its models: 0.6 s of quiet after a voice ends the
    turn, and a voice during the answer cuts it off."""

    def __init__(self):
        self.said, self.heard, self.answering, self.utt, self.over = [], b"", None, 0, None

    async def __call__(self, ws):
        self.ws, quiet, voice, talking = ws, 0, b"", False
        await self.put(type="hello", rows=[], chat=[], kept=[], jobs=[], in_call=False, now=time.time())
        async for message in ws:
            if isinstance(message, str):
                self.said.append(message := json.loads(message))
                if message["type"] == "played" and message["utt"] == self.utt:
                    self.over.set()
                continue
            assert len(message) == 640
            if loud(message):
                quiet = 0
                if not talking:
                    talking = True
                    await self.put(type="user", talking=True)
                    if self.answering and not self.answering.done():
                        self.answering.cancel()
                        await self.put(type="stop", utt=self.utt)
            if talking:
                voice, quiet = voice + message, quiet + 1
                if quiet > 30:
                    self.heard, voice, talking = voice, b"", False
                    await self.put(type="user", talking=False)
                    self.answering = asyncio.create_task(self.answer(self.heard))

    async def put(self, **message):
        await self.ws.send(json.dumps(message))

    async def answer(self, heard):
        self.utt += 1
        self.over = asyncio.Event()
        await self.put(type="ev", ev={"id": self.utt, "kind": "liquid", "open": True})
        await asyncio.sleep(0.3)
        await self.put(type="speaking", on=True)
        await self.put(type="ev", ev={"id": self.utt, "kind": "liquid", "open": False})
        up = array.array("h", heard)
        down = array.array("h", (up[i * 2 // 3] for i in range(len(up) * 3 // 2))).tobytes()      # 16 to 24 kHz
        for at in range(0, len(down), 4800):
            await self.ws.send(struct.pack("<I", self.utt) + down[at:at + 4800])
        await self.put(type="utt_end", utt=self.utt, secs=len(down) / 48000)
        await self.over.wait()
        await self.put(type="speaking", on=False)


class Tv:
    """Talk.kt's side: a microphone that gives `voice` and then quiet, and a speaker that plays in real time."""

    def __init__(self, *voice):
        self.voice, self.shown, self.played, self.heard, self.stopped = list(voice), [], b"", 0.0, threading.Event()

    def frame(self):
        time.sleep(0.02)
        return self.voice.pop(0) if self.voice else bytes(640)

    def play(self, pcm):
        self.stopped.clear()
        if not self.stopped.wait(len(pcm) / 48000):
            self.played += pcm
            self.heard += len(pcm) / 48000

    def finish(self):
        self.heard = 0.0

    def cut(self):
        self.stopped.set()
        heard, self.heard = self.heard, 0.0
        return heard

    def show(self, text):
        if text != (self.shown or [None])[-1]:
            self.shown.append(text)


VOICE = [array.array("h", [8000, -8000] * 160).tobytes()] * 25       # half a second
QUIET = [bytes(640)] * 45


async def called(tv, until, server=None):
    """One call from start to end(), as the button makes and ends it: the server, and what the call said when it was over."""
    server = server or VoiceServer()
    async with serve(server, "127.0.0.1", 0) as listening:
        port = listening.sockets[0].getsockname()[1]
        call = rook_talk.Call(f"ws://127.0.0.1:{port}/ws", "calm-red-fox", tv)
        running = asyncio.create_task(asyncio.to_thread(call.run))
        while not running.done() and not until(server):
            await asyncio.sleep(0.02)
        call.end()
        return server, await running


def played(server):
    return [m for m in server.said if m["type"] == "played"]


def test_a_call_says_who_calls_sends_the_voice_plays_the_answer_and_says_it_was_heard():
    tv = Tv(*VOICE)
    server, why = asyncio.run(called(tv, lambda server: played(server) and tv.shown[-1] == "Listening"))
    assert why == ""
    assert server.said[0] == {"type": "start", "how": "calm-red-fox"}
    assert "calm-red-fox" in server.said[1]["body"]["text"] and server.said[1]["path"] == "messages"
    assert server.heard.startswith(b"".join(VOICE))
    assert len(tv.played) == len(server.heard) * 3 // 2
    assert [m["type"] for m in server.said[2:]] == ["sound", "played", "api", "hangup"]
    assert abs(played(server)[0]["secs"] - len(tv.played) / 48000) < 0.001
    assert tv.shown == ["Listening", "Thinking", "Speaking", "Listening"]


def test_talking_over_the_answer_cuts_it_and_says_how_much_was_heard():
    tv = Tv(*VOICE, *QUIET, *[bytes(640)] * 20, *VOICE)
    server, why = asyncio.run(called(tv, lambda server: len(played(server)) == 2))
    first, second = played(server)
    assert why == "" and (first["utt"], second["utt"]) == (1, 2)
    assert 0 < first["secs"] < 1.1 < second["secs"] + 0.05


def test_why_a_call_could_not_be_made_or_went_away():
    assert "No voice server at ws://127.0.0.1:1/ws" in rook_talk.Call("ws://127.0.0.1:1/ws", "fox", Tv()).run()

    async def refused():
        async with serve(VoiceServer(), "127.0.0.1", 0, process_request=lambda ws, request: ws.respond(403, "not from here")) as listening:
            url = f"ws://127.0.0.1:{listening.sockets[0].getsockname()[1]}/ws"
            return await asyncio.to_thread(rook_talk.Call(url, "fox", Tv()).run)
    assert asyncio.run(refused()) == "The voice server does not let this TV in (403)"

    class Moves(VoiceServer):
        async def __call__(self, ws):
            await ws.send(json.dumps({"type": "moved"}))
            await ws.wait_closed()
    assert asyncio.run(called(Tv(), lambda server: False, Moves()))[1] == "The call moved to another page"

    class Leaves(VoiceServer):
        async def __call__(self, ws):
            await ws.close()
    assert asyncio.run(called(Tv(), lambda server: False, Leaves()))[1] == "The voice server ended the call"


def test_ended_before_it_began():
    call = rook_talk.Call("ws://127.0.0.1:1/ws", "fox", Tv())
    call.end()
    assert call.run() == ""
