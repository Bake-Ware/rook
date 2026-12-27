// The bridge's door: the sign-in page for a person, and with the key from the hub's vault, the cameras for Rook.
// Home network only. See README.md.
import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { open, rm, writeFile } from 'node:fs/promises';
import http from 'node:http';
import { BlockList, isIPv6 } from 'node:net';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { pipeline } from 'node:stream/promises';
import * as ring from './ring.mjs';
import { doorKey, log, Refusal, settings } from './settings.mjs';

const page = readFileSync(new URL('./signin.html', import.meta.url));

const home = new BlockList();
for (const [net, bits] of [['10.0.0.0', 8], ['172.16.0.0', 12], ['192.168.0.0', 16], ['127.0.0.0', 8], ['169.254.0.0', 16]]) home.addSubnet(net, bits, 'ipv4');
for (const [net, bits] of [['::1', 128], ['fc00::', 7], ['fe80::', 10]]) home.addSubnet(net, bits, 'ipv6');
function atHome(address = '') {
  const plain = address.replace(/^::ffff:(?=\d+\.)/, '');
  return home.check(plain, isIPv6(plain) ? 'ipv6' : 'ipv4');
}

const sign = (key, text) => createHmac('sha256', key).update(text).digest('hex');
const same = (a, b) => a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

async function body(request) {
  const parts = [];
  for await (const part of request) parts.push(part);
  return Buffer.concat(parts);
}
function json(bytes) {
  try {
    return bytes.length ? JSON.parse(bytes) : {};
  } catch {
    throw new Refusal('bad_request', 'The request is not JSON.', 400);
  }
}
function answer(response, status, value) {
  response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(value));
}

async function withFile(wav, use) {
  const file = join(tmpdir(), `ring-${randomUUID()}.wav`);
  try {
    await writeFile(file, wav, { mode: 0o600 });
    return await use(file);
  } finally {
    await rm(file, { force: true });
  }
}

/** The sound of an answer, in memory only: fetched once, or gone after a minute. */
const answers = new Map();

async function ask(id, wav, patience) {
  const { answer: heard, ...said } = await withFile(wav, (file) => ring.ask(id, file, patience));
  if (!said.spoken) return { ...said, reply_state: 'skipped' };
  if (!heard) return { ...said, reply_state: 'none' };
  const path = `/answers/${randomUUID()}.wav`;
  answers.set(path, heard);
  setTimeout(() => answers.delete(path), 60000).unref();
  return { ...said, reply_state: 'recorded', sound: `http://127.0.0.1:${settings.port}${path}?key=${sign(doorKey(), path)}` };
}

/** An address other programs on the home network can open, with a key good for that one thing. */
function address(path) {
  if (!settings.address) throw new Refusal('no_address', 'RING_ADDRESS is not set, so the bridge does not know its own address.', 503);
  return `${settings.address}${path}?key=${sign(doorKey(), path)}`;
}
const kept = (file) => ({ ...file, address: address(`/${basename(dirname(file.path))}/${basename(file.path)}`) });

const CAMERA = {
  status: (id) => ring.status(id),
  snapshot: async (id) => kept(await ring.snapshot(id)),
  events: async (id, bytes) => ring.events(id, json(bytes)),
  clip: async (id, bytes) => kept(await ring.clip(id, json(bytes))),
  speak: (id, bytes) => withFile(bytes, (file) => ring.speak(id, file)),
  ask: (id, bytes, query) => ask(id, bytes, Number(query.get('reply_timeout')) || 8),
  live: (id) => {
    ring.find(id);
    return { address: address(`/live/${id}.ts`), format: 'mpegts, h264, no sound' };
  },
};

/** The live picture, for as long as whoever opened it stays. */
async function live(response, id) {
  let gone = false, call;
  response.on('close', () => { gone = true; call?.stop(); });
  call = await ring.live(id, (data) => {
    response.write(data);
    if (response.writableLength > 2 ** 25) response.destroy();      // opened and not watched: hang up
  }, () => response.end());
  if (gone) return call.stop();
  response.writeHead(200, { 'Content-Type': 'video/mp2t', 'Cache-Control': 'no-store' });
  response.flushHeaders();
}

