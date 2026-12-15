# What else breaks at the flip: the gap list

Brief G1 (cutover round, 10 December 2026). Read-only. What the live band (0.5, branch `live`) was actually asked to do in the last 30 days, and whether Rook Core on `house-agent` (07c6bf5d) plus the sibling briefs P1 to P5, S3, I1, H1 and A1 serve it under the same name and arguments. Cap names and counts only: no arguments' values, no names of people, devices or chats.

## How it was measured

- **Live**: the live hub's journal, read on bakenetus with a read-only SQLite connection (`mode=ro`, `nice`/`ionice`), 10 November 13:46 to 10 December 13:44 UTC. For every entry only its kind, time, cap, worker, caller (agent and whether a person), outcome, parent call and the *names* of its arguments were copied into a scratch folder on cachyrig; the copy on bakenetus was deleted. 109,842 calls to 158 caps, plus 929 non-call entries (sessions, enrolment, elevation). The live jobs (83, of which 69 are not archived and 68 enabled) and their runs, the hub's plugin library, the workers' plugin manifests and the setting *keys* were read the same way. No `journalctl`, nothing written there.
- **Core**: a scratch hub and worker started from this branch on cachyrig (127.0.0.1, throwaway data folder and `HOME`), an agent token minted on its Auth API, then `tools/list`, `caps` and probe calls through `POST /mcp` exactly as an agent makes them. The phone caps (they are announced only inside the Android app) were read from `hub/rook_hub/defaults/*/worker.py` with Chaquopy's `java` module stubbed; the remote's from `firmware/remoteapp/src/remote_app.cpp`; TV and Roku from the plugins' hub code.
- **Probes on the scratch hub** (each answer quoted from the door): `shell.exec {argv, timeout}` and `{cmd, timeout}` → `cap_failed: shell.exec takes no argument timeout`; `shell.open {..., stdin}` → `takes no argument stdin`; worker `rook` → `unknown_worker`; `hub.workers`, `approval.list`, `agent.note`, `worker.status` → `unknown_cap`; `shell.shell.exec` (the plugin-qualified form) → `unknown_cap`; `job.create` with live's arguments → `args.title is required`.

### Who the callers are

| Label | What it is | Top-level calls in 30 days |
|---|---|---:|
| site/app (person) | the live site and phone app polling for a signed-in person | 47,802 |
| engine plugin | 0.5's agents-claude-code plugin driving Claude Code (internal) | 24,440 |
| house agent | `agent:house`: its own turns, its skills, and the attention job (runs as the house persona) | 9,672 |
| connector (claude-web) | the claude.ai connectors (`Rook`, `Castling`, OAuth on the live door): Claude Code sessions, the steward, Bake's claude.ai chats. Jobs made by it run as it, so the remote-button jobs' calls are here too | 9,039 |
| agents plugin, jobs plugin, hub | 0.5's own plumbing | 10,911 |

## The ten that matter most

Ordered by use and by what scheduled or always-on work depends on them. "Owner" is a suggestion for the steward's next brief.

### 1. The claude.ai connectors cannot reach the new door (no OAuth)

- Live: the MCP door at `/mcp` signs claude.ai connectors in with OAuth (`doors.mcp.oauth`, agent `claude-web`; `rook/core2/hub/doors/mcp_oauth.py` on `live`). That identity made 13,828 calls in 30 days (9,039 top-level), among them 5,523 `shell.exec`, 2,405 `stream.write`, 1,452 `stream.read`, most of the device work and every job it created (1,345 remote-button runs). Every agent in this round and the steward reach the band through it.
- Core: the door takes a Bearer agent token only. A claude.ai custom connector cannot send a static header, so after the flip the `Rook` and `Castling` connectors stop working.
- Depends on it: the steward, every Claude Code session, Bake's claude.ai and phone chats that use Rook.
- Not in any brief. I1 lists tokens to reissue but a connector has no token to put in.
- Size: OAuth is a sign-in, not a new gate (JWT and login are the allowed gates), but `door.py` is core. Needs Bake: an OAuth front for the door (core change) or a plugin route, and whether the connector keeps one identity per person.

### 2. Attention: the house agent's every-15-minute job has nothing to work with

- Live: plugin `attention` (records `attention`, skill `attention`, ready-made job). The job ran 2,878 times (96 a day; 50 failed). Each run is an `agent.chat.send` to the house agent, whose attention skill calls `sms.list` (758 calls), `notification.list`, `attention.create/update/archive/list` (10), and `approval.list` (2,817 calls by the house agent, from its reach-the-user and attention habits).
- Core: `agent.chat.send` and the phone's `sms.list` and `notification.list` are served. `agent.skill attention` is not (Core's agents plugin ships one skill, `first-run`), the `attention.*` caps and record type do not exist, and `approval.list` is gone by rule.
- Live records: 12 attention records, 5 changed in the last 30 days.
- Not in any brief. Owner: a new brief "attention on Core": record type, caps with live's names and arguments, the skill rewritten without approvals, the job, an importer for the 12 records.

### 3. `shell.exec` refuses `timeout`; `shell.open` refuses `stdin`

