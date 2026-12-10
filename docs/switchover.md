# The switchover: the live band moves itself to this code, and back

Brief M2. A worker runs the version its hub wants. Every machine keeps both versions and one unit; moving is the
same act in both directions. How it works is in `core/python/rook_switch.py`; the live side is
`rook/core2/worker/switch.py` on `castling`. Nobody touches a worker at the flip.

- Each hub answers `GET /worker/version` (no token): `{"version", "url", "sha256"}`, or `{}` for nothing wanted.
  A live hub with nothing set answers `0.5`, so an address pointed back at it is enough to go back.
- A worker whose link is up is told by its hub (`heartbeat_reply.worker_version` here, `rook-announce` there). A
  worker whose link is lost asks the address it has. A DNS change never cuts an open connection: a worker that is
  linked stays with the hub it is linked to until that link ends or that hub wants another version.
- On another version: get it (checked against `sha256`), run its `prepare` while the old one keeps working, write
  `<versions>/current`, stop, exec the other's `start` in the same process. Open terminals and agent turns on that
  machine end, as at a restart. Not possible: said in the worker's log, nothing changes, tried again.
- A live machine keeps its versions in `<live data>/versions`; this worker's key and identity are in
  `<live data>/versions/.state`. The live folder, key and enrollment are never changed.

## Before the flip

1. **Every live worker has the live PR's code** (`update.rollout` on the live hub). `worker.status` on each shows
   `follows`: the address it will ask. It must be the HTTPS name that will move, `https://castling.bakeforge.com`.
   A worker with an IP address, nothing, or no `follows` at all stays behind.
2. The NEW hub runs this code from a whole source tree, and `https://castling.bakeforge.com` pointed at it will
   reach it with `/worker/version`, `/worker/*.tar.gz`, `/knock`, `/link`, `/band` (WebSocket) and `/mcp`.
3. On the NEW hub: `call worker=hub cap=setting.set args={"key": "worker", "value": "this"}`. It packs the worker it
   ships with. Check: `curl https://<new hub>/worker/version`.
4. A copy of the live hub's `<data>/workers.json` (or the reply of its `update.status`), and a client token of the NEW
   hub whose user is to own the workers, in `ROOK_TOKEN`.
5. The machines reach github.com and pypi.org: `prepare` brings uv, Python 3.12 and the packages (about 150 MB on
   disk). A machine that cannot stays on 0.5 and says why in its log.

## The flip

1. Start the sweep, on any machine: `python3 deploy/move/approve_moved.py https://<new hub> --workers workers.json --watch`.
   It approves exactly the knocks whose key is in the file, and names the others. Every line starts with the UTC
   time; it prints a line whenever the knocking or approved workers change, and a heartbeat line every minute. A
   request the hub does not answer within 30 s, or that fails, is printed and tried again at the next look; while
   watching nothing else stops it. So a log silent for more than a minute means the sweep is stuck: `kill -USR1
   <pid>` prints where it is. (At the first flip test one request with no timeout never returned and the sweep was
   silent for 20 minutes.)
2. DNS, both names, together:
   - `castling.bakeforge.com` → the NEW hub (HTTPS).
   - `castling-relay.bakeforge.com` → an address where nothing answers as the relay. This is what makes the live link
     fail. Without it the workers stay linked to the live hub and nothing moves. (Stopping the live hub does the same.)
3. A worker notices after 90 s with no word from its hub, asks every 30 s, downloads, prepares, moves, knocks, and is
   approved at the next sweep. Watch the sweep's output and NEW `workers`. A worker that does not come: its own unit's
   log on that machine says why (`version not ready`).

`castling.bakeforge.com` is also the live MCP door, dashboard, sign-in, APK feed and agents' `door_url`. They all
move with it, and live tokens do not work on the NEW hub.

## Rollback

1. DNS back: `castling.bakeforge.com` → the live hub, `castling-relay.bakeforge.com` → the live relay.
2. End the links to the NEW hub: stop it, or, while it is up, `setting.set worker {"version": "0.5", "url": "", "sha256": ""}`
   on it. Each worker then becomes 0.5 from its own disk: nothing is downloaded. Same key, `worker_id` and name; the
   live hub sees it as it was.
3. Live `workers` shows them online. A machine that is down at the time goes back when it starts: a start asks first.

A NEW build that cannot even start: the unit starts 0.5 each time, which asks the hub first. Point the name back, or
set the NEW hub's `worker` to `{"version": "0.5"}`, and it stays on 0.5.

Moving forward again later is the same, and quicker: the build is on the disk and the NEW hub knows the key. Against
a **different** NEW hub (a rehearsal first, say), remove `<live data>/versions/.state/identity.json` on the machines:
it names the hub that approved them.

## This worker's own updates

A worker installed by `install-worker.sh` moves the same way, from build to build: after a hub deploy,
`setting.set worker this`, and its linked Linux workers go to that build. Run the install script again to put a
machine back on what its unit starts. `setting.set worker ""` wants nothing. A machine with no 0.5 on its disk, whose
hub wants `0.5` with no url, says so and stays.

## Phones and the car's head unit

A 0.5 phone does not move: someone holding it installs the new app (`systems.bake.rook.core`, installed beside the
old one) after the flip, so the app keeps `castling.bakeforge.com`, the address it is downloaded from, for good. Tried
on emulators shaped like a current Samsung phone (Android 15, 1080x2340) and the car's head unit (Android 10,
1280x720), not on the devices:

1. Settings > About phone: set the device name to what the band calls it (`Autumns-phone`, `Bakecar`). The hub
   keeps the name the phone joins with; nothing renames it later.
2. Head unit only: in the Play Store, update Android System WebView and Chrome. The hub's pages need WebView 89 or
   newer (they are blank on 74, the stock Android 10 one); the worker runs either way.
3. In the browser open `https://castling.bakeforge.com/app`, tap Download the app, then Open (or the file in
   Downloads). Android asks to allow installs from the browser: Settings, Allow from this source, back, Install, Open.
4. Sign in with a hub login. The phone joins as a worker of that person by itself; Log out afterwards if the
   phone is someone else's: the worker stays. Allow notifications when Android asks (Android 13 and newer).
5. For the screen and hands caps (ui.*, hid.*, phone.unlock): Android 13 and newer first need Settings > Apps >
   Rook > ⋮ > Allow restricted settings. Then Settings > Accessibility (Samsung: Installed apps) > Rook > on > Allow.
6. Everything else an agent asks for with `access.ask {name}`: the phone shows Android's own prompt (as a
   notification while the app is closed) and the person taps it. `access.list` says what is given.

The worker starts at boot and after a lost network without the app being opened.

## Not covered

ESP32, the Rust net worker, 0.4 workers, 32-bit ARM and musl machines (what is proven on real
hardware, and the TVs' move: docs/hardware-proof.md). Live Windows workers do
not move themselves: each is installed through the old band's shell (docs/upgrade-from-0.5.md, Windows), and from
then on moves with `setting.set worker` like a Linux one. The live hub's data
(tasks, knowledge, secrets, jobs, owners) does not move. Nothing is signed: the download is what the address says,
over TLS, with the sha256 the same address gives.
