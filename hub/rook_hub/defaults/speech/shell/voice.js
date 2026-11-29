// Voice in the chat dock (ship briefs V1, V2): a mic beside Send while speech has an engine. Tap it,
// speak, tap it again (V2: a toggle, not a hold): the recording (16 kHz mono 16-bit PCM, 0.5's
// audio/L16) goes to voice.stt, and what was heard is sent to the agent as the person's message, through the dock's own say(), with
// 0.5's note that it was spoken and the reply is read aloud. Replies that come while the person is
// talking by voice are read aloud with voice.tts, a few sentences at a time (0.5's chunks), the next
// asked for while one plays; Stop, a new recording or a typed message ends it. Typed chat is as it
// was. A shell part of the speech plugin: a classic script loaded after the agents plugin's dock.js,
// whose globals it uses ($, el, call, say, bubble, addRow, dockHooks). No dock, or no engine: nothing.
//
// The recorder is 0.5's (origin/castling rook/web/voice.js, record()), without its time limit: a
// recording runs until the person taps the mic again, and nothing else ends it.
"use strict";

const VOICE_RATE = 16000;
const VOICE_CHUNK = 300;          // characters per spoken piece, as the hub's chunks
// 0.5's words for a spoken message (rook/plugins/speech/scripts/speech.py, SPOKEN), as the dock's note.
const VOICE_NOTE = "(Spoken, in a voice session.) Your reply is read aloud: a few plain spoken sentences, " +
  "no markdown, lists or links.";
const MIC_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-2.08A7 7 0 0 0 19 12h-2z"/></svg>';

// The voice state; window.rookVoice for a look from the console (and the proof): `t` holds the
// last spoken turn's times (performance.now() ms), `clips` the last reply's audio (base64 WAV).
const voice = { on: false, armed: false, rec: null, gen: 0, audio: null, done: null, t: {}, clips: [] };
window.rookVoice = voice;

// The mic's look and its label, which says what a tap does now: idle, "Tap to talk"; recording
// (pressed), "Recording: tap to send"; while what was said is being heard, a tap starts another.
function micState(state) {
  const mic = $("#dock-mic");
  if (!mic) return;
  mic.dataset.state = state;
  mic.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
  mic.title = { listening: "Recording: tap to send", hearing: "Hearing what you said… (tap to talk again)" }[state] || "Tap to talk";
  mic.setAttribute("aria-label", mic.title);
}

// A tap (or Space or Enter on the focused mic): starts a recording, or stops the one running and
// sends what was heard.
function micTap() {
  if (voice.rec) micStop(); else micStart();
}

// Whether speech has an engine now (speech.status): the mic shows only then.
async function voiceCheck() {
  let ready = false;
  try { ready = !!(await call("speech.status", {}, "The chat dock: whether voice is on.")).ready; } catch (x) { /* no speech: off */ }
  voice.on = ready;
  const mic = $("#dock-mic");
  if (mic) mic.hidden = !ready;
  if (!ready) hush();
}

// -- recording -------------------------------------------------------------------

async function micStart() {
  if (voice.rec) return;
  hush();                                     // speaking over a reply ends it (0.5: barge-in is local)
  const rec = voice.rec = { stopped: false, chunks: [], total: 0 };
  micState("listening");
  try {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)
      throw Object.assign(new Error("This browser cannot record here (it needs https, or localhost)."), { plain: true });
    rec.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    try { rec.ctx = new AudioContext({ sampleRate: VOICE_RATE }); } catch (x) { rec.ctx = new AudioContext(); }
    await rec.ctx.resume();
  } catch (x) {
    if (rec.stream) rec.stream.getTracks().forEach((t) => t.stop());
    voice.rec = null;
    micState("");
    bubble("bad", x.name === "NotAllowedError" ? "The microphone was not allowed." : x.plain ? x.message : "Could not start recording: " + x.message);
    return;
  }
  rec.src = rec.ctx.createMediaStreamSource(rec.stream);
  rec.node = rec.ctx.createScriptProcessor(4096, 1, 1);
  rec.node.onaudioprocess = (e) => {
    const x = e.inputBuffer.getChannelData(0);
    rec.chunks.push(new Float32Array(x));
    rec.total += x.length;
  };
  rec.src.connect(rec.node);
  rec.node.connect(rec.ctx.destination);
  if (rec.stopped) micStop();                 // tapped again while the mic was starting
}

async function micStop() {
  const rec = voice.rec;
  if (!rec) return;
  rec.stopped = true;
  if (!rec.node) return;                      // still starting: micStart ends it
  voice.rec = null;
  voice.t = { stopped: performance.now() };     // the tap that ended the recording
  rec.node.disconnect();
  rec.src.disconnect();
  rec.stream.getTracks().forEach((t) => t.stop());
  const rate = rec.ctx.sampleRate;
  rec.ctx.close();
  const flat = new Float32Array(rec.total);
  let o = 0;
  for (const c of rec.chunks) { flat.set(c, o); o += c.length; }
  const pcm = toPcm16(rate === VOICE_RATE ? flat : resample(flat, rate, VOICE_RATE));
  micState("hearing");
  try {
    const got = await call("voice.stt", { audio: { data: b64(pcm), mime: "audio/L16" } }, "What the person said into the chat dock's mic.");
    voice.t.heard = performance.now();
    if (!got.text) {
      addRow(el("div", { className: "msg aside" }, "Nothing was heard: tap the mic, speak, then tap it again."));
      return;
    }
    voice.armed = true;
    voice.t.said = got.text;
    await say(got.text, false, null, VOICE_NOTE);
    voice.t.sent = performance.now();
  } catch (x) {
    bubble("bad", x.message);
  } finally {
    if (!voice.rec) micState("");             // unless a tap has started the next recording meanwhile
  }
}

