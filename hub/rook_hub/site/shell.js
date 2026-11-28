/* Rook hub site: the shell (P1, P2, P6, P10).
   The login (or setup, while the hub has no user), the sidebar (a Pinned
   strip, then the segments with the pages installed in them), pins kept at
   the hub, the page header's pin control, a row menu, a toast line, and the
   background rook scene. A page is an ES module whose default export is a
   Vue component; the hub says which pages exist and where their modules are
   (GET /api/session). */
const { createApp, reactive, markRaw } = Vue;

/* A site file's address with its version (house agent HA5), from the page's import map: for what
   is loaded other than by import (an image, a stylesheet). An address it does not know is as given. */
const VERSIONS = (() => {
  try { return JSON.parse(document.querySelector('script[type="importmap"]').textContent).imports || {}; }
  catch (e) { return {}; }
})();
export const asset = path => VERSIONS[path] || path;

export const store = reactive({ user: null, hub: { name: null }, nav: [], pins: [], toast: '', ready: false,
  view: location.pathname + location.search,   // the page's current view, so the strip can follow it (P6)
  navOpen: false });                           // a phone's sidebar, slid over the page (brief AP10)

/* ---------------- Talking to the hub ---------------- */
/* `signal`: an AbortController's, for a request the page may let go of (held, below). */
export async function api(method, path, body, signal) {
  const response = await fetch(path, {
    method, credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== '/api/login') store.user = null;   // show the login
  if (!response.ok) {
    const error = new Error(data.message ? data.message + (data.next ? ' ' + data.next : '') : response.statusText);
    error.data = data;
    throw error;
  }
  return data;
}

/* One cap call as the logged-in user, journaled under them with `why` (L1): how a page,
   core's or a plugin's, calls a cap (Bake 13 Nov). The cap's result, or for a cap that
   opens a stream its stream_open reply; an error throws, saying what to try next. A call
   still running after the hub's wait (45 s) answers {running: true, id, worker, stream,
   follow}: `await answer.follow()` gives its result, or throws its error, when it ends. */
export async function call(worker, cap, args, why) {
  return called(await api('POST', '/api/call', { worker, cap, args: args || {}, why }));
}

/* call(), for a call that reads with a wait (the dock's agent.chat.read): asked through held(). */
export async function callHeld(worker, cap, args, why) {
  return called(await held('POST', '/api/call', { worker, cap, args: args || {}, why }));
}

function called(reply) {
  if (reply.type === 'running')      // still running after the hub's wait (Bake 13 Nov): it goes on by itself
    return { running: true, id: reply.id, worker: reply.worker, stream: reply.stream, follow: () => follow(reply.stream) };
  return reply.type === 'result' ? reply.result : reply;
}

/* A read the hub may hold open while nothing new comes (one with a wait), asked so that a page
   being left lets go of it (house agent brief HA7). On plain HTTP/1.1 a browser keeps six
   connections to the hub, and a page left goes into the back-forward cache: had it kept its reads
   open there, six pages left within a read's wait would hold every connection, and the next page's
   own files would wait for the oldest read to end. So on pagehide every such read is let go of,
   and on pageshow (the page back from the cache) each is asked again, the same read from the same
   place, so nothing is missed. It ends nothing anyone asked for: the hub answers that read to no
   one, and the page asks again once it is shown. Answers as api() does. */
let away = null;                // while the page is left: a promise its next pageshow keeps
let back = () => {};
const holding = new Set();      // the AbortController of each such read open now
addEventListener('pagehide', () => {
  away = away || new Promise(done => { back = done; });
  for (const reading of holding) reading.abort();
});
addEventListener('pageshow', () => {
  const shown = back;
  away = null;
  back = () => {};
  shown();
});
export async function held(method, path, body) {
  for (;;) {
    if (away) await away;
    const reading = new AbortController();
    holding.add(reading);
    try {
      return await api(method, path, body, reading.signal);
    } catch (e) {
      if (!reading.signal.aborted) throw e;      // let go of as the page was left: asked again once it is back
    } finally {
      holding.delete(reading);
    }
  }
}

/* A long call's stream, read with waits until the hub closes it at the call's end. Resolves to
   what call() would have returned had the call been quick, or throws its error the same way.
   A result that came in pieces (brief 54; its reply has `parts`) is the first `parts` entries
   joined, as JSON. Following starts nothing: the call runs once, whoever follows it. */
export async function follow(stream) {
  let from = 0;
  const entries = [];
  for (;;) {
    const read = await held('GET', `/api/streams/${encodeURIComponent(stream)}/read?from=${from}&wait=25`);
    entries.push(...read.entries);
    from = read.next;
    if (!read.open) break;
  }
  const bytes = entry => Uint8Array.from(atob(entry.data), c => c.charCodeAt(0));
  const reply = JSON.parse(new TextDecoder().decode(bytes(entries[entries.length - 1])));
  if (reply.type === 'result' && reply.parts) {
    const text = new TextDecoder();
    const joined = entries.slice(0, reply.parts).map((entry, i) => text.decode(bytes(entry), { stream: i + 1 < reply.parts })).join('');
    return JSON.parse(joined);
  }
  if (reply.type === 'error') {
    const error = new Error(reply.message + (reply.next ? ' ' + reply.next : ''));
    error.data = reply;
    throw error;
  }
  return reply.type === 'result' ? reply.result : reply;
}

let toastTimer;
export function toast(message) {
  store.toast = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { store.toast = ''; }, 2600);
}

