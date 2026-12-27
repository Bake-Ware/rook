"""cast: Google Cast speakers (Google Home, Nest, a Chromecast) as devices (D1, D2). Bake, 27 December 2026.

An agent speaks on one with the same call as on a phone: voice.speak {text, worker: <the speaker>} on worker hub,
whose voice makes the sound and hands it to voice.speak here. The other caps have the names a TV's have. There is
no listening: Google gives no way to it.

Each cap goes by the device's route (D4) to this plugin's worker part, cast.drive (worker.py says why there is
one). A speaker floats on its band: any worker there carries a call, the one that worked last first (D5). So nothing
about a speaker is kept on a worker: what waits to be said, the player a message keeps open and the volume to put back
after it are held here, in memory.

A speaker is known by its cast id, never by its address, because addresses move: the address found last is kept in
memory, the worker part checks the id each time, and when it is not there, appliance.discover on the same route
finds it by its id."""

import asyncio
import secrets

from rook_hub.library import Error


def _args(required=(), **properties):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


_VOLUME = {"type": "integer", "minimum": 0, "maximum": 100}
CAPS = {
    "cast.status": ("Whether it is reachable, its volume, what is playing ({app, state, title, by}, or null), and its "
                    "note: where it stands and what to mind there.", _args()),
    "voice.speak": ("Play a line spoken as audio; to have a text said here call voice.speak on worker hub, naming this "
                    "speaker. Read its note first (cast.status, or status in the workers list): one may be in a child's "
                    "room. If something is playing, nothing is said and the reply says what.", _args(
                        ["text"], text={"type": "string", "description": "What the audio says."},
                        audio={"type": "string", "description": "The text spoken, a base64 WAV (voice.tts makes it)."},
                        volume={**_VOLUME, "description": "The volume for this message; the old one is put back after."},
                        interrupt={"type": "boolean", "default": False, "description": "Say it now, ending what is being "
                                   "said or played there; Rook cannot bring that back."},
                        say={"type": "string", "description": "The message this is a part of: its parts are said "
                                                              "together."})),
    "voice.drop": ("For worker hub's voice.speak: do not say the rest of a message (say) whose call was stopped.",
                   _args(["say"], say={"type": "string"})),
    "sound.set": ("Set the volume to level (0-100) or move it by step (+3, -2); mute=true/false mutes or unmutes.",
                  _args(level=_VOLUME, step={"type": "integer"}, mute={"type": "boolean"})),
    "media.play": ("Play on what is paused there.", _args()),
    "media.pause": ("Pause what is playing there.", _args()),
    "media.stop": ("Stop what is playing or being said there, and close its app.", _args()),
}
KINDS = {"string": str, "integer": int, "boolean": bool}


def _check(cap, args):
    """The arguments against the cap's schema, so that none is silently ignored (C3)."""
    schema = CAPS[cap][1]
    known = schema["properties"]
    wrong = [f"it takes no {name}" for name in sorted(set(args) - set(known))]
    wrong += [f"it needs {name}" for name in schema["required"] if name not in args]
    for name, value in args.items():
        kind = KINDS[known[name]["type"]] if name in known else None
        if kind and (not isinstance(value, kind) or kind is int and isinstance(value, bool)):
            wrong.append(f"{name} must be {known[name]['type']}")
        elif kind is int and "maximum" in known[name] and not 0 <= value <= 100:
            wrong.append(f"{name} goes from 0 to 100")
    if cap == "sound.set" and not args:
        wrong.append("it needs level, step or mute")
    if wrong:
        raise Error("bad_message", f"{cap}: {'; '.join(wrong)}.", "Call again with the arguments in its schema.")


def _id(value):
    return str(value or "").replace("-", "").lower()


def _note(device):
    return {"note": device.config["note"]} if device.config.get("note") else {}


class Line:
    """One part of a message, waiting to be said."""

    def __init__(self, device, args):
        self.device, self.args, self.say = device, args, args.get("say") or secrets.token_hex(8)
        self.done, self.cut, self.why = asyncio.get_running_loop().create_future(), asyncio.Event(), {}

    def stop(self, **why):
        self.why = self.why or why or {"stopped_by": "an earlier part of it was not said"}
        self.cut.set()