function resample(x, from, to) {
  const n = Math.floor(x.length * to / from), out = new Float32Array(n);
  for (let i = 0; i < n; i++) out[i] = x[Math.min(x.length - 1, Math.floor(i * from / to))];
  return out;
}
function toPcm16(x) {
  const out = new Int16Array(x.length);
  for (let i = 0; i < x.length; i++) { const v = Math.max(-1, Math.min(1, x[i])); out[i] = v < 0 ? v * 0x8000 : v * 0x7fff; }
  return out;
}
function b64(pcm) {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

// -- speaking --------------------------------------------------------------------

// What a reply sounds like: its words, without the chat markup, code, links or markdown marks.
function spokenText(text) {
  return String(text || "").replace(/\[\[[^\]]*\]\]/g, " ").replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]*)`/g, "$1").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/https?:\/\/\S+/g, " ")
    .replace(/[*_#>|~]/g, "").replace(/\s+/g, " ").trim();
}

// The hub's chunks (0.5's): sentences packed into pieces of at most `limit` characters.
function voiceChunks(text, limit = VOICE_CHUNK) {
  const out = [];
  let cur = "";
  for (let sentence of text.split(/(?<=[.!?])\s+/)) {
    while (sentence.length > limit) {
      let cut = sentence.lastIndexOf(" ", limit);
      cut = cut > 0 ? cut : limit;
      if (cur) out.push(cur);
      cur = "";
      out.push(sentence.slice(0, cut).trim());
      sentence = sentence.slice(cut).trim();
    }
    if (cur && cur.length + 1 + sentence.length > limit) { out.push(cur); cur = sentence; }
    else cur = (cur + " " + sentence).trim();
  }
  if (cur) out.push(cur);
  return out;
}

function clip(text) {
  const p = call("voice.tts", { text }, "Reading the agent's reply aloud in the chat dock.");
  p.catch(() => {});                          // seen where it is awaited
  return p;
}

async function speakReply(text) {
  hush();
  const gen = voice.gen, parts = voiceChunks(spokenText(text));
  if (!parts.length) return;
  voice.clips = [];
  $("#dock-hush").hidden = false;
  let next = clip(parts[0]);
  for (let i = 0; i < parts.length; i++) {
    let got;
    try { got = await next; } catch (x) {
      if (gen === voice.gen) bubble("bad", "The reply could not be read aloud: " + x.message);
      break;
    }
    if (gen !== voice.gen) return;
    if (i + 1 < parts.length) next = clip(parts[i + 1]);
    voice.clips.push(got.data);
    await play(got.data, gen);
    if (gen !== voice.gen) return;
  }
  if (gen === voice.gen) $("#dock-hush").hidden = true;
}

function play(data, gen) {
  return new Promise((done) => {
    const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
    const a = voice.audio = new Audio(url);
    const end = () => { URL.revokeObjectURL(url); if (voice.audio === a) voice.audio = null; voice.done = null; done(); };
    voice.done = end;
    a.onplaying = () => {
      if (voice.t.stopped && !voice.t.audio) {
        voice.t.audio = performance.now();
        const t = voice.t, ms = (x) => x ? Math.round(x - t.stopped) + " ms" : "-";
        console.log(`[voice] from the stopping tap: heard ${ms(t.heard)}, sent ${ms(t.sent)}, reply ${ms(t.reply)}, first audio ${ms(t.audio)}`);
      }
    };
    a.onended = a.onerror = end;
    a.play().catch((x) => {
      if (gen === voice.gen) bubble("bad", "The browser would not play the reply aloud: " + x.message);
      end();
    });
  });
}

// Stop: what is being read aloud ends, and the rest of it is not asked for.
function hush() {
  voice.gen++;
  if (voice.audio) voice.audio.pause();
  if (voice.done) voice.done();
  const b = $("#dock-hush");
  if (b) b.hidden = true;
}

// -- wiring ------------------------------------------------------------------------

function mountMic() {
  const form = $("#dock-form");
  const mic = el("button", { type: "button", id: "dock-mic", hidden: true });
  mic.innerHTML = MIC_SVG;
  form.insertBefore(mic, form.querySelector("button"));
  micState("");
  const stop = el("button", { type: "button", id: "dock-hush", hidden: true, title: "Stop reading the reply aloud" }, "Stop");
  form.before(stop);
  stop.onclick = hush;
  // A button's click is a tap, a click, and Space or Enter on it while focused: one press, one
  // toggle. A key held down repeats; its repeats are not presses.
  mic.addEventListener("click", (e) => { e.preventDefault(); micTap(); });
  mic.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && e.repeat) e.preventDefault(); });
  mic.addEventListener("contextmenu", (e) => e.preventDefault());       // a long press on a phone
  form.addEventListener("submit", () => { voice.armed = false; hush(); });    // typed: replies are not read aloud
  dockHooks.reply.push((text) => {
    if (voice.armed && voice.on) {
      if (!voice.t.reply) voice.t.reply = performance.now();
      speakReply(text);
    }
    voiceCheck();                               // the agent may have just turned voice on or off
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) voiceCheck(); });
  voiceCheck();
}

if (typeof shellHooks !== "undefined") {
  shellHooks.starting.push(async () => {
    if (typeof dockHooks === "undefined" || !document.querySelector("#dock-form")) return;   // no dock here
    mountMic();
  });
}