/* ---------------- Views and pins (P6) ---------------- */
/* A view is a page path plus its state in the query string, so a pin restores it. */
export function viewHref(path, state) {
  const query = new URLSearchParams();
  Object.entries(state || {}).forEach(([k, v]) => { if (v !== '' && v != null && v !== false) query.set(k, v); });
  const qs = query.toString();
  return path + (qs ? '?' + qs : '');
}
export function showView(path, state) {
  history.replaceState(null, '', viewHref(path, state));
  store.view = location.pathname + location.search;
}
const sameView = (a, b) => {
  const norm = href => { const u = new URL(href, location.origin); return u.pathname + '?' + [...u.searchParams].sort().map(x => x.join('=')).join('&'); };
  return norm(a) === norm(b);
};

export const pins = {
  find(href) { return store.pins.find(p => sameView(p.href, href)); },
  async save(list) { store.pins = (await api('PUT', '/api/pins', { pins: list })).pins; },
  async add(label, href) {
    if (pins.find(href)) { toast('Already pinned: ' + label); return; }
    await pins.save([...store.pins, { label, href }]);
    toast('Pinned “' + label + '” to the sidebar');
  },
  async remove(index) {
    const [gone] = store.pins.slice(index, index + 1);
    await pins.save(store.pins.filter((_, i) => i !== index));
    toast('Unpinned “' + gone.label + '”');
  },
  async toggle(label, href) {
    const hit = store.pins.findIndex(p => sameView(p.href, href));
    if (hit >= 0) await pins.remove(hit); else await pins.add(label, href);
  },
  async move(from, to) {
    if (from === to) return;
    const list = [...store.pins];
    const [pin] = list.splice(from, 1);
    list.splice(to, 0, pin);
    await pins.save(list);
  },
};

const TACK = 'M9 3h6l-1 6 3 3v2h-4l-1 7-1-7H7v-2l3-3z';

/* The page header's pin control: pins the current view. */
const PinView = {
  props: { label: String, href: String },
  data() { return { store }; },
  computed: { on() { return !!pins.find(this.href); } },
  methods: { click() { pins.toggle(this.label, this.href).catch(e => toast(e.message)); } },
  template: `<button class="tack-btn" :class="{on}" type="button" @click="click" :aria-pressed="on"
      :title="(on ? 'Unpin ' : 'Pin this view to the sidebar: ') + label">
    <svg viewBox="0 0 24 24" :fill="on ? 'currentColor' : 'none'" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" aria-hidden="true"><path d="${TACK}"/></svg>
    <span>{{ on ? 'Pinned' : 'Pin view' }}</span><small>{{ label }}</small></button>`,
};

