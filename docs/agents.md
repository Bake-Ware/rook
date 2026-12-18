# Agent runs (brief F1)

One standard way to start, track and talk to a running agent, on any harness. Part A of the brief is the
plugins' guidance (docs/plugins.md, "Guidance"); this page is part B: the built-in plugin `agent-runs`, the
harness contract, and the first harness, `agents-claude-code`.

A run is one agent doing one task on one worker, for whoever started it. Core has no house agent (PLAN.md P5):
the house agent (`agents`, `agent.chat.*`, `agent.list`) lives in the Rookie repo (https://github.com/Bake-Ware/rookie), installed onto a hub with
`plugin.install {path: "<Rookie checkout>/plugins/agents"}`, and uses `agents-claude-code.turn` for its turns.

## The caps (hub)

| Cap | What it does |
|---|---|
| `agent.start {task, worker, harness, cwd, model, effort, title}` | Starts an agent on `worker` (blank: the one online worker that has the harness) in `harness` (blank: `agents-claude-code`). The prompt is the house rules, then every approved preface that applies to that worker (docs/plugins.md, "Guidance"), then `task`. The run gets its own agent token, minted as the caller, so everything it does through the door is journaled under the caller and that token. The harness starts in its automatic permission mode, so it never stops to ask. It answers `{run, stream, session, title, worker}` only once the harness has said its session id, or fails with the harness's own error: never a half start (the run's record and token go again, and a stream the harness already opened is closed, which ends its process; so does stopping the call while it waits). A report the agent makes while it starts is kept. |
| `agent.runs {query, state, worker, run}` | The catalogue, live and past: title, harness, worker, cwd, state, who started it, parent, stream, session id, last report, when. `query`: runs holding those words (title and task). `run`: one run in full, with its task, model, every stream it has had, its turns, last reply, debrief, exit code and last output. |
| `agent.send {run, text}` | A message into a live run, taken at once, mid-turn or not (Claude Code takes it into the turn it is in, or starts a new turn with it). To a run whose process has ended, it resumes the same session under the same run, on a new stream with a new token: `{run, stream, session, resumed: true}`. A run that is just ending (its debrief done) is resumed once it has ended. |
| `agent.report {state, note}` | For the agent itself, with its own token (that is how the hub knows which run): `working`, `question`, `stuck` or `done`, with a note. Anyone else gets `not_a_run`. |
| `agent.stop {run, why}` | Stops a run now, mid-turn or not, with no debrief (stopping is not finishing; brief F2): its stream is closed, as below, so its process and everything it started end at once. It answers once that is done: `{run, stopped: true, live_children}`, `run` in full as `agent.runs` gives it, `ended`, its token revoked, and one `agent.run.ended` event whose note is "stopped by <who>" and `: <why>` when given; a parent run is told as for any end. A run still starting does not slip through: its start is undone (its stream closed, its token revoked) and `agent.start` (or the resume) answers `run_stopped`; the run is kept, `ended`. A run that has already ended: `{run, stopped: false, note}`, not an error. It stops that run only: `live_children` names the runs it started that are still live, for the caller to decide. `agent.send` resumes a stopped run as any ended one. No gate: anyone who may call `agent.send` may call it. |
| Closing its stream | Still works, as for any stream (the door's stream tool, or the site): the run is `ended`, "stopped by" whoever closed it. |
| `agent.skill {name}` | A skill's playbook (markdown) by name, to read before following it: one a loaded plugin declares (`plugin.skill`, docs/plugins.md), else a knowledge page of kind skill by that slug. An unknown name says which skills there are. It was the house agent's; it is here so it holds on a hub without one. A hub that still has the old `agents` plugin (0.7.1 or before, which served it) keeps `agent-runs` 0.1.0 until a newer `agents` from the Rookie repo replaces it and the hub restarts (`tests/test_agents_upgrade.py`). |
| `agent.follow` | The persistent job "Agent runs" (below). Not for calling by hand. |

The run's record is of type `agent-run` (records: `records.search`, the site's records), owned by whoever
started it.

### States

`starting` (only while `agent.start` waits), `working`, `question`, `stuck`, `done`, `ended`.

- `question` and `stuck` come only from the agent's own `agent.report`. The hub never guesses `stuck` from
  silence.
