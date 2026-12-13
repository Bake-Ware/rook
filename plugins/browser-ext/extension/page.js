// Rook for Chrome: what runs inside a page an agent acts on.
//
// Injected by the service worker (chrome.scripting) into the extension's own isolated world, never the
// page's: the page cannot see these functions, call them, or forge a ref. Refs live here, in a map from
// ref to element, so nothing is written into the person's page (no attributes, no markers). The counter
// they are numbered from comes from the service worker, so a ref is never given to another element in
// this browser, on any page or tab. Password fields: their values are never returned by anything here.
//
// The helpers are those of the browser plugin's page side (hub/rook_hub/defaults/browser/worker.py, LIB),
// so a snapshot reads the same in both; what differs is input: an extension has no real mouse or
// keyboard, so clicks and keys are page events, and typing goes through the editing command Chrome
// uses for typed text.

if (!globalThis.RookPage) {
  const refs = new Map();          // 'e12' -> WeakRef(element)
  const named = new WeakMap();     // element -> 'e12'
  const typedSecret = new WeakSet();   // fields typed into while they were password fields: *** even if shown as text

  const R = {
    SKIP: new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'META', 'LINK']),
    ROLES: new Set(['button', 'link', 'checkbox', 'radio', 'tab', 'menuitem', 'menuitemcheckbox', 'menuitemradio',
      'option', 'switch', 'combobox', 'textbox', 'searchbox', 'slider', 'spinbutton', 'treeitem']),
    CONTROLS: 'a[href],button,input:not([type=hidden]),select,textarea,summary,[contenteditable=""],' +
      '[contenteditable=true],[onclick],[tabindex]:not([tabindex="-1"]),[role]',
    FOCUSABLE: 'a[href],button:not([disabled]),input:not([type=hidden]):not([disabled]),select:not([disabled]),' +
      'textarea:not([disabled]),summary,[contenteditable=""],[contenteditable=true],[tabindex]:not([tabindex="-1"])',
    flat: (s) => (s || '').replace(/\s+/g, ' ').trim(),
    clip: (s, n) => { s = R.flat(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; },
    deepAll(sel, root) {
      root = root || document;
      const out = [...root.querySelectorAll(sel)];
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...R.deepAll(sel, el.shadowRoot));
      return out;
    },
    shown(el) {
      if (el.hidden) return false;
      const st = getComputedStyle(el);
      if (st.display === 'contents') return true;
      if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse') return false;
      return el.getClientRects().length > 0;
    },
    interactive(el) {
      const t = el.tagName;
      if (t === 'A') return el.hasAttribute('href');
      if (t === 'INPUT') return el.type !== 'hidden';
      if (t === 'BUTTON' || t === 'SELECT' || t === 'TEXTAREA' || t === 'SUMMARY') return true;
      const role = el.getAttribute('role');
      if (role && R.ROLES.has(role)) return true;
      if (el.isContentEditable && el.hasAttribute('contenteditable')) return true;
      if (el.hasAttribute('onclick')) return true;
      const ti = el.getAttribute('tabindex');
      return ti !== null && Number(ti) >= 0;
    },
    kind(el) {
      const role = el.getAttribute('role');
      if (role) return role;
      const t = el.tagName;
      if (t === 'A') return 'link';
      if (t === 'BUTTON' || t === 'SUMMARY') return 'button';
      if (t === 'SELECT') return 'select';
      if (t === 'TEXTAREA') return 'textbox';
      if (t === 'INPUT') {
        const ty = (el.type || 'text').toLowerCase();
        if (['submit', 'button', 'reset', 'image'].includes(ty)) return 'button';
        return ty === 'text' ? 'textbox' : ty;
      }
      return el.isContentEditable ? 'textbox' : 'clickable';
    },
    name(el) {
      let n = el.getAttribute('aria-label') || '';
      const by = el.getAttribute('aria-labelledby');
      if (!n && by) n = by.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
      if (!n && el.labels && el.labels.length) n = [...el.labels].map(l => l.innerText).join(' ');
      if (!n && el.tagName === 'INPUT' && ['submit', 'button', 'reset'].includes(el.type)) n = el.value;
      if (!n && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) n = el.placeholder || '';
      if (!n && el.tagName !== 'SELECT' && el.tagName !== 'TEXTAREA') n = el.innerText || '';
      if (!n) { const img = el.querySelector && el.querySelector('img[alt]'); if (img) n = img.alt; }
      if (!n) n = el.title || el.getAttribute('name') || el.id || '';
      return R.clip(n, 80);
    },
    secret(el) {
      if (typedSecret.has(el)) return true;
      const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
      return el.type === 'password' || /password|one-time-code|cc-/.test(ac);
    },
    state(el) {
      const out = [], t = el.tagName;
      if (t === 'INPUT' && (el.type === 'checkbox' || el.type === 'radio')) out.push(el.checked ? 'checked' : 'unchecked');
      else if (t === 'INPUT' || t === 'TEXTAREA') {
        if (el.value) out.push('value=' + JSON.stringify(R.secret(el) ? '***' : R.clip(el.value, 60)));
      } else if (t === 'SELECT') {
        out.push('selected=' + JSON.stringify([...el.selectedOptions].map(o => R.clip(o.text, 40)).join(', ')));
        const opts = [...el.options].slice(0, 8).map(o => R.clip(o.text, 30));
        out.push('options=' + JSON.stringify(opts) + (el.options.length > 8 ? '+' + (el.options.length - 8) : ''));
      } else if (t === 'A') {
        const href = el.getAttribute('href') || '';
        if (href && !href.startsWith('javascript:')) out.push('-> ' + R.clip(href, 80));
      }
      const aria = (a) => el.getAttribute(a);
      if (aria('aria-checked') === 'true') out.push('checked');
      if (aria('aria-selected') === 'true') out.push('selected');
      if (aria('aria-expanded') === 'true') out.push('expanded');
      if (aria('aria-expanded') === 'false') out.push('collapsed');
      if (el.disabled || aria('aria-disabled') === 'true') out.push('disabled');
      if (el.required) out.push('required');
      return out.length ? ' ' + out.join(' ') : '';
    },
    refOf(el) { return named.get(el) || null; },
    describe(el) {
      const ref = R.refOf(el);
      return (ref ? '[' + ref + '] ' : '') + (R.interactive(el) ? R.kind(el) : el.tagName.toLowerCase()) +
        ' ' + JSON.stringify(R.name(el));
    },
    matches(target) {
      if (/^e\d+$/.test(target)) {
        const held = refs.get(target);
        const el = held && held.deref();
        return el && el.isConnected ? [el] : [];
      }
      if (target.startsWith('text=')) {
        const want = R.flat(target.slice(5)).toLowerCase();
        const controls = R.deepAll(R.CONTROLS).filter(el => R.interactive(el) && R.shown(el));
        const exact = controls.filter(el => R.name(el).toLowerCase() === want);
        return exact.length ? exact : controls.filter(el => R.name(el).toLowerCase().includes(want));
      }
      return R.deepAll(target);
    },
    find(target) {
      let found;
      try { found = R.matches(target); }
      catch (e) { throw new Error(target + ' is neither a ref (e12), text=..., nor a CSS selector: ' + e.message); }
      if (/^e\d+$/.test(target) && !found.length)
        throw new Error('no element has the ref ' + target + ' now (the page changed): take a new browser-ext.snapshot');
      if (found.length !== 1)
        throw new Error(target + ' matches ' + found.length + ' elements, not one: use a ref from browser-ext.snapshot');
      return found[0];
    },
    active() {
      let a = document.activeElement;
      while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
      return a;
    },
    editable(el) {
      if (!el) return false;
      if (el.tagName === 'TEXTAREA') return true;
      if (el.tagName === 'INPUT') return !['checkbox', 'radio', 'button', 'submit', 'reset', 'image', 'file', 'range', 'color'].includes(el.type);
      return !!el.isContentEditable;
    },
  };

  const snapshot = (o) => {
    let next = o.base, count = 0;
    let root = document.body || document.documentElement;
    if (o.selector) {
      const m = R.deepAll(o.selector);
      if (!m.length) throw new Error('nothing on the page matches ' + o.selector);
      root = m[0];
    }
    const lines = [], done = new Set();
    const ref = (el) => {
      let r = named.get(el);
      if (!r) { r = 'e' + (next++); named.set(el, r); refs.set(r, new WeakRef(el)); }
      return r;
    };
    const line = (el) => {
      done.add(el); count++;
      lines.push('[' + ref(el) + '] ' + R.kind(el) + ' ' + JSON.stringify(R.name(el)) + R.state(el));
    };
    const control = (el) => {
      if (done.has(el)) return;
      line(el);
      for (const c of R.deepAll(R.CONTROLS, el)) if (!done.has(c) && R.interactive(c) && R.shown(c)) line(c);
    };
    const holders = new Set();
    const up = (p) => p.parentElement || (p.parentNode && p.parentNode.host) || null;
    for (const c of [...R.deepAll(R.CONTROLS).filter(R.interactive), ...R.deepAll('*').filter(e => e.shadowRoot)])
      for (let p = up(c); p && !holders.has(p); p = up(p)) holders.add(p);
    const holdsControls = (el) => holders.has(el) || !!el.shadowRoot;
    const walk = (el) => {
      if (R.SKIP.has(el.tagName) || el.tagName === 'svg' || !R.shown(el)) return;
      if (R.interactive(el)) { control(el); return; }
      const t = el.tagName;
      if (t === 'IFRAME' || t === 'FRAME') { lines.push('iframe ' + R.clip(el.src || '', 100) + ' (contents not included)'); return; }
      if (t === 'IMG') { if (el.alt) lines.push('img ' + JSON.stringify(R.clip(el.alt, 80))); return; }
      const h = /^H([1-6])$/.exec(t);
      if (h) {
        lines.push('#'.repeat(Number(h[1])) + ' ' + R.clip(el.innerText, 200));
        for (const c of R.deepAll(R.CONTROLS, el)) if (R.interactive(c) && R.shown(c)) control(c);
        return;
      }
      if (!holdsControls(el)) {
        if (t === 'LABEL' && el.control) return;
        const text = R.flat(el.innerText);
        if (!text) return;
        if (text.length <= 300 || !el.children.length) { lines.push(R.clip(text, 300)); return; }
      }
      let own = '';
      const flush = () => { if (R.flat(own)) lines.push(R.clip(own, 300)); own = ''; };
      const kids = el.shadowRoot ? [...el.shadowRoot.childNodes, ...el.childNodes] : [...el.childNodes];
      for (const n of kids) {
        if (n.nodeType === 3) { if (!(t === 'LABEL' && el.control)) own += n.textContent; }
        else if (n.nodeType === 1) { flush(); walk(n); }
      }
      flush();
    };
    walk(root);
    return {text: lines.join('\n'), refs: count, next};
  };

  const read = (o) => {
    let el;
    if (o.selector) {
      el = R.deepAll(o.selector)[0];
      if (!el) throw new Error('nothing on the page matches ' + o.selector);
    } else el = document.querySelector('main, article, [role=main]') || document.body || document.documentElement;
    return el ? el.innerText : '';
  };

  const into = (el) => el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});

  // A click as page events at the element's centre: pointer and mouse down and up, then click (which
  // follows a link, submits a form, ticks a box). Events an extension makes are not trusted input: a page
  // that checks event.isTrusted ignores them, and nothing a click opens counts as the person's gesture.
  const click = (o) => {
    const el = R.find(o.target);
    into(el);
    const r = el.getBoundingClientRect();
    if (!r.width && !r.height) throw new Error(o.target + ' takes up no space on the page (it is hidden), so it cannot be clicked');
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    let hit = document.elementFromPoint(x, y);
    while (hit && hit.shadowRoot) { const inner = hit.shadowRoot.elementFromPoint(x, y); if (!inner || inner === hit) break; hit = inner; }
    const host = hit && hit.getRootNode && hit.getRootNode().host;
    const mine = !hit || hit === el || el.contains(hit) || (host && (host === el || el.contains(host)));
    const what = R.describe(el), covered = mine ? null : R.describe(hit);
    const at = {bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, view: window, button: 0};
    // A link to another tab: the service worker opens it (on an allowed site only, in the background), so
    // this click's own opening is cancelled at the window, after the page's handlers had their turn.
    const link = el.closest('a[href]');
    const elsewhere = link && link.target && !['_self', '_parent', '_top'].includes(link.target.toLowerCase());
    let opens = null;
    const take = (e) => { if (!e.isTrusted && !e.defaultPrevented) { e.preventDefault(); opens = link.href; } };
    if (elsewhere) window.addEventListener('click', take);
    try {
      for (let n = 1; n <= (o.double ? 2 : 1); n++) {
        el.dispatchEvent(new PointerEvent('pointerdown', {...at, pointerId: 1, isPrimary: true, buttons: 1}));
        el.dispatchEvent(new MouseEvent('mousedown', {...at, detail: n, buttons: 1}));
        if (n === 1 && el.matches(R.FOCUSABLE)) el.focus();
        el.dispatchEvent(new PointerEvent('pointerup', {...at, pointerId: 1, isPrimary: true}));
        el.dispatchEvent(new MouseEvent('mouseup', {...at, detail: n}));
        el.dispatchEvent(new MouseEvent('click', {...at, detail: n}));
      }
      if (o.double) el.dispatchEvent(new MouseEvent('dblclick', {...at, detail: 2}));
    } finally {
      if (elsewhere) window.removeEventListener('click', take);
    }
    return {what, covered, opens};
  };

  const focus = (o) => {
    const el = R.find(o.target);
    into(el);
    el.focus();
    const f = R.active();
    if (!f || !(f === el || el.contains(f) || (f.getRootNode().host && el.contains(f.getRootNode().host))))
      throw new Error(o.target + ' does not take the keyboard focus, so it cannot be typed into: pick the field itself');
    if (o.place && 'value' in f && f.tagName !== 'SELECT') {
      if (o.place === 'all') f.select && f.select();
      else { try { const n = f.value.length; f.setSelectionRange(n, n); } catch (e) { /* a field with no caret */ } }
    } else if (o.place && f.isContentEditable) {
      const s = getSelection(), range = document.createRange();
      range.selectNodeContents(f);
      if (o.place !== 'all') range.collapse(false);
      s.removeAllRanges(); s.addRange(range);
    }
    if (o.place && R.secret(f)) typedSecret.add(f);    // stays *** if the page later shows it as text
    return {what: R.describe(el)};
  };

  // Text goes in as Chrome's own editing command for typed text, so the page hears beforeinput and
  // input as from a keyboard (React and rich editors take it); a field that refuses it gets the value
  // set and an input event. The text is never kept or returned.
  const insert = (o) => {
    const f = R.active();
    if (!R.editable(f)) throw new Error('nothing that takes text has the focus');
    if (o.text === '') {
      document.execCommand('delete');
      return {};
    }
    const before = 'value' in f ? f.value : null;
    if (document.execCommand('insertText', false, o.text)) return {};
    if (before === null) throw new Error('the field did not take the text');
    const proto = f.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const start = f.selectionStart ?? before.length, end = f.selectionEnd ?? before.length;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(f, before.slice(0, start) + o.text + before.slice(end));
    f.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: o.text}));
    return {};
  };

  // A key as page events (keydown, keypress for a character, keyup) on what has the focus. A page's own
  // handlers hear them; Chrome's own action for a key does not follow events an extension makes, so the
  // usual one is done here when no handler cancelled the key: Enter submits a form, Tab moves the focus,
  // Backspace and Delete delete, a character is typed, Control+A selects all, arrows and page keys
  // scroll. Anything else is the events alone, and the reply says so.
  const key = (o) => {
    const f = R.active() || document.body;
    const init = {key: o.key, code: o.code, keyCode: o.vk, which: o.vk, bubbles: true, cancelable: true, composed: true,
      ctrlKey: o.ctrl, altKey: o.alt, shiftKey: o.shift, metaKey: o.meta, view: window};
    const go = f.dispatchEvent(new KeyboardEvent('keydown', init));
    if (go && o.text) f.dispatchEvent(new KeyboardEvent('keypress', {...init, charCode: o.text.charCodeAt(0)}));
    let done = null;
    if (go) {
      const plain = !o.ctrl && !o.alt && !o.meta;
      const edit = R.editable(f);
      if (o.key === 'Enter' && plain) {
        if (f.tagName === 'TEXTAREA' || f.isContentEditable) { document.execCommand('insertLineBreak') || document.execCommand('insertText', false, '\n'); done = 'typed a line break'; }
        else if (f.form && f.tagName === 'INPUT') { f.form.requestSubmit(); done = 'submitted the form'; }
        else if (['A', 'BUTTON', 'SUMMARY'].includes(f.tagName) || f.getAttribute('role') === 'button') { f.click(); done = 'clicked'; }
      } else if (o.key === 'Tab' && !o.ctrl && !o.alt && !o.meta) {
        const all = R.deepAll(R.FOCUSABLE).filter(el => R.shown(el) && el.tabIndex >= 0);
        const at = all.indexOf(f);
        const to = all[(at + (o.shift ? -1 : 1) + all.length) % all.length];
        if (to) { to.focus(); done = 'moved the focus'; }
      } else if ((o.key === 'Backspace' || o.key === 'Delete') && plain && edit) {
        document.execCommand(o.key === 'Backspace' ? 'delete' : 'forwardDelete'); done = 'deleted';
      } else if (o.key.toLowerCase() === 'a' && (o.ctrl || o.meta) && !o.alt) {
        if (edit && f.select) f.select(); else document.execCommand('selectAll');
        done = 'selected all';
      } else if (o.text && plain && edit) {
        document.execCommand('insertText', false, o.text); done = 'typed';
      } else if (plain && !edit && ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(o.key)) {
        const page = innerHeight * 0.8, by = {ArrowUp: -40, ArrowDown: 40, PageUp: -page, PageDown: page, ' ': o.shift ? -page : page};
        if (o.key === 'Home') scrollTo({top: 0, behavior: 'instant'});
        else if (o.key === 'End') scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'});
        else scrollBy({top: by[o.key], behavior: 'instant'});
        done = 'scrolled';
      }
    }
    f.dispatchEvent(new KeyboardEvent('keyup', init));
    return {done, cancelled: !go};
  };

  const choose = (o) => {
    const el = R.find(o.target);
    if (el.tagName !== 'SELECT') throw new Error(o.target + ' is not a <select>: click it, then click the option');
    const opts = [...el.options];
    const hits = (w) => opts.filter(p => w === p.value || w === p.label || w === R.flat(p.text));
    const missing = o.option.filter(w => !hits(w).length);
    if (missing.length) throw new Error('no option ' + JSON.stringify(missing) + ' here; it has ' + JSON.stringify(opts.map(p => R.flat(p.text))));
    if (!el.multiple && o.option.length > 1) throw new Error('this <select> takes one option, not ' + o.option.length);
    const picked = new Set(o.option.flatMap(hits));
    for (const p of opts) p.selected = picked.has(p);
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    return [...el.selectedOptions].map(p => p.value);
  };

  const where = () => ({x: Math.round(scrollX), y: Math.round(scrollY), height: document.documentElement.scrollHeight,
    view: innerHeight});

  const scroll = (o) => {
    if (o.target) into(R.find(o.target));
    else if (o.to === 'top') scrollTo({top: 0, behavior: 'instant'});
    else if (o.to === 'bottom') scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'});
    else scrollBy({left: o.dx || 0, top: o.dy ?? (o.dx == null ? innerHeight * 0.8 : 0), behavior: 'instant'});
    return where();
  };

  const condition = (o) => {
    if (o.text != null) return ((document.body || document.documentElement).innerText || '').includes(o.text);
    const found = R.matches(o.target);
    const shown = found.filter(el => R.shown(el));
    return {visible: shown.length > 0, hidden: shown.length === 0, attached: found.length > 0, detached: found.length === 0}[o.state];
  };

  // The element's box in the picture captureVisibleTab takes (device pixels of the view).
  const box = (o) => {
    const el = R.find(o.target);
    into(el);
    const r = el.getBoundingClientRect(), d = devicePixelRatio;
    if (!r.width || !r.height) throw new Error(o.target + ' takes up no space on the page, so there is nothing to picture');
    return {x: Math.max(0, r.left * d), y: Math.max(0, r.top * d), width: r.width * d, height: r.height * d};
  };

  const status = () => ({url: location.href, title: document.title, ready: document.readyState,
    status: (performance.getEntriesByType('navigation')[0] || {}).responseStatus || null});

  // A script's answer with every password field's value on the page masked: the values stay here.
  const mask = (o) => {
    let s = o.text;
    for (const el of R.deepAll('input')) if (R.secret(el) && el.value) s = s.split(el.value).join('***');
    return s;
  };

  const fns = {mask, snapshot, read, click, focus, insert, key, choose, scroll, where, condition, box, status};
  globalThis.RookPage = (name, args) => fns[name](args || {});
}