- 4,701 of 5,538 live `shell.exec` calls pass `timeout` (`argv,timeout` 2,493; `cmd,timeout` 2,038); 4,587 of them are top-level calls by agents. Core's `shell.exec` answers `cap_failed: shell.exec takes no argument timeout`. An agent that passes it gets that error and must call again without it; a script or skill that passes it fails every time.
- `shell.open` with `stdin`: 2,903 calls, nearly all from 0.5's own engine plugin (internal), 3 from agents.
- Core built no timeout on purpose (no-gates rule), and refuses unknown arguments on purpose (C3: never silently ignored). Needs Bake: accept `timeout` and say in the reply that it is not applied, or leave it and let agents learn from the error. If accepted, it is a small change in the `shell` built-in plugin (version up, guard line).

### 4. TVs and the remote-button jobs: nothing imports the appliances

- Live: 68 enabled jobs; 39 of them press TV keys (`tv.hid.key` 30 jobs, `tv.app.launch` 6, `tv.power.toggle` 3) and 23 run `shell.exec` on desktops, all on `remote.button` events. In 30 days: 1,345 remote-button runs (916 `tv.hid.key`, 410 `shell.exec`, 17 power, 2 app). The TVs are appliances held in the live hub's `appliances.json` with their pairing keys, and their MAC addresses for wake-on-LAN in the tv plugin's data.
- Core: the `tv` and `tv-roku` caps match live's names and arguments (T1, PR 483), and Core firmware emits `remote.button` with the same `button`, `action`, `target` fields the job filters use. But a job's call names a device by name, and nothing brings the appliances (with pairing keys and MACs) to the new hub. Re-pairing an LG TV needs a person at the TV to accept.
- I1 imports the jobs but not the appliances; H1 proves TVs on the new hub but adds nothing. Owner: I1 (add appliances, pairing keys by vault name, MACs) or a small new brief.
- Closed by brief G4: the import brings the TVs as devices with their keys (by vault name) and MACs, and the jobs step resolves the remote-button jobs to them (docs/cutover-import.md).

### 5. The onn-remote, gamepad and ATOM firmware: the caps people use are not in Core's firmware

- Live ESP32 workers: the plain remote, onn-remote (the one in daily use), gamepad, ATOM Echo. 495 calls in 30 days, 210 of them to caps Core's firmware lacks: `remote.ir` 86, `remote.press` 47, `remote.chat` 40, `remote.bt` 20, `remote.screen` 13, `remote.devices` 4. `remote.map` with onn-remote's arguments (`screen_off`, `sleep`, `tz`, `heap_check`) would be refused. ATOM: `chat`, `say`, `led`, `tone`, `set`, `coredump`.
- Core firmware serves `remote.state, display, ask, wait, map, wifi, update` and the `firmware.*` feed. E1 named gamepad, onn-remote and ATOM as "next"; no brief exists.
- These remotes go dark at the flip, or stay behind on the live hub.
- **Update, 15 December: the onn-remote is on Core.** `firmware/bridge` (kind `remote-onn-xiao-esp32c3`) serves `remote.ir`, `press`, `chat`, `bt`, `screen`, `scan`, `devices`, `device` and `remote.map` with its own arguments, and takes the firmware feed; it was flashed over 0.5 with its profiles, bond and key kept (docs/firmware.md, "The bridge"). It links over plain HTTP, since TLS does not fit in its memory. Voice from it reaches the hub, but the `remote-voice` job's `voice_via` named a worker this hub does not have. Still open: the gamepad and the ATOM Echo.

### 6. The voice path from the remotes

- Live: job `remote-voice` (on the `remote.voice` event, 33 runs) calls `remote-voice.hear` on the hub, which opens a speech session (`speech.open` 8, `speech.hear` 29, `speech.read` 71, `speech.close` 4), transcribes through kaiju's voice server (setting `remote-voice.voice_url`), asks the house agent and shows the reply on the remote (`remote.chat`). `voice.speaker` (6) for speaker id.
- Core: `voice.stt`, `voice.tts`, `speech.status`, `speech.voices` (speech built-in, site voice). No `remote-voice.hear`, no speech sessions, no `voice.speaker`; the job's worker `rook` does not exist.
- Failing on live too some of the time (`voice.stt` 6 of 6, `speech.hear` 6 of 29: "nothing provides voice.stt"), but it is the only voice path from a remote. Not in any brief.

### 7. Plugin-qualified cap names

- Live names a plugin's cap with the plugin in front when the cap's name does not start with it: `hid-android.hid.click`, `screen-android.screen.capture`, `hid-desktop.hid.key`. 228 calls to 20 such names in 30 days (77 `hid-android.hid.click`, 45 `screen-android.screen.capture`, 36 `clipboard-android.clipboard.set`, 21 `screen-desktop.screen.capture`, ...). Core serves `hid.click`, `screen.capture`; the qualified name answers `unknown_cap`.
- Agents adapt by listing caps, but skills, memory, notes and anything stored keep the old names. `tv-roku.*` is fine (Core keeps that prefix).
- A1 (phone) and P5 (desktop: "same caps and arguments") need to know which names to serve. Needs Bake: a Core rule that `<plugin>.<cap>` resolves to `<cap>` (hub, core) or the unqualified names everywhere.

### 8. The hub is `rook` on live and `hub` on Core

