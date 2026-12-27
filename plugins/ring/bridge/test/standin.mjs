// A Ring of our own for tests: node test/standin.mjs FOLDER [PORT]. It plays Ring's sign-in (with a code, and refresh
// tokens good for one use), its history, recordings, snapshots, notifications and live calls (real WebRTC, by werift).
// FOLDER holds live.mp4 (what a live view shows), still.jpg (or still-<camera>.jpg), <event>.mp4 for each recording and events.json, the history.
// It prints its port.
//   POST /control/push {camera, kind, event}   a motion, or a press of the doorbell
//   GET  /control                              {tokens, calls: [{camera, open, heard}], asked: [requests]}
//   POST /control/answer {camera, file}       somebody there answers: a 8 kHz mu-law file, a second after the camera has spoken
//   GET  /control/heard/CAMERA                 what the camera's speaker played in its last call: 8 kHz mu-law
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { createSocket } from 'node:dgram';
import { existsSync, readFileSync } from 'node:fs';
import http from 'node:http';
import { join } from 'node:path';
import { MediaStreamTrack, RTCPeerConnection, RTCRtpCodecParameters, RtpHeader, RtpPacket } from 'werift';

const [folder, port = 0] = process.argv.slice(2);
const EMAIL = 'someone@example.com', PASSWORD = 'not a real password', CODE = '246810';
let refresh = null, waiting = null;
const answers = new Map(), pushes = [], asked = [], calls = [], tokens = { given: 0, refused: 0 };

const camera = (id, kind, description, more = {}) => ({ id, kind, description, location_id: 'home',
  settings: { motion_detection_enabled: true, sheila_settings: { local_storage_enabled: false } }, alerts: { connection: 'online' }, battery_life: null, ...more });
const devices = {
  doorbots: [camera(101, 'cocoa_doorbell_v2', 'Front Door', { battery_life: '76' })],
  stickup_cams: [camera(102, 'stickup_cam_mini_v2', 'Living Room'), camera(103, 'stickup_cam_mini_v2', 'Kitchen')],
  other: [camera(104, 'onvif_camera', 'Old Camera')],
  authorized_doorbots: [], chimes: [], base_stations: [], beams_bridges: [],
};
const history = JSON.parse(readFileSync(join(folder, 'events.json')));

function json(response, value, status = 200) {
  response.writeHead(status, { 'Content-Type': 'application/json' });
  response.end(JSON.stringify(value));
}

function token(response, headers, given) {
  const fresh = () => {
    refresh = randomUUID();
    tokens.given += 1;
    json(response, { access_token: 'an access token', expires_in: 3600, refresh_token: refresh, scope: 'client', token_type: 'Bearer' });
  };
  if (given.grant_type === 'refresh_token') {
    if (given.refresh_token === refresh) return fresh();
    tokens.refused += 1;
    return json(response, { error: 'invalid_grant' }, 401);
  }
  if (given.username !== EMAIL || given.password !== PASSWORD) {
    return json(response, { error: 'access_denied', error_description: 'invalid user credentials' }, 401);
  }
  if (!headers['2fa-code']) return json(response, { tsv_state: 'sms', phone: '+1xxxxxxxx12' }, 412);
  return headers['2fa-code'] === CODE ? fresh() : json(response, { error: 'Verification Code is invalid or expired' }, 400);
}

const routes = [
  ['POST', /^\/clients_api\/session$/, () => ({ profile: {} })],
  ['PATCH', /^\/clients_api\/device$/, () => ({})],
  ['GET', /^\/clients_api\/ring_devices$/, () => devices],
  ['GET', /^\/devices\/v1\/locations$/, () => ({ user_locations: [{ location_id: 'home', name: 'Home' }] })],
  ['POST', /^\/clients_api\/doorbots\/\d+\/(motions_)?subscribe$/, () => ({})],
  ['GET', /^\/clients_api\/doorbots\/\d+\/health$/, () => ({ device_health: { latest_signal_strength: -58, latest_signal_category: 'good' } })],
  ['GET', /^\/clients_api\/locations\/home\/devices\/(\d+)\/events$/, ([, id], query) => {
    const mine = history.filter((event) => String(event.doorbot_id) === id), from = Number(query.get('pagination_key') || 0), size = 2;
    return { events: mine.slice(from, from + size), meta: { pagination_key: from + size < mine.length ? String(from + size) : '' } };
  }],
  ['GET', /^\/clients_api\/dings\/(\d+)\/share\/play$/, ([, id]) => (existsSync(join(folder, `${id}.mp4`))
    ? { url: `http://127.0.0.1:${server.address().port}/recordings/${id}.mp4` } : [404, { error: 'there is no such ding' }])],
  ['POST', /^\/api\/v1\/clap\/ticket\/request\/signalsocket$/, () => ({ ticket: 'a-ticket' })],
  ['GET', /^\/control$/, () => ({ tokens, asked, calls: calls.map(({ id, open, heard }) => ({ camera: id, open, heard: heard.length })) })],
];

