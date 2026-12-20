# browser-ext: agents in a person's own Chrome (cutover brief B4)

The browser plugin (`hub/rook_hub/defaults/browser`) gives agents a Chrome of their own on a worker. This
plugin is the other half: the Rook extension, installed by a person in the Chrome they already use (their
profile, their sign-ins), lets agents on the band act in it, on every site (the default) or only the
sites that person allowed, until they press Stop. The caps are the browser plugin's under `browser-ext.`, with its arguments, so one skill
covers both (`skills/browser-ext.md` says what differs).

It is **not a default plugin**: it reaches a person's real browser, and it needs that person to install
an extension anyway. A hub gets it by hand: `plugin.install {path: "<checkout>/plugins/browser-ext"}`.

## How it fits together

```
agent --call--> hub --link--> Rook worker on the person's computer
                                  | browser-ext.* (worker.py): one TCP connection to 127.0.0.1 per call,
                                  | opened by a secret only this user can read
                                  v
                          Rook's native host (Chrome's child, started when the person presses Connect)
                                  | Chrome native messaging: only the extension with Rook's id may start it
                                  v
                          the Rook extension (background.js) --chrome.scripting--> the page (page.js)
```

- `hub.py`: the skill, and the extension served as a zip at `/browser-ext/extension.zip` (plugin.http).
- `worker.py`: the caps, `browser-ext.setup` (unpacks the extension into the plugin's data folder and
  writes the native host and Chrome's manifest for it), and the host program itself.
- `extension/`: the Manifest V3 extension. Its `key` gives it the fixed id
  `dgkmnkaojnliakocpkhdcgimnfcmhnef`, which the host's manifest names as its only caller.

Nothing runs on the Rook side between calls. The one long-lived piece is the native host, which Chrome
starts when the person presses Connect and ends when they press Stop or close Chrome.

## Installing it for a person, today

1. An agent (or the person, from the site) calls `browser-ext.setup` on the worker of that computer
   (`browser: chrome` by default; `chromium`, `edge`, `brave`, or `dir` for a browser's user data folder).
2. The person, in Chrome: `chrome://extensions`, turn on **Developer mode**, **Load unpacked**, and pick the
   folder setup named (`<worker state>/plugins/browser-ext/extension`). They can also download the zip from
   the hub at `/browser-ext/extension.zip` and load the unzipped folder.
3. They pin the Rook button (puzzle-piece menu) and press **Connect**.
4. Nothing more to allow: "Allow every site" is on by default. A person who wants a list instead turns it
   off (popup or options page) and allows sites: "Allow this tab" or "Always allow" in the toolbar popup on
   that tab, or the options page.
5. For `eval` and `wait {js}`: Chrome's **Allow User Scripts** switch for Rook (chrome://extensions, Rook,
   Details; Chrome 135 or later).

An update: `browser-ext.setup` again, then `browser-ext.reload` on the same worker: the extension calls
`chrome.runtime.reload()`, Chrome loads the new files with every tab left open, and it links again by itself
(once-allowed tabs are forgotten, as at a browser restart). An extension older than 0.2.0 has no reload,
so for that one update the person presses the reload arrow on Rook's card in chrome://extensions.
Chrome keeps an unpacked extension that reloads itself only while Developer mode is on, as it is in any
browser where a person loaded Rook unpacked; with it off, Chrome drops the extension on reload.

## What keeps it the person's browser

- **Every site, or only the sites the person allows: their switch.** "Allow every site" (`everywhere` in
  the extension's `storage.local`) is **on by default** (Bake, 19 Dec 2026: agents act on every site, not
  only listed ones), so an install that never set it, new or updated, has it on. With it on, any http or
  https tab is drivable; everything below still holds (Chrome's own pages stay out of reach, the badge and
  the Rook group show, Stop cuts it all). The person turns it off in the popup or on the options page.
- **With it off, nothing is drivable until the person allows it.** Sites are allowed per origin
  (`https://mail.example.com`), always (kept) or for one tab once. "Allow this tab" (the popup's first
  button) lasts while that tab stays on that site: it ends when the tab goes to another site, closes, the
  browser restarts or Stop is pressed, and a tab that comes back to the site is not allowed again. It is
  the default because it is the smallest grant that lets an agent finish a task the person just pointed it
  at; "Always allow" is a separate, deliberate click. Every action is checked against the list in the
  service worker and again inside the page (`location.origin`), so a tab that moved in between is refused.
  Navigating to a site that is not allowed is refused before it happens. A refusal says how to allow it.
- **Only the person can change that switch and list.** The service worker takes changes only from the extension's own
  pages; the scripts it injects into pages cannot read or write its store (`storage.local` is limited to
  trusted contexts, checked by a test on Chrome 149).
- **The person sees it.** The toolbar badge reads ON while agents can reach the browser and ACT while one
  acts; tabs agents act in go into an orange tab group named Rook ("Rook: acting" while a call runs); new
  tabs agents open are opened in the background, so the person's view is never taken. The popup and
  options page list what was done since the browser started: which action, on which site.
- **One click stops everything.** Stop (popup or options page) cuts the link at once: calls in flight are
  dropped, the host ends, once-allowed tabs are forgotten, the Rook group comes apart. It stays off,
  across restarts, until the person presses Connect.
- **Journal.** Every call is journaled at the hub like any call: who, which cap, and the reply, which for
  an action is the tab's address and title (so the site). Typed text is an argument and arguments are not
  journaled. Read, snapshot and eval replies are page content and are journaled as every call's reply is
  (core keeps replies; a plugin cannot opt out without a core change: see the pull request).
- **Passwords.** Typed from the vault by name (`text: "secret:<name>"`): the hub puts the value in on the
  way and keeps it out of the journal. Password fields (`type=password`, or autocomplete
  password/one-time-code/cc-) read as `***` in snapshots; any such field's value is masked in an `eval`
  answer before it leaves the page. Nothing here logs typed text.
- **No band token in the browser.** The extension holds no token, key or secret of the band. Chrome itself
  checks that only Rook's extension id may start the host. The host's per-run secret lives in a file only
  this user can read (`<data>/hosts/<pid>.json`, mode 600), is new at every Connect, is sent only to
  127.0.0.1, and is gone when the host ends.
- **Revoking.** The person: Stop, or remove the extension. An agent or the person through the site:
  `browser-ext.setup {remove: true}` deletes the host's manifest (Chrome can no longer start it) and ends
  any running host. The worker's plugin opt-out removes the caps.

## What it cannot do, and what Chrome shows

- Chrome keeps every extension out of `chrome://` pages, the Chrome Web Store and other extensions' pages;
  a call there says so.
- **Input is page events, not a real mouse and keyboard** (chrome.scripting, no chrome.debugger). Pages
  that check `event.isTrusted` ignore them; nothing they do counts as a user gesture, so a window a page's
  own script opens may be blocked, and Chrome's back button skips pages only agents used. A link to another
  tab is opened by the extension itself (allowed sites only). Keys: Enter submits a form (or adds a line in
  a text area), Tab moves the focus, Backspace and Delete delete, characters type, Control+A selects all,
  arrows and page keys scroll; other keys are events only, and the reply says so. Typing uses Chrome's
  own editing command for typed text (React and rich editors take it).
- Screenshots: only what shows (the tab must be the front tab of its window); no full page.
- No `networkidle` wait (it would need the network's events).
- Script (`eval`) runs through `chrome.userScripts` in the page's own world, so a page's
  Content-Security-Policy does not stop it; statements must end in `return`.
- **What Chrome shows the person:** no banner. On install of an unpacked extension Chrome shows nothing; a
  store install would warn "Read and change all your data on all websites" (`<all_urls>`) and "Communicate
  with cooperating native applications".

**chrome.debugger, weighed and not used.** It would give real input (trusted clicks and keys, gestures for
pop-ups), screenshots of background tabs and full pages, and network events. It costs Chrome's yellow
"Rook started debugging this browser" bar on every window for as long as it is attached (it cannot be
hidden without a command-line switch), it lets the extension do anything a DevTools user can on that tab,
and a person who closes the bar detaches it. For a person's own browser, scripting only was chosen; adding
debugger as an optional permission per call is listed for Bake in the pull request.

**Chrome's own per-site permissions, weighed and not used as the allow list.** Optional host permissions
granted per site (Chrome's own prompt) would let Chrome enforce the list. Tried on Chrome 149: the grant
needs Chrome's prompt, which no test can click, and `activeTab` (the toolbar click) ends at every
navigation, even within the site. The person can still narrow Chrome's own "Site access" for Rook
(chrome://extensions, Details); Chrome then enforces that too.

## A Web Store listing would take

A developer account, a listing (description, screenshots, a privacy policy saying what is handled and that
nothing leaves the computer except to the person's own hub), justification of `<all_urls>`, `scripting`,
`userScripts` and `nativeMessaging` for review, and review time. The store gives the extension its own id
(the `key` in the manifest must be dropped for upload), so the host's `allowed_origins` would list both ids.
The host would still be installed by `browser-ext.setup`, since the store cannot install native programs.
