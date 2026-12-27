// For tests: `node --import ./test/hooks.mjs server.mjs` with RING_STANDIN=http://127.0.0.1:PORT runs the real bridge and
// the real ring-client-api against test/standin.mjs. Only the addresses in the library change, and Google's push service,
// which carries Ring's notifications, is played by the stand-in too.
import { registerHooks } from 'node:module';

const ring = process.env.RING_STANDIN;
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(ring || '')) throw new Error('RING_STANDIN must be the stand-in\'s address');

const PUSH = `
export class PushReceiver {
  whenReady = Promise.resolve();
  onCredentialsChanged(tell) { this.changed = tell; }
  async registerIfNeeded() { this.changed({ newCredentials: { fcm: { token: 'a stand-in token' }, config: {} } }); }
  on() {}
  onNotification(tell) { this.tell = tell; }
  async connect() { await this.registerIfNeeded(); this.follow(); }
  async follow() {
    while (!this.gone) {
      try {
        for (const message of await (await fetch('${ring}/push')).json()) this.tell?.({ message });
      } catch { await new Promise((again) => setTimeout(again, 200)); }
    }
  }
  destroy() { this.gone = true; }
}`;

registerHooks({
  resolve(name, context, next) {
    return name === '@eneris/push-receiver' ? { url: 'standin:push', format: 'module', shortCircuit: true } : next(name, context);
  },
  load(url, context, next) {
    if (url === 'standin:push') return { format: 'module', source: PUSH, shortCircuit: true };
    const loaded = next(url, context);
    if (!url.includes('/ring-client-api/lib/')) return loaded;
    const source = String(loaded.source)
      .replace(/https:\/\/(api\.ring\.com|oauth\.ring\.com|app-snaps\.ring\.com|prd-api-us\.prd\.rings\.solutions)/g, ring)
      .replace(/wss:\/\/api\.prod\.signalling\.ring\.devices\.a2z\.com:443/g, ring.replace('http', 'ws'))
      .replace(/'stun:[^']+',?/g, '');
    return { ...loaded, source };
  },
});