/* A row's menu. items: [{label, pin: {label, href}} | {label, run()}] */
let openMenu = null;
document.addEventListener('click', () => { if (openMenu) { openMenu.open = false; openMenu = null; } });
const RowMenu = {
  props: { items: Array, label: { type: String, default: 'More actions' } },
  data() { return { open: false }; },
  methods: {
    toggle() { if (openMenu && openMenu !== this) openMenu.open = false; this.open = !this.open; openMenu = this.open ? this : null; },
    pick(item) {
      this.open = false; openMenu = null;
      const done = item.pin ? pins.add(item.pin.label, item.pin.href) : Promise.resolve(item.run && item.run());
      done.catch(e => toast(e.message));
    },
  },
  template: `<span class="rowmenu" @click.stop>
    <button class="kebab" type="button" :aria-label="label" :aria-expanded="open" @click="toggle">⋮</button>
    <div v-if="open" class="menu" role="menu">
      <button v-for="it in items" :key="it.label" type="button" role="menuitem" :class="{pinit: it.pin}" @click="pick(it)">
        <svg v-if="it.pin" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="${TACK}"/></svg>{{ it.label }}</button>
    </div></span>`,
};

/* ---------------- Sidebar (P2) ---------------- */
const SideBar = {
  props: ['active'],
  data() { return { store, drag: null, over: null, host: location.host }; },
  mounted() { this.$refs.art.appendChild(artToggle); },   // the scene's pause control lives in the sidebar
  methods: {
    isHere(p) { return sameView(p.href, store.view); },
    start(i, e) { this.drag = i; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(i)); },
    enter(i) { if (this.drag != null) this.over = i; },
    drop(i) { if (this.drag != null) pins.move(this.drag, i).catch(e => toast(e.message)); this.drag = this.over = null; },
    end() { this.drag = this.over = null; },
    nudge(i, d) { const j = i + d; if (j >= 0 && j < store.pins.length) pins.move(i, j).catch(e => toast(e.message)); },
    remove(i) { pins.remove(i).catch(e => toast(e.message)); },
    split(label) { const i = label.indexOf(': '); return i < 0 ? ['', label] : [label.slice(0, i), label.slice(i + 2)]; },
    chosen(e) { if (e.target.closest('a')) store.navOpen = false; },   // a page chosen: a phone's sidebar closes
    async logout() { await api('POST', '/api/logout').catch(() => {}); store.user = null; store.pins = []; },
  },
  template: `<aside class="sidebar" id="site-nav" @click="chosen">
    <a class="brand" href="/" :title="store.hub.name ? store.hub.name + ' · ' + host : 'Rook hub'">
      <img src="${asset('/site/assets/rook-logo.png')}" alt="" width="30" height="45">
      <div><b>♜ ROOK</b><small>{{ store.hub.name || host }}</small></div></a>
    <div>
      <div class="nav-label"><span>Pinned</span></div>
      <ol class="pinned-strip" aria-label="Pinned views; drag to reorder">
        <li v-for="(p, i) in store.pins" :key="p.href + i" class="pin" :class="{dragging: drag===i, over: over===i && drag!==i, here: isHere(p), gone: p.gone}"
            draggable="true" @dragstart="start(i, $event)" @dragenter.prevent="enter(i)" @dragover.prevent @drop.prevent="drop(i)" @dragend="end">
          <span class="grip" aria-hidden="true" title="Drag to reorder">⠿</span>
          <a :href="p.href" :title="p.gone ? 'Gone: ' + p.gone : p.label"><i v-if="split(p.label)[0]">{{ split(p.label)[0] }}</i>{{ split(p.label)[1] }}<small v-if="p.gone" class="pin-gone">page gone</small></a>
          <button type="button" class="pin-x" @click="remove(i)" :aria-label="'Unpin ' + p.label" title="Unpin">×</button>
          <span class="sr-move"><button type="button" @click="nudge(i,-1)" :aria-label="'Move ' + p.label + ' up'">↑</button><button type="button" @click="nudge(i,1)" :aria-label="'Move ' + p.label + ' down'">↓</button></span>
        </li>
        <li v-if="!store.pins.length" class="pin-empty">Nothing pinned. Use <b>Pin view</b> in a page header or <b>⋮ › Pin</b> on a row.</li>
      </ol>
    </div>
    <div v-for="seg in store.nav" :key="seg.segment">
      <div class="nav-label"><span>{{ seg.segment }}</span></div>
      <nav class="nav">
        <a v-for="p in seg.pages" :key="p.id" :href="p.path" :class="{active: p.id===active}" :aria-current="p.id===active ? 'page' : null">{{ p.label }}</a>
      </nav>
    </div>
    <div class="side-foot">signed in as <span style="color:var(--fg-soft)">{{ store.user.name }}</span><br>
      <button type="button" class="linkish" @click="logout">log out</button>
      <span ref="art"></span></div>
  </aside>`,
};

