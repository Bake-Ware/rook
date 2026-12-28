/* The Settings page's Plugins section (PL1, PL3, PL4): the installed plugins and what each
   added, and install from a folder on the hub's disk, or from a URL of an archive of one, through
   the plugin.install hub cap.
   Before it installs it says what will happen, including that a plugin of the same name
   is replaced at once. It asks the hub again every few seconds.
   Each plugin's guidance (brief F1): every text its plugin.json gives, editable here through
   setting.set. A preface or debrief waits, marked pending, until it is saved: saving it as it is
   approves it (one click), editing it approves the edit. A text chosen before the plugin changed its
   default says so, with the new default a click away.
   And the repositories plugin.search looks in (the hub setting plugin_repos), one a line. */
import { api, call, toast } from '/site/shell.js';
import { ago } from '/site/pages/parts.js';

const REFRESH_MS = 5000;

export default {
  data() { return { plugins: null, error: '', path: '', pending: null, outcome: null, busy: false, timer: null, drafts: {},
    repos: '', reposSaved: '' }; },
  computed: { guided() { return (this.plugins || []).filter(p => p.guidance && p.guidance.length); } },
  mounted() { this.load(); this.loadRepos(); this.timer = setInterval(this.load, REFRESH_MS); },
  unmounted() { clearInterval(this.timer); },
  methods: {
    async load() {
      try { this.plugins = (await api('GET', '/api/plugins')).plugins; this.error = ''; } catch (e) { this.error = e.message; }
      for (const p of this.plugins || [])        // each guidance text's box: kept while the person types
        for (const g of p.guidance || []) if (!(this.id(p, g) in this.drafts)) this.drafts[this.id(p, g)] = g.chosen ? g.text : g.default;
    },
    async loadRepos() {
      try {
        const found = (await call('hub', 'setting.list', {}, 'Read the plugin repositories on the Settings page.')).settings
          .find(s => s.section === 'hub' && s.key === 'plugin_repos');
        this.reposSaved = this.repos = found.value.join('\n');
      } catch (e) { this.error = e.message; }
    },
    async saveRepos(value) {
      this.busy = true;
      try {
        this.reposSaved = this.repos = (await call('hub', 'setting.set', { key: 'plugin_repos', value },
          'Changed the plugin repositories on the Settings page.')).value.join('\n');
        toast('Plugin repositories saved');
      } catch (e) { toast(e.message); }
      this.busy = false;
    },
    lines(text) { return text.split('\n').map(line => line.trim()).filter(Boolean); },
    refusal(e) { return e.data && e.data.code ? e.data : { message: e.message }; },
    /* First say what installing from this folder would do; the person then confirms. */
    async check() {
      this.busy = true; this.outcome = null; this.pending = null;
      try { this.pending = await api('POST', '/api/plugins/check', { path: this.path.trim() }); }
      catch (e) { this.outcome = { refused: this.refusal(e) }; }
      this.busy = false;
    },
    async install() {
      this.busy = true;
      try {
        const reply = await api('POST', '/api/plugins', { path: this.path.trim() });
        this.outcome = { installed: reply.installed, replaced: !!this.pending.replaces };
        toast((this.pending.replaces ? 'Replaced ' : 'Installed ') + reply.installed.name);
        this.path = '';
        await this.load();
      } catch (e) { this.outcome = { refused: this.refusal(e) }; }
      this.pending = null; this.busy = false;
    },
    adds(p) {
      return [...p.caps, ...p.record_types.map(t => 'record: ' + t), ...p.drivers.map(d => 'driver: ' + d),
        ...(p.pages || []).map(x => 'page: ' + x.segment + ' › ' + x.title), ...(p.settings_sections || []).map(t => 'settings: ' + t),
        ...(p.components || []).map(c => 'component: ' + c)];
    },
    /* Where the worker part loaded and where it failed, as the workers report them (PL3): each
       worker, its version of the part when it is not the installed one, and why it failed. */
    workers(p, list) {
      return list.map(w => w.worker + (w.version && w.version !== p.version ? ' (' + w.version + ')' : '')
        + (w.error ? ': ' + w.error : '')).join(', ');
    },
    id(p, g) { return p.name + '|' + g.key; },
    what(g) {
      return g.guidance === 'cap' ? 'hint on ' + g.cap : { preface: 'preface', debrief: 'debrief', worker: 'worker note' }[g.guidance];
    },
    async saveGuidance(p, g, value) {
      const id = this.id(p, g);
      this.busy = true;
      try {
        await call('hub', 'setting.set', { plugin: p.name, key: g.key, value },
          (g.pending ? 'Approved ' : 'Changed ') + p.name + "'s " + this.what(g) + ' on the Settings page.');
        delete this.drafts[id];
        await this.load();
        toast((g.pending ? 'Approved ' : 'Saved ') + p.name + "'s " + this.what(g));
      } catch (e) { toast(e.message); }
      this.busy = false;
    },
    ago,
  },
  template: `<div>
    <p v-if="error" class="callout bad" role="alert">{{ error }}</p>
    <section class="panel">
      <div class="panel-head"><h2>Install a plugin</h2><span class="sub">a plugin folder on the hub’s disk, holding plugin.json, or the URL of a zip or tar archive of one</span></div>
      <form class="panel-body form-stack" @submit.prevent="check">
        <div style="display:flex;gap:8px;align-items:end">
          <label class="field" style="flex:1">Folder on the hub’s disk, or URL<input class="mono" v-model="path" placeholder="/srv/rook/plugins/notes or https://…/notes.zip" spellcheck="false" @input="pending=null"></label>
          <button class="btn accent" type="submit" :disabled="busy || !path.trim()">Install…</button>
        </div>
        <div v-if="pending" class="callout" :class="{bad: pending.replaces}" role="status">
          <template v-if="pending.replaces"><b>This replaces {{ pending.replaces.name }} {{ pending.replaces.version }} at once</b>
            with {{ pending.plugin.version }} from here: its code is swapped while the hub runs, with no restart.</template>
          <template v-else><b>Install {{ pending.plugin.name }} {{ pending.plugin.version }}.</b> It loads at once.</template>
          <div style="display:flex;gap:8px;margin-top:8px">
            <button class="btn primary" type="button" :disabled="busy" @click="install">{{ pending.replaces ? 'Replace it' : 'Install' }}</button>
            <button class="btn ghost" type="button" @click="pending=null">Cancel</button>
          </div>
        </div>
        <div v-if="outcome && outcome.refused" class="callout bad" role="alert"><b>{{ outcome.refused.message }}</b> {{ outcome.refused.next }}</div>
        <div v-if="outcome && outcome.installed" class="callout" role="status">
          <b>{{ outcome.replaced ? 'Replaced' : 'Installed' }} {{ outcome.installed.name }} {{ outcome.installed.version }}</b> · {{ outcome.installed.moniker }}.
          It adds {{ adds(outcome.installed).join(', ') || 'nothing yet' }}.</div>
      </form>
    </section>

    <section class="panel">
      <div class="panel-head"><h2>Plugin repositories</h2><span class="sub">where an agent looks for plugins to add (plugin.search) · add your own</span></div>
      <form class="panel-body form-stack" @submit.prevent="saveRepos(lines(repos))">
        <label class="field">One a line: a GitHub repository, or the URL of a zip or tar archive of one kept elsewhere<textarea class="mono" name="plugin-repos" v-model="repos" rows="3" placeholder="None" spellcheck="false"></textarea></label>
        <div style="display:flex;gap:8px">
          <button class="btn accent" type="submit" :disabled="busy || lines(repos).join('\\n') === reposSaved">Save</button>
          <button class="btn ghost" type="button" :disabled="busy" @click="saveRepos(null)">Use Rook’s own</button>
        </div>
      </form>
    </section>

    <section class="panel">
      <div class="panel-head"><h2>Installed plugins</h2><span class="sub">{{ plugins ? plugins.length : '' }} installed · each loaded at the hub</span></div>
      <div class="tbl" style="--cols:minmax(170px,1fr) 80px 110px minmax(220px,1.6fr) minmax(150px,.8fr)">
        <div class="th"><span>plugin</span><span>version</span><span>installed</span><span>adds</span><span>also has</span></div>
        <div v-for="p in plugins || []" :key="p.guid" class="tr">
          <span><span class="cell-title">{{ p.name }}</span><span class="cell-sub mono">{{ p.moniker }}</span></span>
          <span class="cell-mono">{{ p.version }}</span>
          <span class="cell-mono">{{ ago(p.installed_at) }}</span>
          <span class="chips"><span v-for="a in adds(p)" :key="a" class="chip">{{ a }}</span><span v-if="!adds(p).length" class="dim2 small">—</span></span>
          <span class="chips">
            <span v-for="part in ['worker', 'skill'].filter(x => p[x])" :key="part" class="badge plain">{{ part === 'skill' ? 'skill' : 'worker part' }}</span>
            <span v-if="p.loaded_on.length" class="small worker-line">loaded on {{ workers(p, p.loaded_on) }}</span>
            <span v-if="p.failed_on.length" class="small worker-line bad-text">failed on {{ workers(p, p.failed_on) }}</span>
            <span v-if="!p.worker && !p.skill" class="dim2 small">—</span></span>
        </div>
        <div v-if="plugins && !plugins.length" class="tr"><span class="note" style="grid-column:1/-1">No plugins installed.</span></div>
      </div>
    </section>

    <section v-if="guided.length" class="panel">
      <div class="panel-head"><h2>Guidance</h2><span class="sub">what each plugin tells agents · a preface or debrief is used once you approve it</span></div>
      <div class="panel-body form-stack">
        <div v-for="p in guided" :key="p.guid">
          <h3>{{ p.name }}</h3>
          <div v-for="g in p.guidance" :key="g.key" class="field">
            <span>{{ what(g) }}
              <span v-if="g.pending" class="badge bad">pending: not used until approved</span>
              <span v-if="g.default_changed" class="badge plain">{{ p.name }}'s default changed since this was chosen</span></span>
            <textarea v-model="drafts[id(p, g)]" rows="3" spellcheck="true"></textarea>
            <div style="display:flex;gap:8px;margin-top:4px">
              <button v-if="g.pending" class="btn accent" type="button" :disabled="busy" @click="saveGuidance(p, g, drafts[id(p, g)])">{{ drafts[id(p, g)] === g.default ? 'Approve' : 'Approve as edited' }}</button>
              <button v-else class="btn" type="button" :disabled="busy || drafts[id(p, g)] === (g.chosen ? g.text : g.default)" @click="saveGuidance(p, g, drafts[id(p, g)])">Save</button>
              <button v-if="g.default_changed" class="btn ghost" type="button" @click="drafts[id(p, g)] = g.default">Use the new default</button>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>`,
};
