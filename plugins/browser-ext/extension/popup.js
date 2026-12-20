'use strict';

let tabId = null;

function render(state) {
  showLink(state);
  showEverywhere(state, render);
  showLog($('log'), state.log, 5);
  const here = $('here');
  here.replaceChildren();
  const tab = state.tab;
  $('site').textContent = tab && tab.site ? tab.site : '';
  if (!tab || !tab.site) {
    here.append(Object.assign(document.createElement('p'), {className: 'muted', textContent: 'Agents can act on http and https pages only.'}));
    return;
  }
  const row = document.createElement('div');
  row.className = 'row';
  const button = (text, cls, fn) => {
    const b = Object.assign(document.createElement('button'), {textContent: text, className: cls || ''});
    b.addEventListener('click', () => fn().then(render, said));
    row.append(b);
  };
  if (tab.allowed === 'always' && state.everywhere) {
    here.append(Object.assign(document.createElement('p'), {textContent: 'Agents may act on this site: every site is allowed.'}));
    return;
  }
  if (tab.allowed) {
    here.append(Object.assign(document.createElement('p'), {textContent: tab.allowed === 'always'
      ? 'Agents may act on this site.' : 'Agents may act in this tab while it stays on this site.'}));
    if (tab.allowed === 'once') button('Stop allowing', '', () => ask('forget-once', {tab: tabId}));
    else button('Stop allowing this site', '', () => ask('remove-site', {site: tab.site, tab: tabId}));
  } else {
    button('Allow this tab', 'primary', () => ask('allow-once', {tab: tabId}));
    button('Always allow ' + tab.site.replace(/^https?:\/\//, ''), '', () => ask('allow-site', {site: tab.site, tab: tabId}));
  }
  here.append(row);
}

chrome.tabs.query({active: true, currentWindow: true}).then(([tab]) => {
  tabId = tab ? tab.id : null;
  wire(render);
  first({tab: tabId}, render);
});
