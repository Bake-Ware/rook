// The bridge's settings, all from the environment, and the files it keeps.
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync, writeSync } from 'node:fs';
import { join } from 'node:path';

const env = process.env;
export const settings = {
  port: Number(env.RING_PORT || 8952),
  state: env.RING_STATE || './state',          // token.json and door.key
  cache: env.RING_CACHE || './cache',          // clips and stills; safe to delete at any time
  address: (env.RING_ADDRESS || '').replace(/\/+$/, ''),   // this bridge as the home network reaches it, for the addresses it gives out
  hub: (env.RING_HUB || '').replace(/\/+$/, ''),           // the hub's address, for motion and doorbell events
};
mkdirSync(settings.state, { recursive: true, mode: 0o700 });
for (const folder of ['clips', 'stills']) mkdirSync(join(settings.cache, folder), { recursive: true });

const tokenFile = join(settings.state, 'token.json');

/** Ring's refresh token, or null. Ring replaces it as it is used, so each new one is written at once. */
export function readToken() {
  return existsSync(tokenFile) ? JSON.parse(readFileSync(tokenFile, 'utf8')).refreshToken : null;
}

/** Whole or not at all: a new file, on the disk, then put in place of the old one. Readable by this user only. */
export function saveToken(refreshToken) {
  const fresh = tokenFile + '.new';
  if (existsSync(fresh)) unlinkSync(fresh);
  const file = openSync(fresh, 'wx', 0o600);
  writeSync(file, JSON.stringify({ refreshToken }));
  fsyncSync(file);
  closeSync(file);
  renameSync(fresh, tokenFile);
  const folder = openSync(settings.state, 'r');
  fsyncSync(folder);
  closeSync(folder);
}

/** The door's key, which ring.pair wrote; read each time, so a new one needs no restart. */
export function doorKey() {
  try {
    return readFileSync(join(settings.state, 'door.key'), 'utf8').trim() || null;
  } catch {
    return null;
  }
}

/** What was in the way, for whoever asked: a code, a sentence and the HTTP status. */
export class Refusal extends Error {
  constructor(code, why, status = 409) {
    super(why);
    this.code = code;
    this.status = status;
  }
}

export const log = (text) => console.log(`${new Date().toISOString()} ${text}`);