async function handle(request, response) {
  if (!atHome(request.socket.remoteAddress)) return request.socket.destroy();
  const { pathname, searchParams } = new URL(request.url, 'http://bridge'), asked = `${request.method} ${pathname}`;
  if (asked === 'GET /') {
    response.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; frame-ancestors 'none'" });
    return response.end(page);
  }
  if (asked === 'GET /signed-in') return answer(response, 200, { signed_in: ring.signedIn() });
  if (asked === 'POST /sign-in') {
    if (request.headers.origin !== `http://${request.headers.host}`) throw new Refusal('wrong_page', 'Sign in on the bridge\'s own page.', 403);
    const { email, password, code } = json(await body(request));
    if (!email || !password) throw new Refusal('bad_request', 'Ring needs the email address and the password.', 400);
    return answer(response, 200, await ring.signIn(email, password, code));
  }
  const key = doorKey(), [, what, name] = /^\/(live|clips|stills|answers)\/([\w-]+\.(?:ts|mp4|jpg|wav))$/.exec(pathname) || [];
  if (what && request.method === 'GET') {
    if (!key || !same(searchParams.get('key') || '', sign(key, pathname))) throw new Refusal('no_key', 'The key is missing or wrong.', 401);
    if (what === 'live') return live(response, name.slice(0, -3));
    if (what === 'answers') {
      const heard = answers.get(pathname);
      if (!answers.delete(pathname)) throw new Refusal('gone', 'It was fetched already, or is too old.', 404);
      response.writeHead(200, { 'Content-Type': 'audio/wav', 'Cache-Control': 'no-store' });
      return response.end(heard);
    }
    const file = await open(join(settings.cache, what, name)).catch(() => { throw new Refusal('gone', 'It is not in the cache any more.', 404); });
    response.writeHead(200, { 'Content-Type': what === 'clips' ? 'video/mp4' : 'image/jpeg', 'Cache-Control': 'no-store' });
    return pipeline(file.createReadStream(), response);
  }
  if (!key || !same(request.headers['x-rook-key'] || '', key)) throw new Refusal('no_key', 'The key is missing or wrong.', 401);
  if (asked === 'GET /cameras') return answer(response, 200, ring.list());
  if (asked === 'POST /clear') return answer(response, 200, await ring.clear());
  const [, id, cap] = /^\/cameras\/(\d+)\/([a-z]+)$/.exec(pathname) || [];
  if (request.method !== 'POST' || !Object.hasOwn(CAMERA, cap || '')) throw new Refusal('not_found', 'There is nothing here.', 404);
  answer(response, 200, await CAMERA[cap](id, await body(request), searchParams));
}

const server = http.createServer((request, response) => handle(request, response).catch((e) => {
  const known = e instanceof Refusal;
  if (!known) log(`${request.method} ${request.url.split('?')[0]}: ${e.stack}`);
  if (response.headersSent) return response.end();
  answer(response, known ? e.status : 500, { code: known ? e.code : 'bridge_failed', why: known ? e.message : `The bridge failed: ${e.message}` });
}));
server.requestTimeout = 0;

/** Motion and the doorbell, on to the hub, signed with the door's key. Tried again for ten minutes while the hub is away. */
async function tell(event) {
  const began = Date.now();
  for (let wait = 2000; Date.now() - began < 600000; wait = Math.min(wait * 2, 60000)) {
    const key = doorKey(), text = JSON.stringify({ ...event, sent: Date.now() / 1000 });
    if (!key) return log('an event was not passed on: there is no key yet (ring.pair)');
    try {
      const said = await fetch(`${settings.hub}/ring/event`, { method: 'POST', body: text, redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-Rook-Signature': sign(key, text) } });
      if (said.ok) return undefined;
      if (said.status < 500) return log(`the hub did not take an event (HTTP ${said.status})`);
    } catch { /* the hub is away: again */ }
    await new Promise((resolve) => { setTimeout(resolve, wait); });
  }
  return log('an event was not passed on: the hub was away for ten minutes');
}
if (settings.hub) ring.onEvent(tell);
else log('RING_HUB is not set: motion and the doorbell are not passed on');

server.listen(settings.port, () => log(`listening on port ${server.address().port}`));
ring.start();
// The library throws where nobody can catch it when a live call goes wrong; that call is lost, and nothing else should be.
process.on('uncaughtException', (e) => log(`in the background: ${e.stack || e}`));
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => process.exit(0));
