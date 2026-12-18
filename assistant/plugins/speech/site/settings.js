/* Settings > Voice (ship brief V1): speech's two settings, the voice server's address (`engine`,
   the hub's: blank is voice off) and your voice (`voice`, your own), set with setting.set as the
   house agent sets them. The voices come from speech.voices; whether the server answers from
   speech.status, as 0.5's Voice page showed it. */
import { call } from '/site/shell.js';

const WHY = 'The person changed the voice settings.';

export default {
  data() { return { status: null, engine: '', voices: null, voice: '', error: '', saved: '', busy: false }; },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      try {
        this.status = await call('hub', 'speech.status', {}, 'Settings > Voice.');
        this.engine = this.status.engine; this.voice = this.status.voice; this.error = '';
        this.voices = this.status.ready && this.status.server && this.status.server.ok
          ? await call('hub', 'speech.voices', {}, 'Settings > Voice.') : null;
      } catch (e) { this.error = e.message; }
    },
    async set(key, value, said) {
      this.busy = true; this.saved = '';
      try {
        await call('hub', 'setting.set', { plugin: 'speech', key, value: value === '' ? null : value }, WHY);
        await this.load();
        this.saved = said;
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
    label(v) {
      const c = ((this.voices && this.voices.catalog) || []).find(x => x.id === v);
      return c && c.label && c.label !== v ? `${v}: ${c.label}` : v;
    },
  },
  template: `<div id="speech-settings">
    <p v-if="error" class="callout bad" role="alert">{{ error }}</p>
    <section v-if="status" class="panel">
      <div class="panel-head"><h2>Voice</h2><span class="sub">{{ status.ready ? (status.server && status.server.ok ? 'on · the voice server answers' : 'on · the voice server does not answer') : 'off · ' + status.reason }}</span></div>
      <div class="panel-body form-stack">
        <form class="login inner" @submit.prevent="set('engine', engine.trim(), engine.trim() ? 'Voice is on.' : 'Voice is off.')">
          <label class="field">Voice server<input class="mono" v-model="engine" placeholder="https://voice.example.com" spellcheck="false" autocomplete="off"></label>
          <button class="btn" type="submit" :disabled="busy">Save</button>
        </form>
        <p v-if="status.server && !status.server.ok" class="note">{{ status.server.error }}</p>
        <form v-if="voices" class="login inner" @submit.prevent="set('voice', voice, 'Your voice is saved.')">
          <label class="field">Your voice<select v-model="voice">
            <option value="">The voice server's own ({{ voices.default }})</option>
            <option v-for="v in voices.voices" :key="v" :value="v">{{ label(v) }}</option>
          </select></label>
          <button class="btn" type="submit" :disabled="busy">Save</button>
        </form>
        <p v-if="saved" class="note" role="status">{{ saved }}</p>
      </div>
    </section>
  </div>`,
};
