/* The Tasks page (cutover brief P1): live's task/tasks page (origin/live rook/plugins/tasks/pages/tasks.html)
   as a Core page. Tasks by state (open, done, all) and project; a task opened shows what it is for, what
   done means, the outcome, its links and comments, and takes a comment. Every call is the signed-in
   person's, journaled with its why. */
import { call, toast, viewHref, showView } from '/site/shell.js';
import { ago } from '/site/pages/parts.js';

const OPEN = ['todo', 'in_progress', 'blocked', 'paused'];
const when = t => t ? ago(new Date(t * 1000).toISOString()) : '';

export default {
  data() {
    const q = new URLSearchParams(location.search);
    return { tasks: null, projects: [], comments: [], error: '', say: '',
             state: q.get('state') ?? 'open', project: q.get('project') || '', shown: q.get('task') || '' };
  },
  computed: {
    rows() {
      return (this.tasks || []).filter(t => (!this.state || (this.state === 'open' ? OPEN.includes(t.state) : t.state === this.state))
        && (!this.project || t.project === this.project));
    },
    href() { return viewHref(location.pathname, { state: this.state, project: this.project }); },
  },
  watch: {
    state() { this.keep(); }, project() { this.keep(); },
  },
  async mounted() {
    await this.load();
    try { this.projects = await call('hub', 'project.list', {}, 'Listed the projects on the Tasks page.'); }
    catch (e) { this.projects = []; }
    if (this.shown) this.readComments();
  },
  methods: {
    when,
    keep() { showView(location.pathname, { state: this.state, project: this.project, task: this.shown }); },
    who(t) {
      const claims = (t.claims || []).map(c => c.actor);
      return claims.length ? claims.join(', ') : (t.assignee || '');
    },
    async load() {
      try { this.tasks = await call('hub', 'task.list', {}, 'Listed the tasks on the Tasks page.'); this.error = ''; }
      catch (e) { this.error = e.message; }
    },
    async readComments() {
      this.comments = [];
      try { this.comments = await call('hub', 'task.comment.list', { where: { task: this.shown }, order: 'created' }, 'Read a task’s comments on the Tasks page.'); }
      catch (e) { toast(e.message); }
    },
    open(t) {
      this.shown = this.shown === t.id ? '' : t.id;
      this.say = '';
      this.keep();
      if (this.shown) this.readComments();
    },
    async comment() {
      const text = this.say.trim();
      if (!text) return;
      try {
        await call('hub', 'task.comment', { id: this.shown, text }, 'A comment from the Tasks page.');
        this.say = '';
        await this.readComments();
      } catch (e) { toast(e.message); }
    },
  },
  template: `<div>
    <header class="topbar">
      <div><div class="title-row"><h1>Tasks</h1><pin-view label="Tasks" :href="href"></pin-view></div></div>
      <div class="spacer"></div>
      <select class="mono" v-model="state" aria-label="Which tasks"><option value="open">Open</option><option value="done">Done</option><option value="">All</option></select>
      <select v-if="projects.length" class="mono" v-model="project" aria-label="Project"><option value="">Every project</option>
        <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.title }}</option></select>
      <span class="muted">{{ tasks ? rows.length + ' shown' : '' }}</span>
    </header>
    <div class="wrap">
      <div v-if="error" class="callout bad" role="alert"><b>{{ error }}</b></div>
      <p v-else-if="!tasks" class="muted">Loading…</p>
      <p v-else-if="!rows.length" class="note">No tasks here.</p>
      <section v-else class="panel">
        <div class="tbl" style="--cols:minmax(240px,2fr) 110px minmax(140px,1fr) 110px">
          <div class="th"><span>task</span><span>state</span><span>who</span><span>changed</span></div>
          <template v-for="t in rows" :key="t.id">
            <div class="tr click" @click="open(t)" :aria-expanded="shown === t.id">
              <span class="cell-title">{{ t.title }}</span><span><span class="badge plain">{{ t.state }}</span></span>
              <span class="cell-sub">{{ who(t) }}</span><span class="cell-mono">{{ when(t.updated) }}</span>
            </div>
            <div v-if="shown === t.id" class="task-detail" style="padding:6px 14px 14px;white-space:pre-wrap">
              <p v-if="t.body">{{ t.body }}</p>
              <template v-if="(t.criteria || []).length"><h3>Done means</h3><ul><li v-for="c in t.criteria">{{ c }}</li></ul></template>
              <template v-if="t.outcome"><h3>Outcome</h3><p>{{ t.outcome }}</p></template>
              <template v-if="(t.links || []).length"><h3>Links</h3><ul>
                <li v-for="l in t.links">{{ l.relation }}: {{ l.kind }} {{ l.ref }} <span v-if="l.note" class="muted">{{ l.note }}</span></li></ul></template>
              <template v-if="comments.length"><h3>Comments</h3>
                <p v-for="c in comments" :key="c.id"><span class="muted">{{ c.creator }}, {{ when(c.created) }}:</span> {{ c.text }}</p></template>
              <form style="display:flex;gap:8px" @submit.prevent="comment">
                <input style="flex:1" v-model="say" placeholder="Add a comment" aria-label="Add a comment">
                <button class="btn" type="submit" :disabled="!say.trim()">Comment</button>
              </form>
            </div>
          </template>
        </div>
      </section>
    </div></div>`,
};