/* ---------------- Login (T4), or setup while the hub has no user ---------------- */
/* Setup (Bake 13 Nov): the hub's first user is made here, and signed in. The login asks the
   hub whether setup is needed; if that request fails, it shows the login as before. Setup asks
   for the password twice and sends nothing while the two differ (T4; Bake 13 Nov): a typing
   mistake there would leave a hub whose only user nobody can log in as. */
const LoginView = {
  emits: ['in'],
  data() { return { name: '', password: '', repeat: '', error: '', busy: false, setup: null, asked: false }; },
  computed: {
    differs() { return !!this.setup && this.repeat !== '' && this.repeat !== this.password; },
  },
  async mounted() {
    try { const state = await api('GET', '/api/setup'); if (state.needed) this.setup = state; } catch (e) { /* show the login */ }
    this.asked = true;
  },
  methods: {
    async submit() {
      this.error = '';
      if (this.setup && this.repeat !== this.password) return;      // the message under the fields says why
      this.busy = true;
      try {
        await api('POST', this.setup ? '/api/setup' : '/api/login', { name: this.name, password: this.password });
        this.password = ''; this.repeat = ''; this.$emit('in');
      } catch (e) {
        this.error = e.message;
        if (e.data && e.data.code === 'setup_done') this.setup = null;   // someone else set it up: log in instead
      }
      this.busy = false;
    },
  },
  template: `<main class="login">
    <form v-if="asked" class="panel login-box" :class="{setup}" @submit.prevent="submit">
      <div class="brand"><img src="${asset('/site/assets/rook-logo.png')}" alt="" width="30" height="45"><div><b>♜ ROOK</b><small>{{ setup ? 'set up this hub' : 'log in to this hub' }}</small></div></div>
      <template v-if="setup">
        <p class="login-note">This hub has no user yet. Choose a name and a password for its first user.</p>
        <p v-if="setup.vault_key_file" class="callout login-note">The vault key is in <b class="mono">{{ setup.vault_key_file }}</b>.
          Back up that file, apart from the hub’s data: if it is lost, every secret in the vault is lost with it.</p>
      </template>
      <label class="field">Name<input class="mono" v-model="name" autocomplete="username" required autofocus></label>
      <label class="field">Password<input class="mono" type="password" v-model="password" :autocomplete="setup ? 'new-password' : 'current-password'" required></label>
      <label v-if="setup" class="field">Repeat password<input class="mono" type="password" v-model="repeat" autocomplete="new-password" required></label>
      <p v-if="differs" class="login-error" role="alert">The two passwords differ. Type the same password in both fields.</p>
      <p v-if="error" class="login-error" role="alert">{{ error }}</p>
      <button class="btn primary" type="submit" :disabled="busy">{{ setup ? 'Create user and log in' : 'Log in' }}</button>
    </form></main>`,
};

const Toast = {
  data() { return { store }; },
  template: `<div class="toast" role="status" aria-live="polite" :class="{on: !!store.toast}">{{ store.toast }}</div>`,
};

