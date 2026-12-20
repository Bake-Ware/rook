// Rook for Chrome: the service worker (cutover brief B4).
//
// The link. Chrome's native messaging starts Rook's small host program (written on this computer by
// the worker cap browser-ext.setup) and lets only this extension talk to it. The Rook worker on this
// computer asks the host, the host asks this service worker, and the answer goes back the same way. No
// band token, key or password is ever kept here; nothing a page or another extension can reach opens
// the link. It is open only after the person presses Connect, and stays open (across browser restarts)
// until they press Stop.
//
// What agents may touch. With "Allow every site" on (`everywhere`, kept in chrome.storage.local), any
// http or https site. It is ON by default (Bake, 19 Dec 2026: agents act on every site, not only listed
// ones): an install that never set it, new or updated, has it on with nothing to click. The person turns it
// off on the options page or in the toolbar popup. With it off, only tabs on a site the person allowed:
// always (the options page, or "Always allow" in the toolbar popup), or this tab once (the popup's "Allow
// this tab": that tab, while it stays on that site; gone when it leaves the site, closes, the browser
// restarts, or Stop is pressed). Checked here before every action and again inside the page, so a tab that
// moved to another site in between is refused there too. Either way, Chrome's own pages, the Web Store and
// other extensions' pages are out of every extension's reach, and nothing but http and https is touched.
//
// What the person sees. The toolbar badge says ON while agents can reach this browser and ACT while one
// is acting; tabs agents act in go into an orange tab group named Rook ("Rook: acting" while a call
// runs); the popup and options page list what was done (cap and site: never typed text or page
// content). Stop cuts the link at once: every call in flight is dropped, once-allowed tabs are
// forgotten, the Rook group is taken apart. All of this holds with "Allow every site" on too.
//
// Updating. browser-ext.setup unpacks a newer extension over the folder Chrome loaded; browser-ext.reload
// then has this extension call chrome.runtime.reload() (Chrome reads the new files, the tabs stay open),
// and it links again by itself if the person left it on. Once-allowed tabs are forgotten, as at a restart.

'use strict';

const HOST = 'rook.browser_ext';
const VERSION = chrome.runtime.getManifest().version;
const OWN = chrome.runtime.getURL('');
const NO_USER_SCRIPTS = "running script needs Chrome's \"Allow User Scripts\" switch for the Rook extension " +
  '(Chrome 135 or later): the person turns it on at chrome://extensions, Rook, Details';
const ENTER = {key: 'Enter', code: 'Enter', vk: 13, text: '\r', ctrl: false, alt: false, shift: false, meta: false};
const NOT_SET_UP = 'Rook is not set up on this computer: ask an agent to run browser-ext.setup on this ' +
  "computer's Rook worker, then press Connect.";

let port = null;                         // the native host, while linked
let link = {state: 'off', why: ''};      // off | on | failed
let generation = 0;                      // goes up at Stop: work begun before it is dropped
const running = new Map();               // call id -> {cancelled, generation}

// -------------------------------------------------------------- state

const LOCAL = {on: false, name: 'chrome', sites: [], everywhere: true};   // the person's choices, kept
const SESSION = {once: {}, current: null, nextRef: 1, held: [], log: []};   // this browser run's

async function local() { return Object.assign({}, LOCAL, await chrome.storage.local.get(Object.keys(LOCAL))); }
async function session() { return Object.assign({}, SESSION, await chrome.storage.session.get(Object.keys(SESSION))); }

function siteOf(url) {
  try {
    const u = new URL(url);
    return u.protocol === 'http:' || u.protocol === 'https:' ? u.origin : null;
  } catch (e) {
    return null;
  }
}