const server = http.createServer(async (request, response) => {
  const { pathname, searchParams } = new URL(request.url, 'http://ring');
  let text = '';
  for await (const part of request) text += part;
  const given = text ? JSON.parse(text) : {};
  if (pathname === '/push') {
    if (pushes.length) return json(response, pushes.splice(0));
    waiting = response;
    return undefined;
  }
  if (pathname === '/control/push') {
    const ding = given.kind === 'doorbell';
    pushes.push({ data: {
      android_config: JSON.stringify({ category: `com.ring.pn.live-event.${ding ? 'ding' : 'motion'}`, body: '' }),
      data: JSON.stringify({ device: { id: given.camera }, event: { ding: { id: String(given.event), created_at: new Date().toISOString(),
        subtype: ding ? 'ding' : 'human', ...(ding ? {} : { detection_type: 'human' }) } } }),
    } });
    if (waiting) json(waiting, pushes.splice(0));
    waiting = null;
    return json(response, {});
  }
  if (pathname === '/control/answer') {
    answers.set(given.camera, given.file && readFileSync(given.file));
    return json(response, {});
  }
  const heard = /^\/control\/heard\/(\d+)$/.exec(pathname);
  if (heard) return response.end(calls.findLast((call) => call.id === Number(heard[1]))?.heard);
  if (!pathname.startsWith('/control')) asked.push(`${request.method} ${pathname}`);
  if (pathname === '/oauth/token') return token(response, request.headers, given);
  const file = /^\/recordings\/(\d+\.mp4)$/.exec(pathname);
  if (file) return response.end(readFileSync(join(folder, file[1])));
  if (request.headers.authorization !== 'Bearer an access token' && !pathname.startsWith('/control')) return json(response, {}, 401);
  const still = /^\/snapshots\/next\/(\d+)$/.exec(pathname);
  if (still) {
    response.writeHead(200, { 'Content-Type': 'image/jpeg', 'x-time-millis': String(Date.now()) });
    const own = join(folder, `still-${still[1]}.jpg`);
    return response.end(readFileSync(existsSync(own) ? own : join(folder, 'still.jpg')));
  }
  for (const [method, path, answer] of routes) {
    const found = method === request.method && path.exec(pathname);
    if (!found) continue;
    const said = answer(found, searchParams);
    return Array.isArray(said) ? json(response, said[1], said[0]) : json(response, said);
  }
  return json(response, { error: `the stand-in has no ${request.method} ${pathname}` }, 404);
});

// ---------------------------------------------------------------- live calls

function frame(text) {                                 // one text message to the client (RFC 6455)
  const data = Buffer.from(text), long = data.length > 125;
  const head = Buffer.alloc(long ? 4 : 2);
  head[0] = 0x81;
  head[1] = long ? 126 : data.length;
  if (long) head.writeUInt16BE(data.length, 2);
  return Buffer.concat([head, data]);
}

function* messages(held) {                             // the whole messages in what has come; the rest stays in held.data
  for (;;) {
    const { data } = held;
    if (data.length < 2) return;
    let size = data[1] & 127, at = 2;
    if (size === 126) {
      if (data.length < 4) return;
      size = data.readUInt16BE(2);
      at = 4;
    }
    if (data.length < at + 4 + size) return;
    const mask = data.subarray(at, at + 4), body = Buffer.from(data.subarray(at + 4, at + 4 + size));
    for (let i = 0; i < size; i += 1) body[i] ^= mask[i % 4];
    held.data = data.subarray(at + 4 + size);
    yield { kind: data[0] & 15, body };
  }
}

