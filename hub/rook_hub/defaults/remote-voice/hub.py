"""Remote voice, on the hub (cutover brief G6; gap 6 in docs/cutover-gaps.md): talk to the house agent with
a Rook remote's Assistant key; what it heard and the answer come back on the remote's screen. Ported from
live's remote-voice plugin (origin/live rook/plugins/remote-voice, 0.5.1): its cap, its argument, its
settings and its words.

**What the remote sends** (live's firmware-remote, unchanged): the Bluetooth remote paired to it has the
microphone. While someone speaks, the remote sends what it hears as `remote.voice.part` events {id, seq,
data: base64}; when they stop, one `remote.voice` event {id, parts, codec, bytes, ms}. The audio is
Google's voice-over-BLE frames (ATVV 0.4): 134 bytes each, a 6-byte head (sequence 2, remote id 1, the
ADPCM predictor 2 and step index 1) and 256 samples of 4-bit IMA ADPCM at 8 kHz (`adpcm8k`) or 16 kHz
(`adpcm16k`). Each frame carries its own decoder state, so a lost frame costs only itself.

**How the hub hears it.** A job on `remote.voice` calls hub `remote-voice.hear` (live's job, which the
cutover import brings over). Live's jobs handed the cap the event that fired them, as `event`; a job here
makes its call with fixed arguments, and a hub plugin cannot watch the bus. But the hub journals every
event before it starts the jobs it matches, so the parts and the `remote.voice` event are in the journal
when the job's call starts. `remote-voice.hear` with no `event` takes the newest `remote.voice` in the journal
that no earlier call has taken; with `event` (live's argument) it takes that one. Either way it finds the
parts in the journal by the utterance's id. It reads the journal as core's own health history does: a
read-only connection of its own, in a thread, so a long look never holds up the hub.

Then, as live did: the frames are decoded to 16-bit PCM (8 kHz made 16 kHz), the utterance is heard, and
what was heard and the answer are written on the remote's screen. The last utterance is kept in this
plugin's data folder (last.raw, last.wav, last.json) to look at when something goes wrong; `replay` in
the event's payload hears it again.

**Hearing** (live's settings): `voice_url` set, the voice server's POST /api/transcribe hears it, the way
the phone app asks it (audio/L16, 16 kHz; the server signs its own certificate, so it is not checked);
`voice_token`, the name of a hub secret, is its bearer key when it wants one. `voice_via`, a worker on the
voice server's network, asks it instead when the hub cannot reach it: the hub hands that worker the audio
on `shell.exec`'s standard input and it posts it (python3). Live's worker fetched the audio from the hub
by an address that answered once (`hub_url`): here no hub plugin serves an address, and a call's
arguments are not journaled, so the audio rides in the call and `hub_url` is not needed. `voice_url`
blank: the speech plugin's `voice.stt` hears it (live: "the band's own speech-to-text"). The voice server
takes at most 30 s at once (its limit, not ours), so a longer utterance goes in 30 s pieces and their
words are joined, as the speech plugin does.

**The answer.** Live put the words into a voice session (speech.hear, with its fast front model) and read
the agent's reply from it. Rook Core has no voice sessions (the speech plugin left them out), so the words
go to the house agent as a message, `agent.chat.send {agent, text, wait}`, as whoever the job runs as: the
remote's words and the reply are in that person's conversation with the house agent. The setting `agent`
names the agent (blank: house).

**The screen.** Each line goes to the remote as `remote.chat {who, text}` (you, agent or note), live's
conversation view; a remote whose firmware has no `remote.chat` (Rook Core's firmware has `remote.display`
only) gets plain text with `remote.display {text, seconds}` from then on, as live did for older remotes.
A remote that has gone away misses the line; the call goes on.
"""

import asyncio
import base64
import io
import json
import sqlite3
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

from rook_hub.library import Error

FRAME, HEAD = 134, 6
RATE = 16000                    # what the voice server's /api/transcribe takes: 16 kHz mono 16-bit PCM
PIECE = 30 * RATE * 2           # the voice server hears at most 30 s at once (its limit, not ours)
STEPS = (7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80,
         88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
         598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749,
         3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635,
         13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767)