// A site as the person typed it: example.com, https://example.com/page, 127.0.0.1:8080.
function siteFrom(text) {
  text = String(text || '').trim();
  if (!text) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) {
    const host = text.split(/[/:?#]/)[0].toLowerCase();
    const near = host === 'localhost' || host.endsWith('.localhost') || /^127\./.test(host) || text.startsWith('[::1]');
    text = (near ? 'http://' : 'https://') + text;
  }
  return siteOf(text);
}

// Whether agents may act on `site` (an http or https origin) always: every site, or one the person listed.
function always(site, l) {
  return !!site && (l.everywhere || l.sites.includes(site));
}

async function allowedHow(tab) {
  const site = siteOf(tab.url || tab.pendingUrl || '');
  if (!site) return null;
  if (always(site, await local())) return 'always';
  return (await session()).once[tab.id] === site ? 'once' : null;
}

function refusal(site, name) {
  if (!site) return `agents act on http and https pages only, not on that page in this browser (${name})`;
  return `${site} is not on the sites the person allowed in this browser (${name}), and "Allow every site" is ` +
    'off there, so agents cannot act on it. Only the person at this browser can allow it: they turn "Allow every ' +
    'site" back on (the Rook button in the toolbar, or the Rook options page), or on that tab click the Rook ' +
    'button and choose "Allow this tab" (this visit) or "Always allow", or add the site on the options page.';
}

// -------------------------------------------------------------- what the person sees

async function badge() {
  const acting = running.size > 0;
  const text = link.state === 'on' ? (acting ? 'ACT' : 'ON') : link.state === 'failed' ? '!' : '';
  await chrome.action.setBadgeText({text});
  await chrome.action.setBadgeBackgroundColor({color: acting ? '#c2410c' : link.state === 'on' ? '#15803d' : '#6b7280'});
  await chrome.action.setTitle({title: link.state === 'on'
    ? (acting ? 'Rook: an agent is acting in this browser' : (await local()).everywhere
      ? 'Rook: agents on your band can act on every site' : 'Rook: agents on your band can act on the sites you allowed')
    : link.state === 'failed' ? 'Rook: not linked (' + link.why + ')' : 'Rook: off'});
  const {held} = await session();
  await titleGroups(acting ? 'Rook: acting' : 'Rook', held);
}

async function titleGroups(title, held) {
  const groups = new Set();
  for (const id of held) {
    try {
      const tab = await chrome.tabs.get(id);
      if (tab.groupId >= 0) groups.add(tab.groupId);
    } catch (e) { /* closed */ }
  }
  for (const g of groups) {
    try {
      const group = await chrome.tabGroups.get(g);
      if (group.title.startsWith('Rook') && group.title !== title) await chrome.tabGroups.update(g, {title});
    } catch (e) { /* gone */ }
  }
}

// A tab agents act in goes into the window's Rook group, unless the person keeps it in a group of
// their own (then it stays there; the badge still shows).
async function hold(tab) {
  const s = await session();
  if (!s.held.includes(tab.id)) await chrome.storage.session.set({held: [...s.held, tab.id]});
  if (tab.groupId >= 0) return;            // in a group already: the Rook one, or the person's own
  try {
    const [mine] = (await chrome.tabGroups.query({windowId: tab.windowId})).filter(g => g.title.startsWith('Rook'));
    if (mine) await chrome.tabs.group({tabIds: [tab.id], groupId: mine.id});
    else {
      const id = await chrome.tabs.group({tabIds: [tab.id], createProperties: {windowId: tab.windowId}});
      await chrome.tabGroups.update(id, {title: running.size ? 'Rook: acting' : 'Rook', color: 'orange'});
    }
  } catch (e) { /* a window that takes no groups (a popup window): the badge still shows */ }
}

async function release() {
  const {held} = await session();
  for (const id of held) {
    try {
      const tab = await chrome.tabs.get(id);
      const group = tab.groupId >= 0 ? await chrome.tabGroups.get(tab.groupId) : null;
      if (group && group.title.startsWith('Rook')) await chrome.tabs.ungroup(id);
    } catch (e) { /* closed */ }
  }
  // Rook's own groups whose tabs this run no longer lists (the list goes at a reload or browser restart).
  try {
    for (const group of await chrome.tabGroups.query({color: 'orange'})) {
      if (group.title !== 'Rook' && group.title !== 'Rook: acting') continue;
      const ids = (await chrome.tabs.query({groupId: group.id})).map(t => t.id);
      if (ids.length) await chrome.tabs.ungroup(ids);
    }
  } catch (e) { /* gone meanwhile */ }
  await chrome.storage.session.set({held: [], current: null});
}

async function note(cap, site, ok) {
  const {log} = await session();
  log.push({at: Date.now(), cap, site: site || '', ok});
  try {
    await chrome.storage.session.set({log});
  } catch (e) {          // the session store is full: the oldest half goes (the hub's journal keeps every call)
    await chrome.storage.session.set({log: log.slice(Math.floor(log.length / 2))});
  }
}

// -------------------------------------------------------------- the link

function open() {
  if (port) return;
  let gone = false;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch (e) {
    link = {state: 'failed', why: String(e.message || e)};
    badge();
    return;
  }
  link = {state: 'on', why: ''};
  port.onMessage.addListener(onMessage);
  port.onDisconnect.addListener(() => {
    if (gone) return;
    gone = true;
    const why = chrome.runtime.lastError ? chrome.runtime.lastError.message : 'the host ended';
    port = null;
    generation++;
    running.clear();
    link = {state: 'failed', why: /not found/i.test(why) ? NOT_SET_UP : why};
    badge();
  });
  local().then(({name}) => port && port.postMessage({type: 'hello', name, version: VERSION}));
  badge();
}

async function connect() {
  await chrome.storage.local.set({on: true});
  open();
}

async function stop() {
  generation++;
  for (const job of running.values()) job.cancelled = true;
  running.clear();
  await chrome.storage.local.set({on: false});
  if (port) {
    const p = port;
    port = null;
    p.disconnect();
  }
  await chrome.storage.session.set({once: {}});
  await release();
  link = {state: 'off', why: 'stopped'};
  await badge();
}

async function onMessage(message) {
  if (message.type === 'cancel') {
    const job = running.get(message.id);
    if (job) job.cancelled = true;
    return;
  }
  if (message.type !== 'call') return;
  const job = {cancelled: false, generation, site: null};
  running.set(message.id, job);
  badge();
  let reply;
  try {
    const run = CAPS[message.cap];
    if (!run) throw new Error(`this extension (${VERSION}) has no ${message.cap}: update it (browser-ext.setup, then reload it on chrome://extensions)`);
    reply = {type: 'reply', id: message.id, ok: true, result: await run(message.args || {}, job)};
  } catch (e) {
    reply = {type: 'reply', id: message.id, ok: false, error: String((e && e.message) || e)};
  }
  const live = running.delete(message.id) && job.generation === generation;
  if (message.cap !== 'tabs' && message.cap !== 'release') await note(message.cap, job.site, reply.ok);
  badge();
  if (live && port) port.postMessage(reply);
}

function alive(job) {
  if (job.cancelled || job.generation !== generation) throw new Error('stopped: the person pressed Stop, or the call was stopped');
}

// -------------------------------------------------------------- tabs agents may use

async function usableTabs() {
  const out = [];
  for (const tab of await chrome.tabs.query({})) {
    const how = await allowedHow(tab);
    if (how) out.push({tab, how});
  }
  return out;
}

// The agents' tab; refused unless it is on a site agents may use now (`anywhere`: goto, leaving it).
async function current(job, anywhere = false) {
  const {current, nextRef} = await session();
  const {name} = await local();
  if (current == null)
    throw new Error('no tab is picked for agents yet: browser-ext.tabs lists the tabs they may use; pick one with ' +
      'browser-ext.tab {index}, or open an allowed site with browser-ext.goto {url, new_tab: true}');
  let tab;
  try {
    tab = await chrome.tabs.get(current);
  } catch (e) {
    await chrome.storage.session.set({current: null});
    throw new Error('the tab agents were using is closed: browser-ext.tabs lists the ones they may use');
  }
  const site = siteOf(tab.url || '');
  job.site = site;
  if (!anywhere && !(await allowedHow(tab))) throw new Error(refusal(site, name));
  return {tab, site, nextRef};
}

function reach(error, url) {
  const text = String((error && error.message) || error);
  if (/cannot access|cannot be scripted|extensions gallery|chrome:\/\//i.test(text))
    return new Error(`Chrome does not let extensions into ${url || 'this page'} (its own chrome:// pages, the Web ` +
      "Store and other extensions' pages are out of reach): " + text);
  return error instanceof Error ? error : new Error(text);
}

// Run a page helper (page.js) in the tab, in the extension's isolated world, on `site` only.
async function inPage(tab, site, name, args) {
  let result;
  try {
    await chrome.scripting.executeScript({target: {tabId: tab.id}, files: ['page.js']});
    [result] = await chrome.scripting.executeScript({target: {tabId: tab.id}, args: [site, name, args || {}],
      func: (site, name, args) => {
        if (location.origin !== site) return {moved: location.origin};
        try {
          return {value: globalThis.RookPage(name, args)};
        } catch (e) {
          return {error: String(e.message || e)};
        }
      }});
  } catch (e) {
    throw reach(e, tab.url);
  }
  const out = result && result.result;
  if (!out) throw new Error('the page gave no answer (it was loading or closing): try again');
  if (out.moved) throw new Error(`the tab moved to ${out.moved} before acting: ` + refusal(out.moved, (await local()).name));
  if (out.error) throw new Error(out.error);
  return out.value;
}

// Wait until the tab has finished loading what an action set off. `started` is set by a listener put on
// before the action; a page that was not loading is not waited for. No time limit unless asked.
function watchLoad(tabId) {
  const seen = {started: false, finished: false, popped: null, wake: null};
  const updated = (id, info) => {
    if (id !== tabId) return;
    if (info.status === 'loading') { seen.started = true; seen.finished = false; }
    if (info.status === 'complete' && seen.started) seen.finished = true;
    if (seen.wake) seen.wake();
  };
  const created = (tab) => { if (tab.openerTabId === tabId) seen.popped = tab.id; };
  chrome.tabs.onUpdated.addListener(updated);
  chrome.tabs.onCreated.addListener(created);
  seen.stop = () => { chrome.tabs.onUpdated.removeListener(updated); chrome.tabs.onCreated.removeListener(created); };
  return seen;
}

async function settle(tabId, seen, job, wait = 'load', timeout = null) {
  const began = Date.now();
  try {
    await new Promise((r) => setTimeout(r, 50));      // what the action set off reaches the tab's events
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === 'loading') seen.started = true;
    } catch (e) {
      return;      // the action closed its own tab
    }
    while (seen.started && !(wait === 'commit' || seen.finished)) {
      alive(job);
      if (timeout != null && (Date.now() - began) / 1000 >= timeout)
        throw new Error(`still loading after ${timeout} s, as asked; the page goes on loading (browser-ext.snapshot shows how far it got)`);
      if (wait === 'domcontentloaded') {
        try {
          const [r] = await chrome.scripting.executeScript({target: {tabId}, func: () => document.readyState});
          if (r && r.result && r.result !== 'loading') break;
        } catch (e) { /* between documents */ }
      }
      await new Promise((r) => { seen.wake = r; setTimeout(r, 100); });
      const tab = await chrome.tabs.get(tabId).catch(() => null);
      if (!tab) return;
      if (tab.status === 'complete' && seen.started) seen.finished = true;
    }
  } finally {
    seen.stop();
  }
}

