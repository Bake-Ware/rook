// Shared by the popup and the options page: talk to the service worker, show the link's state.
'use strict';

const $ = (id) => document.getElementById(id);

async function ask(ui, extra) {
  const answer = await chrome.runtime.sendMessage(Object.assign({ui}, extra || {}));
  if (answer && answer.error) throw new Error(answer.error);
  return answer;
}

function showLink(state) {
  const el = $('state');
  const on = state.link.state === 'on';
  el.textContent = on ? (state.acting ? 'an agent is acting' : `on as ${state.name}`) : state.link.state === 'failed' ? 'not linked' : 'off';
  el.className = 'state ' + (on ? (state.acting ? 'acting' : 'on') : state.link.state);
  $('why').hidden = state.link.state !== 'failed';
  $('why').textContent = state.link.why || '';
  $('stop').hidden = !state.on;
  $('connect').hidden = state.on;
}

// The "Allow every site" switch (popup and options page). Wired once; each render sets it.
function showEverywhere(state, render) {
  const box = $('everywhere');
  box.checked = !!state.everywhere;
  if (box.dataset.wired) return;
  box.dataset.wired = '1';
  box.addEventListener('change', () => ask('everywhere', {on: box.checked}).then(render, said));
}

function line(text, button, onClick) {
  const li = document.createElement('li');
  const span = document.createElement('span');
  span.textContent = text;
  li.append(span);
  if (button) {
    const b = document.createElement('button');
    b.textContent = button;
    b.addEventListener('click', onClick);
    li.append(b);
  }
  return li;
}

function showLog(list, log, last) {
  list.replaceChildren();
  const items = last ? log.slice(-last) : log;
  for (const e of items.reverse())
    list.append(line(`${new Date(e.at).toLocaleTimeString()}  ${e.cap}  ${e.site || ''}${e.ok ? '' : '  (refused or failed)'}`));
  if (!items.length) list.append(line('nothing yet'));
}

function wire(render) {
  $('stop').addEventListener('click', () => ask('stop').then(render));
  $('connect').addEventListener('click', () => ask('connect').then(render));
}

// A refusal from the service worker, shown where the link's trouble shows.
function said(e) {
  $('why').hidden = false;
  $('why').textContent = e.message;
}

// The first look: the service worker may still be starting when the page opens, so ask again until it answers.
function first(extra, render) {
  ask('status', extra).then(render, () => setTimeout(() => first(extra, render), 100));
}
