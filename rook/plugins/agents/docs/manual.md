# Agents

Every agent on Rook is the same thing: a **persona** (what it is and how it
works), a **backend** (what it thinks with: Claude Code or Codex), a
**session** with each person or agent it talks to, a private **notepad**
and a **memory**. The house agent is just one agent with a broader persona;
there is no special one.

## Ready-made roles

Installing the agents package makes these, each with its skills:

| Agent | Role | Always on |
|---|---|---|
| `house` | Your personal assistant and guardian of the house; knows how and when to reach you | yes |

Any plugin's manifest can ship personas and skills (`personas:`,
`skills:`). The runtime reads every installed plugin's (`hub.manifests`, at
most a minute old) and makes an agent of each persona, so the workbench's
team roles come with the workbench: `pm`, `lead` and `qa` (plugin `task`),
`writer` and `archivist` (`knowledge`), `producer` (`concept`). Edits to an
agent win over later persona updates. On a persona name two plugins ship,
the first by plugin name wins (this plugin's own come first).

`agent.skill {name}` reads a skill from the manifest that ships it, else
the knowledge page of kind `skill` with that slug (with the workbench).
Its `plugins` skill teaches any agent to write a Rook plugin.

Every agent knows the others (a roster in its prompt) and is told that
pulling in another agent is expected, not overstepping. Agents that need you
go through the house agent.

## Talking to an agent

- `agent.chat.send {agent, text}` messages it and waits for the reply
  (`wait: false` answers at once). It wakes the agent if it sleeps.
- `agent.chat.read {agent, after}` reads your session with it; pass `next`
  back as `after`. `working` says whether a turn is running in it now.
- Children and guests may use both: this plugin adds `agent.chat.*` to the
  `child` and `guest` presets.
- A direct message to the band's Telegram or Discord bot, once you linked
  your account (`telegram.link`, `discord.link`), goes to the `chat_agent`
  (the house agent by default) in your session with it, as you; the reply
  comes back from the bot. Group and channel messages, and people who
  haven't linked, are not answered (they stay events for jobs). Blank
  `chat_agent` turns this off.

Each person (and each agent) has their own session with an agent, kept for
good and resumed next time. A guest never sees your conversation. When an
agent works for you it can do only what both of you may.

## Awake and asleep

An agent wakes when addressed and stays warm for `warm` (10 minutes) after
its last message, then sleeps. Always-on agents (`house`) never
sleep on idle. `agent.wake` and `agent.sleep` do it by hand.

## Notepad, memory and dreams

While it works, an agent jots what it decides, learns and is told on its
private notepad (`agent.note`). Its memory is read-only while it works. When
it goes to sleep, a **dream cycle** - a light model (the backend's System
Three: Haiku for Claude Code) - turns the notepad into lasting memory and
prunes and corrects both. Always-on agents dream every `dream_every` (6
hours). `agent.dream` runs one now. Memories are private records owners
curate with `agent.memory.list/get/search/create/update/archive/delete`;
the notepad is the agent's own (it sees it in its prompt) and has no caps
to read it. Your sessions with an agent are streams: `stream.list
kind=session` on worker `rook` lists them and `stream.read` reads them.

## Making and changing agents

Agents are records: `agent.list` (with `awake`), `get`, `search`,
`history`, and for admins `create`, `update`, `archive`, `delete` (for good).
`agent.create {name, persona?, ...}` makes one; what you leave out
comes from the persona's defaults (prompt, grants, skills, backend, models
like `model: {two: opus, three: haiku}`). `agent.update {id,
revision, ...}` changes one; once anyone but the plugin has changed an agent,
later persona updates no longer touch it. `agent.archive` stops one and
keeps everything; `restore: true` brings it back. Skills are markdown
playbooks; `agent.skill {name}` reads one.

## Backends

Turns go only through the `agent.backend` contract. An agent with backend
`default` uses the `backend` setting's provider (the installer sets it;
blank: the first installed); naming one provider's cap
(`agents-claude-code.turn`, `agents-codex.turn`, or any plugin that provides
the contract) pins it there. Each backend has its own System Two and System
Three models (its `model` and `model_three` settings); an agent's
`model: {two, three}` overrides them. Settings: `backend`, `warm`, `turn_timeout`,
`dream_every`, `chat_agent`.

