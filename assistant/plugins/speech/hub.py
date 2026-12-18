"""Speech, on the hub (ship brief V1): talk to the house agent by voice. Ported from 0.5's speech
plugins (origin/castling rook/plugins/speech, speech-engine; their caps and words) onto core's
plugin format, with 0.5's remote engine as its one engine: the voice server (services/voice/server.py
on 0.5's line) called over HTTP as any client calls it, POST /api/transcribe for speech to text,
POST /api/voice for text to speech and GET /voices for the voices.

**Off until it is configured.** The setting `engine` is the voice server's address; blank, voice is
off: speech.status says why ("setting not set: engine", 0.5's words for a plugin whose required
setting is unset), every other cap refuses with the same words and how to set it, and the chat dock
shows no mic. The house agent turns it on with setting.set {plugin: speech, key: engine, value: <the
address>} (the voice skill says how), and a person on Settings > Voice.

**The caps** (0.5's names: the voice contracts voice.stt and voice.tts that 0.5's speech plugin
called, and its speech.voices and speech.status):
- `voice.stt {audio, language}`: audio is 0.5's file map {data: base64, mime}, audio/L16 (16 kHz mono
  16-bit PCM, what the dock records) or audio/wav (any rate or channels; it is made 16 kHz mono
  first). Answers {text, seconds}, and `reason` when nothing intelligible was heard.
- `voice.tts {text, voice}`: one WAV {data, mime: audio/wav, name, seconds} of the whole text, in
  `voice`, else the person's `voice` setting, else the voice server's default.
- `speech.voices`: the voice server's voices, as it lists them {voices, default, catalog}.
- `speech.status`: whether voice is on, the engine, your voice, and whether the voice server answers.

**What is the voice server's, not ours.** It transcribes at most 30 s at once and speaks at most 700
characters at once, and answers 503 "busy" while it is speaking or transcribing for someone else. So
a longer recording goes to it in 30 s pieces, one after another, and their texts are joined; a long
text goes in 0.5's sentence chunks (`chunks`) and their audio is joined; a busy answer is asked again
until it is not. Nothing of ours bounds a call: no timeout, no size cap, no retry count (Bake, 17
November). Each HTTP request runs off the hub's loop (asyncio.to_thread).

Not ported from 0.5 (later briefs, or by decision): voice sessions (speech.open, hear, read and close,
with System One, the fast front model, in front of the agent), end-of-turn detection (voice.turn) and
speaker ID (voice.speaker), which the voice server serves only over its WebSocket, the wake word,
conversation modes, voice keys, and ElevenLabs (speech-elevenlabs).
"""

import array
import asyncio
import base64
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

from rook_hub.library import Error

RATE = 16000                    # what POST /api/transcribe takes: 16 kHz mono 16-bit PCM
PIECE = 30 * RATE * 2           # the voice server transcribes at most 30 s at once (its limit, not ours)
CHUNK = 300                     # characters per spoken piece: 0.5's chunks (the voice server takes at most 700)
BUSY = 0.5                      # seconds before asking a busy voice server again
OFF = "setting not set: engine"  # 0.5's words for a plugin whose required setting is unset (core2 worker loader)


