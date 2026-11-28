/* A worker's config on its card on the Workers page (brief AP9, part 3): the values the hub holds for it
   (config.get), as written, by plugin: each plugin's section of the config, and any value set outside
   one. Each value can be changed or taken out, and new ones added (config.set, unset). A value that is a
   vault reference (secret:<name>) is shown as that reference, never the secret.

   A plugin may declare the settings its worker part takes (plugin.json `worker.config`, listed by
   /api/plugins as `worker_config`): those are offered by name, each with its line, under the plugin, for
   the plugins this worker loaded. A setting declared secret is typed into a masked field and kept in
   the hub's vault (secret.set, in this worker's scope, as <plugin>-<setting>), and the config gets the
   reference. Any other name and value can be added too.

   A value is written as text: text that is JSON (a number, true or false, null, a list, an object, or a
   quoted string) is that value, anything else is the text itself. config.set replaces a plugin's whole
   section, so a change is made to the section as the hub last said it is. Every change is a cap call as
   the person signed in, journaled, and the hub decides whether they may; nothing here asks "are you sure". */
import { api, call, toast } from '/site/shell.js';

const WHY = 'Workers page, config of ';
const REF = /^secret:[A-Za-z0-9._-]+$/;

const STYLE = `
.wconf{display:flex;flex-direction:column;gap:12px;min-width:0;container-type:inline-size}
.wconf .wc-sec{border:1px solid var(--line);background:var(--panel2)}
.wconf .wc-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:8px 10px;border-bottom:1px solid var(--line)}
.wconf .wc-head b{font:12px var(--mono);color:var(--accent)}
.wconf .wc-row{display:grid;grid-template-columns:minmax(120px,200px) minmax(0,1fr) auto;gap:6px 10px;align-items:center;padding:8px 10px;border-top:1px solid var(--line)}
.wconf .wc-row:first-of-type{border-top:0}
.wconf .wc-name{font:12px var(--mono);color:var(--fg);overflow-wrap:anywhere}
.wconf .wc-line{grid-column:1/-1;margin:0;overflow-wrap:anywhere}
.wconf input,.wconf select{min-width:0;width:100%;min-height:40px;font:12.5px var(--mono);padding:6px 8px;background:var(--panel);border:1px solid var(--line2);color:var(--fg)}
.wconf .wc-acts{display:flex;gap:6px;flex-wrap:wrap}
.wconf .btn{min-height:40px;padding:6px 12px;font-size:11.5px;justify-content:center}
.wconf .wc-ref{font:12px var(--mono)}
.wconf .wc-add{display:grid;grid-template-columns:minmax(120px,180px) minmax(120px,200px) minmax(0,1fr) auto;gap:8px;padding:10px;align-items:end}
.wconf .wc-add label{display:flex;flex-direction:column;gap:3px;font:9px var(--mono);letter-spacing:1px;text-transform:uppercase;color:var(--dim)}
@container (max-width:560px){
  .wconf .wc-row,.wconf .wc-add{grid-template-columns:minmax(0,1fr)}
  .wconf .wc-acts .btn{flex:1 1 auto}}`;
if (!document.getElementById('wconf-style')) {
  document.head.append(Object.assign(document.createElement('style'), { id: 'wconf-style', textContent: STYLE }));
}

/* The text a value is shown as, and the value text is read back as. */
export function shown(value) { return typeof value === 'string' ? value : JSON.stringify(value); }
export function parsed(text) {
  try { return JSON.parse(text); } catch (e) { return text; }
}
const isSection = v => v !== null && typeof v === 'object' && !Array.isArray(v);