`agent.engines` lists the engines (the contract's providers, by the cap an
agent's backend names, with their titles), which one is the default and
whether each can run a turn now (`why` when it can't: no worker set for it,
or its worker offline). `agent.models {engine?}` asks one engine's own
`models` cap for the models it offers and its default (blank: the default
engine). Changing an agent's model is `agent.update {id, revision, model:
{two, three}}`; its engine, `agent.update {backend}`; the default engine,
`setting.set {plugin: agent, key: backend, value}`. A model the engine
doesn't list is still passed on as given.

### Progress while a turn runs

An engine whose turn cap declares a `progress` arg (a `str`; the
`agent.backend` contract itself is unchanged) gets the session stream's id
there and appends what the turn does to it as it goes; the agents plugin
finds out which engines do from `hub.manifests` (once at start, and on an
engine's first turn when it was installed since). An engine that doesn't
declare it is called exactly as before and nothing changes. The
reply is still one `turn` event `{role: reply, text, usage?}` after them, so
`agent.chat.send` with `wait`, speech, the Telegram and Discord bridges and
the phone app see no difference. Dreams have no session and get no
`progress`.

Each progress event is a `status` event in the session with
`state: working` and one of:

| `progress` | Fields | What |
|---|---|---|
| `delta` | `text?`, `thinking?` | Reply text and thinking text since the last delta (coalesced: about ten a second at most, and always before a step or the result). Concatenate them. Gone once the turn ends (below). |
| `step` | `step`, `tool`, `cap?`, `worker?`, `why?`, `stream?`, `summary?` | A tool call starting. `step` is its id. A Rook call is `tool: rook` with its `cap`, `worker` and `why`; following a Rook stream is `tool: rook.stream` with `worker` and `stream`; anything else is the tool's name and a short `summary` of its input. |
| `done` | `step`, `ok`, `summary?`, `worker?`, `stream?` | That call ended, and how (`ok: false`: it failed or was refused; a hold is `ok: true`, "held: waits for a person"). A Rook call that answered a stream (a terminal, a process, or a call still running) names its `worker` and `stream`. |
| `usage` | `tokens_in`, `tokens_out`, `elapsed` | Tokens so far (in counts cached context too) and seconds since the turn started; the last one is the turn's total. |

For example:

```
{"state": "working", "progress": "step", "step": "toolu_01Je6m", "tool": "rook",
 "cap": "shell.open", "worker": "cachyrig", "why": "Check uptime"}
{"state": "working", "progress": "done", "step": "toolu_01Je6m", "ok": true,
 "worker": "cachyrig", "stream": "s_0123456789abcdef", "summary": "{\"stream\":\"s_0123456789abcdef\"}"}
{"state": "working", "progress": "delta", "text": "Ran the echo and the "}
{"state": "working", "progress": "usage", "tokens_in": 80909, "tokens_out": 575, "elapsed": 6.2}
```

Live progress is kept only while it is live (Bake, Dec 10 2026: "drop the
chunks once the reply lands and keep only the steps and the final answer").
When a turn's reply or error lands, its `delta` events and all its `usage`
events but the last are deleted from the session; its `step` and `done`
events, that last `usage` and the reply stay. The rest of the session keeps
its `seq`s, so a cursor (`after`) is still good: a reader never misses or
sees twice an event that stays, it just doesn't get the deleted ones. The
session's `tidied` attr is the seq it is tidy up to. A turn the hub never
finished (it stopped mid-turn) keeps its deltas until the next turn in that
session ends. At start the plugin tidies every session once the same way,
which clears the deltas of turns that finished before this.

`agent.chat.tail {worker, stream, after?, wait?}` reads such a stream as
plain text (colour codes dropped) with your own rights on that worker; the
dock uses it to show a step's terminal. agents-claude-code reports
progress; agents-codex and agents-opencode don't yet.

## Agents page

Agents > Agents on the hub site (`pages/agents.html`) shows each agent, the
house agent first: its name and title, awake or asleep, always on. Its
engine is a dropdown ("Default (...)" or one engine), its model a dropdown of
that engine's models with "Engine's default" first and "Another model id..."
last (a box for any id). A change saves at once, with "Saved" or the error
beside it; changing the engine puts back the engine's default model when the
new engine doesn't offer the old one. An engine that can't run turns now
says why on its agents' rows. The persona shows as text: changing it would
only change the label, not the prompt, skills and grants it filled in. Above
the agents, the default engine and a link to the Engines page; below them, the attention pass on or off
(installing the ready-made `attention/attention` job, or switching it), only
when the jobs plugin offers that job.

## Engines page

Agents > Engines (`pages/engines.html`) shows one card per engine from
`agent.engines`, the default first and marked so: its title, its plugin's
one-line doc, and whether it can run a turn now (when it can't, why, in
bold). Below that, for the keys that engine's settings have
(`setting.list {plugin}`): its Worker (a dropdown of the band's workers but
the hub, online ones marked, "Not set" first), its Model and its Light
model (dream cycles), each a dropdown of `agent.models {engine}` with the
blank choice first, saying what blank means for that engine (its setting's
doc), and "Another model id..." last. A change saves at once with
`setting.set`, "Saved" or the error beside it, and the card asks
`agent.engines` again so the ready line is true. "More settings for ..."
opens Settings, where the rest of the engine's settings are. A link at the
top goes back to the Agents page.

## On the hub site

The agents package adds the house agent to the hub site itself (`shell:` in
its manifest, files in `shell/`): the chat dock beside every page with
Rookie, its avatar, the work pane and the guided first run, and the look
pickers on Your account. `agent.site` is what the dock needs: the agent in
it (the `dock` setting, `house`; blank: no dock), whether it can answer yet
(a worker serving `agent.backend` is online, or for a hub-run backend
with a `worker` setting, that worker), your look and feel and
whether first-run setup is done. `agent.setup {done?}` reads or sets that
(kept in the plugin's data as `setup.json`, which the installer writes
with `done: false`; none: done), with `install`, the facts the installer
left there. A hub made by hand with `init` has no guided first run unless
someone calls `agent.setup {done: false}`. Guided setup does not keep the site
open: once the owner sets a password, a new browser gets the sign-in page
even while setup carries on.
`agent.look {sound?, rookie?, theme?, name?, side?}` sets the look and feel: sound,
Rookie's style and theme are yours (the per-person settings `sound`,
`rookie`, `rookie_theme`), the name is the house agent's (`house_name`;
blank: Rookie). Blank ones haven't been chosen: first-run setup asks them.
`side` is which side of the page your chat is on (`chat_side`: left or
right, right until set); the arrows in the chat's head flip it, and the
agent flips it when you ask. At phone width the chat lies over the page
and the side does nothing.

The chat pane: the open page (or a setup view) on one side, the chat on
the other. When the agent writes `[[open: page agent/agents]]` and
`[[point: agents.house.model | Pick the model here]]`, the page opens and
Rookie walks over to that control and back; a target is a `data-target`
in the shell itself first, else one in the open page (the site asks the
page where it is). The arrow in the chat's head opens the chat in its own
browser window (`/?chat`): the same conversation, read from the same
stream; the main window's pane closes and Rookie leaves it for the chat
window. Pages the agent opens and controls it points at stay in the main
window, and Rookie leaves the chat window to point there and comes back.
Closing the chat window puts the pane back, Rookie with it; the two
windows find each other with a BroadcastChannel, so reloading either one
keeps one chat.

While the agent works, the chat shows one live block where the dots were:
the reply as it streams in, its thinking (folded; tap to open), a row per
step as it happens (running, then a tick or a cross with a short result),
the last lines of a step's terminal or process while the turn runs, and
time, tokens in and out and tokens a second. When the reply lands the
block folds into one line under it ("4 steps · 11 s · 1.3k tokens", the
tokens the agent wrote), which opens to the steps and the time and tokens.
The thinking is not kept after the turn (the hub drops the streamed text
once the reply lands), so the folded block never shows it. A reload shows
finished turns folded and picks a running one up live, thinking included;
a turn the hub never finished (it restarted) folds with "stopped". An
engine that reports nothing shows the dots and the time, and the reply
alone.

## Identity

Each agent is `agent:<name>` on the hub, with its own grants plus
`agent.backend` (its own turns). A turn runs as the agent for the person
whose message it answers, so it gets only what both may; with no person
behind the message (a persona job, another agent acting alone) it acts
alone, with its own grants. The backend gets a token for that same pair,
good for that turn only (the `door` arg, passed as `{{secret:turn-...}}`:
the hub puts the token in on the way to the worker, so the journal keeps
only the name), so every Rook call the agent makes from its harness is
journaled as the agent and checked the same way. Dreams
run as the agent alone, without a token. Archiving an agent takes its
identity off the hub; a name hub.yaml already uses is refused.
