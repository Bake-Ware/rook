"""The TV's voice call with Bake's voice server, by its page's own protocol (~/voice-playground, server.py and
static/app.js, 22 December): the microphone goes up as 16 kHz mono Int16, 20 ms at a time; speech comes down as a
number (which utterance) and 24 kHz mono Int16, and the server is told how much of each was heard.

Talk.kt runs one Call per call, on a thread of its own, and is the TV's side of it (`tv`): `frame()` a piece of the
microphone or null when it is closed, `play(pcm)` once there is room for it, `finish()` when all of it was heard,
`cut()` stop now, and how many seconds were heard, `show(text)` the banner's line."""

import asyncio
import contextlib
import json
import struct

import websockets


class Call:
    def __init__(self, url, name, tv):
        self.url, self.name, self.tv = url, name, tv
        self.loop = self.task = None
        self.over = False

    def run(self):
        """Until end(), or why it ended otherwise. Blocking."""
        try:
            return asyncio.run(self._run()) or ""
        except asyncio.CancelledError:
            return ""

    def end(self):
        """From any thread."""
        self.over = True
        if self.task is not None:
            with contextlib.suppress(RuntimeError):     # it has just ended by itself
                self.loop.call_soon_threadsafe(self.task.cancel)

    async def _run(self):
        self.loop, self.task = asyncio.get_running_loop(), asyncio.current_task()
        if self.over:
            return
        try:
            async with websockets.connect(self.url, max_size=None) as ws:
                return await self._talk(ws)
        except websockets.InvalidStatus as e:
            return f"The voice server does not let this TV in ({e.response.status_code})"
        except websockets.ConnectionClosed:
            return "The voice server ended the call"
        except (OSError, websockets.InvalidHandshake, websockets.InvalidURI) as e:
            return f"No voice server at {self.url} ({e})"

    async def _talk(self, ws):
        self.ws, self.sound = ws, asyncio.Queue()
        self.done, self.thinking = set(), set()         # utterances heard or cut; Liquid's open steps
        self.hearing = self.speaking = False
        await self._send(type="start", how=self.name)
        await self._note(f'this call comes from the TV whose Rook worker is {self.name}: "this TV" and "here" mean that one')
        self._show()
        jobs = [asyncio.create_task(job()) for job in (self._up, self._down, self._speak)]
        try:
            await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            return next(job.result() for job in jobs if job.done())
        except asyncio.CancelledError:
            await self._note(f"the call from the TV {self.name} has ended")
            await self._send(type="hangup")
        finally:
            for job in jobs:
                job.cancel()

    async def _send(self, **message):
        await self.ws.send(json.dumps(message))

    async def _note(self, text):
        await self._send(type="api", id=1, path="messages", body={"from": "the TV", "kind": "note", "text": text})

    def _show(self):
        self.tv.show("Speaking" if self.speaking else "Thinking" if self.thinking and not self.hearing else "Listening")

    async def _up(self):
        while (frame := await asyncio.to_thread(self.tv.frame)) is not None:
            await self.ws.send(bytes(frame))
        return "The microphone stopped"

    async def _down(self):
        async for message in self.ws:
            if isinstance(message, bytes):
                self.sound.put_nowait((struct.unpack_from("<I", message)[0], message[4:]))
                continue
            message = json.loads(message)
            kind = message["type"]
            if kind == "utt_end":
                self.sound.put_nowait((message["utt"], None))
            elif kind == "stop" and message["utt"] not in self.done:
                self.done.add(message["utt"])
                await self._send(type="played", utt=message["utt"], secs=await asyncio.to_thread(self.tv.cut))
            elif kind == "moved":
                return "The call moved to another page"
            elif kind == "user":
                self.hearing = message["talking"]
            elif kind == "speaking":
                self.speaking = message["on"]
            elif kind == "ev" and message["ev"]["kind"] == "liquid":
                (self.thinking.add if message["ev"]["open"] else self.thinking.discard)(message["ev"]["id"])
            self._show()
        return "The voice server ended the call"

    async def _speak(self):
        now = secs = None
        while True:
            utt, pcm = await self.sound.get()
            if utt in self.done:
                continue
            if utt != now:
                now, secs = utt, 0
                await self._send(type="sound", utt=utt)
            if pcm is not None:
                secs += len(pcm) / 48000
                await asyncio.to_thread(self.tv.play, pcm)
                continue
            await asyncio.to_thread(self.tv.finish)
            if utt not in self.done:                    # cut meanwhile: _down has said how much was heard
                self.done.add(utt)
                await self._send(type="played", utt=utt, secs=secs)