export default {
  props: {
    worker: { type: String, required: true },          // its moniker or GUID
    guid: { type: String, default: '' },               // for a secret's scope (worker:<guid>)
    plugins: { type: Array, default: () => [] },       // the plugin parts it loaded ({name, version, error?})
  },
  data() {
    return { config: null, error: '', declared: {}, edits: {}, adding: {}, busy: false, sent: null,
      free: { plugin: '', name: '', value: '' } };
  },
  computed: {
    values() { return this.config ? this.config.values : {}; },
    /* Each plugin's section: the ones set, then the plugins this worker loaded that declare settings. */
    sections() {
      const names = Object.keys(this.values).filter(k => isSection(this.values[k]));
      for (const p of this.plugins) {
        if (!names.includes(p.name) && Object.keys(this.declared[p.name] || {}).length) names.push(p.name);
      }
      return names.map(name => {
        const set = isSection(this.values[name]) ? this.values[name] : {};
        const known = this.declared[name] || {};
        return { name, set, known, offered: Object.keys(known).filter(k => !(k in set)) };
      });
    },
    loose() { return Object.keys(this.values).filter(k => !isSection(this.values[k])); },
    /* Where the values are: as config.get said at load, then as the last change's reply said. */
    applied() {
      if (!this.config) return '';
      if (this.sent) return this.sent;
      return this.config.applied === this.config.version ? 'The worker has applied these values.'
        : 'The worker has not applied these yet: it gets them when it links.';
    },
    pluginChoices() {
      return [...new Set([...this.plugins.map(p => p.name), ...Object.keys(this.declared)])].sort();
    },
  },
  watch: { worker() { this.load(); } },
  mounted() { this.load(); },
  methods: {
    key(section, name) { return (section || '') + '\u0000' + name; },
    async load() {
      try {
        const [got, listed] = await Promise.all([
          call('hub', 'config.get', { worker: this.worker }, WHY + this.worker + ': read it'),
          api('GET', '/api/plugins'),
        ]);
        this.config = got.config;
        this.declared = Object.fromEntries(listed.plugins.filter(p => p.worker_config && Object.keys(p.worker_config).length)
          .map(p => [p.name, p.worker_config]));
        this.error = '';
      } catch (e) { this.error = e.message; }
    },
    line(section, name) { const d = (this.declared[section] || {})[name]; return d ? d.line : ''; },
    secret(section, name) { const d = (this.declared[section] || {})[name]; return !!(d && d.secret); },
    /* One change, as config.set takes it: `section` null for a value outside any plugin's section. */
    async change(section, name, value, what) {
      this.busy = true;
      try {
        let args;
        if (section === null) {
          args = value === undefined ? { worker: this.worker, unset: [name] } : { worker: this.worker, set: { [name]: value } };
        } else {
          const next = { ...(isSection(this.values[section]) ? this.values[section] : {}) };
          if (value === undefined) delete next[name]; else next[name] = value;
          args = Object.keys(next).length ? { worker: this.worker, set: { [section]: next } } : { worker: this.worker, unset: [section] };
        }
        const reply = await call('hub', 'config.set', args, WHY + this.worker + ': ' + what);
        this.config = reply.config;
        this.sent = reply.sent ? 'Sent to the worker as they are now.'
          : 'Kept at the hub, not sent: ' + (reply.not_sent ? reply.not_sent.message : 'the worker gets them when it links.');
        delete this.edits[this.key(section, name)];
        delete this.adding[this.key(section, name)];
        toast((section ? section + ' › ' : '') + name + (value === undefined ? ' taken out' : ' set') +
          (reply.sent ? '' : ': ' + (reply.not_sent ? reply.not_sent.message : 'the worker gets it when it links')));
        return true;
      } catch (e) { toast(e.message); return false; } finally { this.busy = false; }
    },
    save(section, name) {
      const text = this.edits[this.key(section, name)];
      return this.change(section, name, parsed(text), 'set ' + name);
    },
    remove(section, name) { return this.change(section, name, undefined, 'take out ' + name); },
    /* A declared or new setting: a secret one goes to the vault and the config gets its reference. */
    async add(section, name) {
      const text = this.adding[this.key(section, name)];
      if (text === undefined || text === '') return;
      if (this.secret(section, name) && !REF.test(text)) {
        const secretName = section + '-' + name;
        this.busy = true;
        try {
          await call('hub', 'secret.set', { scope: 'worker:' + (this.guid || this.worker), name: secretName, value: text },
            WHY + this.worker + ': ' + section + ' › ' + name + ', into the vault');
        } catch (e) { toast(e.message); this.busy = false; return; }
        this.busy = false;
        return this.change(section, name, 'secret:' + secretName, 'set ' + name + ' to the vault\'s secret:' + secretName);
      }
      return this.change(section, name, parsed(text), 'set ' + name);
    },
    async addFree() {
      const { plugin, name, value } = this.free;
      if (!name.trim()) return;
      if (await this.change(plugin.trim() || null, name.trim(), parsed(value), 'set ' + name.trim())) this.free = { plugin, name: '', value: '' };
    },
    editing(section, name) { return this.key(section, name) in this.edits; },
    startEdit(section, name, value) { this.edits[this.key(section, name)] = shown(value); },
    cancel(section, name) { delete this.edits[this.key(section, name)]; },
    isRef(value) { return typeof value === 'string' && REF.test(value); },
    shown,
  },
  template: `<div class="wconf">
    <p v-if="error" class="callout bad" role="alert" style="margin:0">{{ error }}</p>
    <template v-else-if="config">
      <p class="note" style="margin:0">Each plugin reads its own section on this worker. A value that is JSON (a number, true or false, a list) is
        that value; anything else is text. secret:&lt;name&gt; is a vault reference: the hub puts the secret in as it sends the config. {{ applied }}</p>
      <section v-for="s in sections" :key="s.name" class="wc-sec" :data-plugin="s.name">
        <div class="wc-head"><b>{{ s.name }}</b><span class="dim2 small">{{ Object.keys(s.set).length }} set<template v-if="s.offered.length"> · {{ s.offered.length }} more it takes</template></span></div>
        <div v-for="(value, name) in s.set" :key="'set-' + name" class="wc-row" :data-setting="name">
          <span class="wc-name">{{ name }}</span>
          <input v-if="editing(s.name, name)" v-model="edits[key(s.name, name)]" :aria-label="s.name + ' ' + name" spellcheck="false"
            @keydown.enter="save(s.name, name)">
          <span v-else-if="isRef(value)" class="wc-ref"><span class="badge plain">vault</span> {{ value }}</span>
          <span v-else class="wc-ref" style="overflow-wrap:anywhere">{{ shown(value) }}</span>
          <span class="wc-acts">
            <template v-if="editing(s.name, name)">
              <button class="btn primary" type="button" :disabled="busy" @click="save(s.name, name)">Save</button>
              <button class="btn ghost" type="button" @click="cancel(s.name, name)">Cancel</button></template>
            <template v-else>
              <button class="btn" type="button" :disabled="busy" @click="startEdit(s.name, name, value)">Change</button>
              <button class="btn danger" type="button" :disabled="busy" @click="remove(s.name, name)">Take out</button></template>
          </span>
          <p v-if="line(s.name, name)" class="note wc-line">{{ line(s.name, name) }}</p>
        </div>
        <div v-for="name in s.offered" :key="'offer-' + name" class="wc-row" :data-offer="name">
          <span class="wc-name">{{ name }} <span class="dim2 small">not set</span></span>
          <input v-model="adding[key(s.name, name)]" :type="secret(s.name, name) ? 'password' : 'text'" autocomplete="off" spellcheck="false"
            :aria-label="s.name + ' ' + name" :placeholder="secret(s.name, name) ? 'kept in the vault' : 'value'" @keydown.enter="add(s.name, name)">
          <span class="wc-acts"><button class="btn accent" type="button" :disabled="busy || !adding[key(s.name, name)]" @click="add(s.name, name)">Set</button></span>
          <p class="note wc-line">{{ line(s.name, name) }}<template v-if="secret(s.name, name)"> Typed here, it goes into the hub's vault and the config holds only its reference; a reference (secret:&lt;name&gt;) is kept as given.</template></p>
        </div>
      </section>
      <section v-if="loose.length" class="wc-sec" data-plugin="">
        <div class="wc-head"><b>outside any plugin's section</b></div>
        <div v-for="name in loose" :key="'loose-' + name" class="wc-row" :data-setting="name">
          <span class="wc-name">{{ name }}</span>
          <input v-if="editing(null, name)" v-model="edits[key(null, name)]" :aria-label="name" spellcheck="false" @keydown.enter="save(null, name)">
          <span v-else-if="isRef(values[name])" class="wc-ref"><span class="badge plain">vault</span> {{ values[name] }}</span>
          <span v-else class="wc-ref" style="overflow-wrap:anywhere">{{ shown(values[name]) }}</span>
          <span class="wc-acts">
            <template v-if="editing(null, name)">
              <button class="btn primary" type="button" :disabled="busy" @click="save(null, name)">Save</button>
              <button class="btn ghost" type="button" @click="cancel(null, name)">Cancel</button></template>
            <template v-else>
              <button class="btn" type="button" :disabled="busy" @click="startEdit(null, name, values[name])">Change</button>
              <button class="btn danger" type="button" :disabled="busy" @click="remove(null, name)">Take out</button></template>
          </span>
        </div>
      </section>
      <form class="wc-sec wc-add" @submit.prevent="addFree" autocomplete="off">
        <label>Plugin<input v-model="free.plugin" list="wconf-plugins" placeholder="none: outside any" spellcheck="false" aria-label="Plugin"></label>
        <label>Name<input v-model="free.name" placeholder="name" spellcheck="false" aria-label="Name"></label>
        <label>Value<input v-model="free.value" placeholder="value, or secret:<name>" spellcheck="false" aria-label="Value"></label>
        <button class="btn accent" type="submit" :disabled="busy || !free.name.trim()">Add</button>
        <datalist id="wconf-plugins"><option v-for="p in pluginChoices" :key="p" :value="p"></option></datalist>
      </form>
    </template>
    <p v-else class="note" style="margin:0">Asking the hub…</p>
  </div>`,
};