// What every action answers: where the agents' tab is now ({tab, url, title}), as the page says when
// agents may be there (a tab's title lags behind a page restored from the back-forward cache), and a
// note when it is somewhere they may not act.
// Until the tab shows another address than `from`, fully loaded.
async function moved(tabId, from, job, timeout) {
  const began = Date.now();
  for (;;) {
    alive(job);
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return;
    if (tab.status === 'complete' && tab.url !== from) return;     // no url: a page agents may not see
    if (timeout != null && (Date.now() - began) / 1000 >= timeout)
      throw new Error(`still loading after ${timeout} s, as asked; the page goes on loading`);
    await new Promise((r) => setTimeout(r, 50));
  }
}

async function reply(tab, extra) {
  const now = await chrome.tabs.get(tab.id).catch(() => tab);
  const out = {tab: await indexOf(now.id), url: now.url || '', title: now.title || ''};
  const how = await allowedHow(now);
  if (how) {
    try {
      const page = await inPage(now, siteOf(now.url), 'status', {});
      Object.assign(out, {url: page.url, title: page.title});
    } catch (e) { /* between documents: the tab's own fields */ }
  } else {
    out.note = 'this tab is now on ' + (siteOf(now.url) || now.url || 'a page agents may not see') + ': ' +
      refusal(siteOf(now.url), (await local()).name);
  }
  return Object.assign(out, extra || {});
}

