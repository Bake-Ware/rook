'use strict';

function render(state) {
  showLink(state);
  showEverywhere(state, render);
  if (document.activeElement !== $('name')) $('name').value = state.name;
  const sites = $('sites');
  sites.replaceChildren();
  for (const site of state.sites) sites.append(line(site, 'Remove', () => ask('remove-site', {site}).then(render)));
  if (!state.sites.length) sites.append(line('none yet'));
  const once = $('once');
  once.replaceChildren();
  for (const o of state.once) once.append(line(`${o.site} (tab ${o.tab})`, 'Forget', () => ask('forget-once', {tab: o.tab}).then(render)));
  if (!state.once.length) once.append(line('none'));
  showLog($('log'), state.log, 0);
}

wire(render);
$('save-name').addEventListener('click', () => ask('name', {name: $('name').value}).then(render, said));
$('allow').addEventListener('click', () => ask('allow-site', {site: $('site').value}).then((s) => { $('site').value = ''; render(s); }, said));
first({}, render);
setInterval(() => ask('status').then(render, () => {}), 2000);
