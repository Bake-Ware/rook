# The switchover: workers move themselves to the version their hub wants

For moving the band from this code (0.5, castling) to the new code
(house-agent) and back. It is not a core update: core releases inside 0.5 stay
with `update.rollout` (docs/castling-updates.md).

Code: `rook/core2/worker/switch.py` (the worker), `update.want` and
`GET /worker/version` in `rook/core2/hub/updates.py` and `hub/doors/http.py`.
The new code's side is its `core/python/rook_switch.py`.

## How it works

- `GET <hub>/worker/version`, no token, on both hubs:
  `{"version": "...", "url": "...", "sha256": "..."}`. A version is only equal
  or not equal, so forward and back are the same act. This code is always
  version `0.5`, whatever core release it runs. A 0.5 hub with nothing set
  answers `0.5`. `url` may be relative; `GET /worker/artefact` serves the file
  an owner gave `update.want`.
- A worker whose home hub is out of contact (no signed announce for 90 s) asks
  that route every 30 s, at the address in `<data>/enrollment.json`. A worker
  whose hub announces another version (`worker_version` in `rook-announce`,
  there only after `update.want`) asks at once. Asking fails, or the answer is
  `0.5` or `{}`: nothing changes.
- Another version: the worker fetches it into `<data>/versions/<version>/`,
  checks the sha256, runs its `prepare` while it keeps working, writes
  `<data>/versions/0.5/start` (its own unit's command line), writes
  `<data>/versions/current`, stops, ends what it started, and execs that
  version's `start`. Same process, same unit, so never two workers. Open
  terminals do not hold it up; they end. Anything that fails before the exec is
  logged (`version not ready`), changes nothing, and is tried again.
- The file is unpacked only when none of its members would land outside the
  version's folder (an absolute name, `..` above the top, a path through a
  link, a link pointing out, a device): the worker checks that itself, on every
  Python, since Debian 12's Python 3.11.2 has no tarfile filters. Where tarfile
  has them (3.12, 3.11.4 up) its `data` filter runs as well.
- `start` and `prepare` get `ROOK_HUB_URL`, `ROOK_KEY` (the path of
  `worker.key`), `ROOK_NAME` and `ROOK_VERSIONS`.
- When the unit starts again, this code reads `current`. Another version there:
  it asks the hub once, and unless the hub says `0.5` it becomes that version
  again. So a version that cannot start is left by setting the wanted version
  back, and a reboot stays on the new code.
- Coming back, the new code writes `current` = `0.5` and execs `0.5/start`. The
  0.5 folder, key, `worker_id` and band were never touched.

`update.want` is for owners, like `update.rollout`. `update.status` lists each
worker's public `key`, for approving it on the new hub. `worker.status` gives
`follows`: the address this worker asks, or null (it will not move).

Only Linux workers started by `python -m rook.core2.worker` do this. The voice
service's worker, the phone, Windows and the Rust worker do not.

## Runbook

### Before

1. The 0.5 hub runs this code.
   `curl https://castling.bakeforge.com/worker/version` gives version `0.5`.
2. Every Linux worker runs this code (`update.rollout`), and its
   `worker.status` says `follows: https://castling.bakeforge.com`. An IP
   address, another name or null there does not move. A worker that skipped the
   rollout (busy, offline) does not move either.
3. Every one of them can reach GitHub and PyPI: the new code's `prepare` gets
   Python and packages from there. One already prepared does not need them.
4. Copy the 0.5 hub's `<data>/workers.json` (public keys and names).
5. The new hub is up, serves `castling.bakeforge.com` with a certificate for
   that name, and wants its own worker: `setting.set worker this`. Check it
   before the flip with `curl --resolve castling.bakeforge.com:443:<its IP>
   https://castling.bakeforge.com/worker/version`.
6. Lower the TTL of both DNS names.
7. Start the sweep: house-agent's `deploy/move/approve_moved.py ... --watch`.

### The flip

Two DNS names:

| Name | Now | At the flip | At the rollback |
|---|---|---|---|
| `castling.bakeforge.com` (HTTPS) | the 0.5 hub | the new hub | the 0.5 hub |
| `castling-relay.bakeforge.com` (UDP 7474) | the relay | any address with no relay | the relay |

Change the HTTPS name first, then the relay name. Do not delete the relay
record: point it elsewhere, so that "no such name" is not cached at the
rollback.

With the relay name left alone the workers stay linked to the 0.5 hub and do
not move. Then `update.want {version: <the new hub's version>}` on the 0.5 hub
moves them at once, with both hubs up; only `castling.bakeforge.com` changes.
Call it on the 0.5 hub's own address: its name is the new hub's by then.
It is also the way to move a worker linked by WebSocket, which follows a name
only when its connection drops.

The whole band loses the relay name, so phones, Windows machines and the other
workers that cannot move are off the band until they have their own path.

### Watch

- The sweep prints each approval and who is not here yet.
- The new hub's Workers page; the 0.5 hub's `update.status`, where they go
  offline.
- On a machine that does not come: its unit's log lines `hub wants another
  version`, `version not ready` (with why) or `hub not asked for its version`.
  The worker writes no log file of its own; its lines go to the unit's journal.
- **Never run `journalctl` (or `systemctl status`, which reads the journal) on
  bakenetus or bakenetcanada.** Those micro VMs stall on it, and bakenetus runs
  the 0.5 hub and the relay: on 2 Dec it took the whole band down twice. There,
  and anywhere the journal is slow, look instead at:
  - `worker.status` on the worker (through the hub): `version`, `release`,
    `follows`; and the 0.5 hub's `update.status`.
  - `systemctl show <unit> -p ActiveState,SubState,MainPID,NRestarts,ExecMainStartTimestamp`
    (add `--user` for a user unit): the same `MainPID` after a move is right,
    since the move keeps the process.
  - `<data>/versions/`: `current` (the version it runs or will run), a folder
    per version it has, and a `<version>.tar.gz` or `<version>.new` left
    behind by a fetch or unpack that failed.

### Rollback

1. On the 0.5 hub: `update.want` with no version, if it was used.
2. Point both names back.
3. On the new hub, at its own address: `setting.set worker` to
   `{"version": "0.5"}`, or stop that hub. **This step is needed.** A worker's
   open connection to the new hub does not follow DNS, so with that hub up and
   wanting itself nothing moves back.
4. `update.status` on the 0.5 hub shows them online. A machine that does not
   come back: restart its unit. It asks the hub, hears `0.5`, and stays on 0.5.

The flip can be done again: the new version and its identity are still on each
machine.

## Not covered

Windows, phones (the APK), ESP32 remotes, the Rust net worker, 0.4 workers, the
voice service's own worker, and machines whose new `prepare` refuses them
(32-bit ARM, musl). Other bands a 0.5 worker is on: it is off them while it
runs the new code. Plugins, settings, trust, `run_as` and secrets do not move.
A signature: the version and its checksum are what the name says over TLS.

## Tests

`tests/test_core2_switch.py` (each test both with tarfile's filters and with tarfile as
3.11.2 has it), `tests/e2e/test_switch_e2e.py` (real hub and
worker, a stand-in for the new version), and `tests/e2e/switch_proof.py`: three
workers, both hubs' real code, both trips. It takes a house-agent checkout.
