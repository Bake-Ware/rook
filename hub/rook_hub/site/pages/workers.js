/* The Workers page (P4, P7, B2, B5, R2, R4, W6, D1, D4, D6, D8, PL3): workers and devices
   grouped by band, with a group for roaming ones; a filter for workers, devices or
   both; the stats strip; pending approvals; unrecognised networks; band rename and
   merge on the group header; a worker expanded to its owner, which can be changed, its facts, health, caps, streams, the devices pinned to it and
   whether it serves devices, and whether it receives plugins with the plugin parts it
   loaded or failed to load; a device expanded to its driver, route, latest status
   and caps. A stream on the card opens in place as a terminal (P8), its closed
   streams on request (S5); a view may hold one stream open (P6). Ported from 0.4
   (P7): list, grid and 3D views, and the heartbeats graph; a worker's health charts
   from its heartbeat history (P4, H4, H5). It asks the hub again every few seconds,
   so it stays up to date. A phone's card has its settings (brief AP9: sections/phone-settings.js), and in
   the Rook app the phone's own row says it is this phone (rook-app.js). Every worker's card has its config,
   by plugin, to read and change (brief AP9, part 3: pages/worker-config.js). */
import { api, toast, viewHref, showView } from '/site/shell.js';
import { PhoneSettings } from '/site/sections/phone-settings.js';
import WorkerConfig from '/site/pages/worker-config.js';
import { phone as thisPhone, isThisPhone } from '/site/rook-app.js';
import StreamTerminal from '/site/terminal.js';
import { FleetView, HB_WINDOW, HealthCharts, HeartbeatsTile, sceneKind } from '/site/pages/workers-graphs.js';

const REFRESH_MS = 5000;
const BEATS_MS = 2000;     // the heartbeats graph asks for the last minute this often

/* A device's and a worker's expanded detail: the same markup in the list and the grid. */
const DEVICE_DETAIL = `
            <div class="dblock"><h4>Device</h4>
              <div class="kv"><span class="k">Driver</span><span class="v">{{ w.driver }}</span>
                <span class="k">Route</span><span class="v">{{ w.route.kind }}<template v-if="w.route.via"> · through {{ nameOf(w.route.via) }} ({{ w.route.via }})</template></span>
                <span class="k">Band</span><span class="v">{{ g.band ? g.band.name : 'none' }}</span>
                <span class="k">Status poll</span><span class="v">{{ w.interval ? 'every ' + w.interval + ' s' : 'not polled' }}</span>
                <span class="k">Last poll</span><span class="v">{{ w.polled_at ? ago(w.polled_at) + ' · ' + reach(w) : 'never' }}</span></div></div>
            <div class="dblock"><h4>Status <span class="dim2">latest poll</span></h4>
              <div v-if="status(w.status)" class="kv"><template v-for="[k, v] in status(w.status)" :key="k"><span class="k">{{ k }}</span><span class="v">{{ v }}</span></template></div>
              <pre v-else-if="w.status !== null" class="json">{{ json(w.status) }}</pre>
              <p v-else class="note" style="margin:0">No status yet.</p></div>
            <div class="dblock"><h4>Caps <span class="dim2">{{ w.caps.length }} from driver {{ w.driver }}</span></h4>
              <div v-for="c in w.caps" :key="c.name" class="capline"><code>{{ c.name }}</code><span class="note">{{ c.description }}</span></div>
              <p v-if="!w.caps.length" class="note" style="margin:0">No caps: no installed plugin declares driver {{ w.driver }}.</p></div>`;