class Queue:
    """What is to be said on one speaker: one message at a time, its parts together."""

    def __init__(self, drive):
        self.drive, self.lines, self.runner = drive, [], None

    async def say(self, device, args):
        line = Line(device, args)
        if args.get("interrupt"):
            self.stop(lambda other: other.say != line.say, stopped_by="another message interrupted it")
        self.lines.append(line)
        if self.runner is None:
            self.runner = asyncio.create_task(self._run())
        try:
            return await line.done
        finally:
            line.stop(stopped_by="the call was stopped")           # does nothing to a line already said

    def stop(self, which, **why):
        for line in filter(which, self.lines):
            line.stop(**why)

    async def _run(self):
        player = say = None                                        # of the message under way
        while self.lines:
            line = next((other for other in self.lines if other.say == say), self.lines[0])
            say = line.say
            try:
                answer, failed = await self._part(line, player), None
            except Exception as e:
                answer, failed = {}, e
            self.lines.remove(line)
            player = answer.pop("player", player)
            if not answer.get("spoken"):                           # nor is the rest of it, for the same reason
                self.stop(lambda other: other.say == say, **{k: v for k, v in answer.items() if k in ("stopped_by", "note")})
            if player and (not answer.get("spoken") or not any(other.say == say for other in self.lines)):
                try:
                    await self.drive(line.device, "end", player)
                except Error as e:
                    answer["warning"] = f"its player was left open, and a volume set for this stays: {e.message['message']}"
                player = None
            if line.done.done():
                continue
            if failed:
                line.done.set_exception(failed)
            else:
                line.done.set_result(answer)
        self.runner = None

    async def _part(self, line, player):
        if line.why:
            return {"spoken": False, "via": "server", **line.why}
        args = {k: line.args[k] for k in ("audio", "volume", "interrupt") if k in line.args}
        saying = asyncio.create_task(self.drive(line.device, "voice.speak",
                                                {**args, **({"player": player} if player else {})}))
        cut = asyncio.create_task(line.cut.wait())
        await asyncio.wait({saying, cut}, return_when=asyncio.FIRST_COMPLETED)
        cut.cancel()
        while not saying.done():                                   # cut off, by closing the player on the speaker: a
            try:                                                   # line that is only starting has none yet
                await self.drive(line.device, "hush", {})
            except Error:
                pass
            await asyncio.wait({saying}, timeout=0.5)
        answer = saying.result()
        return {**answer, **line.why} if line.why and not answer["spoken"] else answer


def setup(plugin):
    cast = plugin.driver("cast")
    at, queues = {}, {}                                            # by device: {host, port} as found last; its Queue

    async def find(device):
        """Where the speaker announces itself now."""
        found = await device._send("appliance.discover", {})
        for host in found["items"]:
            for service in host.get("mdns") or []:
                if service["service"].startswith("_googlecast.") \
                        and _id((service.get("txt") or {}).get("id")) == _id(device.config["id"]):
                    return {"host": host["host"], "port": service.get("port", 8009)}
        raise Error("device_unreachable", f"{device.name} is not on the network: no cast device there has its id.",
                    "Check that it has power and Wi-Fi, then call again.")

    async def drive(device, cap, args):
        if not _id(device.config.get("id")):
            raise Error("bad_device", f"{device.name}: its config has no id.",
                        "Add it again with device.add and config {\"id\": ...}: the id in the txt of _googlecast._tcp "
                        "in appliance.discover's answer.")

        async def ask(where):
            return await device._send("cast.drive", {"speaker": {**where, "id": _id(device.config["id"])}, "cap": cap,
                                                     "args": args})
        where, result, trouble = at.get(device.guid), None, None
        if where:
            try:
                result = await ask(where)
            except Error as e:                                     # no worker could: is it elsewhere by now?
                if e.message["code"] != "device_unreachable":
                    raise
                trouble = e
        if result is None or (result.get("failed") or {}).get("code") == "moved":
            now = await find(device)
            if trouble and now == where:
                raise trouble
            at[device.guid] = now
            result = await ask(now)
        if "failed" in result:
            failed = result["failed"]
            raise Error(failed["code"], f"{device.name}: {failed['message']}.", failed["next"])
        return result

    @cast.status                                                   # the hub's poll (D6): an error is not reachable
    async def status(device):
        return {"name": device.name, **await drive(device, "cast.status", {}), **_note(device)}

    async def look(device, args):
        try:
            return await status(device)
        except Error as e:
            if e.message["code"] != "device_unreachable":
                raise
            return {"name": device.name, "reachable": False, "error": e.message["message"], **_note(device)}

    async def speak(device, args):
        if not args.get("audio"):
            raise Error("no_audio", "A cast speaker has no voice of its own, and no audio came with the text.",
                        "Call voice.speak on worker hub, naming this speaker; if you did, the voice server made no "
                        "sound: voice.tts on worker hub says why.")
        return await queues.setdefault(device.guid, Queue(drive)).say(device, args)

    async def drop(device, args):
        if device.guid in queues:
            queues[device.guid].stop(lambda line: line.say == args["say"], stopped_by="the call was stopped")
        return {}

    own = {"cast.status": look, "voice.speak": speak, "voice.drop": drop}

    def serve(cap, description, schema):
        @cast.cap(cap, description, schema)
        async def handler(device, args):
            _check(cap, args)
            return await (own[cap](device, args) if cap in own else drive(device, cap, args))

    for cap, (description, schema) in CAPS.items():
        serve(cap, description, schema)
    plugin.skill("cast", "skills/cast.md")