async function indexOf(tabId) {
  const list = await usableTabs();
  const at = list.findIndex(u => u.tab.id === tabId);
  return at < 0 ? null : at;
}

// After an action that may open a tab: one it opened on an allowed site becomes the agents' tab.
async function popped(seen, out) {
  if (seen.popped == null) return out;
  let tab = await chrome.tabs.get(seen.popped).catch(() => null);
  for (let i = 0; tab && !tab.url && i < 50; i++) {
    await new Promise((r) => setTimeout(r, 100));
    tab = await chrome.tabs.get(seen.popped).catch(() => null);
  }
  if (!tab) return out;
  if (await allowedHow(tab)) {
    await chrome.storage.session.set({current: tab.id});
    await hold(tab);
    Object.assign(out, {tab: await indexOf(tab.id), url: tab.url, title: tab.title,
      note: 'a new tab opened and is now the agents\' tab; browser-ext.tabs lists them'});
  } else {
    out.note = 'a new tab opened on ' + (siteOf(tab.url || tab.pendingUrl) || 'a page') + ', which is not allowed, so it is not the agents\' tab';
  }
  return out;
}

// -------------------------------------------------------------- caps (the worker checked the arguments)

const CAPS = {
  async hello() {
    return {version: VERSION};
  },

  async tabs() {
    const {current} = await session();
    return {tabs: (await usableTabs()).map(({tab, how}, index) => ({
      index, id: tab.id, url: tab.url || '', title: tab.title || '', current: tab.id === current, allowed: how}))};
  },

  async tab(args, job) {
    const list = await usableTabs();
    const found = args.id != null ? list.find(u => u.tab.id === args.id) : list[args.index];
    if (!found) throw new Error(`no tab agents may use has ${args.id != null ? 'id ' + args.id : 'index ' + args.index}: browser-ext.tabs lists them`);
    job.site = siteOf(found.tab.url);
    await chrome.storage.session.set({current: found.tab.id});
    await hold(found.tab);
    if (args.front) {
      await chrome.tabs.update(found.tab.id, {active: true});
      await chrome.windows.update(found.tab.windowId, {focused: true});
    }
    return CAPS.tabs();
  },

  async goto(args, job) {
    const l = await local();
    const {name} = l;
    const s = await session();
    let tab = null;
    if (['back', 'forward', 'reload'].includes(args.url)) {
      if (args.new_tab) throw new Error('new_tab goes with an address, not ' + args.url);
      tab = (await current(job)).tab;
      const seen = watchLoad(tab.id);
      if (args.url === 'reload') {
        await chrome.tabs.reload(tab.id);
        await settle(tab.id, seen, job, args.wait, args.timeout);
      } else {
        seen.stop();
        await (args.url === 'back' ? chrome.tabs.goBack(tab.id) : chrome.tabs.goForward(tab.id)).catch(() => {
          throw new Error(`there is no page to go ${args.url} to in this tab`);
        });
        await moved(tab.id, tab.url, job, args.timeout);   // a page from the back-forward cache fires no load
      }
      return reply(tab, {status: await statusOf(tab.id)});
    }
    if (!args.new_tab) tab = (await current(job, true)).tab;
    const site = siteOf(args.url);
    job.site = site;
    if (!site) throw new Error('agents may load http and https addresses only, not ' + args.url);
    const ok = always(site, l) || (tab && s.once[tab.id] === site && siteOf(tab.url) === site);
    if (!ok) throw new Error(refusal(site, name) + (tab && s.once[tab.id] ? ' (this tab was allowed once for ' +
      s.once[tab.id] + ' only)' : ''));
    alive(job);
    let seen;
    if (args.new_tab) {          // in the background, in the window of the agents' tab: the person's view stays
      const near = s.current != null ? await chrome.tabs.get(s.current).catch(() => null) : null;
      tab = await chrome.tabs.create({url: args.url, active: false, ...(near ? {windowId: near.windowId} : {})});
      seen = watchLoad(tab.id);
      seen.started = true;       // a tab made with an address is loading it until it is done
      await chrome.storage.session.set({current: tab.id});
      await hold(tab);
    } else {
      await hold(tab);
      seen = watchLoad(tab.id);
      await chrome.tabs.update(tab.id, {url: args.url});
    }
    await settle(tab.id, seen, job, args.wait, args.timeout);
    const out = await reply(tab, {status: await statusOf(tab.id)});
    if (args.snapshot && !out.note) out.snapshot = await snap(tab, job);
    return out;
  },

  async snapshot(args, job) {
    const {tab, site} = await current(job);
    const found = await snapshotOf(tab, site, args.selector);
    return reply(tab, {snapshot: found.text, refs: found.refs});
  },

  async read(args, job) {
    const {tab, site} = await current(job);
    return reply(tab, {text: await inPage(tab, site, 'read', {selector: args.selector})});
  },

  async click(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    const seen = watchLoad(tab.id);
    let point;
    try {
      point = await inPage(tab, site, 'click', {target: args.target, double: !!args.double});
    } catch (e) {
      seen.stop();
      throw e;
    }
    await settle(tab.id, seen, job);
    if (point.opens && seen.popped == null) {
      const site = siteOf(point.opens);
      if (always(site, await local())) {
        const made = await chrome.tabs.create({url: point.opens, openerTabId: tab.id, active: false, windowId: tab.windowId});
        const waiting = watchLoad(made.id);
        waiting.started = true;
        await settle(made.id, waiting, job);
        seen.popped = made.id;
      } else {
        const out = await reply(tab, point.covered ? {covered_by: point.covered} : {});
        out.note = 'the link opens ' + (site || point.opens) + ' in another tab, which is not an allowed site, so it was not opened';
        return out;
      }
    }
    const out = await popped(seen, await reply(tab, point.covered ? {covered_by: point.covered} : {}));
    if (args.snapshot && !out.note) out.snapshot = await snap(await chrome.tabs.get(tab.id), job);
    return out;
  },

  async type(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    await inPage(tab, site, 'focus', {target: args.target, place: args.clear === false ? 'end' : 'all'});
    if (args.text !== '' || args.clear !== false) await inPage(tab, site, 'insert', {text: args.text});
    let done = null;
    if (args.submit) {
      const seen = watchLoad(tab.id);
      done = (await inPage(tab, site, 'key', ENTER).catch((e) => { seen.stop(); throw e; })).done;
      await settle(tab.id, seen, job);
    }
    const out = await reply(tab, args.submit && !done ? {note: 'Enter was sent, but nothing here takes it as a submit'} : {});
    if (args.snapshot && !out.note) out.snapshot = await snap(tab, job);
    return out;
  },

  async press(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    if (args.target) await inPage(tab, site, 'focus', {target: args.target, place: null});
    const seen = watchLoad(tab.id);
    const did = await inPage(tab, site, 'key', args.key).catch((e) => { seen.stop(); throw e; });
    await settle(tab.id, seen, job);
    const extra = did.done ? {done: did.done} : {note: did.cancelled ? 'the page took the key (it cancelled it)'
      : 'sent to the page as key events only: Chrome\'s own action for this key does not follow keys an extension sends'};
    const out = await popped(seen, await reply(tab, extra));
    if (args.snapshot && !out.note) out.snapshot = await snap(await chrome.tabs.get(tab.id), job);
    return out;
  },

  async select(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    return reply(tab, {selected: await inPage(tab, site, 'choose', {target: args.target, option: args.option})});
  },

  async scroll(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    const now = await inPage(tab, site, 'scroll', args);
    return reply(tab, now);
  },

  async wait(args, job) {
    const {tab, site} = await current(job);
    const began = Date.now();
    for (;;) {
      alive(job);
      const now = await chrome.tabs.get(tab.id).catch(() => null);
      if (!now) throw new Error('the tab closed while waiting');
      let met = false;
      if (siteOf(now.url) === site) {
        try {
          met = args.js != null ? !!(await mainWorld(now, site, args.js, true)).value
            : await inPage(now, site, 'condition', {text: args.text ?? null, target: args.target, state: args.state || 'visible'});
        } catch (e) {
          const text = String(e.message || e);
          if (!/no answer|moved|Frame with ID|No frame|closed|loading/i.test(text)) throw e;   // the condition itself is wrong
        }
      } else if (!(await allowedHow(now))) {
        throw new Error('the tab left the site while waiting: ' + refusal(siteOf(now.url), (await local()).name));
      }
      if (met) return reply(now, {waited: Math.round((Date.now() - began) / 10) / 100});
      if (args.timeout != null && (Date.now() - began) / 1000 >= args.timeout)
        throw new Error(`not yet after ${args.timeout} s, as asked: still waiting for ` +
          (args.text != null ? 'text ' + JSON.stringify(args.text) : args.target ? `${args.target} ${args.state || 'visible'}` : args.js));
      await new Promise((r) => setTimeout(r, 100));
    }
  },

  async eval(args, job) {
    const {tab, site} = await current(job);
    await hold(tab);
    return reply(tab, await mainWorld(tab, site, args.js, false));
  },

  async screenshot(args, job) {
    const {tab, site} = await current(job);
    if (!tab.active) throw new Error('this tab is not the one showing in its window, and an extension can picture ' +
      'only what shows: browser-ext.tab {index, front: true} brings it to the front (the person sees it switch), ' +
      'then take the screenshot');
    const box = args.target ? await inPage(tab, site, 'box', {target: args.target}) : null;
    const format = args.format === 'jpeg' ? 'jpeg' : 'png';
    let url;
    try {
      url = await chrome.tabs.captureVisibleTab(tab.windowId, {format, ...(args.quality != null && format === 'jpeg' ? {quality: args.quality} : {})});
    } catch (e) {
      throw reach(e, tab.url);
    }
    let data = url.slice(url.indexOf(',') + 1);
    if (box) {
      const image = await createImageBitmap(await (await fetch(url)).blob());
      const w = Math.max(1, Math.min(Math.round(box.width), image.width - Math.round(box.x)));
      const h = Math.max(1, Math.min(Math.round(box.height), image.height - Math.round(box.y)));
      const canvas = new OffscreenCanvas(w, h);
      canvas.getContext('2d').drawImage(image, Math.round(box.x), Math.round(box.y), w, h, 0, 0, w, h);
      const blob = await canvas.convertToBlob({type: 'image/' + format, ...(args.quality != null ? {quality: args.quality / 100} : {})});
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let text = '';
      for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      data = btoa(text);
    }
    return reply(tab, {data, mime: 'image/' + format});
  },

  async close(args, job) {
    if (args.tab == null && args.id == null) {        // let go: nothing is closed
      await release();
      await badge();
      return {released: true};
    }
    const list = await usableTabs();
    const found = args.id != null ? list.find(u => u.tab.id === args.id) : list[args.tab];
    if (!found) throw new Error(`no tab agents may use has ${args.id != null ? 'id ' + args.id : 'index ' + args.tab}: browser-ext.tabs lists them`);
    job.site = siteOf(found.tab.url);
    await chrome.tabs.remove(found.tab.id);
    return CAPS.tabs();
  },

  async release() {
    await release();
    await badge();
    return {released: true};
  },

  // Load the files browser-ext.setup unpacked last: answer first, then reload. The link drops and comes
  // back by itself (the person's `on` is kept); the tabs stay as they are.
  async reload() {
    setTimeout(() => chrome.runtime.reload(), 1000);
    return {reloading: true, version: VERSION};
  },
};