/* ---------------- Background rook scene (P10) ---------------- */
const SKETCH = `<svg class="rook-sketch" viewBox="0 0 600 760" fill="none" xmlns="http://www.w3.org/2000/svg">
    <defs><pattern id="rook-hatch" width="9" height="9" patternUnits="userSpaceOnUse" patternTransform="rotate(-32)"><path d="M0 0V9" style="stroke:var(--art-hatch)" stroke-width=".6" opacity=".4"/></pattern></defs>
    <g style="stroke:var(--art-line)" stroke-width=".65" opacity=".6"><ellipse cx="310" cy="622" rx="174" ry="62"/><ellipse cx="310" cy="622" rx="205" ry="76" stroke-dasharray="3 5"/><path d="M76 622H543M310 110V716M160 205V635M149 205H173M149 623H173" stroke-dasharray="4 5"/></g>
    <g style="stroke:var(--art-ink)" stroke-width="1.4"><path d="M209 604L215 579L243 564L254 519L266 333L247 310L232 305V236L251 218V183L280 171V208L306 203V162L339 165V204L367 214V176L392 191V235L404 251V306L386 324L365 344L372 528L385 569L411 590V617L378 639L253 639Z" style="fill:var(--art-fill)"/>
    <path d="M254 519L266 333L306 348L302 554L269 568L243 564Z" fill="url(#rook-hatch)"/>
    <path d="M232 305L305 328L404 306M247 310L306 348L386 324M215 579L276 603L385 569M209 604L276 627L411 590M276 627V646M280 171L298 183V211M339 165L351 183V210M367 214L391 236M251 218L278 229L306 221L338 230L368 226L392 241M243 564L302 581L385 569M266 333L302 350L365 344"/>
    </g><g style="stroke:var(--art-ink)" opacity=".22"><path d="M211 608L218 581L247 565L257 520L269 334M233 309L305 333L405 309M247 643L380 642L413 619"/></g>
  </svg>`;
function mountArt() {
  const host = document.createElement('div');
  host.className = 'rook-art'; host.id = 'rook-art'; host.setAttribute('aria-hidden', 'true'); host.dataset.mode = 'sketch';
  host.innerHTML = SKETCH + '<div class="rook-canvas"></div><span class="plate-number">FIG. 01 / CASTELLUM</span><span class="plate-caption"><b>ROOK / YOUR MACHINES, YOUR MOVE</b><br>ENCRYPTED · AGENT MESH · POWERFUL</span>';
  document.body.prepend(host);
  if (navigator.connection && navigator.connection.saveData) return;   // keep the drawing, skip three.js
  import('/site/vendor/rook-scene.js').then(({ mountRook }) => mountRook(host, artToggle)).catch(() => {});
}
/* One pause button for the scene, made once: the scene shows it when it animates, and the
   sidebar holds it while someone is logged in (the login page has no sidebar). */
const artToggle = Object.assign(document.createElement('button'), { className: 'art-toggle', type: 'button', hidden: true, textContent: 'Pause artwork' });

/* ---------------- Plugins' shell parts (house agent brief HA1) ---------------- */
/* 0.5's manifest `shell:`, on core: files a plugin's site section lists under `shell`, loaded on
   every page once a person is signed in, in order: a stylesheet as a <link>, a script as a
   classic <script> (not a module, so the parts share one scope, as 0.5's did). They hook in
   through window.shellHooks.starting (run once all have loaded) and reach the shell through
   window.rookShell. The shell gives every page two places for them: #work, a pane at the head
   of the page area (empty and hidden until a part fills it), and #shell-dock, beside the page.
   A part that fails to load is said in the toast line; the rest of the site works. */
window.shellHooks = { starting: [] };
let shellParts = null;
function loadShellParts(parts, page) {
  if (shellParts) return shellParts;
  window.rookShell = { api, call, callHeld, held, follow, toast, store, page,
    async reloadNav() { store.nav = (await api('GET', '/api/session')).nav; } };
  shellParts = (async () => {
    for (const part of parts) {
      await new Promise(done => {
        const node = part.kind === 'style'
          ? Object.assign(document.createElement('link'), { rel: 'stylesheet', href: part.url })
          : Object.assign(document.createElement('script'), { src: part.url, async: false });
        node.onload = done;
        node.onerror = () => { toast(`Plugin ${part.plugin}'s shell file ${part.url} failed to load.`); done(); };
        (part.kind === 'style' ? document.head : document.body).append(node);
      });
    }
    for (const hook of window.shellHooks.starting) {
      try { await hook(); } catch (e) { toast(e.message); }
    }
  })();
  return shellParts;
}

