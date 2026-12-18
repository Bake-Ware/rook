/* The Inventory page (Bake, 18 Dec 2026: "build the UI. Around inventory. Add it under the work section"):
   the inventory plugin's items in the Work segment (P2, PL1). Every item on hand, or the archived ones, with
   a search box and a filter per column (tag, location, in use by, low, expiring soon), as the Journal's
   filter row; an item opened changes its count with a reason, edits its fields, shows its history, and is
   archived or restored. Every write carries the revision the page last saw, so a change made elsewhere in
   between is refused and the item is read again. No page takes events live, so the list is read again
   after each write. Every call is the signed-in person's, journaled with its why (L1). */
import { call, toast, viewHref, showView } from '/site/shell.js';
import { ago } from '/site/pages/parts.js';

const when = t => t ? ago(new Date(t * 1000).toISOString()) : '';
const fold = s => (s || '').trim().toLowerCase();
const day = n => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
const FIELDS = ['name', 'unit', 'tags', 'location', 'low_at', 'note', 'expires', 'in_use_by'];
const blank = () => ({ name: '', quantity: '', unit: '', tags: '', location: '', low_at: '', note: '', expires: '', in_use_by: '' });
const num = v => v === '' || v == null ? null : Number(v);
const text = v => (v || '').trim() || null;

/* The form's fields as the caps take them: blanks are null (cleared), tags a list. */
function fields(form) {
  return { name: form.name.trim(), unit: text(form.unit) || 'pcs', location: text(form.location), note: text(form.note),
           expires: text(form.expires), in_use_by: text(form.in_use_by), low_at: num(form.low_at),
           tags: form.tags.split(',').map(t => t.trim()).filter(Boolean) };
}

const isLow = i => i.low_at != null && i.quantity <= i.low_at;