- Every hub call on live is addressed to worker `rook`: live's door instructions say so, and so do the skills, the persona, the `remote-voice` and `remote-update` jobs and the agents' habits. Top-level agent calls to the hub in 30 days: 9,723 (house agent 8,793, connector 930). On Core, worker `rook` is `unknown_worker`.
- Agents read the new door's instructions and adapt; stored text does not. Needs Bake: an alias in the door (core) or rewrite on import (I1) plus new skills.

### 9. The house agent's notepad and the other agents

- Live: `agent.note` 51 calls by the house agent (its notepad skill); `agent.engines`, `agent.models`, `agent.update`, `agent.get`, `agents-claude-code.models`: 10 calls, mostly by people and the connector. Eight agent records; only the house agent changed in 30 days.
- Core: the agents plugin knows one agent, the house agent (`agent.chat.send` takes `house`), and has memory (`agent.memory.*`) but no notepad cap. I1 imports agents, notes and sessions with nowhere to use them.
- Owner: I1 must say where the seven idle agents and the 2 notes go; a cap for the notepad or a decision that memory replaces it.

### 10. The nightly backup and the off-machine store

- Live: job `nightly` calls `backup.run {}`; it failed 27 of 30 nights with "Permission denied" (a live fault worth telling Bake now). The connector's hand-run backups go off the machine through `backup-store` on kaiju (`backup.part` 159 on the hub, `backup-store.get/pull/list/delete` 174 on kaiju). Setting `backup.target` names the store.
- Core: `backup.run` needs `to` (a new file each time), so the job as imported is refused; no off-machine store; `backup.target` has no home. The house agent's housekeeping skill calls `backup.list/run/verify`.
- Not in any brief.

## The rest of the gaps

Each one line: what live does, what Core does, how often in 30 days.

- **Jobs' cap shape** (job.create 70, job.update 40, job.run.list 14, job.list 10, job.archive 4, job.run 2, job.get 1, job.run.get 1, job.templates 1): live `name, doc, trigger, call, worker, args, revision`; Core `title, description, match, call {worker, cap, args}`, `job.delete` for archive, runs in the journal tool. Agents follow the schema; the house agent's plugins skill and stored notes use the old one. Triggers: live `cron` and `every`; Core `every Nm` and `at HH:MM` (all live crons are daily or every N minutes, so they translate; I1's part).
- **Worker version** (worker.update 63, update.want 12, update.rollout 6, update.history 4, update.status 3): Core's hub setting `worker`; no rollout list or history (parity row 42).
- **worker.status** 178 (connector 159, house 19): Core's `workers` tool carries health and heartbeat; no cap.
- **hub.status** 21, **hub.load** 18 (→ `plugin.install`), **hub.join** 7 / **hub.join_code** 4 (→ `worker.approve`, `worker.join-token`).
- **secret.set** 2: live `name, value, description`; Core needs `scope` and has no description. I1 brings descriptions over; Core's vault has no field for them.
- **agent.list** 26 (site, with `limit`, `where`): Core takes no arguments. **agent.look** 7: live `side` has no home.
- **Stream and journal tools**: same tool names, different arguments (`after`/`input`/`body` → `from`/`text`, `action` required, `wait` at most 40 where the live site uses 55; journal `since` Unix → ISO, `query` → `text`). MCP clients re-read the schema; skills that spell the old shape do not. Live `call` answers `{id, ok, result}`, Core answers the result itself.
- **Bishop window module** (window.* 33 calls on one desktop): no counterpart.
- **remote-deck** (8 calls on the Steam Deck): a local plugin that is not in the repo.
- **Hub pages** (page.list 96, page.view 52, page.site 51 by the site; page.create 1, page.archive 2, page.get 2): Core has no agent-made pages. Both live pages are archived, so only the house agent's hub-pages skill loses something.
- **llm.complete** 23 and **info.ping** 4: failed every time on live too.
- Live-only plumbing with no outside caller, not gaps: `hub.workers` 11,938 and `hub.joins` 11,882 (site polling), `hub.manifests` 10,553, `core.manifests` 357, `agent.backend` 3,030 and `agents-claude-code.turn` 3,071 (engine), 0.5 engine's `stream.read` 10,151, `file.write` 5,576, `shell.env` 5,807 and `shell.open` 2,900 (Core's engine does this inside its own worker part), TV-driver plumbing `net.open` 632, `net.udp` 18, `stream.write` 1,975, `stream.close` 480.
- Dropped by rule (gates): `approval.list` 2,832, `trust.map` 13, `core.trust.get` 1. The skills that call them need rewriting (see 2).

## Live plugins with no counterpart and no brief

From the live hub's library and the workers' manifests. "Used" is calls in the 30 days.

| Plugin | Where on live | Used | Note |
|---|---|---:|---|
| attention | hub | 2,878 job runs, 10 calls | gap 2 |
| remote-voice | hub | 36 | gap 6 |
| backup-store | kaiju | 174 (+159 `backup.part` on the hub) | gap 10 |
| remote firmware: onn-remote, gamepad, ATOM | ESP32 | 210 to missing caps | gap 5 |
| window (Bishop) | one desktop | 33 | |
| remote-deck | Steam Deck | 8 | not in the repo |
| github | hub | 0 | `checks, commit, diff, file, merge, pr, review, reviews`; setting `github.token`. GitHub merges go through the steward's `gh` today |
| changes | hub | 0 | 30 change records, none changed in 30 days |
| serial | net worker on cachyrig, Windows workers | 0 | `serial.open` |
| voice-android | phones | 0 | deferred by the Android rules |
| remote-update | hub | 24 job runs | replaced by Core's firmware feed; drop the job |
| trust, approvals | hub | 2,846 | gates, dropped by rule |
| pages (core2) | hub | 204 | see the rest of the gaps |
| net (0.5 `net.open`, `net.udp`) | net worker | 650 | TV-driver plumbing; Core has `net.http/tcp/udp` and `tv.drive` |

