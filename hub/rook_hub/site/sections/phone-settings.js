/* A phone's settings (brief AP9): one implementation, taking a worker. In the app it is Settings >
   This phone (the default export, for this phone); from any browser it is on a phone's card on the
   Workers page (PhoneSettings, for that phone), and an agent plugin's dock can open it in the work
   pane (the Rook Assistant's [[open: phone]]). Three parts:

   - The worker: linked or not and why not, its moniker, the hub it is on, the app's version.
   - The unlock PIN: whether one is set, never what it is. Save puts the digits in the hub's vault as
     the secret unlock-pin in this worker's scope (secret.set) and sets the phone plugin's unlock_pin in
     this worker's config to the reference, secret:unlock-pin (config.set): the digits are never in the
     config, the journal, a log or a reply. phone.unlock with no pin then unlocks the phone. Remove
     takes the reference out of the config and the secret out of the vault.
   - What Rook may do on this phone: access.list's entries (access-android), each with what it is for,
     whether it is given now, and a button that brings up Android's own prompt or settings page for it
     on the phone, now (access.ask). The state is asked of the phone again when the page is shown again
     (back from Android's settings, say), after each ask, and with Check again.

   Every read and change is a cap call as the person signed in, so the hub decides, as for any call,
   whether they may read or change this worker; the page decides nothing. Nothing of ours stands in
   front of anything: no confirmation boxes. One column at phone width, with controls a thumb can hit. */
import { api, call, toast } from '/site/shell.js';
import { phone as thisPhone, isThisPhone } from '/site/rook-app.js';

const PIN_SECRET = 'unlock-pin';
const PIN_REF = 'secret:' + PIN_SECRET;
const WHY = 'Phone settings: ';

/* The section's own look, inside whatever frame it is in (the frame is core's). */
const STYLE = `
.phone-set{display:flex;flex-direction:column;gap:14px;min-width:0;container-type:inline-size}
.phone-set .panel{min-width:0}
.phone-set .ps-rows{display:flex;flex-direction:column}
.phone-set .ps-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px 12px;align-items:center;padding:12px 14px;border-top:1px solid var(--line)}
.phone-set .ps-row:first-child{border-top:0}
.phone-set .ps-row b{font-size:13px;color:var(--fg);font-weight:600;overflow-wrap:anywhere}
.phone-set .ps-row .note{grid-column:1/-1;margin:0;overflow-wrap:anywhere}
.phone-set .ps-state{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.phone-set .ps-act{grid-column:1/-1;display:flex;gap:8px;flex-wrap:wrap}
.phone-set .btn{min-height:44px;padding:8px 14px;font-size:12px;justify-content:center}
.phone-set .ps-pin{display:flex;gap:8px;flex-wrap:wrap;align-items:stretch}
.phone-set .ps-pin input{flex:1 1 160px;min-width:0;min-height:44px;font:16px var(--mono);letter-spacing:3px;padding:8px 10px;
  background:var(--panel2);border:1px solid var(--line2);color:var(--fg)}
.phone-set .kv{grid-template-columns:minmax(80px,110px) minmax(0,1fr)}
.phone-set .kv .v{overflow-wrap:anywhere}
@container (max-width:460px){
  .phone-set .kv{grid-template-columns:minmax(0,1fr);gap:2px}
  .phone-set .kv .v{margin-bottom:8px}
  .phone-set .ps-act .btn,.phone-set .ps-pin .btn{flex:1 1 auto}
  .phone-set .ps-row{padding:12px 10px;grid-template-columns:minmax(0,1fr)}
  .phone-set .panel-body{padding:12px 10px}}`;
if (!document.getElementById('phone-set-style')) {
  document.head.append(Object.assign(document.createElement('style'), { id: 'phone-set-style', textContent: STYLE }));
}

