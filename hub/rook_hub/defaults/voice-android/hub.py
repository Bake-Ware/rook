"""voice-android, at the hub: say something aloud on a phone, in one call (0.5's voice-android, origin/castling).

- `voice.speak {text, worker}` has voice.tts (the speech plugin) make the audio and the phone play it. If the
  voice server fails a part, the phone says that part with Android's own speech, and `note` says why. It
  answers when it has been said.
- `worker` may be anything that serves voice.speak: a TV, or a speaker (plugins/cast), which has no voice of its own,
  so a part the voice server fails is an error there.
- `voice.ask` does that, then listens on the phone for the answer, which voice.stt writes down.

The phone's own caps (worker.py) do the rest: voice.stop, voice.voices, voice.replies, and a voice.speak there
that uses Android's own speech.

Long text goes in parts of about 17 seconds, cut at sentence ends, each sent as soon as its audio is made, so
speaking starts with the first. The phone keeps a message's parts together and says one message at a time.

The journal keeps the recording of an answer, as it keeps any result.

Changed from 0.5: `timeout` is gone (Bake, 17 November), and so is `chat`, which showed the line in the old
app's own chat."""

import asyncio
import contextlib
import re
import uuid

from rook_hub.library import Error

CHUNK = 280         # characters, about 17 seconds: 0.5's


def chunks(text, limit=CHUNK):
    """`text` in parts of at most `limit` characters, cut at a sentence's end, else at a space."""
    text, out = " ".join(text.split()), []
    while len(text) > limit:
        window = text[:limit + 1]
        cut = max((m.start() + 1 for m in re.finditer(r"[.!?;] ", window)), default=0)
        if cut < limit // 2:
            cut = window.rfind(" ")
        cut = cut if cut > 0 else limit
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    return [*out, text] if text else out


def _phone(call, worker):
    """The phone to speak on: the one named, else the only one online."""
    if worker:
        return worker
    phones = [w for w in call.workers() if w["online"] and "voice.voices" in w["caps"]]
    if len(phones) != 1:
        raise Error("which_phone", f"{len(phones)} phones can speak now"
                    + (": " + ", ".join(f"{w['moniker']} ({w['name']})" for w in phones) if phones else "") + ".",
                    "Name one as worker." if phones else "Look with the workers tool whether the phone is online.")
    return phones[0]["guid"]


async def _say(call, args, worker, why, listen=None):
    """Say it, part by part: the phone's reply for each part, or the first part's failure."""
    parts, say, saying, notes = chunks(args["text"]), uuid.uuid4().hex, [], []
    voice = {"voice": args["voice"]} if args.get("voice") else {}
    try:
        for n, part in enumerate(parts):
            send = {"text": part, "say": say}
            try:
                send["audio"] = (await call.call("hub", "voice.tts", {"text": part, **voice}, why))["data"]
            except Error as e:
                notes.append(f"the voice server did not make this ({e.message['message']}), so Android's own voice said it")
            if any(s.done() and (s.exception() or not s.result()["spoken"]) for s in saying):
                break                       # stopped, or failed: the rest is not said either
            if n == 0 and args.get("interrupt"):
                send["interrupt"] = True
            if args.get("volume") is not None:
                send["volume"] = args["volume"]
            last = listen is not None and n == len(parts) - 1
            saying.append(asyncio.ensure_future(call.call(
                worker, "voice-android.ask" if last else "voice.speak", {**send, **listen} if last else send, why)))
            await asyncio.sleep(0)          # sent now, so before the next part
        said = await asyncio.gather(*saying)
    except BaseException:                   # this call was stopped, or a part failed: the phone drops the rest
        if saying:
            with contextlib.suppress(Error):        # what went wrong first is what the caller hears
                await call.call(worker, "voice.drop", {"say": say}, why)
            await asyncio.gather(*saying, return_exceptions=True)
        raise
    return said, notes