- `done`: the agent reported done, or a turn ended with no question or stuck report standing, nothing queued,
  and every message the hub gave the process used by a turn (the reply's `taken` is the hub's count, `given`): a
  message sent just as a turn ends is more work, so one finish gives one `done` and at most one debrief. An
  answer to a question or stuck report answers it for the turn that uses it: the end of the asking turn, which
  has not used it, is neither done nor a debrief.
  The hub then sends ONE debrief turn holding every approved debrief that applies to the worker, joined (none
  approved: no turn), keeps its answer on the run (`debrief`), and ends the process. A resumed run is debriefed
  again only if it did more turns since.
- `ended`: the process ended any other way: its stream was closed, it was killed, it crashed, the harness said
  an error, or the worker or its plugin part restarted. The run keeps the exit code and the last output.
- A dropped link never ends a run: the process goes on, and lines written while the link was down are asked for
  again (below). A worker or plugin-part restart ends the process; the run shows `ended`, and `agent.send`
  resumes it.
- The run's token is revoked when its process ends, and a new one is minted on resume. A token is never in an
  argument list, a log, the journal, a stream or a committed file: the harness gets it as the `door` argument
  of its run cap (journal entries leave `door` out of what they record, as for `agents-claude-code.turn`) and
  writes it to a 0600 file in a temporary folder that goes when the process ends.

### Events

Each change of state is an event on the hub's bus, journaled like any other: `agent.run.started` (with
`resumed: true` on a resume), `agent.run.question`, `agent.run.stuck`, `agent.run.done`, `agent.run.ended`, each
with `run`, `title`, `worker`, `note`, `parent`, `by` and `state`. Jobs and the notify channels
act on them with what exists.

