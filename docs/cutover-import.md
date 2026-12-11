# Importing the live 0.5 hub at cutover

Brief I1. One copy step on the live hub's machine, one import command on the new hub's machine. P1 (tasks,
projects, concepts), P2 (knowledge), P3 (huddle, whiteboard) and G2 (attention) bring their record types
through the same command: each ships `import05.py` in its plugin's folder and the command runs it. I1 owns the copy step and
the command.

Never run `journalctl` on bakenetus or bakenetcanada (REVIEW-LOG: it stalled both machines).

## 1. Copy the live data (bakenetus, read-only)

```
scp deploy/cutover/copy_live.py ubuntu@<bakenetus>:/tmp/
ssh ubuntu@<bakenetus> 'sudo python3 /tmp/copy_live.py --hub /var/lib/rook05 --to /tmp/rook-live-copy --keys'
```

It opens every database read-only and copies it with SQLite's online backup, so the live hub keeps serving.
The copy is owner-only. `--keys` adds what opens the live vault (`data/keys/root.key`) and leaves
`hub.yaml`'s credentials in: only the steward's copy has it. Without `--keys` the copy holds no credential
(tested and handed to other agents that way). It also writes `last-used.json`: for each person and agent a
token stands for, the newest journal entry, read by index, so the 400 MB journal is not copied.

Bring it to the new hub's machine, then delete it from bakenetus:

```
scp -r ubuntu@<bakenetus>:/tmp/rook-live-copy ~/rook-live-copy && chmod -R go-rwx ~/rook-live-copy
ssh ubuntu@<bakenetus> 'sudo rm -rf /tmp/rook-live-copy /tmp/copy_live.py'
```

## 2. Dry run, then import (the new hub's machine, hub stopped)

Run it from the checkout the new hub runs (its plugins are installed from that code), as the hub's user:

```
sudo systemctl stop rook-hub
cd ~/.rook/src
PYTHONPATH=protocol/python:hub ~/.rook/venv/bin/python deploy/cutover/import05.py \
    --live ~/rook-live-copy --data ~/.rook/hub --vault-key ~/.rook/vault.key            # dry run: counts only
PYTHONPATH=protocol/python:hub ~/.rook/venv/bin/python deploy/cutover/import05.py \
    --live ~/rook-live-copy --data ~/.rook/hub --vault-key ~/.rook/vault.key --apply --out ~/rook-cutover
sudo systemctl start rook-hub
```

(Paths as on the rook05 hub; use that machine's own data, vault key and venv paths.) The command takes the
hub's data lock, so it refuses while a hub serves that data. The dry run writes nothing; every line says how
many the live hub has, how many are new and how many are here already. `--only` runs some steps
(`people,secrets,settings,<plugin>,jobs,tokens`).

Run it again whenever it says something waits: jobs and engine settings whose worker has not joined the new
hub yet, a TV whose worker has not joined yet (and the remote's jobs that press its keys), a job whose cap no
plugin serves yet. The dry run names, for each TV, the worker it will be pinned to and whether its key is in the
live vault: check it before `--apply`, since Rook Core cannot change a device's route afterwards (only
`appliance.remove` and onboarding it again). A second run imports only what is still missing.

`--out` (made 0700) gets:

- `tokens.json` (0600): one new agent token per live token, for the same person, by the live token's id.
  Only the steward reads it. A run again mints none for a live token already minted and not revoked.
- `checklist.md`: every live token and identity (who, purpose, grants, last used) and where its replacement
  goes, plus the bots and the workers.
- `report.json`: every count and note; each secret's live description (the vault here has no description).

## What comes over, and what does not

| Live | Here | Not carried |
|---|---|---|
| hub.yaml users | users, by name; a missing one is made with a password nobody knows | passwords (sign-ins cannot be copied: an owner sets one on the Auth page), presets |
| vault | each secret by name, hub scope, sealed with this hub's key; unchanged values skipped | descriptions (in report.json) |
| plugin and per-person settings | `agent.*` look and name -> `agents.*`; `agents-claude-code.worker` -> `agents.worker`; the engine's own settings -> the engine worker's config | `door_url` (it names the live door), and every setting no plugin here has: listed |
| jobs | name -> title, doc -> description, `on`+filter -> event + payload, `every N` -> `every Nm`, daily cron -> `at HH:MM` on this hub's clock, `manual` -> event `manual` (run with job.run), disabled -> paused, lone `{{secret:x}}` -> `secret:x` | timeout, retries, notify, catch_up, vars, persona runs (a job runs as its owner here), archived jobs, script jobs, cron that is not daily or every N minutes, a reference inside longer text, a filter with dotted keys or lists |
| agents (agents plugin's import05.py) | every agent record; the house agent's fields go onto this hub's house agent, its prompt stays this hub's persona (0.5's text kept as `prompt05`); memories and notepad kept on the record (`memory05`, `notes05`); every session stream with its events in order and their times, and its harness session id, so the next turn resumes it | other agents take no turns here (this hub's agent caps answer for the house agent only); grants |
| tokens | one new token per live token, same person | grants (Rook Core tokens may do what their person may) |
| appliances (appliance plugin's import05.py, brief G4) | each TV (`tv`, `tv-roku`) as appliance.add makes it, without pairing: a device by its live name, pinned to a worker here (the live delegate by name, or for 0.5's net worker `cachyrig-net` the worker of its machine, `cachyrig`), host, port and `mac` in its config, its pairing key named (`secret:appliance.<name>.client_key`, brought by the secrets step); so the remote-button jobs, which name a TV by name, find it | other appliance kinds (0.5's Bishop `window`: listed); a second delegate (Rook Core pins one worker) |
| the tv plugin's learned MACs (tv's import05.py, G4) | `plugins/tv/macs.json` by TV name -> this hub's tv data by the TV's device | |

The house agent's conversation with a person becomes that person's conversation here, unless they already
talk with the house agent on this hub: then 0.5's is kept beside it as history. Its conversations with
agents and jobs are kept as history, which no turn, restart notice or dream takes up.