In `origin/live` but not deployed on the live band (no worker or hub carries them): adb, agents-codex, agents-opencode, browser, camera, cec, claudecode, decide, dongle, dongle-s3 (`info.ping` was tried 4 times, all failed), kvm, llm-anthropic, llm-cli, llm-openai, speech-elevenlabs, speech-engine, torrent.

Covered by a sibling brief: tasks, projects, concepts (P1; 24 calls), knowledge (P2; 13), huddle and whiteboard (P3; no calls in 30 days, 26 huddles and 130 boards stored), notify, telegram, discord (P4; 4 calls, plus notify through the reach-the-user skill), screen-desktop, hid-desktop, notification-desktop (P5; 38 calls, mind gap 7), chat streaming (S3), secrets, jobs, agents, people, tokens (I1).

## Live jobs whose call would fail on the new hub

As defined today, moved as they are (I1 translates the trigger and call shape; this is about whether the call can then succeed).

| Job (count) | Call | Runs in 30 days | On Core |
|---|---|---:|---|
| attention (1) | `agent.chat.send` to the house agent | 2,878 | the call is served; the turn fails in substance: no attention skill, no `attention.*` caps, no `approval.list` (gap 2) |
| TV buttons (39) | `tv.hid.key`, `tv.app.launch`, `tv.power.toggle` on a TV by name | 935 | fails until the TVs are on the new hub with their pairing keys (gap 4) |
| desktop buttons (23) | `shell.exec {argv}` on cachyrig and the Steam Deck | 410 | served, once those machines run Core workers |
| worker-online kills (2) | `shell.exec {cmd}` | 43 | served; the trigger becomes `worker.online` with the worker's moniker |
| nightly (1) | `backup.run {}` | 30 (27 failed on live) | refused: `to` is required (gap 10) |
| remote-voice (1) | `remote-voice.hear` on `rook` | 33 | no such cap, no worker `rook` (gaps 6, 8) |
| remote-update (1) | `remote-update.check` on `rook` | 24 | no such cap; Core remotes use the firmware feed, drop it |
| soundwave traffic audit (1, off) | 0.4 step definition | 0 | 0.4 format; off on live |

14 archived jobs are not counted.

## Settings with no home on Core

| Live setting (key only) | Core |
|---|---|
| `github.token` | no github plugin |
| `agent.house_name` | `agents.house_name` |
| `agents-claude-code.worker` | `agents.worker` |
| `agents-claude-code.claude`, `door_url`, `allowed_tools`, `permission_mode` | the worker's config (`config.set`), same names |
| `remote-voice.voice_url`, `voice_via`, `hub_url` | none (gap 6) |
| `remote-update.firmware_url` | none needed: Core's `firmware.*` feed |
| hub.yaml `settings.backup.target` | none (gap 10) |
| hub.yaml `settings.telegram.token`, `settings.discord.token` | P4 (vault by name) |
| hub.yaml `doors.mcp.oauth` (three allowed origins) | none (gap 1) |
| hub.yaml `doors.http.web.secure_cookie` | none: Core's site has no Secure-cookie switch |
| hub.yaml `agents.claude-web.grants` | none needed: no grants on Core |
| hub.yaml `log.level`, `log.format` | none |
| person setting: the dock's `side` | none (Core: `sound`, `rookie`, `theme`) |
| tv plugin data: TV MAC addresses; `appliances.json` with pairing keys | none imports them (gap 4) |
| pages: `pages.json`, `page-opens.json` | none (both pages archived) |

Also for the flip itself: the settings above that hold an address (`door_url`, `hub_url`, `firmware_url`) name `rook.bakeforge.com`, which also points at the live hub today, not only `castling.bakeforge.com`.

## Every cap called in the 30 days

Core column: **S** served with the same name and arguments; **A** same name, some live argument forms refused; **N** served under another name or shape; **B** a sibling brief builds it; **M** missing, no brief; **I** live-internal plumbing with no outside caller; **D** a gate, dropped by rule. "Where" is the kind of worker the call went to (hub, Linux, phone, ESP32, the net worker that drives the TVs, Windows, the Bishop module, unknown = a worker the hub did not know). Calls by S: 40,571; I: 41,481; N: 15,203; A: 8,591; D: 2,846; M: 1,071; B: 79.