async function statusOf(tabId) {
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab || !(await allowedHow(tab))) return null;
  try {
    const [r] = await chrome.scripting.executeScript({target: {tabId}, func: () =>
      (performance.getEntriesByType('navigation')[0] || {}).responseStatus || null});
    return r ? r.result : null;
  } catch (e) {
    return null;
  }
}

async function snapshotOf(tab, site, selector) {
  const {nextRef} = await session();
  const found = await inPage(tab, site, 'snapshot', {base: nextRef, selector: selector || null});
  const s = await session();
  if (found.next > s.nextRef) await chrome.storage.session.set({nextRef: found.next});
  return found;
}

async function snap(tab, job) {
  const now = await chrome.tabs.get(tab.id);
  const site = siteOf(now.url);
  if (!(await allowedHow(now))) return undefined;
  job.site = site;
  return (await snapshotOf(now, site, null)).text;
}

// Script as the page, in its own (main) world, through chrome.userScripts: Chrome compiles it, so a
// page's Content-Security-Policy does not stop it. An expression or a function (called; a promise is
// awaited), else statements run as an async function's body (`return` gives the answer). Chrome tells
// nothing of a script that fails, so each form answers an envelope of its own: no envelope means the
// form did not compile. Any password field's value found in the answer is masked, in the page (page.js,
// mask), so the value never leaves it.
async function mainWorld(tab, site, js, quiet) {
  if (!chrome.userScripts || !chrome.userScripts.execute) throw new Error(NO_USER_SCRIPTS);
  const head = `const __guard = () => { if (location.origin !== ${JSON.stringify(site)}) throw new Error("the tab moved to " + location.origin); };
    const __json = (v) => { if (v === undefined) return null;
      if (typeof Node !== 'undefined' && v instanceof Node) return JSON.stringify('<' + v.nodeName.toLowerCase() + '>');
      let s; try { s = JSON.stringify(v); } catch (e) { s = JSON.stringify(String(v)); }
      return s === undefined ? JSON.stringify(String(v)) : s; };
    const __fail = (e) => ({rook: 'error', error: String(e && e.message !== undefined ? (e.name && e.name !== 'Error' ? e.name + ': ' : '') + e.message : e)});`;
  const forms = [
    `(async () => { ${head} try { __guard(); let v = (\n${js}\n); if (typeof v === 'function') v = v(); return {rook: 'ok', json: __json(await v)}; } catch (e) { return __fail(e); } })()`,
    `(async () => { ${head} try { __guard(); return {rook: 'ok', json: __json(await (async () => {\n${js}\n})())}; } catch (e) { return __fail(e); } })()`,
  ];
  let r = null;
  for (const code of forms) {
    r = await runCode(tab, code);
    if (r && r.rook) break;
  }
  if (!r || !r.rook) throw new Error('the script does not compile: give an expression, a function such as () => ' +
    'document.title, or statements that end with return');
  if (r.rook === 'error') throw new Error(r.error);
  const text = r.json == null ? null : await inPage(tab, site, 'mask', {text: r.json});
  const value = text == null ? null : JSON.parse(text);
  return quiet ? {value} : {value, json: text};
}

