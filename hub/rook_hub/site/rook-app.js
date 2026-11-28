/* Whether this page is open in the Rook app, which worker this phone is, and where its worker is now
   (brief AP9). The one place on the site that reads how the app says so: the app gives the hub's own
   pages, and no others, an object called rookApp (a web message listener, PageBridge.kt) before any of
   the page's scripts run. This module says hello to it; the app answers, and tells it again each time
   its worker's state changes. In an ordinary browser there is no such object and every answer is no.

   It is a claim for showing things, never a key: the hub gives nothing for it, and whether the person
   signed in may read or change that worker is the hub's to decide, as for any call.

     inApp()     true in the app, at once (before the app has answered)
     phone       reactive: {app, version, hub, worker: {guid, moniker} | null, state, said, heard}
                 state is the worker's: stopped, joining, linked or failed, with `said` its own words
     heard()     a promise of `phone` once the app has answered; null outside the app
     isThisPhone(worker)   whether a worker (an object with guid or moniker, or either as text) is this phone */

const port = typeof window.rookApp === 'object' && window.rookApp && typeof window.rookApp.postMessage === 'function'
  ? window.rookApp : null;

export const phone = Vue.reactive({ app: !!port, version: null, hub: null, worker: null, state: null, said: '', heard: false });

let answered;
const first = new Promise(done => { answered = done; });

if (port) {
  port.addEventListener('message', event => {
    let told;
    try { told = JSON.parse(event.data); } catch (e) { return; }
    if (!told || told.app !== 'rook') return;
    Object.assign(phone, { version: told.version || null, hub: told.hub || null, worker: told.worker || null,
      state: told.state || null, said: told.said || '', heard: true });
    answered(phone);
  });
  port.postMessage('hello');
} else {
  answered(null);
}

export const inApp = () => !!port;

export const heard = () => first;

export function isThisPhone(worker) {
  if (!phone.worker || !worker) return false;
  const ids = typeof worker === 'string' ? [worker] : [worker.guid, worker.moniker];
  return ids.some(id => id && (id === phone.worker.guid || id === phone.worker.moniker));
}