| Calls | Failed on live | Cap | Who called it | Where | Jobs behind it (runs) | Core | Note |
|---:|---:|---|---|---|---|---|---|
| 23,748 | 2 | `agent.chat.read` | site/app (person) 23,744, connector (claude-web) 4 | hub |  | S |  |
| 11,938 | 0 | `hub.workers` | site/app (person) 11,931, connector (claude-web) 4, agents plugin 2, house agent 1 | hub |  | I | live site polling; Core: `workers` tool, /api/workers |
| 11,882 | 0 | `hub.joins` | site/app (person) 11,876, connector (claude-web) 5, house agent 1 | hub |  | I | live site polling; Core: `workers` tool lists knocking |
| 11,605 | 12 | `stream.read` | engine plugin 10,151, connector (claude-web) 1,452, house agent 2 | linux 10,236, net worker 827, hub 539, windows 3 |  | N | door tool `stream` action read (after→from, wait at most 40) |
| 10,553 | 0 | `hub.manifests` | agents plugin 8,355, jobs plugin 2,194, connector (claude-web) 4 | hub |  | I | agents and jobs plugins reading manifests |
| 5,851 | 5 | `file.write` | engine plugin 5,576, connector (claude-web) 275 | linux 5,811, net worker 24, windows 16 |  | S |  |
| 5,828 | 7 | `shell.env` | engine plugin 5,807, connector (claude-web) 21 | linux |  | S |  |
| 5,538 | 158 | `shell.exec` | connector (claude-web) 5,523, house agent 15 | linux 5,324, windows 179, net worker 35 | remote-button jobs 410, kill-04 jobs 43 | A | `timeout` refused: 4,701 of 5,538 calls carry it |
| 3,071 | 47 | `agents-claude-code.turn` | house agent 3,020, connector (claude-web) 51 | hub 2,907, linux 163, unknown 1 |  | I | hub→engine; Core's agents plugin calls it itself (`timeout` refused on a direct call) |
| 3,030 | 53 | `agent.backend` | house agent 3,030 | hub |  | I | Core: setting agents.backend names the engine cap |
| 2,967 | 5 | `shell.open` | engine plugin 2,900, connector (claude-web) 67 | linux 2,964, windows 3 |  | A | `stdin` refused (2,903 calls, nearly all the 0.5 engine's own) |
| 2,916 | 36 | `agent.chat.send` | house agent 2,878, connector (claude-web) 31, site/app (person) 7 | hub | attention 2,878 | S | `agent` takes house only (I1 seam) |
| 2,832 | 0 | `approval.list` | house agent 2,817, site/app (person) 14, connector (claude-web) 1 | hub |  | D | approvals are a gate; the house agent's skills poll it |
| 2,408 | 356 | `stream.write` | connector (claude-web) 2,405, engine plugin 3 | net worker 1,975, linux 433 |  | N | `stream` action write (body→text); 1,975 are TV-driver socket plumbing |
| 891 | 101 | `tv.hid.key` | connector (claude-web) 891 | net worker | remote-button jobs 916 | S | device cap; the TVs must exist on the new hub (no import brief) |
| 758 | 25 | `sms.list` | house agent 758 | phone |  | S | Android app |
| 632 | 72 | `net.open` | connector (claude-web) 632 | net worker |  | I | TV driver sockets; Core drives TVs with tv.drive |
| 483 | 3 | `stream.close` | connector (claude-web) 480, engine plugin 3 | net worker 480, linux 3 |  | N | `stream` action close |
| 357 | 58 | `core.manifests` | hub 356, connector (claude-web) 1 | linux 281, esp32 73, phone 1, net worker 1, windows 1 |  | I | hub reading worker manifests |
| 178 | 6 | `worker.status` | connector (claude-web) 159, house agent 19 | linux 172, unknown 3, phone 1, net worker 1, windows 1 |  | N | `workers` tool (health, heartbeat); no cap |
| 159 | 0 | `backup.part` | connector (claude-web) 159 | hub |  | M | off-machine backup store |
| 159 | 0 | `backup-store.get` | connector (claude-web) 159 | linux |  | M | off-machine backup store (kaiju) |
| 96 | 0 | `page.list` | site/app (person) 94, house agent 1, connector (claude-web) 1 | hub |  | M | agent-made hub pages (both live pages are archived) |
| 91 | 32 | `remote.state` | connector (claude-web) 91 | esp32 79, unknown 12 |  | S | Core firmware (plain remote) |
| 88 | 23 | `remote.update` | connector (claude-web) 88 | esp32 84, unknown 4 |  | S | Core firmware; 0.5 remotes move by the 0.5 feed |
| 86 | 16 | `remote.ir` | connector (claude-web) 86 | esp32 |  | M | onn-remote firmware (E1 'next') |
| 82 | 6 | `file.read` | connector (claude-web) 51, house agent 31 | linux 56, net worker 19, unknown 6, windows 1 |  | S |  |
| 77 | 0 | `hid-android.hid.click` | connector (claude-web) 77 | phone |  | N | the plugin-qualified name; Core serves hid.click (A1) |
| 71 | 0 | `speech.read` | connector (claude-web) 71 | hub |  | M | voice sessions (remote push-to-talk) |
| 70 | 1 | `job.create` | connector (claude-web) 70 | hub |  | N | Core job.create takes title, description, match, call{worker,cap,args} |
| 63 | 1 | `journal.search` | site/app (person) 57, connector (claude-web) 6 | hub |  | N | door tool `journal` (query→text, since/until ISO) |
| 63 | 0 | `worker.update` | connector (claude-web) 63 | linux |  | N | hub setting `worker`; workers move themselves |
| 52 | 0 | `page.view` | site/app (person) 52 | hub |  | M | pages |
| 51 | 0 | `page.site` | site/app (person) 51 | hub |  | M | pages |
| 51 | 0 | `agent.note` | house agent 51 | hub |  | M | house agent's notepad skill; no cap on Core (I1 imports the records) |
| 50 | 0 | `agent.site` | site/app (person) 50 | hub |  | S |  |
| 50 | 0 | `setting.list` | site/app (person) 45, connector (claude-web) 2, agents plugin 2, house agent 1 | hub |  | S |  |
| 47 | 1 | `remote.press` | connector (claude-web) 47 | esp32 |  | M | onn-remote firmware |
| 45 | 1 | `screen-android.screen.capture` | connector (claude-web) 45 | phone |  | N | the plugin-qualified name; Core serves screen.capture (A1) |
| 41 | 1 | `remote.chat` | connector (claude-web) 41 | esp32 40, unknown 1 |  | M | onn-remote / ATOM firmware |
| 40 | 0 | `job.update` | connector (claude-web) 40 | hub |  | N | Core: job=…, no revision, no enabled (job.pause/unpause) |
| 36 | 6 | `remote-voice.hear` | connector (claude-web) 36 | hub | remote-voice 33 | M | voice path from the remotes (job on remote.voice) |
| 36 | 0 | `clipboard-android.clipboard.set` | connector (claude-web) 36 | phone |  | N | the plugin-qualified name; Core serves clipboard.set |
| 35 | 4 | `remote.display` | connector (claude-web) 35 | esp32 32, unknown 3 |  | S | Core firmware |
| 32 | 0 | `shell.which` | connector (claude-web) 32 | linux |  | S |  |
| 30 | 27 | `backup.run` | connector (claude-web) 30 | hub | nightly 30 | A | Core requires `to`; the nightly job passes {} |
| 29 | 6 | `speech.hear` | connector (claude-web) 29 | hub |  | M | voice sessions |
| 28 | 24 | `tv-roku.hid.key` | connector (claude-web) 28 | unknown 21, net worker 7 |  | S |  |
| 27 | 3 | `remote-update.check` | connector (claude-web) 27 | hub | remote-update 24 | N | replaced by Core's firmware feed (firmware.*) |
| 26 | 0 | `agent.list` | site/app (person) 15, connector (claude-web) 11 | hub |  | A | Core takes no limit/where |
| 23 | 23 | `llm.complete` | connector (claude-web) 23 | hub |  | M | no provider on live either: 23 of 23 failed |
| 21 | 0 | `hub.status` | site/app (person) 16, connector (claude-web) 4, house agent 1 | hub |  | M | hub summary (parity row 47, not in plan) |
| 21 | 4 | `screen-desktop.screen.capture` | connector (claude-web) 21 | linux |  | B | P5; qualified name, see gap 7 |
| 20 | 4 | `remote.bt` | connector (claude-web) 20 | esp32 |  | M | onn-remote firmware |
| 19 | 0 | `project.list` | site/app (person) 18, connector (claude-web) 1 | hub |  | B | P1 |
| 18 | 1 | `hub.load` | connector (claude-web) 18 | hub |  | N | plugin.install |
| 18 | 0 | `net.udp` | connector (claude-web) 18 | net worker |  | I | TV wake-on-LAN; Core net.udp needs host and port |
| 17 | 10 | `tv.power.toggle` | connector (claude-web) 17 | net worker | remote-button jobs 17 | S | device cap; see tv.hid.key |
| 14 | 0 | `job.run.list` | connector (claude-web) 11, site/app (person) 3 | hub |  | N | journal tool with job/run filters |
| 14 | 9 | `appliance.add` | connector (claude-web) 14 | hub |  | S |  |
| 13 | 0 | `trust.map` | site/app (person) 12, connector (claude-web) 1 | hub |  | D | trust map is a gate |
| 13 | 2 | `setting.set` | connector (claude-web) 13 | hub |  | S |  |
| 13 | 0 | `remote.screen` | connector (claude-web) 13 | esp32 |  | M | onn-remote firmware |
| 12 | 0 | `window.element.search` | connector (claude-web) 12 | bishop |  | M | Bishop window module |
| 12 | 0 | `update.want` | connector (claude-web) 12 | hub | switch-test-unwant 2 | N | setting `worker` |
| 11 | 7 | `tv.pair` | connector (claude-web) 11 | net worker |  | S | needs a person at the TV |
| 10 | 1 | `job.list` | connector (claude-web) 8, site/app (person) 2 | hub |  | A | Core takes no limit/order/where |
| 10 | 3 | `tv.status` | connector (claude-web) 10 | net worker |  | S |  |
| 10 | 0 | `knowledge.search` | connector (claude-web) 10 | hub |  | B | P2 |
| 9 | 0 | `window.input.send` | connector (claude-web) 9 | bishop |  | M | Bishop |
| 9 | 0 | `backup-store.pull` | connector (claude-web) 9 | linux |  | M | off-machine backup store |
| 9 | 3 | `remote.map` | connector (claude-web) 9 | esp32 8, unknown 1 |  | A | Core takes names, targets; onn-remote's screen_off, sleep, tz, heap_check refused |
| 8 | 2 | `screen-android.screen.keep_on` | connector (claude-web) 8 | phone |  | N | the plugin-qualified name; Core serves screen.keep_on |
| 8 | 0 | `secret.list` | connector (claude-web) 7, site/app (person) 1 | hub |  | S |  |
| 8 | 0 | `speech.open` | connector (claude-web) 8 | hub |  | M | voice sessions |
| 7 | 0 | `agent.look` | site/app (person) 7 | hub |  | A | live `side` has no home; Core: name, rookie, sound, theme |
| 7 | 0 | `token.list` | site/app (person) 6, connector (claude-web) 1 | hub |  | S |  |
| 7 | 0 | `hub.join` | site/app (person) 4, connector (claude-web) 3 | hub |  | N | worker.approve |
| 6 | 0 | `appliance.list` | connector (claude-web) 6 | hub |  | S |  |
| 6 | 6 | `voice.stt` | connector (claude-web) 6 | hub |  | S | failing on live: no provider |
| 6 | 6 | `voice.speaker` | connector (claude-web) 6 | hub |  | M | speaker id; failing on live |
| 6 | 0 | `update.rollout` | connector (claude-web) 6 | hub |  | N | setting `worker` (no rollout) |
| 5 | 1 | `attention.create` | house agent 5 | hub |  | M | attention plugin |
| 5 | 0 | `ui-android.ui.screen` | connector (claude-web) 5 | phone |  | N | the plugin-qualified name; Core serves ui.screen |
| 5 | 2 | `remote.wifi` | connector (claude-web) 5 | esp32 |  | S | Core firmware |
| 5 | 2 | `hid-desktop.hid.key` | connector (claude-web) 5 | linux |  | B | P5; qualified name |
| 4 | 0 | `window.list` | connector (claude-web) 4 | bishop |  | M | Bishop |
| 4 | 1 | `ui-android.ui.wait` | connector (claude-web) 4 | phone |  | N | the plugin-qualified name; Core serves ui.wait |
| 4 | 1 | `file.search` | house agent 3, connector (claude-web) 1 | linux |  | S |  |
| 4 | 0 | `hub.join_code` | connector (claude-web) 4 | hub |  | N | worker.join-token |
| 4 | 0 | `hid-desktop.hid.status` | connector (claude-web) 4 | linux |  | B | P5; qualified name |
| 4 | 0 | `remote.wait` | connector (claude-web) 4 | esp32 |  | S | Core firmware |
| 4 | 1 | `remote.devices` | connector (claude-web) 4 | esp32 |  | M | onn-remote / gamepad firmware |
| 4 | 0 | `speech.close` | connector (claude-web) 4 | hub |  | M | voice sessions |
| 4 | 0 | `task.list` | site/app (person) 4 | hub |  | B | P1 |
| 4 | 4 | `info.ping` | connector (claude-web) 4 | unknown |  | M | dongle-s3; 4 of 4 failed on live |
| 4 | 0 | `update.history` | connector (claude-web) 4 | hub |  | M | no rollout history |
| 4 | 1 | `job.archive` | connector (claude-web) 4 | hub |  | N | job.delete |
| 3 | 0 | `window.tree.get` | connector (claude-web) 3 | bishop |  | M | Bishop |
| 3 | 0 | `window.element.steps` | connector (claude-web) 3 | bishop |  | M | Bishop |
| 3 | 0 | `attention.update` | house agent 3 | hub |  | M | attention plugin |
| 3 | 0 | `notification-desktop.notification.post` | house agent 3 | linux |  | B | P5; qualified name; house agent uses it |
| 3 | 1 | `app-android.app.open_url` | connector (claude-web) 3 | phone |  | N | the plugin-qualified name; Core serves app.open_url |
| 3 | 0 | `backup-store.list` | connector (claude-web) 3 | linux |  | M | off-machine backup store |
| 3 | 0 | `backup-store.delete` | connector (claude-web) 3 | linux |  | M | off-machine backup store |
| 3 | 3 | `battery-android.battery.status` | connector (claude-web) 3 | phone |  | N | the plugin-qualified name; Core serves battery.status |
| 3 | 0 | `agents-claude-code.models` | agents plugin 2, connector (claude-web) 1 | hub |  | M | engine models list |
| 3 | 0 | `knowledge.list` | site/app (person) 3 | hub |  | B | P2 |
| 3 | 0 | `stream.search` | connector (claude-web) 3 | hub |  | N | `stream` action search |
| 3 | 0 | `remote-deck.remote.state` | connector (claude-web) 3 | linux |  | M | steamdeck's local remote-deck plugin, not in the repo |
| 3 | 0 | `remote-deck.remote.ir` | connector (claude-web) 3 | linux |  | M | remote-deck |
| 3 | 0 | `hid-desktop.hid.click` | connector (claude-web) 3 | linux |  | B | P5; qualified name |
| 3 | 0 | `update.status` | connector (claude-web) 3 | hub |  | N | GET /worker/version |
| 2 | 0 | `window.element.act` | connector (claude-web) 2 | bishop |  | M | Bishop |
| 2 | 0 | `telegram.status` | site/app (person) 2 | hub |  | B | P4 |
| 2 | 0 | `discord.status` | site/app (person) 2 | hub |  | B | P4 |
| 2 | 0 | `screen-android.screen.status` | connector (claude-web) 2 | phone |  | N | the plugin-qualified name; Core serves screen.status |
| 2 | 1 | `hid-android.hid.drag` | connector (claude-web) 2 | phone |  | N | the plugin-qualified name; Core serves hid.drag |
| 2 | 0 | `page.archive` | site/app (person) 1, connector (claude-web) 1 | hub |  | M | pages |
| 2 | 0 | `agent.update` | connector (claude-web) 2 | hub |  | M | multi-agent admin |
| 2 | 0 | `tv.notification.post` | connector (claude-web) 2 | net worker |  | S |  |
| 2 | 0 | `job.run` | connector (claude-web) 2 | hub |  | A | Core takes job only (no wait, no vars) |
| 2 | 0 | `tv-roku.status` | connector (claude-web) 2 | net worker |  | S |  |
| 2 | 0 | `appliance.remove` | connector (claude-web) 2 | hub |  | S |  |
| 2 | 0 | `stream.list` | connector (claude-web) 2 | linux 1, hub 1 |  | N | `stream` action list |
| 2 | 2 | `tv.app.launch` | connector (claude-web) 2 | net worker | remote-button jobs 2 | S | device cap; see tv.hid.key |
| 2 | 0 | `app-android.app.launch` | connector (claude-web) 2 | phone |  | N | the plugin-qualified name; Core serves app.launch |
| 2 | 0 | `agent.engines` | site/app (person) 1, connector (claude-web) 1 | hub |  | M | multi-agent admin |
| 2 | 0 | `agent.models` | site/app (person) 1, connector (claude-web) 1 | hub |  | M | multi-agent admin |
| 2 | 1 | `location.navigate` | connector (claude-web) 2 | phone |  | S |  |
| 2 | 0 | `page.get` | site/app (person) 1, connector (claude-web) 1 | hub |  | M | pages |
| 2 | 1 | `worker.ping` | connector (claude-web) 2 | linux |  | S |  |
| 2 | 0 | `secret.set` | connector (claude-web) 2 | hub |  | A | Core needs scope; `description` refused (I1 seam) |
| 2 | 0 | `remote-deck.remote.press` | connector (claude-web) 2 | linux |  | M | remote-deck |
| 2 | 0 | `hid-desktop.hid.type` | connector (claude-web) 2 | linux |  | B | P5; qualified name |
| 1 | 0 | `attention.archive` | house agent 1 | hub |  | M | attention plugin |
| 1 | 0 | `phone.unlock` | connector (claude-web) 1 | phone |  | S |  |
| 1 | 0 | `hid-android.hid.key` | connector (claude-web) 1 | phone |  | N | the plugin-qualified name; Core serves hid.key |
| 1 | 0 | `ui-android.ui.click` | connector (claude-web) 1 | phone |  | N | the plugin-qualified name; Core serves ui.click |
| 1 | 0 | `job.templates` | site/app (person) 1 | hub |  | M | ready-made jobs (parity row 31, not in plan) |
| 1 | 0 | `tv.inputs` | connector (claude-web) 1 | net worker |  | S |  |
| 1 | 0 | `job.run.get` | connector (claude-web) 1 | hub |  | N | journal tool |
| 1 | 1 | `tv-roku.power.on` | connector (claude-web) 1 | net worker |  | S |  |
| 1 | 0 | `appliance.discover` | connector (claude-web) 1 | net worker |  | S |  |
| 1 | 0 | `task.search` | connector (claude-web) 1 | hub |  | B | P1 |
| 1 | 0 | `tv.app.list` | connector (claude-web) 1 | net worker |  | S |  |
| 1 | 0 | `stream.get` | connector (claude-web) 1 | hub |  | N | `stream` list/search; no get |
| 1 | 0 | `speech.status` | connector (claude-web) 1 | hub |  | S |  |
| 1 | 1 | `agent.run` | connector (claude-web) 1 | unknown |  | M | unknown on live too |
| 1 | 0 | `app-android.app.list` | connector (claude-web) 1 | phone |  | N | the plugin-qualified name; Core serves app.list |
| 1 | 0 | `worker.log` | connector (claude-web) 1 | phone |  | M | parity row 40, not in plan |
| 1 | 1 | `worker.restart` | connector (claude-web) 1 | unknown |  | M | parity row 41, not in plan |
| 1 | 1 | `remote.status` | connector (claude-web) 1 | unknown |  | M | unknown cap on live too |
| 1 | 1 | `job.get` | connector (claude-web) 1 | hub |  | N | job.list |
| 1 | 0 | `page.create` | connector (claude-web) 1 | hub |  | M | pages |
| 1 | 0 | `attention.list` | house agent 1 | hub |  | M | attention plugin |
| 1 | 0 | `core.trust.get` | connector (claude-web) 1 | linux |  | D | trust is a gate |
| 1 | 1 | `agent.get` | connector (claude-web) 1 | hub |  | M | multi-agent admin |

## Not verified

- The phone caps were read from code with Chaquopy stubbed, not announced by a running app; the remote's from the firmware source, not a device. H1 and A1 prove those on hardware.
- Who a job's call is journaled under: live journals a job's calls under the job's creator, so remote-button calls sit in the connector's column. The job-runs column comes from the jobs' own run records, which count runs, not calls.
- Whether the house agent's skills on Core will call what live's did: Core ships one skill (`first-run`); what I1 imports as the house agent's prompt and skills may still name live caps (`approval.list`, `agent.note`, worker `rook`).
- Calls made through the live site's own API rather than a cap are not in the journal and not counted.