async function runCode(tab, code) {
  let results;
  try {
    results = await chrome.userScripts.execute({target: {tabId: tab.id}, world: 'MAIN', injectImmediately: true, js: [{code}]});
  } catch (e) {
    const text = String(e.message || e);
    if (/user ?scripts/i.test(text) && /enabled|allow|toggle|developer/i.test(text)) throw new Error(NO_USER_SCRIPTS);
    throw reach(e, tab.url);
  }
  const r = results && results[0];
  return r && r.result && typeof r.result === 'object' ? r.result : null;
}

// -------------------------------------------------------------- the person's own pages (popup, options)

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  // Only this extension's own pages: never a page, a script injected into one, or another extension.
  if (sender.id !== chrome.runtime.id || !sender.url || !sender.url.startsWith(OWN)) return false;
  person(message).then(respond, (e) => respond({error: String(e.message || e)}));
  return true;
});

async function person(message) {
  const s = await session();
  switch (message.ui) {
    case 'connect': await connect(); break;
    case 'stop': await stop(); break;
    case 'name': {
      const name = String(message.name || '').trim();
      if (!/^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(name)) throw new Error("a name of letters, digits, '-', '_' and '.'");
      await chrome.storage.local.set({name});
      if (port) port.postMessage({type: 'hello', name, version: VERSION});
      break;
    }
    case 'allow-once': {
      const tab = await chrome.tabs.get(message.tab);
      const site = siteOf(tab.url);
      if (!site) throw new Error('agents can act on http and https pages only');
      await chrome.storage.session.set({once: Object.assign(s.once, {[tab.id]: site}), current: tab.id});
      await hold(tab);
      break;
    }
    case 'allow-site': {
      const site = siteFrom(message.site);
      if (!site) throw new Error('give a site as example.com or https://example.com');
      const {sites} = await local();
      if (!sites.includes(site)) await chrome.storage.local.set({sites: [...sites, site].sort()});
      if (message.tab != null) await chrome.storage.session.set({current: message.tab});
      break;
    }
    case 'everywhere': {
      if (typeof message.on !== 'boolean') throw new Error('on: true or false');
      await chrome.storage.local.set({everywhere: message.on});
      break;
    }
    case 'remove-site': {
      const {sites} = await local();
      await chrome.storage.local.set({sites: sites.filter(x => x !== message.site)});
      break;
    }
    case 'forget-once': {
      delete s.once[message.tab];
      await chrome.storage.session.set({once: s.once});
      break;
    }
  }
  await badge();
  const now = await session();
  const l = await local();
  let tab = null;
  if (message.tab != null) {
    const t = await chrome.tabs.get(message.tab).catch(() => null);
    if (t) tab = {id: t.id, site: siteOf(t.url || ''), allowed: await allowedHow(t), agents: t.id === now.current};
  }
  const once = [];
  for (const [id, site] of Object.entries(now.once)) once.push({tab: Number(id), site});
  return {link, version: VERSION, on: l.on, name: l.name, sites: l.sites, everywhere: l.everywhere, once, tab, log: now.log,
    acting: running.size};
}

// -------------------------------------------------------------- tabs coming and going

chrome.tabs.onUpdated.addListener(async (id, info) => {
  if (!info.url) return;
  const s = await session();
  if (s.once[id] && siteOf(info.url) !== s.once[id]) {       // a once-allowed tab left its site: the grant ends
    delete s.once[id];
    await chrome.storage.session.set({once: s.once});
  }
});

chrome.tabs.onRemoved.addListener(async (id) => {
  const s = await session();
  const changes = {};
  if (s.once[id]) { delete s.once[id]; changes.once = s.once; }
  if (s.current === id) changes.current = null;
  if (s.held.includes(id)) changes.held = s.held.filter(x => x !== id);
  if (Object.keys(changes).length) await chrome.storage.session.set(changes);
});

// Scripts injected into pages run as content scripts, which may read storage.local by default: this
// keeps the person's choices to the extension's own pages and this worker.
chrome.storage.local.setAccessLevel?.({accessLevel: 'TRUSTED_CONTEXTS'}).catch(() => {});

// Every start of this service worker (the browser starting, or Chrome waking it): linked again if the
// person left it on.
local().then(({on}) => { if (on) open(); else badge(); });