server.on('upgrade', (request, socket) => {
  const accept = createHash('sha1').update(`${request.headers['sec-websocket-key']}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`).digest('base64');
  socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
  const held = { data: Buffer.alloc(0) }, session = randomUUID();
  const call = { id: null, open: true, speaker: false, heard: Buffer.alloc(0) };
  let peer, video, dialog, microphone;
  const say = (method, body = {}) => socket.writable
    && socket.write(frame(JSON.stringify({ method, dialog_id: dialog, body: { doorbot_id: call.id, session_id: session, ...body } })));
  const end = () => { call.open = false; clearInterval(microphone); video?.kill(); peer?.close().catch(() => {}); };

  const show = (track) => {                            // live.mp4, over and over, as the camera's picture
    const packets = createSocket('udp4');
    packets.on('message', (data) => track.writeRtp(RtpPacket.deSerialize(data)));
    packets.bind(0, '127.0.0.1', () => {
      video = spawn('ffmpeg', ['-v', 'error', '-re', '-stream_loop', '-1', '-i', join(folder, 'live.mp4'), '-an', '-c:v', 'copy',
        '-bsf:v', 'h264_mp4toannexb', '-f', 'rtp', `rtp://127.0.0.1:${packets.address().port}?pkt_size=1200`], { stdio: 'ignore' });
      video.on('exit', () => packets.close());
    });
  };

  const listen = (track) => {                          // the room: a low hum, and after what was asked its answer
    const answer = answers.get(call.id);
    let n = 0, at = 0;
    microphone = setInterval(() => {
      let payload = Buffer.alloc(160, n % 2 ? 0xfe : 0x7e);
      if (answer && call.quietSince && Date.now() - call.quietSince > 1000 && at < answer.length) {
        payload = answer.subarray(at, at + 160);
        at += 160;
      }
      n += 1;
      track.writeRtp(new RtpPacket(new RtpHeader({ payloadType: 0, sequenceNumber: n & 0xffff, timestamp: n * 160, ssrc: 77, marker: n === 1 }), payload));
    }, 20);
  };

  const handle = async ({ method, dialog_id: id, body }) => {
    dialog = id;
    if (method === 'live_view') {
      call.id = body.doorbot_id;
      calls.push(call);
      peer = new RTCPeerConnection({ iceServers: [], codecs: {
        audio: [new RTCRtpCodecParameters({ mimeType: 'audio/PCMU', clockRate: 8000, channels: 1, payloadType: 0 })],
        video: [new RTCRtpCodecParameters({ mimeType: 'video/H264', clockRate: 90000,
          parameters: 'packetization-mode=1;profile-level-id=640029;level-asymmetry-allowed=1' })],
      } });
      const picture = new MediaStreamTrack({ kind: 'video' }), sound = new MediaStreamTrack({ kind: 'audio' });
      peer.onTrack.subscribe((track) => {
        if (track.kind !== 'audio') return;
        track.onReceiveRtp.subscribe(({ payload }) => {
          if (!call.speaker) return;
          call.heard = Buffer.concat([call.heard, payload]);
          if (payload.some((byte) => (byte & 0x7f) < 0x50)) call.quietSince = Date.now();
        });
      });
      await peer.setRemoteDescription({ type: 'offer', sdp: body.sdp });
      for (const each of peer.getTransceivers()) {
        each.setDirection(each.kind === 'video' ? 'sendonly' : 'sendrecv');
        await each.sender.replaceTrack(each.kind === 'video' ? picture : sound);
      }
      peer.connectionStateChange.subscribe((state) => {
        if (state !== 'connected') return;
        say('notification', { text: 'camera_connected' });
        show(picture);
        listen(sound);
      });
      await peer.setLocalDescription(await peer.createAnswer());
      say('session_created');
      say('sdp', { type: 'answer', sdp: peer.localDescription.sdp });
    } else if (method === 'ice') {
      await peer.addIceCandidate({ candidate: body.ice, sdpMLineIndex: body.mlineindex });
    } else if (method === 'camera_options') {
      call.speaker = body.stealth_mode === false;
    } else if (method === 'ping') {
      say('pong');
    }
  };

  let turn = Promise.resolve();
  socket.on('data', (data) => {
    held.data = Buffer.concat([held.data, data]);
    for (const { kind, body } of messages(held)) {
      if (kind === 8) {
        end();
        socket.end();
        return;
      }
      if (kind === 1) turn = turn.then(() => handle(JSON.parse(body))).catch((e) => console.error(e));
    }
  });
  socket.on('close', end);
  socket.on('error', end);
});

server.listen(Number(port), '127.0.0.1', () => console.log(server.address().port));