INDEX = (-1, -1, -1, -1, 2, 4, 6, 8)

TAKEN: set[int] = set()         # journal entries of remote.voice events a call has taken, since the hub started
PLAIN: set[str] = set()         # remotes whose firmware has no conversation view (remote.chat): plain text for them


def setup(plugin):
    plugin.setting("agent", "The agent the remote talks to; blank: the house agent.", default="")
    plugin.setting("voice_url", "A voice server to do the hearing (its POST /api/transcribe, as the phone app uses "
                                "it), e.g. https://kaiju:8900. Blank: the speech plugin's speech-to-text (voice.stt).",
                   default="")
    plugin.setting("voice_token", "That server's key, when it wants one: the name of a hub secret that holds it "
                                  "(secret.create), never the key itself.", default="")
    plugin.setting("voice_via", "A worker on the voice server's network to ask it from, when the hub itself can't "
                                "reach it: the hub hands it the audio and it posts it (shell.exec, python3). "
                                "Blank: straight from the hub.", default="")
    plugin.cap("remote-voice.hear", HEAR_DOC, HEAR_SCHEMA)(hear)


HEAR_DOC = ("One utterance from a remote, heard and answered by the house agent, both shown on the remote's "
            "screen; a job on remote.voice calls it. Answers {heard, reply, audio}.")
HEAR_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "event": {"type": "object", "description": "{name, payload}: the remote.voice event to hear (live's "
                                               "argument). None: the newest one not heard yet."}}}


# ------------------------------------------------------------------------ the audio

def _nibbles(data, pred, index):
    """IMA ADPCM to samples: the high nibble of each byte first (checked on a real remote by live: decoded
    that way, every frame ends on exactly the state the next one's head gives)."""
    out = []
    for b in data:
        for n in (b >> 4, b & 15):
            step = STEPS[index]
            diff = step >> 3
            if n & 4:
                diff += step
            if n & 2:
                diff += step >> 1
            if n & 1:
                diff += step >> 2
            pred = max(-32768, min(32767, pred - diff if n & 8 else pred + diff))
            index = max(0, min(88, index + INDEX[n & 7]))
            out.append(pred)
    return out


def _frames(raw):
    """The 134-byte frames in raw. Frames follow one another with rising sequence numbers and a step
    index of at most 88; where that breaks (a notification was lost, or junk leads), it picks up at the
    offset from which the longest run of frames starts."""
    def run(at):
        n, want = 0, None
        while at + FRAME <= len(raw):
            seq = struct.unpack_from(">H", raw, at)[0]
            if raw[at + 5] > 88 or (want is not None and seq != want):
                break
            n, want, at = n + 1, (seq + 1) % 65536, at + FRAME
        return n

    frames, skipped, at = [], 0, 0
    while at + FRAME <= len(raw):
        start = max(range(at, min(at + FRAME, len(raw) - FRAME + 1)), key=lambda o: (run(o), -o))
        n = run(start)
        if not n:
            break
        skipped += start - at
        frames += [raw[start + i * FRAME:start + (i + 1) * FRAME] for i in range(n)]
        at = start + n * FRAME
    return frames, skipped


def decode(raw):
    """ATVV frames to 16-bit samples, and what was found: (samples, {bytes, frames, skipped, peak})."""
    frames, skipped = _frames(raw)
    info = {"bytes": len(raw), "frames": len(frames), "skipped": skipped}
    pcm = []
    for f in frames:
        pcm += _nibbles(f[HEAD:], struct.unpack_from(">h", f, 3)[0], f[5])
    if pcm:
        info["peak"] = max(abs(x) for x in pcm)
    return pcm, info


