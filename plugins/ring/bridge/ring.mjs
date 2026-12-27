// Ring itself, through ring-client-api: the account, its cameras and what they saw. Read only, but for speech out.
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import { readdir, rename, rm, stat, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { firstValueFrom, filter } from 'rxjs';
import { PushNotificationAction, RingApi } from 'ring-client-api';
import { clientApi, RingRestClient } from 'ring-client-api/rest-client';
import { useLogger } from 'ring-client-api/util';
import { BEEP, LEAD, listener, questionReady, seconds, speechReady, TAIL, withoutSound } from './media.mjs';
import { log, readToken, Refusal, saveToken, settings } from './settings.mjs';

useLogger({ logInfo() {}, logError: (e) => log(`ring: ${e?.message || (typeof e === 'string' ? e : JSON.stringify(e))}`) });

const KINDS = { motion: 'motion', ding: 'doorbell', on_demand: 'live' };        // Ring's word: ours
const clips = join(settings.cache, 'clips'), shots = join(settings.cache, 'stills');
const DAY = 24 * 3600 * 1000;
const systemId = randomUUID();         // one for both steps of a sign-in; afterwards the token carries it

let api = null, cameras = new Map(), trouble = null, starting = false, told = () => {};
const fetching = new Map();

/** Called with each motion and each press of a doorbell: {camera, kind, event, at, saw}. */
export const onEvent = (tell) => { told = tell; };

export const signedIn = () => api !== null && trouble === null && !starting;

/** One step of the sign-in. The page sends all three each time, so nothing is held here in between. {need: "code", why} or {}. */
export async function signIn(email, password, code) {
  const rest = new RingRestClient({ email, password, systemId });
  let token;
  try {
    token = (await rest.getAuth(code || undefined)).refresh_token;
  } catch (e) {
    if (rest.promptFor2fa) return { need: 'code', why: rest.promptFor2fa };
    throw new Refusal('sign_in_failed', e.message, 403);
  } finally {
    rest.close();
  }
  saveToken(token);
  await start();
  if (trouble) throw new Refusal('ring_failed', `Ring took the sign-in, but not what came after it: ${trouble}. The bridge tries again by itself.`, 502);
  return {};
}

export async function start() {
  const refreshToken = readToken();
  api?.disconnect();
  api = null;
  cameras = new Map();
  if (!refreshToken) return;
  starting = true;
  const mine = api = new RingApi({ refreshToken, ffmpegPath: 'ffmpeg', controlCenterDisplayName: 'Rook' });
  mine.onRefreshTokenUpdated.subscribe(({ newRefreshToken }) => { if (api === mine) saveToken(newRefreshToken); });
  try {
    for (const camera of await mine.getCameras()) {
      cameras.set(String(camera.id), camera);
      const seen = new Set();
      camera.onNewNotification.subscribe(({ android_config: { category }, data: { event } }) => {
        const ding = event.ding, kind = category === PushNotificationAction.Ding ? 'doorbell' : 'motion';
        if (seen.has(ding.id + kind)) return;
        seen.add(ding.id + kind);
        told({ camera: String(camera.id), kind, event: String(ding.id), at: new Date(ding.created_at).toISOString(),
          saw: ding.detection_type || null });
      });
    }
    if (api !== mine) return;
    trouble = null;
    starting = false;
    log(`signed in to Ring: ${cameras.size} cameras`);
  } catch (e) {
    if (api !== mine) return;
    trouble = e.message || `Ring said HTTP ${e.response?.status}`;
    starting = false;
    log(`Ring does not let us in: ${trouble}`);
    setTimeout(() => { if (api === mine) start(); }, 300000);       // it may be Ring's bad moment
  }
}

export function find(id) {
  if (!api) throw new Refusal('not_signed_in', 'Nobody has signed in to Ring on the bridge\'s page yet.');
  if (starting) throw new Refusal('starting', 'The bridge is still signing in to Ring.', 503);
  if (trouble) throw new Refusal('not_signed_in', `Ring does not let the bridge in: ${trouble}`);
  const camera = cameras.get(id);
  if (!camera) throw new Refusal('no_camera', `The Ring account has no camera ${id}.`, 404);
  return camera;
}

/** Whatever Ring or the library said, as a refusal. */
const refused = (code, camera, doing) => (e) => {
  throw e instanceof Refusal ? e : new Refusal(code, `${camera.name}: ${doing}: ${e.message || `Ring said HTTP ${e.response?.status}`}`, 502);
};

const facts = (camera) => ({
  camera: String(camera.id), name: camera.name, model: camera.model, doorbell: camera.isDoorbot,
  battery_powered: camera.operatingOnBattery,
  speaker: camera.deviceType !== 'onvif_camera',    // every camera Ring makes has one; another make's behind Ring may not
});

export function list() {
  if (!signedIn()) find('');
  return { cameras: [...cameras.values()].map(facts) };
}

/** What Ring's own service knows of the camera. Nothing here reaches or wakes the camera. */
export async function status(id) {
  const camera = find(id), fail = refused('ring_failed', camera, 'its state could not be read');
  const { allCameras } = await api.fetchRingDevices().catch(fail), now = allCameras.find((each) => String(each.id) === id);
  if (now) camera.updateData(now);
  const health = await camera.getHealth().catch(fail);
  return { ...facts(camera), online: !camera.isOffline, battery: camera.batteryLevel, charging: camera.isCharging,
    signal: health.latest_signal_strength ?? null, signal_is: health.latest_signal_category ?? null };
}

export async function snapshot(id) {
  const camera = find(id);
  const jpeg = await camera.getSnapshot().catch(refused('no_picture', camera, 'no new picture came'));
  const at = new Date(camera.lastSnapshotTimestampLocal).toISOString();
  const path = join(shots, `${id}-${at.replace(/[:.]/g, '')}.jpg`);
  await writeFile(path, jpeg);
  return { path, at, bytes: jpeg.length };
}

/** Ring's history of the camera, newest first. */
export async function events(id, { since, until, kind } = {}) {
  const camera = find(id), to = until ? Date.parse(until) : Date.now(), from = since ? Date.parse(since) : to - DAY;
  if (Number.isNaN(to) || Number.isNaN(from)) {
    throw new Refusal('bad_time', 'since and until must be times such as 2026-12-27T08:00:00Z.', 400);
  }
  const found = [];
  for (let page; ;) {
    const { events: some, meta } = await camera.getEvents({ limit: 50, ...(page ? { pagination_key: page } : {}) })
      .catch(refused('ring_failed', camera, 'its history could not be read'));
    for (const event of some) {
      const at = Date.parse(event.created_at), is = KINDS[event.kind] || event.kind;
      if (at < from || at > to || (kind && is !== kind)) continue;
      found.push({ event: event.ding_id_str, at: new Date(at).toISOString(), kind: is, recorded: event.recording_status === 'ready',
        saw: event.cv_properties?.detection_type || (event.cv_properties?.person_detected ? 'human' : null) });
    }
    if (!some.length || Date.parse(some.at(-1).created_at) < from || !meta?.pagination_key || meta.pagination_key === page) break;
    page = meta.pagination_key;
  }
  return { since: new Date(from).toISOString(), until: new Date(to).toISOString(), events: found };
}

async function fetchClip(camera, event, path) {
  // camera.getRecordingUrl's request, but with an end: the library asks again for ever while Ring has no recording
  const { url } = await camera.restClient.request({ url: clientApi(`dings/${event}/share/play?disable_redirect=true`),
    signal: AbortSignal.timeout(60000), allowNoResponse: true })
    .catch(refused('no_clip', camera, `Ring gives no recording of ${event}, or not yet`));
  if (!url) throw new Refusal('no_clip', `${camera.name}: Ring has no recording of ${event}, or not yet.`, 404);
  const whole = `${path}.ring`, silent = `${path}.new`;
  try {
    const answer = await fetch(url);
    if (!answer.ok) throw new Refusal('no_clip', `${camera.name}: the recording of ${event} did not come (HTTP ${answer.status}).`, 502);
    await writeFile(whole, answer.body);
    await withoutSound(whole, silent);
    await rename(silent, path);
  } catch (e) {
    refused('no_clip', camera, `the recording of ${event} could not be kept`)(e);
  } finally {
    await Promise.all([whole, silent].map((each) => rm(each, { force: true })));
  }
}

/** The recording of an event, without its sound, fetched once and kept in the cache. */
export async function clip(id, { event } = {}) {
  const camera = find(id);
  if (!/^\d+$/.test(event || '')) throw new Refusal('no_event', 'event must be one that camera.events listed.', 400);
  const path = join(clips, `${id}-${event}.mp4`);
  if (!existsSync(path)) {
    if (!fetching.has(path)) fetching.set(path, fetchClip(camera, event, path).finally(() => fetching.delete(path)));
    await fetching.get(path);
  }
  return { path, bytes: (await stat(path)).size, seconds: await seconds(path) };
}

export async function clear() {
  let files = 0, bytes = 0;
  for (const folder of [clips, shots]) {
    for (const name of await readdir(folder)) {
      const path = join(folder, name), { size } = await stat(path);
      await rm(path);
      files += 1;
      bytes += size;
    }
  }
  return { files, bytes };
}

/** The live picture as MPEG-TS, given to `write` until `stop()`. The camera's sound is not passed on. */
export async function live(id, write, ended) {
  const camera = find(id);
  const call = await camera.startLiveCall().catch(refused('no_live', camera, 'no live view'));
  call.onCallEnded.subscribe(ended);
  call.startTranscoding({ audio: ['-an'], video: ['-c:v', 'copy'], output: ['-f', 'mpegts', 'pipe:1'], stdoutCallback: write })
    .catch((e) => { log(`${camera.name}: live view: ${e.message}`); call.stop(); });
  return { stop: () => call.stop() };
}

/** A live call as soon as the camera is on the line with its speaker open. The caller stops it. */
async function onTheLine(camera) {
  const call = await camera.startLiveCall().catch(refused('no_call', camera, 'no call'));
  let timer;
  try {
    call.activateCameraSpeaker();
    await Promise.race([
      Promise.all([firstValueFrom(call.connection.onCameraConnected),
        firstValueFrom(call.connection.pc.onConnectionState.pipe(filter((state) => state === 'connected')))]),
      firstValueFrom(call.onCallEnded).then(() => { throw new Refusal('no_call', `${camera.name}: Ring ended the call before it began.`, 502); }),
      new Promise((_, reject) => {            // else a battery camera would be kept awake for nothing
        timer = setTimeout(() => reject(new Refusal('no_call', `${camera.name}: the camera did not answer within 45 seconds.`, 504)), 45000);
      }),
    ]);
    return call;
  } catch (e) {
    call.stop();
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

/** Speak a WAV file through the camera: call, speak, hang up. What comes back on the call is dropped unread. */
export async function speak(id, wav) {
  const camera = find(id), ready = `${wav}.ready.wav`;
  await speechReady(wav, ready).catch(() => { throw new Refusal('bad_audio', 'What came is not a sound file.', 400); });
  try {
    const long = await seconds(ready), call = await onTheLine(camera);
    try {
      const ended = firstValueFrom(call.onCallEnded), began = Date.now();
      await call.transcodeReturnAudio({ input: [ready] });       // at the speed of speech; the call ends with it
      await ended;
      const spoke = (Date.now() - began) / 1000, words = Math.round((long - LEAD - TAIL) * 10) / 10;
      const said = Math.max(0, Math.min(words, Math.round((spoke - LEAD) * 10) / 10));
      if (said < words) return { spoken: false, stopped_by: 'the call ended early', seconds: said, of: words };
      return { spoken: true, at: new Date().toISOString(), seconds: words };
    } finally {
      call.stop();
    }
  } finally {
    await rm(ready, { force: true });
  }
}

/** Ask through the camera and listen once, in the same call, for the answer: {spoken, answer: a WAV or null}. The one place
 *  where a camera's sound is heard at all, and never at a doorbell. Whether this camera may is asked before (camera.may_listen). */
export async function ask(id, wav, patience) {
  const camera = find(id), ready = `${wav}.ready.wav`;
  if (camera.isDoorbot) throw new Refusal('never_listens', `${camera.name} is a doorbell, and nobody is listened to at a door.`, 403);
  await questionReady(wav, ready, patience).catch(() => { throw new Refusal('bad_audio', 'What came is not a sound file.', 400); });
  try {
    const words = await seconds(wav), call = await onTheLine(camera), ear = listener(patience);
    let timer;
    try {
      const ended = firstValueFrom(call.onCallEnded).then(() => 'ended');
      await call.startTranscoding({ video: false, audio: ['-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le'],
        output: ['-f', 's16le', 'pipe:1'], stdoutCallback: ear.hear });       // dropped until the ear opens, after the beep
      await call.transcodeReturnAudio({ input: [ready] });
      const asked = new Promise((resolve) => { timer = setTimeout(resolve, (LEAD + words + BEEP + 0.3) * 1000); });
      if (await Promise.race([asked, ended]) === 'ended') return { spoken: false, stopped_by: 'the call ended early', answer: null };
      ear.open();
      const answer = await Promise.race([ear.answer, ended]);
      return { spoken: true, seconds: words, answer: answer === 'ended' ? null : answer };
    } finally {
      clearTimeout(timer);
      call.stop();
    }
  } finally {
    await rm(ready, { force: true });
  }
}