export default {
  data() {
    const q = new URLSearchParams(location.search);
    return { items: null, error: '', busy: false, adding: false, form: blank(),
             query: q.get('q') || '', tag: q.get('tag') || '', place: q.get('location') || '', user: q.get('in_use_by') || '',
             low: q.get('low') === '1', soon: q.get('soon') || '', archived: q.get('archived') === '1', shown: q.get('item') || '',
             tab: 'count', said: '', change: { how: 'delta', amount: '', reason: '' }, edit: blank(), history: null };
  },
  computed: {
    rows() {
      const words = fold(this.query).split(/\s+/).filter(Boolean), until = this.soon ? day(Number(this.soon)) : null;
      return (this.items || []).filter(i => {
        const hay = [i.name, ...(i.tags || []), i.location, i.note, i.expires, i.in_use_by].map(fold).join(' ');
        return words.every(w => hay.includes(w))
          && (!this.tag || (i.tags || []).some(t => fold(t) === fold(this.tag)))
          && (!this.place || fold(i.location).includes(fold(this.place)))
          && (!this.user || fold(i.in_use_by).includes(fold(this.user)))
          && (!this.low || isLow(i))
          && (!until || (i.expires && i.expires <= until));
      });
    },
    tags() { return [...new Set((this.items || []).flatMap(i => i.tags || []))].sort((a, b) => a.localeCompare(b)); },
    item() { return (this.items || []).find(i => i.id === this.shown) || null; },
    view() {
      return { q: this.query, tag: this.tag, location: this.place, in_use_by: this.user, low: this.low ? 1 : '',
               soon: this.soon, archived: this.archived ? 1 : '' };
    },
    href() { return viewHref(location.pathname, this.view); },
  },
  watch: {
    view() { this.keep(); },
    archived() { this.shown = ''; this.load(); },
  },
  mounted() { this.load().then(() => { if (this.item) this.open(this.item, true); }); },
  methods: {
    when, isLow,
    keep() { showView(location.pathname, { ...this.view, item: this.shown }); },
    expiry(i) {
      if (!i.expires) return '';
      return i.expires < day(0) ? 'bad' : i.expires <= day(7) ? 'warn' : 'plain';
    },
    async load() {
      try {
        this.items = await call('hub', 'inventory.list', { archived: this.archived },
                                'Listed the inventory on the Inventory page.');
        this.error = '';
      } catch (e) { this.error = e.message; }
    },
    /* An item opened (or, again, read afresh after a write: its tab stays). */
    open(i, again) {
      this.shown = !again && this.shown === i.id ? '' : i.id;
      if (!again) this.tab = 'count';
      this.said = ''; this.history = null;
      if (again && this.tab === 'history') this.showHistory(i);
      this.change = { how: 'delta', amount: '', reason: '' };
      this.edit = { ...blank(), ...Object.fromEntries(FIELDS.map(f => [f, i[f] ?? ''])), tags: (i.tags || []).join(', ') };
      this.keep();
    },
    /* One write; a refusal says so in place. A stale revision reads the item again and says so plainly. */
    async write(cap, args, why) {
      this.busy = true; this.said = '';
      try {
        const done = await call('hub', cap, args, why);
        await this.load();
        return done || true;
      } catch (e) {
        if (e.data && e.data.code === 'changed') {
          await this.load();
          const now = this.item;
          if (now) this.open(now, true);
          this.said = 'Someone else changed this item while you had it open; it now shows their change. Make yours again.';
        } else this.said = e.message;
        return null;
      } finally { this.busy = false; }
    },
    async add() {
      const args = fields(this.form);
      Object.keys(args).forEach(k => { if (args[k] === null) delete args[k]; });
      if (this.form.quantity !== '') args.quantity = Number(this.form.quantity);
      this.busy = true;
      try {
        const made = await call('hub', 'inventory.add', args, 'Added an item on the Inventory page.');
        this.adding = false; this.form = blank();
        await this.load();
        toast('Added ' + made.name);
      } catch (e) { toast(e.message); }
      finally { this.busy = false; }
    },
    async adjust(i) {
      const amount = Number(this.change.amount), args = { id: i.id, reason: this.change.reason.trim(), revision: i.revision };
      if (this.change.how === 'set') args.set = amount; else args.delta = this.change.how === 'minus' ? -amount : amount;
      if (await this.write('inventory.adjust', args, 'Changed a count on the Inventory page.')) {
        this.change = { how: this.change.how, amount: '', reason: '' };
        toast(i.name + ': ' + (this.item ? this.item.quantity + ' ' + this.item.unit : 'changed'));
      }
    },
    cancel() { this.adding = false; this.form = blank(); },
    /* Only the fields that differ go, so the history says what was edited. */
    async save(i) {
      const now = fields(this.edit), was = fields({ ...blank(), ...Object.fromEntries(FIELDS.map(f => [f, i[f] ?? ''])), tags: (i.tags || []).join(',') });
      const changed = Object.fromEntries(Object.entries(now).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(was[k])));
      if (!Object.keys(changed).length) { this.said = 'Nothing changed.'; return; }
      if (await this.write('inventory.update', { id: i.id, revision: i.revision, ...changed },
                           'Edited an item on the Inventory page.')) {
        if (this.item) this.open(this.item, true);
        toast('Saved ' + this.edit.name.trim());
      }
    },
    async archive(i) {
      const restore = !!i.archived;
      if (await this.write('inventory.archive', { id: i.id, revision: i.revision, ...(restore ? { restore } : {}) },
                           (restore ? 'Restored' : 'Archived') + ' an item on the Inventory page.')) {
        this.shown = ''; this.keep();
        toast((restore ? 'Restored ' : 'Archived ') + i.name);
      }
    },
    async showHistory(i) {
      this.tab = 'history'; this.history = null;
      try { this.history = (await call('hub', 'inventory.history', { id: i.id }, 'Read an item’s history on the Inventory page.')).reverse(); }
      catch (e) { this.said = e.message; this.history = []; }
    },
    step(c) {
      if (c.op === 'add') return 'added with ' + c.quantity;
      const signed = (c.delta > 0 ? '+' : '') + c.delta;
      if (c.op === 'set') return '= ' + c.quantity + ' (' + signed + ')';
      if (c.op === 'adjust') return signed + ' → ' + c.quantity;
      return c.op === 'update' ? 'edited' : c.op === 'archive' ? 'archived' : c.op === 'restore' ? 'restored' : c.op;
    },
  },
  template: `<div>
    <header class="topbar">
      <div><div class="title-row"><h1>Inventory</h1><pin-view label="Inventory" :href="href"></pin-view></div></div>
      <div class="spacer"></div>
      <button v-if="!adding && !archived" class="btn accent" type="button" @click="adding = true">+ Add item</button>
    </header>
    <div class="wrap">
      <div v-if="error" class="callout bad" role="alert"><b>{{ error }}</b></div>

      <section v-if="adding" class="panel">
        <div class="panel-head"><h2>Add item</h2></div>
        <form class="panel-body form-stack" @submit.prevent="add" autocomplete="off">
          <div class="row2">
            <label class="field">Name<input v-model="form.name" placeholder="AA batteries" aria-label="Name"></label>
            <label class="field">Location<input v-model="form.location" placeholder="garage bin 4" aria-label="Location"></label>
          </div>
          <div class="row2">
            <label class="field">Quantity<input class="mono" type="number" step="any" v-model="form.quantity" placeholder="0" aria-label="Quantity"></label>
            <label class="field">Unit<input class="mono" v-model="form.unit" placeholder="pcs" aria-label="Unit"></label>
          </div>
          <div class="row2">
            <label class="field">Tags<input v-model="form.tags" placeholder="parts, batteries" aria-label="Tags"></label>
            <label class="field">Low at<input class="mono" type="number" step="any" v-model="form.low_at" placeholder="never low" aria-label="Low at"></label>
          </div>
          <div class="row2">
            <label class="field">Expires<input class="mono" type="date" v-model="form.expires" aria-label="Expires"></label>
            <label class="field">In use by<input v-model="form.in_use_by" placeholder="nobody" aria-label="In use by"></label>
          </div>
          <label class="field">Note<textarea v-model="form.note" aria-label="Note"></textarea></label>
          <div style="display:flex;gap:8px">
            <button class="btn primary" type="submit" :disabled="busy || !form.name.trim()">Add item</button>
            <button class="btn ghost" type="button" @click="cancel">Cancel</button>
          </div>
        </form>
      </section>

      <section class="panel">
        <div class="jtools">
          <input type="search" v-model="query" placeholder="search name, tags, location, note…" aria-label="Search the inventory">
          <label class="note" style="display:flex;gap:6px;align-items:center"><input type="checkbox" v-model="archived" aria-label="Show archived"> show archived</label>
          <span class="count">{{ items ? rows.length + ' of ' + items.length : '' }}</span>
        </div>
        <div class="tbl" style="--cols:minmax(180px,1.6fr) 120px minmax(120px,1fr) minmax(120px,1fr) minmax(110px,.9fr) 110px">
          <div class="th"><span>item</span><span>count</span><span>location</span><span>tags</span><span>in use by</span><span>expires</span></div>
          <div class="fr" role="group" aria-label="Column filters">
            <span></span>
            <label class="note" style="display:flex;gap:6px;align-items:center"><input type="checkbox" style="width:auto" v-model="low" aria-label="Low only"> low only</label>
            <input :class="{set: place}" v-model="place" placeholder="any" aria-label="Filter by location">
            <select :class="{set: tag}" v-model="tag" aria-label="Filter by tag"><option value="">any tag</option>
              <option v-for="t in tags" :key="t" :value="t">{{ t }}</option></select>
            <input :class="{set: user}" v-model="user" placeholder="anyone" aria-label="Filter by in use by">
            <select :class="{set: soon}" v-model="soon" aria-label="Filter by expiry"><option value="">any</option>
              <option value="7">within 7 days</option><option value="30">within 30 days</option></select>
          </div>
          <p v-if="!items && !error" class="muted" style="padding:9px 14px">Loading…</p>
          <p v-else-if="items && !rows.length" class="note" style="padding:9px 14px">{{ items.length ? 'Nothing matches.' : archived ? 'Nothing archived.' : 'Nothing counted yet.' }}</p>
          <template v-for="i in rows" :key="i.id">
            <div class="tr click" @click="open(i)" :aria-expanded="shown === i.id">
              <span class="cell-title">{{ i.name }}</span>
              <span class="cell-mono">{{ i.quantity }} {{ i.unit }} <span v-if="isLow(i)" class="badge warn">low</span></span>
              <span class="cell-sub">{{ i.location }}</span>
              <span class="cell-sub">{{ (i.tags || []).join(', ') }}</span>
              <span class="cell-sub">{{ i.in_use_by }}</span>
              <span><span v-if="i.expires" class="badge" :class="expiry(i)">{{ i.expires }}</span></span>
            </div>
            <div v-if="shown === i.id && item" class="item-detail" style="padding:8px 14px 16px;display:flex;flex-direction:column;gap:12px">
              <p v-if="item.note" style="margin:0;white-space:pre-wrap">{{ item.note }}</p>
              <p class="note" style="margin:0">revision {{ item.revision }}, changed {{ when(item.updated) }}<template v-if="item.creator">, added by {{ item.creator }}</template><template v-if="item.archived">, archived {{ when(item.archived) }}</template></p>
              <div style="display:flex;gap:6px;flex-wrap:wrap">
                <button v-if="!item.archived" class="chip" type="button" :aria-pressed="tab === 'count'" @click="tab = 'count'">Count</button>
                <button v-if="!item.archived" class="chip" type="button" :aria-pressed="tab === 'edit'" @click="tab = 'edit'">Edit</button>
                <button class="chip" type="button" :aria-pressed="tab === 'history'" @click="showHistory(item)">History</button>
                <span style="flex:1"></span>
                <button class="btn sm" :class="{danger: !item.archived}" type="button" :disabled="busy" @click="archive(item)">{{ item.archived ? 'Restore' : 'Archive' }}</button>
              </div>
              <div v-if="said" class="callout bad" role="alert">{{ said }}</div>

              <form v-if="tab === 'count' && !item.archived" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center" @submit.prevent="adjust(item)">
                <select class="mono" v-model="change.how" aria-label="How"><option value="delta">+ add</option><option value="minus">− use</option><option value="set">= set to</option></select>
                <input class="mono" type="number" step="any" min="0" v-model="change.amount" style="width:90px" aria-label="Amount">
                <span class="cell-mono">{{ item.unit }}</span>
                <input style="flex:1;min-width:200px" v-model="change.reason" placeholder="why: used 2 for the porch light, bought a 10-pack, counted" aria-label="Reason">
                <button class="btn primary" type="submit" :disabled="busy || change.amount === '' || !change.reason.trim()">Apply</button>
              </form>

              <form v-if="tab === 'edit' && !item.archived" class="form-stack" @submit.prevent="save(item)" autocomplete="off">
                <div class="row2">
                  <label class="field">Name<input v-model="edit.name" aria-label="Edit name"></label>
                  <label class="field">Location<input v-model="edit.location" aria-label="Edit location"></label>
                </div>
                <div class="row2">
                  <label class="field">Unit<input class="mono" v-model="edit.unit" placeholder="pcs" aria-label="Edit unit"></label>
                  <label class="field">Tags<input v-model="edit.tags" aria-label="Edit tags"></label>
                </div>
                <div class="row2">
                  <label class="field">Low at<input class="mono" type="number" step="any" v-model="edit.low_at" placeholder="never low" aria-label="Edit low at"></label>
                  <label class="field">Expires<input class="mono" type="date" v-model="edit.expires" aria-label="Edit expires"></label>
                </div>
                <label class="field">In use by<input v-model="edit.in_use_by" placeholder="nobody" aria-label="Edit in use by"></label>
                <label class="field">Note<textarea v-model="edit.note" aria-label="Edit note"></textarea></label>
                <div><button class="btn primary" type="submit" :disabled="busy || !edit.name.trim()">Save</button></div>
              </form>

              <template v-if="tab === 'history'">
                <p v-if="!history" class="muted">Loading…</p>
                <div v-else class="tbl history" style="--cols:110px 130px minmax(140px,1fr) minmax(200px,2fr)">
                  <div class="th"><span>when</span><span>change</span><span>who</span><span>why</span></div>
                  <div v-for="c in history" :key="c.revision" class="tr">
                    <span class="cell-mono" :title="new Date(c.ts * 1000).toLocaleString()">{{ when(c.ts) }}</span>
                    <span class="cell-mono">{{ step(c) }}</span><span class="cell-sub">{{ c.actor }}</span>
                    <span class="cell-sub">{{ c.reason }}</span>
                  </div>
                </div>
              </template>
            </div>
          </template>
        </div>
      </section>
    </div></div>`,
};
