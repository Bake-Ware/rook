"""voice-android, on the phone the Rook Android app runs on: the speaker and the microphone (0.5's voice-android,
origin/castling), through the app's Speaker.kt and Replies.kt.

- voice.speak says a line: the audio it is given (hub.py sends the voice server's), else Android's own speech.
- voice.stop, voice.voices and voice.replies are 0.5's.
- voice-android.ask and voice-android.heard are for hub.py's voice.ask: say a line, listen, and give the recording
  to the hub; then take what it said, which clears the notification and goes in voice.replies. voice.drop
  is for a call of hub.py's that was stopped.

A line whose call is stopped is not said, or stops. Off the app it announces nothing; on a TV, which has no
microphone, nothing that listens."""

import asyncio
import base64
import json

from rook_worker import Cap

try:
    from java import jclass     # Chaquopy's: only in the Rook Android app
except ImportError:
    jclass = None

APP = "systems.bake.rook.core.worker."
MICROPHONE = "android.permission.RECORD_AUDIO"
POLL = 0.2


def _check(args, cap, allowed, required=()):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed) or 'none'}")
    for name in required:
        if args.get(name) is None:
            raise ValueError(f"{cap} needs {name}")


def _number(args, name, default):
    value = args.get(name, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a number above 0")
    return value


def _answer(text):
    """A JSON reply from the app: its value, or its error as the call's."""
    got = json.loads(str(text))
    if "error" in got:
        raise ValueError(got["error"])
    return got


async def _say(args, listen_ms=0):
    """Say a line and wait until it was said and, with listen_ms, answered."""
    if not isinstance(args["text"], str) or not args["text"].strip():
        raise ValueError("text must be a non-blank string")
    rate, pitch = _number(args, "rate", 1.0), _number(args, "pitch", 1.0)
    audio = base64.b64decode(args["audio"], validate=True) if args.get("audio") else None
    speaker = jclass(APP + "Speaker")
    # Not in a thread: the parts of a message are queued in the order they came.
    said = json.loads(str(speaker.say(str(args.get("say") or ""), args["text"], audio, str(args.get("voice") or ""),
                                      float(rate), float(pitch), args.get("interrupt") is True, listen_ms)))
    over = False
    try:
        while True:
            now = json.loads(str(speaker.status(said["id"])))
            if now.get("state") in ("done", "stopped", "error", None) and now.get("reply_state") not in ("waiting", "listening"):
                break
            await asyncio.sleep(POLL)
        over = True
    finally:
        if not over:
            speaker.drop(args.get("say") or said["id"])
    state = now.pop("state", None)
    if state not in ("done", "stopped"):
        raise ValueError(now.get("error") or "it was not said")
    if "error" in now:
        now["stopped_by"] = now.pop("error")
    return {**said, **now, "spoken": state == "done"}


async def speak(args):
    _check(args, "voice.speak", ("text", "audio", "voice", "rate", "pitch", "interrupt", "say"), ("text",))
    return await _say(args)


async def ask(args):
    _check(args, "voice-android.ask", ("text", "audio", "voice", "rate", "pitch", "interrupt", "say", "reply_timeout"), ("text",))
    listen_ms = int(_number(args, "reply_timeout", 8) * 1000)
    refused = await asyncio.to_thread(jclass(APP + "Bridge").ask, MICROPHONE, "voice.ask")
    if refused is not None:
        raise ValueError(str(refused))
    out = await _say(args, listen_ms)
    if out["reply_state"] == "recorded":
        out["audio"] = base64.b64encode(bytes(jclass(APP + "Replies").take(out["id"]))).decode("ascii")
    return out


async def heard(args):
    _check(args, "voice-android.heard", ("id", "text"), ("id", "text"))
    return _answer(jclass(APP + "Replies").heard(args["id"], args["text"]))


async def drop(args):
    _check(args, "voice.drop", ("say",), ("say",))
    jclass(APP + "Speaker").drop(args["say"])
    return {}


async def stop(args):
    _check(args, "voice.stop", ())
    return _answer(jclass(APP + "Speaker").stop())


async def replies(args):
    _check(args, "voice.replies", ("since",))
    since = args.get("since", 0)
    if not isinstance(since, (int, float)) or isinstance(since, bool):
        raise ValueError("since must be a number of epoch seconds")
    return _answer(jclass(APP + "Replies").since(int(since * 1000)))


async def voices(args):
    _check(args, "voice.voices", ("locale",))
    while (got := _answer(jclass(APP + "Speaker").voices())).get("starting"):
        await asyncio.sleep(POLL)
    want = str(args.get("locale") or "").lower().replace("_", "-")
    return {**got, "voices": [v for v in got["voices"] if v["locale"].lower().startswith(want)]}


def _tv():
    return bool(jclass(APP + "Bridge").context().getPackageManager().hasSystemFeature("android.software.leanback"))


_LINE = {
    "text": {"type": "string", "description": "What to say."},
    "audio": {"type": "string", "description": "The text spoken, a base64 WAV; blank: Android's own speech says it."},
    "voice": {"type": "string", "description": "For Android's own speech: a name from voice.voices, or a language (en-GB)."},
    "rate": {"type": "number", "default": 1.0, "description": "For Android's own speech: 1.0 is normal."},
    "pitch": {"type": "number", "default": 1.0, "description": "For Android's own speech: 1.0 is normal."},
    "interrupt": {"type": "boolean", "default": False, "description": "Cut off what is being said; else wait for it."},
    "say": {"type": "string", "description": "The message this is a part of: its parts are said together."}}

CAPS = {} if jclass is None else {
    "voice.speak": Cap(
        "Say text aloud here with Android's own speech, or play the audio given; to speak in Rook's voice call voice.speak on "
        "worker hub, naming this one.",
        {"type": "object", "additionalProperties": False, "required": ["text"], "properties": _LINE},
        speak),
    "voice.stop": Cap(
        "Stop speaking and listening now, and drop everything waiting to be said: {stopped: how many lines}.",
        {"type": "object", "additionalProperties": False, "properties": {}},
        stop),
    "voice.voices": Cap(
        "The voices of Android's own speech here: {engine, default, voices: [{name, locale, quality, network, installed}]}.",
        {"type": "object", "additionalProperties": False, "properties": {
            "locale": {"type": "string", "description": "Only those whose locale starts with this (en, en-GB)."}}},
        voices),
    "voice.replies": Cap(
        "The last answers to voice.ask, newest last, one typed after it ended among them: {replies: [{id, text, via, at_ms, line}]}.",
        {"type": "object", "additionalProperties": False, "properties": {
            "since": {"type": "number", "default": 0, "description": "Epoch seconds: only those after it."}}},
        replies),
    "voice-android.ask": Cap(
        "For voice.ask on worker hub, which is the one to call: say a line, listen, and give the recording.",
        {"type": "object", "additionalProperties": False, "required": ["text"], "properties": {
            **_LINE, "reply_timeout": {"type": "number", "default": 8, "description": "Seconds to wait for speech to start."}}},
        ask),
    "voice-android.heard": Cap(
        "For voice.ask on worker hub: what the recording said.",
        {"type": "object", "additionalProperties": False, "required": ["id", "text"], "properties": {
            "id": {"type": "string"}, "text": {"type": "string"}}},
        heard),
    "voice.drop": Cap(
        "For worker hub's voice caps: do not say the rest of a message (say) whose call was stopped.",
        {"type": "object", "additionalProperties": False, "required": ["say"], "properties": {"say": {"type": "string"}}},
        drop),
}
if jclass is not None and _tv():
    for _name in ("voice.replies", "voice-android.ask", "voice-android.heard"):
        del CAPS[_name]