When a run was started by another run (`agent.start` called with a run's token), the child's question, stuck,
done and ended are also sent to the parent as a message ("Your agent run X ('title') is question: ..."), through
`agent.send`, so a parent that has ended is resumed by it. A caller on claude.ai cannot be pushed to: it reads
`agent.runs` or the journal.

### Telling Bake (documented, not installed)

A job that tells Bake through `notify.send` when a run needs him. A job is one event match and one call with
fixed arguments (hub/rook_hub/jobs.py), so it is one job per event, and the message says where to look. Made with
`job.create`; not installed by default:

```json
{"title": "Tell me when an agent run has a question",
 "match": {"event": "agent.run.question"},
 "call": {"worker": "hub", "cap": "notify.send",
          "args": {"title": "Agent run", "text": "An agent run has a question for you: agent.runs {state: \"question\"}, then agent.send."}}}
```

The same with `agent.run.stuck`, `agent.run.done` or `agent.run.ended` for the others. The event itself (run,
title, note) is in the journal.

## The follow job

Everything that runs as long as the hub runs is a job people can see (Bake, 10 December), so `agent-runs`
ships the persistent job "Agent runs" (`agent.follow`, made as the system owner, kept running). It follows
every live run's stream, line by line: it raises the events, decides done, asks the debrief, and ends the
process. Paused, runs go on but are not followed (no events, no debrief, nothing ended) until it runs again;
then it picks up every live run from where it was.

## The harness contract

A harness is a plugin whose worker part serves the stream cap `<plugin>.run` (opens_stream). `agent.start
{harness}` names the plugin.

Arguments: `prompt` (the first message), `session` (resume this session; blank: a new one), `cwd`, `model`,
`effort`, `title`, and `door` (the run's agent token, for the agent's Rook MCP server; never put it in an
argument list or a log).

The cap answers only once the agent has started; its stream carries, one JSON object a line:

| Out (the harness writes) | |
|---|---|
| `{"run": "started", "session": id}` | The first line, as soon as the session id is known. |
| `{"progress": ...}` | What a turn does as it goes, in agents-claude-code's progress form (`delta`, `step`, `done`, `usage`; docs/plugins.md, `agents-claude-code`). |
| `{"run": "reply", "text", "error", "queued", "taken", "session"}` | A turn ended: its reply, whether it was an error, how many messages are queued behind it, and `taken`: how many messages from the stream (`{"text"}` lines, not the prompt) the agent's turns have used so far, by what the agent itself says a turn used, not by what was written to its input. |
| `{"run": "exited", "code", "output"}` | The process ended: its exit code and its last output. Then the stream closes with that exit code. |

Every line out has `n`, its place (0, 1, 2 ...).

| In (the hub writes) | |
|---|---|
| `{"text": ...}` | A message for the agent, taken at once, even mid-turn. A line that is not JSON is a message as it stands. |
| `{"end": true}` | Close the agent's input: it ends when its turn does. |
| `{"sync": n}` | Send every line from `n` again. A worker's lines written while its link is down are lost on the way; the follow job sees the gap and asks; on an idle run it asks when it sees the worker back online, and once when it starts following a run (after a hub restart, or the job unpaused). An idle run is looked at every 40 seconds (`READ_WAIT`): that is how often a read with nothing new is made again, not a limit on anything. |

Closing the stream ends the process and everything it started, at once. So does the worker stopping, or the plugin's worker part being dropped or replaced (which closes its streams): a run's process never outlives the worker that holds it, except a worker killed outright (SIGKILL, power loss), which can end nothing; its agent then sees its input close and should stop when its turn ends (not verified with real Claude Code).

### Claude Code (`agents-claude-code.run`, built)

One `claude -p --output-format stream-json --verbose --input-format stream-json [--effort E] [--resume ID]
[--model M] --permission-mode auto ...` process per run, in the plugin's work folder or `cwd`, with the plugin's
worker settings (the same `config.set {worker, set: {"agents-claude-code": {...}}}` section that
`agents-claude-code.turn` uses). A run shares that section with those turns, except `permission_mode`: a run is
always `auto`, whatever the setting says (brief F2; the setting is for `agents-claude-code.turn`). Shared as they are: `claude`, `model`
(when `agent.start` names none) and `model_three`, `allowed_tools`, `tools`, `mcp_config`, `isolate`, `door_url`,
`endpoint` and `endpoint_key`. Its MCP server is the hub's door with the run's token, from a 0600
file. The Rook mod for Claude Code (a hook in the person's own Claude Code settings) reads its rules from
`ROOK_CCMOD_DIR`; a run's process has that set to its temporary folder, which holds none, so the mod adds
nothing to a run (no end-of-turn ask in place of the agent's answer) and the person's own sessions keep it.
Messages go in on its standard input as stream-json user messages, so one sent mid-turn is queued by
Claude Code itself and used without a restart. Each has a `uuid`; the `result` that ends a turn lists the ones
that turn used (`user_message_uuids`), and `taken` counts from that. `queued_turn_count` is not relied on: it
counts only messages stamped as a person's. A Claude Code whose results have no `user_message_uuids` (an older
build) is taken to have used every message it was given. It shares `argv`, the settings, the door config and the
progress lines with `agents-claude-code.turn`, which is unchanged. Built for Claude Code 2.1.346.

### Codex and OpenCode (not built)

What each would need to be a harness, from their documentation; neither was built or run.

- **Codex** (`codex exec --json`): a plugin `agents-codex` whose worker part serves `agents-codex.run`. Codex's
  JSON event lines carry a thread id on its first event (`thread.started`), which is the session; `codex exec
  resume <id>` resumes it. Its permission mode is `--full-auto` (or `--dangerously-bypass-approvals-and-sandbox`;
  which one is Bake's decision). The Rook MCP server goes in its config (`-c mcp_servers.rook...`), which needs
  the token in a file Codex reads, not on its command line. Codex exec takes one prompt per process, so a
  message sent mid-turn would wait for the turn's end and resume the thread with it; the contract allows that
  (the reply line says nothing is queued, then the hub's message starts the next turn).
- **OpenCode** (`opencode run --format json`, or its server `opencode serve` with an HTTP API and an event
  stream): a plugin `agents-opencode`. With the server, a session is made by POST and messages are posted to it
  while it runs, which fits the contract closely; its session id answers `started`. Permissions are its config's
  `permission` section set to allow. The Rook MCP server is a remote MCP entry in its config, with the token in
  that config file (0600, temporary).

Either maps its own event lines to `progress` lines, writes `reply` at each turn's end and `exited` at the
process's end, and honours `text`, `end` and `sync`.

## Not built (Needs Bake)

- **A run outliving its worker's restart.** The process is a child of the worker, with its input and output on
  pipes; a worker restart ends it. Keeping it would need a detached process with its own files or socket that a
  restarted worker attaches to again: not simple. A restart shows the run `ended`, and `agent.send` resumes it.
- **Stuck from silence.** The hub does not guess; only the agent's own report says stuck.
- **A worker that never comes back.** A dropped link never ends a run, so a run on a worker gone for good stays
  as it was, with its token live, until that worker links again and its heartbeat closes the stream.
- **Turn tool limits in a run.** `tools` and `allowed_tools` apply to a run too. A section that limits
  the tools of `agents-claude-code.turn` (as Rookie's house agent does) (`tools: []`, only the door's, brief S2) would leave a run without Claude Code's
  file and shell tools. Whether a run should take them or always get Claude Code's own is for Bake.
- **Runs page.** None, as the brief says; `agent.runs`, records and streams on the site show them.