const WORKER_DETAIL = `
            <div v-if="isPhone(w)" class="dblock full"><h4>Phone settings <span class="dim2">{{ mine(w) ? 'this phone' : 'on ' + w.name }}</span></h4>
              <phone-settings :worker="w.guid"></phone-settings></div>
            <div class="dblock full"><h4>Config <span class="dim2">what its plugins read on {{ w.name }}, kept at the hub</span></h4>
              <worker-config :worker="w.moniker" :guid="w.guid" :plugins="w.plugins"></worker-config></div>
            <health-charts :worker="w.moniker"></health-charts>
            <div class="dblock"><h4>Runs on</h4>
              <div class="kv"><template v-for="[k, v] in facts(w.facts)" :key="k"><span class="k">{{ k }}</span><span class="v">{{ v }}</span></template></div>
              <p v-if="!facts(w.facts).length" class="note" style="margin:0">It has not reported yet.</p></div>
            <div class="dblock"><h4>Owner <span class="dim2">a fact: it allows and refuses nothing</span></h4>
              <div class="kv"><span class="k">Owner</span><span class="v">{{ w.owner.name }} <span class="dim2 mono small">{{ w.owner.moniker }}</span></span></div>
              <div class="gw-row" style="margin-top:8px"><select class="mono" v-model="ownerTo[w.moniker]" :aria-label="'New owner of ' + w.name" @click.stop>
                  <option value="" disabled>choose a user</option>
                  <option v-for="u in data.users.filter(u => u.moniker !== w.owner.moniker)" :key="u.moniker" :value="u.moniker">{{ u.name }}{{ u.revoked ? ' (revoked)' : '' }}</option></select>
                <button class="btn sm" type="button" :disabled="!ownerTo[w.moniker]" @click.stop="reassign(w)">Change owner</button></div></div>
            <div class="dblock"><h4>Caps <span class="dim2">{{ w.caps.length }} served</span></h4>
              <div v-for="c in w.caps" :key="c.name" class="capline"><code>{{ c.name }}</code><span v-if="c.returns==='stream'" class="badge plain">stream</span><span class="note">{{ c.description }}</span></div>
              <p v-if="!w.caps.length" class="note" style="margin:0">No caps.</p></div>
            <div class="dblock" :class="{full: streamsOf(w).some(s => attached[s.moniker])}"><h4>Streams <span class="dim2">{{ w.streams.length }} open</span></h4>
              <div v-for="s in streamsOf(w)" :key="s.moniker" class="stream" :class="{attached: attached[s.moniker]}">
                <span class="k">{{ s.moniker }}</span>
                <div><b>{{ s.title }}<span v-if="!s.open" class="badge plain" style="margin-left:6px">closed</span></b><p>{{ s.description }}</p>
                  <p class="dim2 mono small">opened by {{ who(s) }} {{ ago(s.opened_at) }}<template v-if="!s.open && s.closed_at"> · closed by {{ s.closed_by === 'worker' ? 'the worker' : s.closed_by === 'hub' ? 'the hub, as its call ended' : s.closed_by ? s.closed_by.name : 'someone' }} {{ ago(s.closed_at) }}</template></p></div>
                <span style="display:flex;gap:4px;align-items:start">
                  <button class="btn sm" :class="{accent: attached[s.moniker]}" type="button" @click.stop="attached[s.moniker] ? detach(s) : attach(s)">{{ attached[s.moniker] ? 'detach' : s.open ? 'attach' : 'open read-only' }}</button>
                  <row-menu :items="streamMenu(w, s)" label="Stream actions"></row-menu></span>
                <stream-terminal v-if="attached[s.moniker]" :stream="s" :worker="w.name" @detach="detach(s)" @closed="closedNow(w, s)"></stream-terminal>
              </div>
              <p v-if="!w.streams.length" class="note" style="margin:0">Nothing open.</p>
              <button class="btn sm ghost" type="button" style="margin-top:6px" @click.stop="toggleClosed(w)">{{ closedOf[w.moniker] ? 'hide closed streams' : 'show closed streams' }}</button>
              <p v-if="closedOf[w.moniker] && !closedOf[w.moniker].length" class="note" style="margin:0">No closed streams.</p></div>
            <div class="dblock"><h4>Plugins <span class="dim2">worker parts from the hub's plugins</span></h4>
              <div class="optout"><div class="p">Receives plugins<small>Loads the worker parts of the hub's plugins and serves their caps.</small></div>
                <span class="state" :class="{out: !w.receives_plugins}">{{ w.receives_plugins ? 'allowed' : 'opted out' }}</span>
                <button class="toggle" type="button" :class="{on: w.receives_plugins}" :aria-pressed="w.receives_plugins" :aria-label="'Plugins on ' + w.name"
                  @click.stop="receive(w, !w.receives_plugins)"></button></div>
              <div v-for="p in w.plugins" :key="p.name" class="capline"><code>{{ p.name }}</code><span class="badge plain">{{ p.version }}</span><span v-if="p.error" class="badge bad">failed to load</span><span class="note">{{ p.error }}</span></div></div>
            <div class="dblock full"><h4>Devices <span class="dim2">{{ pinnedTo(w).length }} pinned to {{ w.name }}</span></h4>
              <div class="optout"><div class="p">Serves devices<small>Carries out network steps for devices: those pinned to it, and floating ones on its band.</small></div>
                <span class="state" :class="{out: !w.serves_devices}">{{ w.serves_devices ? 'allowed' : 'opted out' }}</span>
                <button class="toggle" type="button" :class="{on: w.serves_devices}" :aria-pressed="w.serves_devices" :aria-label="'Serve devices from ' + w.name"
                  @click.stop="serve(w, !w.serves_devices)"></button></div>
              <div v-for="d in pinnedTo(w)" :key="d.moniker" class="devcard" style="margin-top:8px">
                <span class="ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 5h16v11H4zM9 20h6M12 16v4"/></svg></span>
                <div><b>{{ d.name }}</b> <span class="dim2 mono small">· {{ d.moniker }}</span><br><span class="note">driver {{ d.driver }} · {{ d.caps.length }} caps</span></div>
                <span class="badge" :class="{good: d.reachable, bad: d.reachable === false}">{{ reach(d) }}</span>
              </div></div>`;