def to_16k(pcm):
    """8 kHz to the 16 kHz the speech engines take: each sample, then the midpoint to the next."""
    out = []
    for i, s in enumerate(pcm):
        out.append(s)
        out.append((s + pcm[i + 1]) // 2 if i + 1 < len(pcm) else s)
    return out


def wav_bytes(pcm, rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(pcm)}h", *pcm))
    return buf.getvalue()


# ------------------------------------------------------------------------ the utterance, from the journal

def _read(hub, sql, params, scan=None):
    """One read of the hub's journal on a read-only connection of its own, run in a thread (as core's
    health history reads it: the database is in WAL mode, so this never waits on the hub or holds it up).
    `scan(rows)` takes the rows as they come and says what to keep; without it, all of them."""
    db = sqlite3.connect(hub.state_dir.resolve().as_uri() + "/hub.db?mode=ro", uri=True)
    try:
        rows = db.execute(sql, params)
        return scan(rows) if scan else rows.fetchall()
    finally:
        db.close()


NEWEST = ("SELECT id, result FROM journal WHERE kind = 'event' AND json_extract(result, '$.event') = 'remote.voice' "
          "ORDER BY id DESC LIMIT ?")


async def _newest(call):
    """The newest remote.voice event in the journal that no call has taken since the hub started, taken
    now: (journal id, payload), or None. A job's call starts just after its event is journaled, so it is
    the newest; two utterances at once are each heard by one of the two calls."""
    want = len(TAKEN) + 1               # one of these many newest is not taken, unless there are fewer
    while True:
        rows = await asyncio.to_thread(_read, call._hub, NEWEST, (want,))
        for entry, result in rows:
            if entry not in TAKEN:          # checked and taken on the hub's loop: no two calls take one
                TAKEN.add(entry)
                return entry, json.loads(result).get("payload") or {}
        if len(rows) < want:
            return None
        want *= 2


def _parts(hub, uid, before, remote):
    """The parts of utterance `uid`: {seq: base64 data}, from the events journaled before entry `before`.
    It looks back from there and stops at the utterance's first part (they are journaled in order) or at
    the remote's utterance before; a remote whose first part was lost and that has spoken no utterance
    before is looked for back to the journal's start, in this thread, holding nothing up."""
    def scan(rows):
        got = {}
        for _, result in rows:
            event = json.loads(result)
            name, payload = event.get("event"), event.get("payload") or {}
            if name == "remote.voice.part" and str(payload.get("id")) == uid:
                seq = payload.get("seq") if isinstance(payload.get("seq"), int) else 0
                got.setdefault(seq, payload.get("data") or "")
                if seq == 0:
                    break
            elif name == "remote.voice" and payload.get("worker") == remote and str(payload.get("id")) != uid:
                break
        return got
    return _read(hub, "SELECT id, result FROM journal WHERE kind = 'event' AND id < ? ORDER BY id DESC",
                 (before,), scan)


def _named(call, named):
    """The moniker of the one worker called `named` (GUID, moniker or name), or None."""
    found = [w for w in call.workers() if named in (w["guid"], w["moniker"])] or \
            [w for w in call.workers() if w["name"] == named]
    return found[0]["moniker"] if len(found) == 1 else None


def _remote(call, payload):
    """The remote's moniker: the event names it (worker_moniker, as the hub adds it to a worker's event)
    or, in live's event, by its name (worker)."""
    if payload.get("worker_moniker"):
        return payload["worker_moniker"]
    named = payload.get("worker")
    if not named:
        raise Error("bad_message", "The remote.voice event names no worker.",
                    "Give the event as the remote sent it: its payload names the remote.")
    moniker = _named(call, named)
    if moniker is None:
        raise Error("unknown_worker", f"The remote.voice event names {named!r}, which is not one worker here.",
                    "List the workers and give the event the remote's moniker.")
    return moniker


# ------------------------------------------------------------------------ hearing

def _server(url):
    base = url.strip().rstrip("/")
    for was, now in (("wss://", "https://"), ("ws://", "http://")):
        if base.startswith(was):
            base = now + base[len(was):]
    if base.endswith("/ws"):
        base = base[:-3]
    return base + "/api/transcribe"


def _token(call):
    """The voice server's key, from the hub secret voice_token names ("" when it names none)."""
    name = str(call.settings["voice_token"] or "").strip().removeprefix("secret:")
    if not name:
        return ""
    reference = "secret:" + name
    try:
        value = call._hub.vault.substitute({"key": reference}, "hub")["key"]
    except Error:
        value = reference
    if value == reference:      # never echo it: it may be a key put there by mistake
        raise Error("bad_setting", "remote-voice's voice_token names no hub secret.",
                    "Keep the voice server's key in the vault (secret.create, hub scope) and set voice_token to "
                    "its name.")
    return value


def _post(url, token, pcm):
    """The voice server's words for 16 kHz PCM, 30 s at a time (blocking: run it off the loop)."""
    tls = ssl.create_default_context()
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    headers = {"Content-Type": "audio/L16", "User-Agent": "rook-remote-voice",
               **({"Authorization": f"Bearer {token}"} if token else {})}
    texts = []
    for at in range(0, len(pcm), PIECE):
        request = urllib.request.Request(url, data=pcm[at:at + PIECE], method="POST", headers=headers)
        with urllib.request.urlopen(request, context=tls) as answer:
            text = str(json.loads(answer.read()).get("text") or "").strip()
        if text:
            texts.append(text)
    return " ".join(texts)


# Run on the voice_via worker: the audio (16 kHz PCM, base64) on standard input, the voice server's
# address and its key as arguments; it prints {"text": ...}. The same requests as _post above.
AWAY = r'''
import base64, json, ssl, sys, urllib.request
url, token = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else ""
pcm = base64.b64decode(sys.stdin.read())
tls = ssl.create_default_context()
tls.check_hostname = False
tls.verify_mode = ssl.CERT_NONE
headers = {"Content-Type": "audio/L16", "User-Agent": "rook-remote-voice"}
if token:
    headers["Authorization"] = "Bearer " + token
texts = []
for at in range(0, len(pcm), %d):
    req = urllib.request.Request(url, data=pcm[at:at + %d], method="POST", headers=headers)
    with urllib.request.urlopen(req, context=tls) as r:
        text = str(json.loads(r.read()).get("text") or "").strip()
    if text:
        texts.append(text)
print(json.dumps({"text": " ".join(texts)}))
''' % (PIECE, PIECE)


async def transcribe(call, pcm):
    """What the voice server hears in 16 kHz PCM (bytes): from the hub, or from the voice_via worker."""
    url, via = _server(call.settings["voice_url"]), str(call.settings["voice_via"] or "").strip()
    token = _token(call)
    if not via:
        return await asyncio.to_thread(_post, url, token, pcm)
    worker = _named(call, via)
    if worker is None:
        raise Error("bad_setting", f"remote-voice's voice_via names {via!r}, which is not one worker here.",
                    "Set voice_via to the moniker of the worker on the voice server's network.")
    got = await call.call(worker, "shell.exec", {
        "argv": ["python3", "-c", AWAY, url, *([token] if token else [])],
        "stdin": base64.b64encode(pcm).decode("ascii")}, f"Remote voice: {worker} asks the voice server what was said.")
    if got.get("code") != 0:
        raise ValueError(str(got.get("stderr") or "").strip()[-200:] or f"exit {got.get('code')}")
    return str(json.loads(got.get("stdout") or "{}").get("text") or "").strip()


# ------------------------------------------------------------------------ the screen

async def _show(call, remote, text, hold=60, who="note"):
    """One more line of the conversation on the remote's screen: what the person said (who you), what the
    agent said (agent), or a note about it. A remote whose firmware has no conversation view gets it as
    plain text for `hold` seconds."""
    why = f"Remote voice: a line on {remote}'s screen."
    if remote not in PLAIN:
        try:
            await call.call(remote, "remote.chat", {"who": who, "text": text[:700]}, why)
            return
        except Error as e:
            if e.message["code"] != "unknown_cap":
                return                   # the remote went away: there is nothing to show it on
            PLAIN.add(remote)            # an older remote, or Rook Core's firmware: say it the plain way, now
    shown = f"> {text}" if who == "you" else text
    try:
        await call.call(remote, "remote.display", {"text": shown[:6000], "seconds": hold}, why)
    except Error:
        pass


# ------------------------------------------------------------------------ the cap

async def hear(call, args):
    event = args.get("event")
    if event is not None:
        payload, before = (event.get("payload") or {}) if isinstance(event, dict) else {}, sys.maxsize
    else:
        newest = await _newest(call)
        if newest is None:
            raise Error("no_utterance", "No remote has sent anything to hear (no remote.voice event in the journal).",
                        "A remote sends remote.voice when someone lets go of its Assistant key; a job on that event "
                        "calls remote-voice.hear.")
        before, payload = newest
    remote = _remote(call, payload)
    uid = str(payload.get("id"))
    raw, parts = None, {}
    if payload.get("replay") and (call.data / "last.raw").is_file():     # the utterance before, again (to test with)
        raw = (call.data / "last.raw").read_bytes()
    else:
        guid = next((w["guid"] for w in call.workers() if w["moniker"] == remote), None)
        parts = await asyncio.to_thread(_parts, call._hub, uid, before, guid)
        if parts:
            raw = b"".join(base64.b64decode(parts[k]) for k in sorted(parts))
    if not raw:
        await _show(call, remote, "The audio didn't arrive", 6)
        raise Error("no_audio", f"No audio arrived for utterance {uid}.",
                    "Check that the remote's remote.voice.part events reach the hub (the journal), then speak again.")
    t_start = time.monotonic()
    rate = 16000 if payload.get("codec") == "adpcm16k" else 8000
    pcm, info = decode(raw)
    info.update(parts=len(parts), of=payload.get("parts"), rate=rate,
                seconds=round(len(pcm) / rate, 2))
    try:                                 # the last utterance, kept to look at when it goes wrong
        (call.data / "last.raw").write_bytes(raw)
        if pcm:
            (call.data / "last.wav").write_bytes(wav_bytes(pcm, rate))
            (call.data / "last.json").write_text(json.dumps(info))
    except OSError:
        pass
    if len(pcm) < rate // 4:
        await _show(call, remote, "Heard nothing", 6)
        return {"heard": "", "reply": "", "audio": info}
    if rate == 8000:
        pcm = to_16k(pcm)
    audio = struct.pack(f"<{len(pcm)}h", *pcm)
    t0 = time.monotonic()
    if call.settings["voice_url"]:       # a voice server hears it (as the phone app does)
        try:
            heard = await transcribe(call, audio)
        except (OSError, ValueError, urllib.error.URLError, Error) as e:
            await _show(call, remote, "The voice server didn't answer", 8)
            detail = e.message["message"] if isinstance(e, Error) else f"{type(e).__name__}: {e}"
            raise Error("voice_failed", f"The voice server did not hear it: {detail}",
                        "Check remote-voice's voice_url and voice_via settings and that the voice server is up.") from None
        info["heard_by"] = "voice server"
    else:                                # the speech plugin's speech-to-text
        try:
            got = await call.call("hub", "voice.stt", {"audio": {"data": base64.b64encode(wav_bytes(pcm, RATE)).decode(),
                                                                  "mime": "audio/wav"}},
                                  f"Remote voice: what was said into {remote}.")
        except Error as e:
            await _show(call, remote, "The hub has no speech-to-text yet" if e.message["code"] == "not_configured"
                        else "That didn't work", 8)
            raise
        heard = str(got.get("text") or "").strip()
        info["heard_by"] = "voice.stt"
    info["stt_seconds"] = round(time.monotonic() - t0, 1)
    if not heard:
        await _show(call, remote, "Didn't catch that", 6)
        return {"heard": "", "reply": "", "audio": info}
    await _show(call, remote, heard, 60, "you")
    agent = str(call.settings["agent"] or "").strip() or "house"
    try:
        said = await call.call("hub", "agent.chat.send", {"agent": agent, "text": heard, "wait": True},
                               f"Remote voice: what was said into {remote}.")
    except Error:
        await _show(call, remote, "That didn't work", 8)
        raise
    reply = str(said.get("text") or "").strip()
    info["to_reply_seconds"] = round(time.monotonic() - t_start, 1)
    await _show(call, remote, reply or "(no answer yet)", 120 if reply else 8, "agent" if reply else "note")
    return {"heard": heard, "reply": reply, "audio": info}
