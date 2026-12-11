# Firmware: the Rook remote on Rook Core, and the hub's firmware feed

Parity brief E1. The live band's ESP32 devices run 0.5 firmware and go dark at the switchover. This is the first of
them on Rook Core: the ESP32-S3 button remote. Code in `firmware/`, the hub's side in the built-in plugin
`firmware` (`hub/rook_hub/defaults/firmware`).

## What is where

| | |
|---|---|
| `firmware/rookcore/` | A Rook Core worker for small devices, in portable C++17: Ed25519, X25519, HKDF and ChaCha20-Poly1305 (Monocypher 4.0.2, vendored), the Telesthete link (`rc_tele`: SPEC v1.2 at the pinned 92bcae0, written from the spec), HTTP/1.1 and WebSocket over any byte stream (`rc_net`), and the worker (`rc_worker`): knock, the link exchange, heartbeat, calls, events, as docs/protocol.md and docs/link-design.md say. JSON is ArduinoJson 7.4.2, vendored. |
| `firmware/remoteapp/` | What the remote does, apart from its board: its caps, the screen, the buttons' meaning, the menu, and its side of an update. |
| `firmware/remote/` | The ESP32-S3 build (PlatformIO, Arduino): Wi-Fi, NVS, the SSD1306, the PCF8574 and GPIO buttons, the firmware slots (esp_ota and the bootloader's rollback), TLS. |
| `firmware/host/` | The same rookcore and remote app built for a PC, with a stand-in board: a text screen on stdout, settings in files, two firmware slots in files with the bootloader's rollback emulated. `tests/test_firmware.py` runs it against a real hub. |

## The remote

Hardware as 0.5's (`firmware-remote/` on origin/live): Seeed XIAO ESP32-S3; I2C SDA GPIO5, SCL GPIO6; a PCF8574 at
0x20 and the free GPIOs 1 2 3 4 7 8 9 43 44 for 11 buttons; an SSD1306 128x32 at 0x3C, held upright (5 columns by 16
lines).

**It keeps its key.** Same board, same partition table (the board's default 8 MB layout, which 0.5's `env:remote`
uses), so the NVS partition is where 0.5 left it. The identity key is Ed25519 from the 32-byte seed 0.5 keeps in NVS
`rook-remote`/`seed`, derived the same way (RFC 8032; 0.5 used Monocypher's too). So the Core remote announces the key
the live hub knows, and the switchover's sweep (`deploy/move/approve_moved.py`) approves it. The test proves the key
from a 0.5 seed is the one PyNaCl derives.

**It keeps its settings, where 0.5 kept them, in 0.5's formats:** `rook-remote` (`wifi` as JSON
`[{ssid, pass}]`, `wifi_last`, `name`, `targets` as a comma list, `target`, `rot`, `enroll`) and `rook-buttons`
(`layout`: `{pairs, names}`). A remote that goes back to 0.5 finds them as it left them. This firmware's own settings
are in a namespace 0.5 never used, `rook-core`: `link_secret` (the X25519 link key, link design 2.2), `identity` (the
approval: hub, guid, moniker, signature, hub_key), `hub`, `token`, `trial_s`.

**The hub it knocks on:** `rook-core`/`hub` (set from the serial console), else the build's `ROOK_HUB`, else the
address 0.5 enrolled it with (`rook-remote`/`enroll`'s `url`).

**Caps and events, as 0.5's** (same names, arguments and reply fields; `firmware-remote/manifest/remote.yaml` on
origin/live):

| | |
|---|---|
| `remote.state` | Buttons (index, name, lines), which are held, the last presses, target and targets, mode, what the screen shows, Wi-Fi, hub contact, events sent, free heap, uptime, the update's state. |
| `remote.display {text, seconds}` | Text on the screen, wrapped; `seconds` 0 keeps it. Up and down scroll a long one, back puts it away. |
| `remote.ask {prompt, options, timeout}` | Asks the person holding it; up/down step through the options, OK (or a long press) picks. `{choice, index, button}`, or `{timeout: true}`. `timeout` 0 waits as long as it takes. |
| `remote.wait {timeout, buttons}` | The next press (of those buttons): `{button, action, held_ms, index}`, or `{timeout: true}`. |
| `remote.map {names, targets}` | Names the buttons; sets the devices the remote's own menu offers (its input button opens it). |
| `remote.wifi {action, ssid, password}` | Lists, adds or forgets a saved network. |
| `remote.update {url, sha256}` | 0.5's update: downloads the build from the URL into the spare slot, checks the SHA-256 that came over the link, restarts into it on trial. |
| `firmware.status`, `firmware.begin`, `firmware.write`, `firmware.finish` | The firmware feed's side (below). |
| event `remote.button` | `{button, action: press or long, index, held_ms, target}`; the hub adds `worker`. |
| event `firmware.ask` | `{kind, version}`: when it links, and from its menu's Update line. |

Buttons are keyed as 0.5 keyed them (`P3` an expander line to ground, `G2` a GPIO to ground, `0-2` two expander
lines joined, seen from both ends), so a saved layout means the same buttons; debounce and long press as 0.5 (5 scans
down, 8 up, long at 600 ms). The scanner is written anew from that description.

**Setting one up** (a device of your own, over USB, 115200 baud): `wifi <ssid> <password>`, `hub <url>`,
`name <name>`, `token <join token>` (R3, for an unattended join), `status`, `restart`. Without a token it knocks and
waits for approval, as any worker (R2).

**TLS.** The hub is known by its key: the approval is signed by the hub key and so is every link_accept (link design
2.5), so a man in the middle cannot link the remote anywhere. The certificate is not checked unless the build is given
one (`-DROOK_CA_PEM=...`), as 0.5's remote did not check it either: until approval, a knock and its join token could
be read by whoever answers the address (Needs Bake).

## The firmware feed (built-in plugin `firmware`)

The hub holds builds per device kind and the version each kind is to run (U5, U7); a device asks, and is sent the
build if it runs another version, forward or back.

1. `firmware.add {kind, path | url | data}` keeps a build. A build of `firmware/` carries `rook-firmware-kind:<kind>`
   and `rook-firmware-version:<version>` inside it (`rc_mark.h`), and the feed files it by them, so the version a
   device reports after an update is the one it was sent.
2. `firmware.want {kind, version}` says what that kind runs. It also makes, once, the job that answers devices: event
   `firmware.ask` calls hub `firmware.offer` (U7: rollout is a job; nothing updates until someone wants a version).
3. The device emits `firmware.ask` when it links and when a person picks Update in its menu. `firmware.offer` reads
   `firmware.status` from each device online and sends the build to one that runs another version:
   `firmware.begin {version, size, sha256, trial}`, then `firmware.write {offset, data}` in pieces of the size the
   device names, then `firmware.finish`.
4. The device writes it into its spare slot, checks the SHA-256, boots it next and restarts. The new build is on trial:
   it is kept once a Rook Core hub answers it (a knock_reply or a heartbeat_reply) within `trial` seconds (the hub's
   setting, U3). Otherwise it goes back to the build before (the ESP-IDF bootloader's rollback: a build that restarts
   or hangs before it is kept is given up too).

`firmware.list` shows how the last offer to each device went. Nothing of ours bounds a send.

**Why the device asks over its link, not at `GET /worker/version`.** The parity rule has a device ask its hub which
version it should run at `GET <hub>/worker/version`. That route answers one version, the Linux worker's artefact, and
core is frozen; a plugin cannot add a route, and a worker cannot call a hub cap. So the remote asks with an event over
the link it is on, and the feed answers it with the build over the same link: the same rule (ask, get it if different,
swap, keep the key), carried by the link. A per-kind `/worker/version` would be a core change (Needs Bake).

**Signed builds (U9).** Only the hub can call a worker's caps, over a link signed by the key the worker was approved
by, and the device checks the whole build against the SHA-256 that came with it. The build itself is not signed by
the hub: plugin code cannot reach the hub's key (Needs Bake).

## From 0.5: one update pushed by the 0.5 hub (designed, not done)

The remote cannot be on both hubs, and only the 0.5 hub can reach it before the flip. So the 0.5 hub pushes the Core
build just before the flip, and the Core build has its trial window to reach the new hub at the name that moves.
Nobody touches a remote, and a remote the move fails for goes back to 0.5 by itself.

Before the flip (docs/switchover.md's "Before the flip" as well):

1. Build it for the name that moves, with a window that covers the flip:
   `cd firmware/remote && ROOK_HUB=https://castling.bakeforge.com PLATFORMIO_BUILD_FLAGS=-DROOK_TRIAL_S=1800 pio run`.
   Version `1.0.0`, above 0.5's `0.8.1`. The image is `.pio/build/remote/firmware.bin`; note its SHA-256.
2. On the NEW hub: `firmware.add {kind: remote-xiao-esp32s3, path: <that file>}` and
   `firmware.want {kind: remote-xiao-esp32s3, version: 1.0.0}`, so the feed wants what the remote will run.
3. On the 0.5 hub: put the file in its firmware folder, `<data>/firmware/rook-remote-<board>-1.0.0.bin`, which it serves
   at `GET /firmware/<name>` (0.5's remote-update plugin and its `firmware_url` setting).
4. The remotes' keys are in the copy of the live hub's `workers.json` the sweep uses; nothing to add.

At the flip:

5. Start the sweep (`deploy/move/approve_moved.py ... --watch`).
6. On the 0.5 hub, for each remote: `remote.update {url: <firmware_url>/firmware/rook-remote-<board>-1.0.0.bin,
   sha256}`. The remote downloads it from the 0.5 hub, checks it, and restarts into the Core build, on trial. It knocks
   on `castling.bakeforge.com`, which still answers as 0.5 (no Core knock), so it keeps trying.
7. DNS, as docs/switchover.md says. The remote's next knock reaches the NEW hub: its knock_reply keeps the build, the
   sweep approves the key, the remote links, and asks the feed, which wants what it runs.

If the flip comes later than the window, the Core build is given up and 0.5 boots, enrolled as it was; push again.

Back, after the flip: DNS back (docs/switchover.md "Rollback"), and on the NEW hub `firmware.add {kind:
remote-xiao-esp32s3, version: 0.8.1, path: <0.5's build>}` (0.5's build carries no marks, so the version is given)
then `firmware.want {kind: remote-xiao-esp32s3, version: 0.8.1}`. The remote takes it as any build; 0.5's own trial
keeps it once it reaches the 0.5 hub, or goes back to Core.

## Proof, and what is not verified

- Nothing is attached to cachyrig but the Geppetto RP2040 on `/dev/ttyACM0`, which is not an ESP32 and was not
  touched. There is no ESP32 emulator here (`qemu-system-xtensa` is not installed; 0.5's `emu-castling-test` was an
  Android emulator worker). **No real device was flashed and no ESP32 was emulated.**
- The ESP32-S3 build compiles with PlatformIO 6.1.19 (espressif32, arduino-esp32 2.0.17), and the image carries its
  marks; the hub's `firmware.add` takes it as `remote-xiao-esp32s3 1.0.0` and refuses it under another kind.
- The crypto matches Rook's own link vectors (`protocol/vectors.json`) and Telesthete's frame keys
  (`tests/test_firmware.py`).
- The host build, the same rookcore and remote app, runs against a real hub over the real carrier: knock, approval,
  link, heartbeat, the caps and events above, its key kept across a restart, a 0.5 seed's key, 0.5's `remote.update`,
  the feed's push, the menu's ask, and a build that cannot reach a hub given up (`tests/test_firmware.py`).
- Not run anywhere: Wi-Fi, NVS, the screen, the button scanner, esp_ota and the real bootloader's rollback, TLS, the
  gateway MAC lookup, the 0.5 hub pushing the build, and the timing of a real flip.

## Next (not in this PR)

The gamepad node, the onn-remote variants and the ATOM Echo voice mote. Of the remote's 0.5 caps: `remote.bt`
(pairing a Bluetooth remote) and voice through it (`remote.voice`; the hub's side is the default plugin
`remote-voice`, which takes 0.5's events as they are: `remote.voice.part {id, seq, data}`, then `remote.voice {id,
parts, codec}`), and `remote.scan`,
`remote.devices`, `remote.device` (the TVs it drove on its own network). The network primitives on ESP32 workers (D3).