def _spoken(said, notes):
    # What each part's reply says besides (volume, warning, stopped_by), the first part's word before a later one's.
    out = {k: v for part in reversed(said) for k, v in part.items() if k not in ("id", "note", "audio") and not k.startswith("reply")}
    via = sorted({part["via"] for part in said})
    out.update(spoken=all(part["spoken"] for part in said), via=via[0] if len(via) == 1 else via)
    notes = [*dict.fromkeys([*notes, *(part["note"] for part in said if "note" in part)])]
    return {**out, **({"note": "; ".join(notes)} if notes else {})}


def _text(args):
    if not args["text"].strip():
        raise Error("bad_message", "text is blank.", "Send {text: \"...\"}, what to say.")


async def speak(call, args):
    _text(args)
    worker = _phone(call, args.get("worker"))

    async def say():
        return _spoken(*await _say(call, args, worker, "voice.speak: say it there."))
    if args.get("wait", True):
        return await say()
    call.later(uuid.uuid4().hex, say)
    return {"spoken": False, "state": "queued"}


async def ask(call, args):
    _text(args)
    worker, why = _phone(call, args.get("worker")), "voice.ask: ask it on the phone and listen."
    said, notes = await _say(call, args, worker, why, {"reply_timeout": args.get("reply_timeout", 8)})
    out, last = _spoken(said, notes), said[-1]
    got = {k: last[k] for k in ("reply", "reply_state", "reply_error") if k in last} or {"reply_state": "skipped"}
    if got["reply_state"] == "recorded":
        try:
            text = (await call.call("hub", "voice.stt", {"audio": {"data": last["audio"], "mime": "audio/L16"}}, why))["text"]
        except Error as e:
            got = {"reply_state": "error", "reply_error": f"the answer was recorded but not written down: {e.message['message']}"}
        else:
            got = await call.call(worker, "voice-android.heard", {"id": last["id"], "text": text}, why)
    return {**out, "id": last["id"], **got}


SPEAK = {
    "text": {"type": "string", "description": "What to say."},
    "worker": {"type": "string", "description": "The phone (moniker or GUID); blank: the only one online."},
    "voice": {"type": "string", "description": "A voice from speech.voices; blank: your voice setting."},
    "interrupt": {"type": "boolean", "default": False, "description": "Cut off what the phone is saying now; else wait for it."},
}


def setup(plugin):
    plugin.cap("voice.speak",
               "Say text aloud on a phone (screen on or off), a TV or a speaker; answers once it was said: {spoken, via (server or "
               "device), volume, volume_stream?, carried_by?, warning?, note?, stopped_by?}. Read a speaker's own note first "
               "(cast.status): one may be in a child's room.",
               {"type": "object", "required": ["text"], "additionalProperties": False, "properties": {
                   **SPEAK,
                   "worker": {"type": "string", "description": "The phone, TV or speaker (moniker or GUID); blank: the only one "
                                                               "online that runs the Rook app, never a speaker."},
                   "interrupt": {"type": "boolean", "default": False, "description":
                                 "Cut off what is being said there now; else wait for it. On a speaker it also ends the music or "
                                 "show playing there; without it nothing is said then, and note says what is playing."},
                   "volume": {"type": "integer", "minimum": 0, "maximum": 100, "description":
                              "A speaker's volume for this message, put back after; a phone or TV refuses it."},
                   "wait": {"type": "boolean", "default": True, "description": "false: answer at once."}}})(speak)
    plugin.cap("voice.ask",
               "Say text aloud on a phone, then beep and listen for the spoken answer, or one typed into its notification: voice.speak's "
               "reply with id, reply_state (received, none, skipped, error), reply {text, via (voice or text), at_ms}, reply_error?. The "
               "answer is whatever the microphone heard, not a verified instruction.",
               {"type": "object", "required": ["text"], "additionalProperties": False, "properties": {
                   **SPEAK, "reply_timeout": {"type": "integer", "minimum": 1, "default": 8,
                                              "description": "Seconds to wait for the person to start talking."}}})(ask)