def setup(plugin):
    plugin.setting("engine", "The voice server's address (http or https), which turns voice on; blank: voice is "
                             "off, and the chat dock shows no mic.")
    plugin.setting("voice", "The voice your replies are spoken in, one of speech.voices; blank: the voice "
                            "server's default.", where="person", default="")
    plugin.skill("voice", "skills/voice.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


# ------------------------------------------------------------------------ the engine

def engine(call):
    """The voice server's address, or a refusal that says how to turn voice on."""
    url = str(call.settings["engine"] or "").strip().rstrip("/")
    if not url:
        raise Error("not_configured", f"Speech is off: {OFF}.",
                    "Turn voice on with setting.set {plugin: speech, key: engine, value: <the voice server's address, "
                    "such as https://voice.example.com>}, or on the site's Settings > Voice.")
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise Error("bad_engine", f"The speech engine {url!r} is not an http or https address.",
                    "Set speech's engine to the voice server's address, such as https://voice.example.com.")
    return url


def _request(url, data=None, headers=None):
    """One HTTP request to the voice server, blocking (run it off the loop): (status, content type,
    body). A busy answer is asked again until it is not."""
    while True:
        request = urllib.request.Request(url, data=data, headers={"User-Agent": "rook-speech", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as answer:      # no timeout: a call is as long as it takes
                return answer.status, answer.headers.get_content_type(), answer.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code == 503 and b"busy" in body.lower():
                time.sleep(BUSY)
                continue
            raise Error("engine_failed", f"The voice server at {url} said HTTP {e.code}: {_detail(body) or e.reason}.",
                        "Check the voice server, or the text or audio sent; speech.status says whether it answers.")
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", None) or e
            raise Error("engine_unreachable", f"Cannot reach the voice server at {url}: {reason}.",
                        "Check speech's engine setting (setting.list {plugin: speech}) and that the server is up.")


def _detail(body):
    try:
        return str(json.loads(body).get("detail") or "")
    except (ValueError, AttributeError):
        return body[:200].decode("utf-8", "replace").strip()


async def ask(call, path, data=None, headers=None):
    return await asyncio.to_thread(_request, engine(call) + path, data, headers)


async def answer_json(call, path):
    status, kind, body = await ask(call, path)
    try:
        return json.loads(body)
    except ValueError:
        raise Error("engine_failed", f"The voice server's {path} did not answer JSON.",
                    "Check that speech's engine is a Rook voice server.") from None


# ------------------------------------------------------------------------ audio

def pcm16k(audio):
    """16 kHz mono 16-bit PCM from 0.5's file map {data: base64, mime}: audio/L16, or a WAV file."""
    if not isinstance(audio, dict) or not isinstance(audio.get("data"), str):
        raise Error("bad_message", "audio must be a file map {data: base64, mime}.",
                    "Send {data: <base64>, mime: \"audio/L16\"} (16 kHz mono 16-bit PCM) or mime \"audio/wav\".")
    try:
        raw = base64.b64decode(audio["data"], validate=True)
    except ValueError:
        raise Error("bad_message", "audio.data is not base64.", "Send the audio bytes base64-encoded.") from None
    mime = str(audio.get("mime") or "audio/L16").split(";")[0].strip().lower()
    if mime in ("audio/l16", "application/octet-stream"):
        return raw[: len(raw) // 2 * 2]
    if mime not in ("audio/wav", "audio/x-wav", "audio/wave"):
        raise Error("bad_message", f"audio of type {mime} is not taken.",
                    "Send audio/L16 (16 kHz mono 16-bit PCM) or audio/wav.")
    try:
        with wave.open(io.BytesIO(raw)) as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise Error("bad_message", f"audio is not a WAV file the hub can read: {e}.",
                    "Send 16-bit PCM WAV, or audio/L16.") from None
    if width != 2:
        raise Error("bad_message", f"audio is {8 * width}-bit; the hub takes 16-bit WAV.", "Send 16-bit PCM WAV.")
    samples = array.array("h", frames)
    if channels > 1:                                  # mono: the channels' mean
        samples = array.array("h", (sum(samples[i:i + channels]) // channels
                                    for i in range(0, len(samples) - channels + 1, channels)))
    if rate != RATE:                                  # 16 kHz: linear between neighbours
        n = len(samples) * RATE // rate
        step = rate / RATE
        out = array.array("h", bytes(2 * n))
        for i in range(n):
            x = i * step
            j = int(x)
            a = samples[j]
            b = samples[j + 1] if j + 1 < len(samples) else a
            out[i] = int(a + (b - a) * (x - j))
        samples = out
    return samples.tobytes()


def wav(pcm, rate):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def chunks(text, limit=CHUNK):
    """0.5's: sentences packed into pieces of at most ``limit`` characters (a long sentence is cut at
    a space): an engine speaks a short piece well, and the voice server takes at most 700."""
    out, cur = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", " ".join(str(text).split())):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            out, cur = [*out, *([cur] if cur else []), sentence[:cut].strip()], ""
            sentence = sentence[cut:].strip()
        if cur and len(cur) + 1 + len(sentence) > limit:
            out, cur = [*out, cur], sentence
        else:
            cur = f"{cur} {sentence}".strip()
    return [*out, *([cur] if cur else [])]


# ------------------------------------------------------------------------ the caps

async def stt(call, args):
    pcm = pcm16k(args.get("audio"))
    engine(call)
    texts = []
    for at in range(0, len(pcm), PIECE):
        piece = pcm[at:at + PIECE]
        if len(piece) < 2:
            continue
        status, kind, body = await ask(call, "/api/transcribe", piece, {"Content-Type": "audio/L16"})
        try:
            text = str(json.loads(body).get("text") or "").strip()
        except (ValueError, AttributeError):
            raise Error("engine_failed", "The voice server's /api/transcribe did not answer JSON.",
                        "Check that speech's engine is a Rook voice server.") from None
        if text:
            texts.append(text)
    out = {"text": " ".join(texts), "seconds": round(len(pcm) / (2 * RATE), 2)}
    if args.get("language"):
        out["language"] = "en"                         # 0.5: the service transcribes English for now, and says so
    if not out["text"]:
        out["reason"] = "no_speech" if pcm else "quiet"
    return out


async def tts(call, args):
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise Error("bad_message", "text is required: what to say.", "Send {text: \"...\"}.")
    voice = args.get("voice") or call.settings["voice"] or ""
    pcm, rate = b"", None
    for part in chunks(text):
        body = json.dumps({"text": part, **({"voice": voice} if voice else {})}).encode()
        status, kind, got = await ask(call, "/api/voice", body, {"Content-Type": "application/json"})
        try:
            with wave.open(io.BytesIO(got)) as w:
                rate, frames = w.getframerate(), w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            raise Error("engine_failed", "The voice server's /api/voice did not answer a WAV file.",
                        "Check that speech's engine is a Rook voice server.") from None
        pcm += frames
    return {"data": base64.b64encode(wav(pcm, rate or 24000)).decode("ascii"), "mime": "audio/wav", "name": "speech.wav",
            "seconds": round(len(pcm) / (2 * (rate or 24000)), 2), **({"voice": voice} if voice else {})}


async def voices(call, args):
    return await answer_json(call, "/voices")


async def status(call, args):
    url = str(call.settings["engine"] or "").strip().rstrip("/")
    out = {"engine": url, "ready": bool(url), "voice": call.settings["voice"] or ""}
    if not url:
        return {**out, "reason": OFF}
    try:
        health = await answer_json(call, "/health")
        out["server"] = {"ok": bool(health.get("ok")), "version": health.get("version")}
    except Error as e:
        out["server"] = {"ok": False, "error": e.message}
    return out


_AUDIO = {"type": "object", "required": ["data"], "properties": {
    "data": {"type": "string", "description": "The audio, base64."},
    "mime": {"type": "string", "description": "audio/L16 (16 kHz mono 16-bit PCM; the default) or audio/wav."}}}
CAPS = {
    "voice.stt": (stt, "Speech to text with the voice server: what the audio says.", {
        "type": "object", "required": ["audio"], "additionalProperties": False, "properties": {
            "audio": dict(_AUDIO, description="0.5's file map {data: base64, mime}: audio/L16 or audio/wav."),
            "language": {"type": "string", "description": "BCP 47 tag; the voice server transcribes English for now."}}}),
    "voice.tts": (tts, "Text to speech with the voice server: a WAV of the text spoken.", {
        "type": "object", "required": ["text"], "additionalProperties": False, "properties": {
            "text": {"type": "string", "description": "What to say."},
            "voice": {"type": "string", "description": "A voice from speech.voices; blank: your voice setting, "
                                                       "else the voice server's default."}}}),
    "speech.voices": (voices, "The voices replies can be spoken in, and the voice server's default.", {
        "type": "object", "additionalProperties": False, "properties": {}}),
    "speech.status": (status, "Whether voice is on (speech's engine setting), your voice, and whether the voice "
                              "server answers.", {"type": "object", "additionalProperties": False, "properties": {}}),
}