/* ---------------- The app ---------------- */
/* Plugins' pages and components (PL1, P1) load like core's. One that fails to load, or a
   plugin page that is gone, is said in the page area; the rest of the site works. */
const App = {
  data() { return { store, page: null, component: null, failed: '' }; },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      try {
        const session = await api('GET', '/api/session');
        store.user = session.user; store.hub = session.hub; store.nav = session.nav;
        store.pins = (await api('GET', '/api/pins')).pins;
        await Promise.all(session.components.map(async c => {
          if (app.component(c.name)) return;
          try { app.component(c.name, markRaw((await import(c.script)).default)); }
          catch (e) { toast(`Plugin ${c.plugin}'s component ${c.name} failed to load: ${e.message}`); }
        }));
        const pages = session.nav.flatMap(s => s.pages);
        const [, top, plugin, name] = location.pathname.split('/');
        this.page = pages.find(p => p.path === location.pathname) || (top === 'plugins' ? null : pages[0]);
        if (!this.page) { this.failed = `This page is gone: plugin ${plugin} has no page ${name} now, or is not installed.`; return; }
        if (location.pathname === '/') showView(this.page.path + location.search);
        try { this.component = markRaw((await import(this.page.script)).default); }
        catch (e) { if (!this.page.plugin) throw e; this.failed = `Plugin ${this.page.plugin}'s page ${this.page.label} failed to load: ${e.message}`; }
        if ((session.shell || []).length) {
          const page = { id: this.page.id, label: this.page.label, path: this.page.path };
          this.$nextTick(() => loadShellParts(session.shell, page));   // once #work and #shell-dock are drawn
        }
      } catch (e) {
        if (store.user) toast(e.message);
      } finally {
        store.ready = true;
      }
    },
  },
  template: `<template v-if="store.ready">
      <login-view v-if="!store.user" @in="load"></login-view>
      <div v-else class="layout">
        <header class="phone-bar"><button id="nav-open" type="button" aria-controls="site-nav" :aria-expanded="String(store.navOpen)"
            aria-label="The hub's pages" @click="store.navOpen = !store.navOpen"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg></button>
          <b class="phone-title">{{ page ? page.label : store.hub.name || 'Rook hub' }}</b></header>
        <side-bar :active="page && page.id"></side-bar><div class="nav-scrim" @click="store.navOpen = false"></div>
        <main class="main"><section id="work" hidden></section><component v-if="component" :is="component"></component>
          <div v-else-if="failed" class="wrap"><p class="callout bad page-failed" role="alert">{{ failed }}</p></div></main>
        <div id="shell-dock"></div></div>
    </template><toast-line></toast-line>`,
};

/* A phone-width screen (brief AP10): the sidebar is not a column but slides over the page from the
   top bar's one control (#nav-open), and goes again when a page is chosen, its scrim is tapped or
   Escape is pressed. On a wide screen neither the top bar nor the scrim shows and this changes nothing. */
Vue.watchEffect(() => document.body.classList.toggle('nav-open', store.navOpen));
document.addEventListener('keydown', e => { if (e.key === 'Escape') store.navOpen = false; });

/* The browser tab names the hub once it has a name ("Hubs have names"). */
Vue.watchEffect(() => { document.title = store.hub.name ? store.hub.name + ' · Rook hub' : 'Rook hub'; });

const app = createApp(App);
app.component('side-bar', SideBar);
app.component('login-view', LoginView);
app.component('pin-view', PinView);
app.component('row-menu', RowMenu);
app.component('toast-line', Toast);
app.mount('#app');
mountArt();
