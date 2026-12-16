/* The Settings page's Hub section ("Hubs have names"; P4 Settings, hub name): the hub's
   name, shown in the sidebar and the browser tab. Saving it shows at once. And the house rules
   (brief F1): the owner's own words to every agent, through setting.list and setting.set. */
import { api, call, toast, store } from '/site/shell.js';

export default {
  data() { return { name: '', saved: null, error: '', busy: false, rules: '', rulesSaved: '' }; },
  async mounted() {
    try { this.saved = (await api('GET', '/api/hub')).name; this.name = this.saved || ''; }
    catch (e) { this.error = e.message; }
    try {
      const found = (await call('hub', 'setting.list', {}, 'Read the house rules on the Settings page.')).settings
        .find(s => s.section === 'hub' && s.key === 'house_rules');
      this.rulesSaved = this.rules = (found && found.value) || '';
    } catch (e) { this.error = e.message; }
  },
  methods: {
    async save() {
      this.busy = true;
      try {
        this.saved = (await api('POST', '/api/hub/name', { name: this.name })).name;
        this.name = this.saved; store.hub = { name: this.saved };
        toast('The hub is called ' + this.saved);
      } catch (e) { toast(e.message); }
      this.busy = false;
    },
    async saveRules() {
      this.busy = true;
      try {
        this.rulesSaved = this.rules = (await call('hub', 'setting.set', { key: 'house_rules', value: this.rules },
          'Changed the house rules on the Settings page.')).value || '';
        toast(this.rulesSaved ? 'House rules saved' : 'House rules cleared');
      } catch (e) { toast(e.message); }
      this.busy = false;
    },
  },
  template: `<div>
    <p v-if="error" class="callout bad" role="alert">{{ error }}</p>
    <section class="panel">
      <div class="panel-head"><h2>Hub name</h2><span class="sub">{{ saved ? 'shown in the sidebar and the browser tab' : 'not named yet: the sidebar shows its address' }}</span></div>
      <form class="panel-body form-stack" @submit.prevent="save">
        <div style="display:flex;gap:8px;align-items:end">
          <label class="field" style="flex:1">Name<input v-model="name" placeholder="Home" spellcheck="false"></label>
          <button class="btn accent" type="submit" :disabled="busy || !name.trim() || name.trim() === saved">Save</button>
        </div>
      </form>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>House rules</h2><span class="sub">your words to every agent: at the door, and first in every agent the hub starts</span></div>
      <form class="panel-body form-stack" @submit.prevent="saveRules">
        <label class="field">House rules<textarea v-model="rules" rows="5" placeholder="None" spellcheck="true"></textarea></label>
        <div><button class="btn accent" type="submit" :disabled="busy || rules === rulesSaved">Save</button></div>
      </form>
    </section>
  </div>`,
};