export default {
  components: { 'phone-settings': PhoneSettings, 'worker-config': WorkerConfig, 'stream-terminal': StreamTerminal, 'heartbeats-tile': HeartbeatsTile, 'health-charts': HealthCharts,
    'fleet-view': FleetView },
  data() {
    const view = new URLSearchParams(location.search);
    return {
      data: null, error: '', q: view.get('q') || '', only: view.get('worker') || '', open: {},
      show: ['workers', 'devices'].includes(view.get('show')) ? view.get('show') : 'all',
      renaming: {}, rename: {}, newBand: {}, addTo: {}, merging: {}, mergeInto: {}, ownerTo: {}, timer: null,
      attached: {}, closedOf: {}, focus: view.get('stream') || '', focusStream: null,
      layout: ['grid', '3d'].includes(view.get('view')) ? view.get('view') : 'list', beats: null, beatTimer: null, thisPhone,
    };
  },
  computed: {
    view() {
      return { q: this.q, worker: this.only, show: this.show === 'all' ? '' : this.show, view: this.layout === 'list' ? '' : this.layout,
        stream: this.focus };
    },
    href() { return viewHref('/workers', this.view); },
    onlyName() {
      const w = [...this.allWorkers, ...this.allDevices].find(x => x.moniker === this.only);
      return w ? w.name : this.only;
    },
    pinLabel() {
      if (this.focus && this.focusStream) return 'Stream: ' + this.focusStream.title;
      if (this.only) return 'Workers: ' + this.onlyName;
      const bits = [this.show !== 'all' ? this.show : '', this.layout !== 'list' ? this.layout : '', this.q].filter(Boolean);
      return 'Workers' + (bits.length ? ': ' + bits.join(' · ') : '');
    },
    allWorkers() { return this.data ? this.data.groups.flatMap(g => g.workers) : []; },
    allDevices() { return this.data ? this.data.groups.flatMap(g => g.devices) : []; },
    groups() {
      if (!this.data) return [];
      return this.data.groups
        .map(g => ({ ...g, shown: this.rows(g) }))
        .filter(g => g.shown.length || (g.band && !this.only && !this.q && this.show === 'all'));
    },
    bands() { return this.data ? this.data.groups.filter(g => g.band).map(g => g.band) : []; },
    /* The heartbeats graph's bars, in the order the page lists the workers (P7). */
    beatOrder() { return this.allWorkers.map(w => ({ moniker: w.moniker, name: w.name })); },
    /* The 3D view's pieces: what the list shows, grouped by band, ages from the heartbeat history (P7). */
    pieces() {
      if (!this.data) return [];
      const last = Object.fromEntries((this.beats ? this.beats.workers : []).map(w => [w.moniker, w.last_heartbeat]));
      const now = this.beats ? Date.parse(this.beats.now) / 1000 : Date.now() / 1000;
      return this.groups.flatMap(g => g.shown.map(({ w }) => ({
        id: w.moniker, name: w.name, group: g.band ? g.band.name : 'Roaming', bandName: g.band ? g.band.name : 'roaming',
        kind: sceneKind(w), hub: false, banned: false, serves: null, caps: w.caps.map(c => c.name),
        age: w.device ? (w.reachable ? 0 : 10 * HB_WINDOW) : last[w.moniker] ? Math.max(0, now - Date.parse(last[w.moniker]) / 1000) : 10 * HB_WINDOW,
        description: w.device ? 'device · driver ' + w.driver + ' · ' + this.route(w) : [w.facts.os, w.facts.arch, w.facts.form].filter(Boolean).join(' · '),
        version: w.device ? '' : w.facts.version || '', battery: w.device ? null : w.health.battery ?? null,
      })));
    },
  },
  watch: { view: { handler() { showView('/workers', this.view); }, deep: true } },
  mounted() {
    if (this.only) this.open[this.only] = true;
    if (this.focus) this.openStream(this.focus);
    this.load();
    this.loadBeats();
    this.timer = setInterval(this.load, REFRESH_MS);
    this.beatTimer = setInterval(this.loadBeats, BEATS_MS);
  },
  unmounted() { clearInterval(this.timer); clearInterval(this.beatTimer); },
  methods: {
    async load() {
      try { this.data = await api('GET', '/api/workers'); this.error = ''; } catch (e) { this.error = e.message; return; }
      for (const gw of this.data.unrecognised) if (!(gw.gateway_mac in this.addTo)) this.addTo[gw.gateway_mac] = '';
    },
    match(w) {
      if (this.only) return w.moniker === this.only;
      const q = this.q.trim().toLowerCase();
      if (!q) return true;
      return [w.name, w.moniker, w.owner.name, w.owner.moniker, w.driver, ...w.caps.map(c => c.name)]
        .some(s => (s || '').toLowerCase().includes(q));
    },
    /* A band's rows: each worker followed by the devices pinned to it, then its other devices (P4). */
    rows(g) {
      const workers = this.show === 'devices' ? [] : g.workers.filter(this.match);
      const devices = this.show === 'workers' ? [] : g.devices.filter(this.match);
      const out = [];
      for (const w of workers) {
        out.push({ w, child: false });
        devices.filter(d => d.route.via === w.moniker).forEach(d => out.push({ w: d, child: true }));
      }
      devices.filter(d => !out.some(r => r.w === d)).forEach(d => out.push({ w: d, child: false }));
      return out;
    },
    count(show) {
      return (show === 'devices' ? 0 : this.allWorkers.length) + (show === 'workers' ? 0 : this.allDevices.length);
    },
    /* A phone the Rook app runs on: it serves the app's caps (access-android, phone). */
    isPhone(w) { return !w.device && w.caps.some(c => c.name === 'access.list' || c.name === 'phone.unlock'); },
    mine(w) { return isThisPhone(w); },
    pinnedTo(w) { return this.allDevices.filter(d => d.route.via === w.moniker); },
    route(d) { return d.route.kind === 'pinned' ? 'via ' + this.nameOf(d.route.via) : d.route.kind; },
    nameOf(moniker) { const w = this.allWorkers.find(x => x.moniker === moniker); return w ? w.name : moniker; },
    reach(d) { return d.reachable === null ? 'not polled yet' : d.reachable ? 'reachable' : 'unreachable'; },
    serve(w, serves) {
      return this.act(() => api('POST', `/api/workers/${w.moniker}/serves-devices`, { serves }),
        serves ? w.name + ' serves devices again' : w.name + ' no longer serves devices');
    },
    receive(w, receives) {
      return this.act(() => api('POST', `/api/workers/${w.moniker}/plugins`, { receives }),
        receives ? w.name + ' receives plugins again' : w.name + ' no longer receives plugins');
    },
    status(s) {
      if (s === null || typeof s !== 'object' || Array.isArray(s)) return null;
      const pairs = Object.entries(s);
      return pairs.every(([, v]) => v === null || typeof v !== 'object') ? pairs.map(([k, v]) => [k, String(v)]) : null;
    },
    json(value) { return JSON.stringify(value, null, 2); },
    toggle(moniker) { this.open[moniker] = !this.open[moniker]; },
    async loadBeats() {
      try { this.beats = { ...(await api('GET', `/api/heartbeats?span=${HB_WINDOW}&step=${HB_WINDOW}`)), at: Date.now() }; } catch (e) { /* the page's own load reports */ }
    },
    /* A bar of the heartbeats graph, or a pawn in 3D, was picked: show that worker in the list or grid. */
    find(moniker) {
      if (this.layout === '3d') this.layout = 'list';
      this.open[moniker] = true;
      this.$nextTick(() => { const el = document.getElementById('w-' + moniker); if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' }); });
    },
    /* A pinned view with a stream open: its worker expanded, the stream attached (P6, P8). */
    async openStream(moniker) {
      try {
        const { stream } = await api('GET', '/api/streams/' + encodeURIComponent(moniker));
        this.open[stream.worker] = true;
        if (!stream.open) await this.loadClosed(stream.worker);
        this.attach(stream);
      } catch (e) { toast(e.message); this.focus = ''; }
    },
    /* A worker's streams on its card: the open ones, then the closed ones once asked for (S5). */
    streamsOf(w) {
      const open = new Set(w.streams.map(s => s.moniker));
      return [...w.streams, ...(this.closedOf[w.moniker] || []).filter(s => !open.has(s.moniker))];
    },
    async loadClosed(worker) {
      this.closedOf[worker] = (await api('GET', `/api/streams?worker=${encodeURIComponent(worker)}&open=false`)).streams;
    },
    toggleClosed(w) {
      if (this.closedOf[w.moniker]) { delete this.closedOf[w.moniker]; return; }
      this.loadClosed(w.moniker).catch(e => toast(e.message));
    },
    attach(s) { this.attached[s.moniker] = true; this.focus = s.moniker; this.focusStream = s; },
    detach(s) {
      delete this.attached[s.moniker];
      if (this.focus === s.moniker) { this.focus = ''; this.focusStream = null; }
    },
    /* An attached stream closed: keep it on the card, read-only, among the closed ones. */
    closedNow(w, s) {
      this.closedOf[w.moniker] = [{ ...s, open: false }, ...(this.closedOf[w.moniker] || []).filter(x => x.moniker !== s.moniker)];
      this.loadClosed(w.moniker).catch(() => {});
    },
    streamMenu(w, s) {
      return [{ label: 'Pin this stream', pin: { label: 'Stream: ' + s.title, href: viewHref('/workers', { worker: w.moniker, stream: s.moniker }) } }];
    },
    who(s) { return s.opened_by ? s.opened_by.name : 'the hub'; },
    async act(request, done) {
      try { await request(); toast(done); await this.load(); } catch (e) { toast(e.message); }
    },
    approve(k) { return this.act(() => api('POST', '/api/approve', { key: k.key }), 'Approved ' + k.name); },
    saveName(band) {
      const name = (this.rename[band.moniker] || '').trim();
      if (!name) { this.renaming[band.moniker] = false; return; }
      return this.act(() => api('POST', `/api/bands/${band.moniker}/name`, { name }), 'Renamed to ' + name)
        .then(() => { this.renaming[band.moniker] = false; });
    },
    nameBand(gw) {
      const name = (this.newBand[gw.gateway_mac] || '').trim();
      if (!name) { toast('Give the new band a name.'); return; }
      return this.act(() => api('POST', '/api/bands', { name, gateway_mac: gw.gateway_mac }), 'Named ' + name);
    },
    addGateway(gw) {
      const band = this.addTo[gw.gateway_mac];
      if (!band) { toast('Choose a band to add it to.'); return; }
      return this.act(() => api('POST', `/api/bands/${band}/gateways`, { gateway_mac: gw.gateway_mac }), 'Added to the band');
    },
    /* W6: the worker's owner becomes the chosen user, through the worker.reassign hub cap. */
    reassign(w) {
      const to = this.data.users.find(u => u.moniker === this.ownerTo[w.moniker]);
      if (!to) return;
      return this.act(() => api('POST', `/api/workers/${w.moniker}/owner`, { owner: to.moniker }), w.name + ' is now owned by ' + to.name)
        .then(() => { this.ownerTo[w.moniker] = ''; });
    },
    /* P4: band `band` joins the chosen band; its gateways and workers go there and it is gone. */
    merge(band) {
      const into = this.bands.find(b => b.moniker === this.mergeInto[band.moniker]);
      if (!into) { toast('Choose the band it joins.'); return; }
      return this.act(() => api('POST', `/api/bands/${band.moniker}/merge`, { into: into.moniker }), band.name + ' merged into ' + into.name)
        .then(() => { this.merging[band.moniker] = false; });
    },
    rowMenu(w) {
      const pin = { label: w.device ? 'Pin this device' : 'Pin this worker', pin: { label: 'Workers: ' + w.name, href: viewHref('/workers', { worker: w.moniker }) } };
      return w.device || w.key_revoked ? [pin] : [pin, { label: 'Revoke key', run: () => this.revoke(w) }];
    },
    /* R5: the worker is told at once and stops; attaching a new key to it brings it back. */
    revoke(w) { return this.act(() => api('POST', `/api/workers/${w.moniker}/revoke`), 'Revoked the key of ' + w.name); },
    ago(iso) {
      if (!iso) return 'never';
      const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
      return s < 60 ? s + ' s ago' : s < 3600 ? Math.round(s / 60) + ' min ago' : s < 86400 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' d ago';
    },
    facts(f) {
      return [['Hostname', f.hostname], ['System', [f.os, f.arch].filter(Boolean).join(' · ')], ['Form', f.form],
        ['Version', f.version], ['MACs', (f.macs || []).join(', ')]].filter(([, v]) => v);
    },
  },
  template: `<div>
    <header class="topbar">
      <div>
        <div class="title-row"><h1>Workers</h1><pin-view :label="pinLabel" :href="href"></pin-view></div>
        <p v-if="data">{{ data.stats.online }} online · {{ data.stats.pending }} pending · {{ data.stats.devices }} devices · grouped by band</p>
      </div>
      <div class="spacer"></div>
      <div class="filter-row">
        <input class="mono" type="search" placeholder="filter by name, cap, owner…" v-model="q" style="width:220px" aria-label="Filter workers">
        <div v-if="data" class="chips" role="group" aria-label="Show">
          <button v-for="f in ['all', 'workers', 'devices']" :key="f" class="chip" type="button" :aria-pressed="show===f" @click="show=f">{{ f }} <span class="n">{{ count(f) }}</span></button>
        </div>
        <div class="seg" role="group" aria-label="Worker view">
          <button type="button" :class="{on: layout==='list'}" :aria-pressed="layout==='list'" @click="layout='list'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>list</button>
          <button type="button" :class="{on: layout==='grid'}" :aria-pressed="layout==='grid'" @click="layout='grid'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z"/></svg>grid</button>
          <button type="button" :class="{on: layout==='3d'}" :aria-pressed="layout==='3d'" @click="layout='3d'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 2l9 5v10l-9 5-9-5V7zM12 12l9-5M12 12v10M12 12L3 7"/></svg>3D</button>
        </div>
      </div>
    </header>

    <div class="wrap">
      <p v-if="error" class="callout bad" role="alert">{{ error }}</p>
      <template v-if="data">
      <section class="stats" aria-label="At a glance">
        <div class="tile mini online"><div class="k">{{ data.stats.online }}</div><div class="l">workers online</div></div>
        <div class="tile mini pend"><div class="k">{{ data.stats.pending }}</div><div class="l">pending</div></div>
        <div class="tile mini dev"><div class="k">{{ data.stats.devices }}</div><div class="l">devices</div></div>
        <heartbeats-tile :beats="beats" :order="beatOrder" @pick="find"></heartbeats-tile>
      </section>

      <div v-if="only" class="one-banner">Showing one: <b>{{ onlyName }}</b><span style="flex:1"></span><button class="btn sm" type="button" @click="only=''">show all workers</button></div>

      <section v-if="!only && data.pending.length" class="panel pending" aria-labelledby="pending-h">
        <div class="panel-head"><h2 id="pending-h">Pending</h2><span class="sub">workers asking to join this hub</span>
          <div class="spacer"></div><span class="badge warn">awaiting approval</span></div>
        <div v-for="k in data.pending" :key="k.key" class="pending-item">
          <div><div class="name">{{ k.name }}</div>
            <div class="facts">knocking since {{ ago(k.first_seen) }}<br>key {{ k.key.slice(0, 16) }}…<br><template v-if="k.macs.length">MAC {{ k.macs.join(', ') }}</template></div></div>
          <div><div class="section-title">Offered caps (read-only)</div>
            <div class="chips"><span v-for="c in k.caps" :key="c.name" class="chip ro" :title="c.description">{{ c.name }}</span></div>
            <p v-if="!k.caps.length" class="note" style="margin:0">It offers no caps.</p></div>
          <div><button class="btn primary" type="button" @click="approve(k)">Approve</button></div>
        </div>
      </section>

      <section v-if="!only && data.unrecognised.length" class="panel" aria-labelledby="unrec-h">
        <div class="panel-head"><h2 id="unrec-h">Unrecognised networks</h2><span class="sub">gateways workers report that no band holds</span></div>
        <div v-for="gw in data.unrecognised" :key="gw.gateway_mac" class="pending-item">
          <div><div class="name mono">{{ gw.gateway_mac }}</div>
            <div class="facts">{{ gw.workers.map(w => w.name).join(', ') }}</div></div>
          <div class="gw-actions">
            <label class="field">Name it as a new band<span class="gw-row"><input class="mono" v-model="newBand[gw.gateway_mac]" placeholder="band name" :aria-label="'New band for ' + gw.gateway_mac">
              <button class="btn accent" type="button" @click="nameBand(gw)">Name band</button></span></label>
            <label v-if="bands.length" class="field">Or add it to a band<span class="gw-row"><select class="mono" v-model="addTo[gw.gateway_mac]" :aria-label="'Band for ' + gw.gateway_mac">
                <option value="" disabled>choose a band</option><option v-for="b in bands" :key="b.moniker" :value="b.moniker">{{ b.name }}</option></select>
              <button class="btn" type="button" @click="addGateway(gw)">Add to band</button></span></label>
          </div>
          <div></div>
        </div>
      </section>

      <fleet-view v-if="layout==='3d'" :pieces="pieces" @open="find"></fleet-view>
      <template v-else>
      <section v-for="g in groups" :key="g.band ? g.band.moniker : 'roaming'" class="panel">
        <div class="band-head">
          <template v-if="g.band && renaming[g.band.moniker]">
            <input v-model="rename[g.band.moniker]" @keydown.enter="saveName(g.band)" aria-label="Band name">
            <button class="btn sm accent" type="button" @click="saveName(g.band)">Save</button>
            <button class="btn sm ghost" type="button" @click="renaming[g.band.moniker]=false">Cancel</button>
          </template>
          <template v-else-if="g.band && merging[g.band.moniker]">
            <h2>{{ g.band.name }}</h2><span class="count">joins</span>
            <select class="mono" v-model="mergeInto[g.band.moniker]" :aria-label="'Band ' + g.band.name + ' joins'">
              <option value="" disabled>choose a band</option>
              <option v-for="b in bands.filter(b => b.moniker !== g.band.moniker)" :key="b.moniker" :value="b.moniker">{{ b.name }}</option></select>
            <button class="btn sm accent" type="button" :disabled="!mergeInto[g.band.moniker]" @click="merge(g.band)">Merge</button>
            <button class="btn sm ghost" type="button" @click="merging[g.band.moniker]=false">Cancel</button>
            <span class="count">its gateways and workers go to that band, and {{ g.band.name }} is gone</span>
          </template>
          <h2 v-else>{{ g.band ? g.band.name : 'Roaming' }}</h2>
          <span class="count">{{ g.shown.length }} shown · {{ g.band ? g.band.gateways.join(', ') : 'on networks no band holds, or none' }}</span>
          <div class="spacer"></div>
          <button v-if="g.band && !renaming[g.band.moniker] && !merging[g.band.moniker]" class="btn sm ghost" type="button"
            @click="rename[g.band.moniker]=g.band.name; renaming[g.band.moniker]=true">✎ rename</button>
          <button v-if="g.band && bands.length > 1 && !renaming[g.band.moniker] && !merging[g.band.moniker]" class="btn sm ghost" type="button"
            @click="mergeInto[g.band.moniker]=''; merging[g.band.moniker]=true">⇲ merge</button>
        </div>
        <p v-if="!g.shown.length" class="note" style="margin:0;padding:10px 14px">Nothing on this band right now.</p>
        <div v-else-if="layout==='grid'" class="wgrid">
          <article v-for="{ w, child } in g.shown" :key="w.moniker" :id="'w-' + w.moniker" class="wcard" :class="{open: open[w.moniker], child}"
                   :style="open[w.moniker] ? {columnSpan: 'all', display: 'block'} : null">
            <div class="top" @click="toggle(w.moniker)" role="button" tabindex="0" :aria-expanded="!!open[w.moniker]" @keydown.enter="toggle(w.moniker)">
              <span class="sdot" :class="{off: w.device ? !w.reachable : !w.online}" :title="w.device ? reach(w) : w.online ? 'online' : 'offline'"></span>
              <div class="wname"><span class="n">{{ w.name }} <span v-if="mine(w)" class="badge good">this phone</span><span v-if="w.device" class="via">{{ route(w) }}</span><span v-if="w.device" class="badge plain">device · {{ w.driver }}</span><span v-else-if="!w.online" class="badge plain">offline</span><span v-if="w.key_revoked" class="badge bad">key revoked</span></span><span class="m">{{ w.moniker }}</span></div>
              <row-menu :items="rowMenu(w)"></row-menu>
            </div>
            <div class="meta">
              <template v-if="w.device"><span>{{ w.polled_at ? 'polled ' + ago(w.polled_at) : 'not polled' }}</span><span>{{ reach(w) }}</span></template>
              <template v-else><span v-if="w.facts.form">{{ w.facts.form }}</span><span v-if="w.facts.version">v{{ w.facts.version }}</span><span>heartbeat {{ ago(w.last_heartbeat) }}</span></template>
              <span>{{ w.owner.name }}</span><span>{{ w.caps.length }} caps</span></div>
            <div v-if="open[w.moniker]" class="more" @click.stop><div class="wdetail" style="grid-template-columns:1fr;padding:0;border:0;background:none">
              <template v-if="w.device">${DEVICE_DETAIL}</template><template v-else>${WORKER_DETAIL}</template></div></div>
          </article>
        </div>
        <template v-else>
        <div class="wcols wsite wlist-head" aria-hidden="true"><span></span><span></span><span>name · moniker</span><span>owner</span><span>last heartbeat</span><span></span></div>
        <template v-for="{ w, child } in g.shown" :key="w.moniker">
          <div v-if="w.device" :id="'w-' + w.moniker" class="wcols wsite wrow" :class="{open: open[w.moniker], child}" @click="toggle(w.moniker)" role="button" tabindex="0"
               :aria-expanded="!!open[w.moniker]" @keydown.enter="toggle(w.moniker)">
            <span class="caret">{{ open[w.moniker] ? '▾' : '▸' }}</span>
            <span class="sdot" :class="{off: !w.reachable}" :title="reach(w)"></span>
            <div class="wname"><span class="n">{{ w.name }} <span class="via">{{ route(w) }}</span><span class="badge plain">device · {{ w.driver }}</span><span v-if="w.reachable === false" class="badge bad">unreachable</span></span><span class="m">{{ w.moniker }}</span></div>
            <span class="owner" :title="w.owner.moniker">{{ w.owner.name }}</span>
            <span class="owner" :title="reach(w)">{{ w.polled_at ? 'polled ' + ago(w.polled_at) : 'not polled' }}</span>
            <row-menu :items="rowMenu(w)"></row-menu>
          </div>
          <div v-if="w.device && open[w.moniker]" class="wdetail">
${DEVICE_DETAIL}
          </div>
          <div v-if="!w.device" :id="'w-' + w.moniker" class="wcols wsite wrow" :class="{open: open[w.moniker]}" @click="toggle(w.moniker)" role="button" tabindex="0"
               :aria-expanded="!!open[w.moniker]" @keydown.enter="toggle(w.moniker)">
            <span class="caret">{{ open[w.moniker] ? '▾' : '▸' }}</span>
            <span class="sdot" :class="{off: !w.online}" :title="w.online ? 'online' : 'offline'"></span>
            <div class="wname"><span class="n">{{ w.name }}<span v-if="mine(w)" class="badge good">this phone</span><span v-if="!w.online" class="badge plain">offline</span><span v-if="w.key_revoked" class="badge bad" title="its key was revoked: attach a new key to bring it back">key revoked</span><span v-if="!w.serves_devices" class="badge plain" title="opted out of serving devices">no devices</span><span v-if="!w.receives_plugins" class="badge plain" title="opted out of plugins">no plugins</span></span><span class="m">{{ w.moniker }}</span></div>
            <span class="owner" :title="w.owner.moniker">{{ w.owner.name }}</span>
            <span class="owner">{{ ago(w.last_heartbeat) }}</span>
            <row-menu :items="rowMenu(w)"></row-menu>
          </div>
          <div v-if="!w.device && open[w.moniker]" class="wdetail">
${WORKER_DETAIL}
          </div>
        </template>
        </template>
      </section>
      </template>
      </template>
    </div>
  </div>`,
};