export const PhoneSettings = {
  props: { worker: { type: String, required: true } },     // the worker's GUID or moniker
  data() {
    return { thisPhone, w: null, workerError: '', config: null, configError: '', pin: '', pinBusy: false,
      access: null, app: null, accessError: '', asking: {}, host: location.host };
  },
  computed: {
    mine() { return isThisPhone(this.w || this.worker); },
    target() { return this.w ? this.w.moniker : this.worker; },
    pinRef() { const p = this.config && this.config.values.phone; return p && typeof p === 'object' ? p.unlock_pin : undefined; },
    pinSet() { return this.pinRef !== undefined && this.pinRef !== null && this.pinRef !== ''; },
    pinDigits() { return /^[0-9]+$/.test(this.pin); },
    linked() {
      if (this.mine && this.thisPhone.heard) return this.thisPhone.state === 'linked';
      return !!(this.w && this.w.online);
    },
    /* Linked or not, and why not: the app's own words on this phone, else what the hub knows. */
    linkLine() {
      if (this.mine && this.thisPhone.heard) {
        const s = this.thisPhone.state;
        if (s === 'linked') return 'Linked to the hub';
        return { joining: 'Not linked yet: ', failed: 'Stopped: ', stopped: 'Stopped' }[s] + (s === 'stopped' && this.thisPhone.said ? ': ' : '') + (this.thisPhone.said || '');
      }
      if (!this.w) return this.workerError || 'Asking the hub…';
      if (this.w.key_revoked) return 'Not linked: its key was revoked on the Workers page. Attaching a new key brings it back.';
      if (this.w.online) return 'Linked to the hub';
      return 'Not linked: the hub has not heard from it since ' + this.ago(this.w.last_heartbeat) +
        '. The phone may be off, without a network, or the Rook app stopped (open it on the phone).';
    },
    appVersion() { return (this.app && this.app.version) || (this.mine && this.thisPhone.version) || null; },
  },
  watch: { worker() { this.load(); } },
  mounted() {
    this.load();
    this.seen = () => { if (document.visibilityState === 'visible') this.loadAccess(); };
    document.addEventListener('visibilitychange', this.seen);
    addEventListener('focus', this.seen);
  },
  unmounted() {
    document.removeEventListener('visibilitychange', this.seen);
    removeEventListener('focus', this.seen);
  },
  methods: {
    load() { this.loadWorker(); this.loadConfig(); this.loadAccess(); },
    async loadWorker() {
      try {
        const data = await api('GET', '/api/workers');
        this.w = data.groups.flatMap(g => g.workers).find(x => x.guid === this.worker || x.moniker === this.worker) || null;
        this.workerError = this.w ? '' : 'The hub has no worker ' + this.worker + '.';
      } catch (e) { this.workerError = e.message; }
    },
    async loadConfig() {
      try { this.config = (await call('hub', 'config.get', { worker: this.worker }, WHY + 'whether an unlock PIN is set')).config; this.configError = ''; }
      catch (e) { this.config = null; this.configError = e.message; }
    },
    async loadAccess() {
      try {
        const reply = await call(this.worker, 'access.list', {}, WHY + 'what Rook may do on this phone');
        this.access = reply.access; this.app = reply.app; this.accessError = '';
      } catch (e) {
        this.accessError = e.data && e.data.code === 'unknown_cap'
          ? 'This phone does not say yet: its Rook app has no access.list (an older app, or the access-android plugin not loaded there yet).'
          : e.message;
      }
    },
    /* The phone plugin's values with unlock_pin as given (undefined: taken out). */
    phoneValues(pin) {
      const now = this.config && this.config.values.phone && typeof this.config.values.phone === 'object' ? this.config.values.phone : {};
      const next = { ...now };
      if (pin === undefined) delete next.unlock_pin; else next.unlock_pin = pin;
      return next;
    },
    async savePin() {
      if (!this.pinDigits) return;
      this.pinBusy = true;
      try {
        const scope = 'worker:' + (this.w ? this.w.guid : this.worker);
        await call('hub', 'secret.set', { scope, name: PIN_SECRET, value: this.pin }, WHY + "the phone's unlock PIN, into the vault");
        this.pin = '';
        const reply = await call('hub', 'config.set', { worker: this.worker, set: { phone: this.phoneValues(PIN_REF) } },
          WHY + "the phone plugin's unlock_pin is the vault's " + PIN_REF);
        this.config = reply.config;
        toast(reply.sent ? 'Unlock PIN saved: phone.unlock uses it now' : 'Unlock PIN saved; the phone gets it when it links');
      } catch (e) { toast(e.message); }
      this.pinBusy = false;
    },
    async removePin() {
      this.pinBusy = true;
      try {
        const values = this.phoneValues(undefined);
        const reply = await call('hub', 'config.set', Object.keys(values).length
          ? { worker: this.worker, set: { phone: values } } : { worker: this.worker, unset: ['phone'] }, WHY + 'no unlock PIN');
        this.config = reply.config;
        const scope = 'worker:' + (this.w ? this.w.guid : this.worker);
        try { await call('hub', 'secret.delete', { scope, name: PIN_SECRET }, WHY + "the phone's unlock PIN out of the vault"); }
        catch (e) { if (!(e.data && e.data.code === 'unknown_secret')) throw e; }
        toast('Unlock PIN removed');
      } catch (e) { toast(e.message); }
      this.pinBusy = false;
    },
    async ask(entry) {
      this.asking = { ...this.asking, [entry.name]: true };
      try {
        let said = await call(this.worker, 'access.ask', { name: entry.name }, WHY + 'Android asks about ' + entry.label.toLowerCase());
        if (said && said.running) { toast('Answer it on the phone'); said = await said.follow(); }
        if (said && said.note && !said.given) toast(said.note);
      } catch (e) { toast(e.message); }
      this.asking = { ...this.asking, [entry.name]: false };
      await this.loadAccess();
    },
    stateOf(entry) { return entry.given === true ? ['good', 'given'] : entry.given === false ? ['bad', 'not given'] : ['plain', 'Android does not say']; },
    needsLine(entry) {
      const first = (this.access || []).find(e => e.name === entry.needs);
      if (!first || first.given === true || entry.given === true) return '';
      return entry.needs === 'restricted'
        ? 'If its switch is greyed out ("Restricted setting"), first: ' + first.label + ', below.'
        : 'Needs ' + first.label + ' first: the button asks for that, then this.';
    },
    button(entry) { return this.asking[entry.name] ? 'Answer on the phone…' : entry.given === true ? 'Open its settings' : entry.name === 'restricted' ? "Open Rook's app info" : 'Ask on the phone'; },
    ago(iso) {
      if (!iso) return 'it joined';
      const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
      return s < 60 ? s + ' s ago' : s < 3600 ? Math.round(s / 60) + ' min ago' : s < 86400 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' d ago';
    },
  },
  template: `<div class="phone-set">
    <section class="panel">
      <div class="panel-head"><h2>The worker</h2><span class="sub">{{ mine ? 'this phone' : 'a phone on this hub' }}</span>
        <span class="spacer"></span><span class="badge" :class="linked ? 'good' : 'bad'">{{ linked ? 'linked' : 'not linked' }}</span></div>
      <div class="panel-body"><div class="kv">
        <span class="k">Link</span><span class="v">{{ linkLine }}</span>
        <span class="k">Moniker</span><span class="v">{{ w ? w.moniker : (mine && thisPhone.worker ? thisPhone.worker.moniker : worker) }}</span>
        <template v-if="w && w.name !== w.moniker"><span class="k">Name</span><span class="v">{{ w.name }}</span></template>
        <span class="k">Hub</span><span class="v">{{ mine && thisPhone.hub ? thisPhone.hub : host }}</span>
        <span class="k">App</span><span class="v">{{ appVersion ? 'Rook ' + appVersion : 'not known: the phone has not said' }}<template v-if="app"> · Android {{ app.android }}</template></span>
        <template v-if="app && !app.unlocked"><span class="k">Unlocked</span><span class="v">not since it restarted: phone.unlock does that</span></template>
      </div></div>
    </section>

    <section class="panel">
      <div class="panel-head"><h2>Unlock PIN</h2><span class="sub">for phone.unlock; kept in the hub's vault, never shown</span>
        <span class="spacer"></span><span class="badge" :class="pinSet ? 'good' : 'plain'">{{ config ? (pinSet ? 'set' : 'not set') : '…' }}</span></div>
      <div class="panel-body form-stack">
        <p v-if="configError" class="callout bad" role="alert">{{ configError }}</p>
        <p v-else-if="pinSet && pinRef !== '${PIN_REF}'" class="note" style="margin:0">Set in this worker's config as
          {{ /^secret:/.test(pinRef) ? 'the vault reference ' + pinRef : 'digits, not a vault reference' }}. Saving here replaces it with the vault's ${PIN_REF}.</p>
        <p v-else class="note" style="margin:0">{{ pinSet ? 'A PIN is set: phone.unlock with no pin uses it. Type a new one to change it.' : 'With a PIN saved, phone.unlock with no pin unlocks this phone.' }}</p>
        <form class="ps-pin" @submit.prevent="savePin" autocomplete="off">
          <input type="password" inputmode="numeric" pattern="[0-9]*" autocomplete="off" v-model.trim="pin"
            :aria-label="'Unlock PIN for ' + target" placeholder="PIN" :disabled="pinBusy || !config">
          <button class="btn primary" type="submit" :disabled="pinBusy || !config || !pinDigits">Save</button>
          <button class="btn danger" type="button" :disabled="pinBusy || !config || !pinSet" @click="removePin">Remove</button>
        </form>
        <p v-if="pin && !pinDigits" class="note" style="margin:0">A PIN is digits only.</p>
      </div>
    </section>

    <section class="panel">
      <div class="panel-head"><h2>What Rook may do on this phone</h2><span class="sub">as Android says now</span>
        <span class="spacer"></span><button class="btn ghost" type="button" @click="loadAccess">Check again</button></div>
      <p v-if="accessError" class="callout bad" role="alert" style="margin:14px">{{ accessError }}</p>
      <div v-else-if="!access" class="panel-body note">Asking the phone…</div>
      <div v-else class="ps-rows">
        <div v-for="e in access" :key="e.name" class="ps-row" :data-access="e.name">
          <b>{{ e.label }}</b>
          <span class="ps-state"><span class="badge" :class="stateOf(e)[0]">{{ stateOf(e)[1] }}</span></span>
          <p class="note">For {{ e.for }}.</p>
          <p v-if="needsLine(e)" class="note">{{ needsLine(e) }}</p>
          <p v-if="e.note" class="note">{{ e.note }}</p>
          <div class="ps-act"><button class="btn" :class="{accent: e.given !== true}" type="button" :disabled="!!asking[e.name]" @click="ask(e)">{{ button(e) }}</button></div>
        </div>
      </div>
    </section>
  </div>`,
};

/* Settings > This phone, in the app: the section for the phone the page is open on. */
export default {
  components: { PhoneSettings },
  data() { return { thisPhone }; },
  template: `<div>
    <phone-settings v-if="thisPhone.worker" :worker="thisPhone.worker.guid"></phone-settings>
    <p v-else-if="thisPhone.heard" class="callout" role="status">This phone has not joined the hub yet{{ thisPhone.said ? ': ' + thisPhone.said : '' }}.
      Once it has, its settings are here.</p>
    <p v-else class="note">Asking the app…</p>
  </div>`,
};
