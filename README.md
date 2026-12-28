# Rook

Run things on all your machines from one place, yourself or through any AI agent that speaks MCP.

You run one **hub**. Each machine you want to reach runs a small **worker** that dials out to it, so nothing has to be opened on that machine. A worker offers **caps** (run a command, read a file, take a screenshot), and you or an agent call them through the hub, which writes every call and its reason in a journal.

This is Rook Core. Everything optional is a plugin.

> Early software, looked after by one person. Whoever can sign in to a hub can run commands on its workers: guard its password and its tokens like a root password.

## Quickstart

On a Linux machine with systemd, curl and git:

```sh
curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/main/deploy/install/install.sh | bash
```

That sets up a hub and a worker for this machine and opens the hub's site ([what it does](#installing-with-the-installer)). Then [add another machine](#a-worker-for-a-hub-that-already-runs). To run it from a clone instead, see [Tests](#tests) for the setup and [Starting a hub](#starting-a-hub).

## Plugins

Core comes with a set of built-in plugins. More are in [rook-plugins](https://github.com/Bake-Ware/rook-plugins), one folder each: cameras, Ring, casting, inventory, a browser extension and others. An agent finds one with `plugin.search` and adds it with `plugin.install`. The hub searches a list of repositories, and you can add your own to it in the site's plugin settings. [docs/plugins.md](docs/plugins.md) says how to write one.

[Rookie](https://github.com/Bake-Ware/rookie), the assistant with its chat, memory and voice, is a set of plugins too.

## Where the older Rook is

This code was written from scratch and shares no history with what came before. The older versions stay on their own branches: 0.4 on [`master`](https://github.com/Bake-Ware/rook/tree/master), with its releases, and the 0.5 rework on [`castling`](https://github.com/Bake-Ware/rook/tree/castling).

## Layout

- `PLAN.md`: the locked plan, and the only source of what gets built in Core.
- `docs/telesthete-surface.md`: what the pinned Telesthete offers Rook, and where it disagrees with the plan.
- `docs/protocol.md`: the Rook protocol, v1 (W1).
- `protocol/`: the protocol library, one per language (U1). `vectors.json` is shared by every language; `python/` is the Python library.
- `hub/`: the hub, in Python.
- `core/python/`: the worker core written in Python (U1), its start command (`rook_start.py`), and how it moves to the version its hub wants (`rook_switch.py`, `docs/switchover.md`). `core/linux/`: what starts a build it moves to.
- `deploy/install/install.sh`: the installer: a hub and a worker as systemd user units, in one command.
- `tests/`: the tests for all of the above.
- `android/`: the Android app, for phones and TV boxes. `docs/android.md` says how to build and use it.

## Tests

Python 3.11 or newer. From a fresh clone:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest
```

`requirements.txt` installs Telesthete from GitHub at the commit Rook pins (`docs/link-design.md`, section 8), so the install needs `git` and network access.

## Installing with the installer

On a Linux machine with systemd, curl and git, one command sets up a hub and a worker for this machine, each as a systemd user unit, and opens the hub's site:

```sh
curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/main/deploy/install/install.sh | bash
```

or `deploy/install/install.sh` from Rook's source, which installs that tree: a checkout's commit, or a copied folder as it is. Only the curl form downloads. It asks what you use for AI now (Claude Code is set up, signed in and tested; the others are coming soon), puts uv's Python 3.12 and Rook in `~/.rook`, starts the hub on port 8740 on every interface, joins this machine's worker with a join token, and opens the site. `--dir`, `--name` and `--http-port` let it run beside other installs; `--open` opens the site again; `--uninstall` stops it and removes its units and its folder, and nothing else. `--help` lists every option. What a curl install fetches is the `REF=` line near the top of the script: the `main` branch for now.

### A worker for a hub that already runs

```sh
curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/main/deploy/install/install-worker.sh | bash -s -- http://HUB:8740 --code JOIN_TOKEN
```

makes this machine a worker of that hub, beside anything already on it: its own folder (`~/.rook-core`, or `/opt/rook-core` as root) with its own uv, Python 3.12 and state, and one unit, `rook-core-worker` (a system unit as root, a user unit otherwise; with no systemd it runs in the background and says so). The join token is `token.create {"purpose": "join"}` on the hub. Run again, it updates and keeps its identity; `--uninstall` removes it. `docs/upgrade-from-0.5.md` is the runbook for doing this to a 0.5 band's machines through their old workers.

## Starting a hub

From the clone, after the first two commands above:

```sh
PYTHONPATH=protocol/python:hub .venv/bin/python -m rook_hub --data ~/rook-hub --vault-key ~/rook-vault.key
```

- `--data` is the hub's data directory. It is made on the first start, readable by you only, and so is everything the hub writes in it. If an older start left anything there readable by other users, the hub makes it owner-only as it starts and says so in a `tightened:` line. What another user owns there it cannot change: it leaves it, says how many and the first path in a `could not tighten` line, and serves as usual.
- `--vault-key` is the vault key file. It must be outside the data directory. On the first start the hub makes a random key there, readable by you only, and reads it on every start after. Back it up apart from the data: if it is lost, every secret in the vault is lost with it. If the file is missing after the vault was keyed, the hub starts with the vault locked and makes no new key.
- `--host` and `--port` say where to listen: 127.0.0.1 and 8700 unless given.
- Everything is served at that one address: the site, the MCP door at `/mcp`, and for workers `POST /knock`, `POST /link` and `GET /band`, the WebSocket every worker's link runs over (Telesthete; `docs/link-design.md`). The hub opens no other port, UDP included. Behind HTTPS, the proxy passes `/band` upgrades through with the rest.

Open the address it prints. While the hub has no user, the site shows a setup page: choose a name and a password for the first user, typing the password twice, and you are signed in. After that the site shows the login page. The hub runs until you stop it with Ctrl-C.

Or start a new hub open until claimed: add `--no-password` (and `--owner NAME`, which defaults to this computer's login). With no user yet, the hub makes that owner with no password, and the site lets whoever opens it in as the owner, with no login, until a password is set (the Auth page sets one). Setting any password ends that for good: from then on a new browser gets the login page, while the browser that set it stays signed in. On a hub that has a user already the flag changes nothing. When the first person claims the hub (the setup page makes them, or their password ends open-until-claimed), every worker the system owner owns becomes theirs in the same step, journaled as a reassignment: the installer joins this machine's worker with a join token the system owner holds, since no person exists yet, and the setup page's first user claims it.

Every hub also has a system owner, `system` (moniker `hub-system-owner`): not a person, it cannot log in, and no one can take its name. It owns the one built-in job, "Heartbeat roll-up", which every 12 hours rolls heartbeats older than 12 hours into one-minute buckets. The job is on the Jobs page, where it can be paused or deleted like any other; a deleted one is made again at the next start.

## Starting a worker

On the machine the worker is for, from a clone, after the first two commands under Tests, with the address the hub prints when it starts:

```sh
PYTHONPATH=protocol/python:core/python .venv/bin/python -m rook_worker http://127.0.0.1:8700/
```

- The hub's address is the only input. The worker keeps its keys, and the identity the hub gives it, in `~/.rook-worker`.
- On the first start it knocks under this machine's hostname and says it is waiting for approval. Approve it on the hub: on the Workers page, or by an agent. It then links, prints `Linked to … as <moniker>.` and serves until you stop it with Ctrl-C.
- Started again, it links at once as the same worker: no second knock, no second approval.
- To join with no one approving, add `--code TOKEN` with a join token from the hub (an agent mints one with `worker.join-token`, or `token.create` with `purpose: join`). It is approved at once, owned by whoever minted the token. A join token works once.
- If the hub cannot be reached, the address is not a hub, or the hub refuses the worker's key, it says so in one line and exits. Once approved, a hub that goes away is waited for: the worker says why it cannot link and links again when the hub is back.

## Agents on a worker

Core has no house agent and no chat pane (PLAN.md P5). An agent at the MCP door works through caps; `agent.start` starts an agent run on a worker in a harness, Claude Code by default (`agents-claude-code`; docs/agents.md), so the machine of that worker needs Claude Code installed and signed in (`claude` on its PATH, or its path set in that worker's config as `agents-claude-code.claude`). The house agent, Rookie, its chat dock, memory and first-run setup, attention, speech and remote-voice are not core: they live in the Rookie repo (https://github.com/Bake-Ware/rookie), as plugins a hub gets with `plugin.install {path: "<Rookie checkout>/plugins/<name>"}`; its README says how, how to upgrade a hub that had them as built-ins, and how to run its tests against a Rook checkout (`ROOK_CHECKOUT=<rook checkout> pytest`).

To think with a model served elsewhere: Claude Code can drive any Anthropic-compatible messages API, such as a model proxy on the LAN. Set the address, and the model, in the engine's section of that worker's config: `call worker=hub cap=config.set args={worker: <moniker>, set: {"agents-claude-code": {endpoint: "http://MODEL-HOST:1234", model: "inkling-2-mini"}}}`. Where the endpoint wants a key, keep it in the vault (`secret.set {scope: hub, name: proxy-key, value: ...}`) and add `endpoint_key: "secret:proxy-key"`. Each turn then goes to that endpoint with that key (or the word `none` when no key is set) and never with the worker's own Claude sign-in, and every model Claude Code would pick on its own (auto mode's classifier, its small fast model, its subagents) is the `model` set here. Setting the section again without `endpoint` (a `set` replaces the whole section), or `unset: ["agents-claude-code"]`, goes back to Claude with the worker's sign-in. On the site, the worker's card on the Workers page has its config: the engine's section offers `endpoint`, `endpoint_key` (typed there, it goes into the vault and the config gets the reference), `model` and `permission_mode` by name. Any agent at the door can make the same call.

On a model like that, measured on `inkling-2-mini` (brief S2), multi-step work through Rook succeeded every time with two more values in the same section: `permission_mode: "bypassPermissions"` (auto mode's safety check runs each tool call past the same model again, with the whole transcript, and timed out under load) and `tools: []` (Claude Code offers none of its own tools, so each request is a third the size and Rook's tools come straight away; the turn then works through Rook's caps alone, its own machine included). On the worker's card these are `permission_mode` and `tools`; in one call: `config.set {worker: <moniker>, set: {"agents-claude-code": {endpoint: "http://MODEL-HOST:1234", model: "inkling-2-mini", permission_mode: "bypassPermissions", tools: []}}}`.

## Backing up, restoring and moving a hub

A backup is one file holding everything the hub needs to come back as itself: users and their sessions, tokens, the vault's secrets, installed plugins and their own data folders (the house agent's memory among them, where Rookie is installed), records and blob bytes, the journal, stream recordings, heartbeat history, and the hub's own key, so its workers are still accepted. It can be taken while the hub is running: the hub keeps serving, and the backup holds the data as it was at one moment.

```sh
PYTHONPATH=protocol/python:hub .venv/bin/python -m rook_hub backup --data ~/rook-hub --vault-key ~/rook-vault.key --to ~/rook-hub.backup
```

The backup is encrypted with a key made from the vault key. Without the vault key file nobody can read anything in it, and neither can you: the vault key is **not** in the backup. Keep the key file, and move it, apart from the backup.

While it runs, a backup keeps a plain working copy of the database in the data directory itself (`.backup.db`), never where the backup is written, and removes it when done; the data directory's disk needs free space for that copy, as big as `hub.db`. The backup file is written readable by you only. Its disk needs room for the backup, about the size of the data directory.

An agent can do the same through the hub's caps (worker `hub`): `backup.run {to}` writes a backup of the running hub to a new file on the hub's disk, `backup.list {folder}` lists the backups in a folder, and `backup.verify {path}` reads one through and proves it opens with this hub's vault key, writing nothing. Restoring stays a command, below: it writes a hub that is not running.

To restore, on this machine or another one, into a new or empty directory:

```sh
PYTHONPATH=protocol/python:hub .venv/bin/python -m rook_hub restore --from ~/rook-hub.backup --data ~/rook-hub --vault-key ~/rook-vault.key
```

Then start the hub on that directory with the start command above. A restore refuses, and writes nothing, when the directory already holds anything (so it never writes into a hub's data, running or not), when the key file is not the one the backup was made with, and when the file is not a whole, unchanged backup.

To move a hub to another machine: take a backup, copy it and the vault key file there, restore, and start the hub there. Its users, tokens, secrets, plugins, records and workers come with it.
