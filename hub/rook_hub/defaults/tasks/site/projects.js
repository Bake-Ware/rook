/* The Projects page (cutover brief P1): live's project/projects page (origin/live
   rook/plugins/projects/pages/projects.html) as a Core page. Each project with its state and how many
   open tasks it has; a project opened shows its goal, its concepts and its open tasks. */
import { call, viewHref } from '/site/shell.js';
import { ago } from '/site/pages/parts.js';

const OPEN = ['todo', 'in_progress', 'blocked', 'paused'];
const when = t => t ? ago(new Date(t * 1000).toISOString()) : '';

export default {
  data() { return { projects: null, tasks: [], error: '', shown: '' }; },
  computed: { href() { return viewHref(location.pathname, {}); } },
  async mounted() {
    try { this.projects = await call('hub', 'project.list', {}, 'Listed the projects on the Projects page.'); }
    catch (e) { this.error = e.message; return; }
    try { this.tasks = await call('hub', 'task.list', {}, 'Counted open tasks on the Projects page.'); }
    catch (e) { this.tasks = []; }
  },
  methods: {
    when,
    open(p) { return this.tasks.filter(t => t.project === p.id && OPEN.includes(t.state)); },
    tasksHref() { return '/plugins/tasks/tasks'; },
  },
  template: `<div>
    <header class="topbar"><div><div class="title-row"><h1>Projects</h1><pin-view label="Projects" :href="href"></pin-view></div></div></header>
    <div class="wrap">
      <div v-if="error" class="callout bad" role="alert"><b>{{ error }}</b></div>
      <p v-else-if="!projects" class="muted">Loading…</p>
      <p v-else-if="!projects.length" class="note">No projects yet.</p>
      <section v-else class="panel">
        <div class="tbl" style="--cols:minmax(240px,2fr) 90px 100px 110px">
          <div class="th"><span>project</span><span>state</span><span>open tasks</span><span>changed</span></div>
          <template v-for="p in projects" :key="p.id">
            <div class="tr click" @click="shown = shown === p.id ? '' : p.id" :aria-expanded="shown === p.id">
              <span class="cell-title">{{ p.title }}</span><span>{{ p.state }}</span>
              <span>{{ open(p).length }}</span><span class="cell-mono">{{ when(p.updated) }}</span>
            </div>
            <div v-if="shown === p.id" style="padding:6px 14px 14px">
              <p v-if="p.body" style="white-space:pre-wrap">{{ p.body }}</p>
              <p v-if="(p.concepts || []).length" class="muted">{{ p.concepts.join(', ') }}</p>
              <ul v-if="open(p).length"><li v-for="t in open(p)" :key="t.id">{{ t.title }} <span class="muted">{{ t.state }}</span></li></ul>
              <p v-else class="muted">No open tasks.</p>
              <p><a :href="tasksHref()">All tasks</a></p>
            </div>
          </template>
        </div>
      </section>
    </div></div>`,
};
