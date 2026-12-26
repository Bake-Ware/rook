# Firmware: the Rook remote and the mote on Rook Core, and the hub's firmware feed

Parity brief E1. The live band's ESP32 devices run 0.5 firmware and go dark at the switchover. This is the first of
them on Rook Core: the ESP32-S3 button remote. Code in `firmware/`, the hub's side in the built-in plugin
`firmware` (`hub/rook_hub/defaults/firmware`).

## What is where

| | |
|---|---|
| `firmware/rookcore/` | A Rook Core worker for small devices, in portable C++17: Ed25519, X25519, HKDF and ChaCha20-Poly1305 (Monocypher 4.0.2, vendored), the Telesthete link (`rc_tele`: SPEC v1.2 at the pinned 92bcae0, written from the spec), HTTP/1.1 and WebSocket over any byte stream (`rc_net`), and the worker (`rc_worker`): knock, the link exchange, heartbeat, calls, events, as docs/protocol.md and docs/link-design.md say. JSON is ArduinoJson 7.4.2, vendored. |
| `firmware/remoteapp/` | What the remote does, apart from its board: its caps, the screen, the buttons' meaning, the menu, and its side of an update. |
| `firmware/remote/` | The ESP32-S3 build (PlatformIO, Arduino): Wi-Fi, NVS, the SSD1306, the PCF8574 and GPIO buttons, the firmware slots (esp_ota and the bootloader's rollback), TLS. |
| `firmware/bridge/` | The onn remote bridge (below): a XIAO ESP32-C3 that hosts a Bluetooth TV remote, sends IR and keeps device profiles. 0.5's bridge program on rookcore. |
| `firmware/mote/` | The mote: a Wi-Fi board with a screen (below). Its caps and its board profiles. |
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

## The bridge (the onn remote)

`firmware/bridge/`, kind `remote-onn-xiao-esp32c3`. A Seeed XIAO ESP32-C3 (4 MB flash) with an SSD1306, an IR LED,
and a bonded onn Google TV remote on Bluetooth: its keys, microphone and find-me are bridged. It is 0.5's bridge
program (`firmware-remote`, env `bridge`, 0.12.10) with its band client replaced by rookcore (`src/corelink.cpp`).
The menus, profiles, IR, the Wi-Fi manager, the LAN scan and Tetris are as they were. Swarm, 2048 and Towers are left
out for memory and flash room.

**Coming from 0.5.** Flash the app only. The bridge reads 0.5's NVS namespace `rook-remote` in place: the seed (so
the key is the same), the Wi-Fi list, the profiles and IR codes, the key names, the Bluetooth bond and the settings.
0.5's `enroll` and `replay` keys are left alone and not read. What Core adds is kept in its own namespace,
`rook-core` (hub, link secret, identity, trial window). The partition table is 0.5's (`min_spiffs.csv`: NVS at
0x9000, two 1.9 MB app slots). `scripts/flash_app.py` checks the chip's MAC and the table, writes one app slot and
never the bootloader, the table or NVS; `--restore` puts back a whole image read earlier.

**Caps.** `worker.ping`; `remote.state`, `display`, `chat`, `screen`, `press`, `map`, `ask`, `wait`, `bt`, `ir`,
`wifi`, `scan`, `devices`, `device`, `update`, `coredump`; `firmware.status`, `begin`, `write`, `finish`. Events:
`remote.button`, `firmware.ask`, and voice as 0.5 sent it (`remote.voice.part`, `remote.voice`). Presses made while
the link is down are held (40 events, 12 KB) and sent when it is back, unless they are older than 2 s.

**Updates.** The feed's build goes into the spare slot (2048-byte pieces, about 4 minutes), boots on trial and is
kept once a Core hub answers a knock or a heartbeat; otherwise the bootloader goes back after the trial window (300 s
unless the hub says). A USB flash into the spare slot is on trial the same way.

**Memory is the limit.** With Bluetooth, Wi-Fi and the link up the C3 has about 45 KB of heap free (largest block
16 to 24 KB). What that costs:

- **No TLS.** mbedTLS needs two 16 KB record buffers. The bridge is given the hub as `http://...`. The link is
  still Telesthete-encrypted, and the approval and every link_accept are signed by the hub key, so nobody in the
  middle can link the bridge elsewhere or read the link. A knock and a join token would cross in the clear: approve
  its key (`worker.approve`) and give it no token. (Needs Bake: the hub must answer plain HTTP for it.)
- rookcore holds less at once for it: cap texts are read in place (`cap_static`), the caps are written into a knock
  or heartbeat one at a time, a message is cut into chunks without a second copy, one frame is in flight at a time
  (`tx_window = 1`), calls run on one standing 8 KB task, and it takes messages up to 8 KB. Out of memory in a call
  answers that call with an error; in the link, it ends the session and the bridge links again.
- The LAN scan sends one search at a time and does not send `upnp:rootdevice`: one media server's ten answers in
  20 ms took the free heap to 6 KB.
- Measured on the device: lowest free heap since start 27 KB through a scan, heartbeats and hub calls; 13 KB during
  a feed. `remote.state` reports `heap`, `heap_min` and `heap_block`.

**Console** (USB serial, 115200): `status`, `key`, `hub <url>`, `token <t>`, `name <n>`, `wifi <ssid> <password>`,
`forget`, `restart`. `scripts/console.py` talks to it without resetting the chip; `scripts/bridge_shot.py` presses
keys and saves the screen's picture through the hub.

**Proven on the device** (15 December 2026, 0.12.10 to 1.0.1): the same key and six profiles after the flash, the
bond reconnecting without pairing, link and relink after restarts, the caps above through the hub, `remote.button`
in the journal, the feed's build kept, and a build that never keeps itself rolled back by the bootloader. **Not
proven:** IR reaching a TV (nobody watched), the glass, voice end to end (the hub's `remote-voice` job named a
worker that is not on this hub), TV control through the hub's jobs.

## The mote

A mote is a small Wi-Fi board with a screen that is a worker: `firmware/mote/`. It uses rookcore as the remote does
(knock, link, heartbeat, calls, events), and shares nothing with 0.5: a new device, joined with a join token (R3) or
by knocking and being approved (R2). Its ESP32 glue (Wi-Fi, NVS, TLS, esp_ota) and its side of an update are written
out again in `mote/src/main.cpp` rather than shared with the remote's; one library for both is a later tidy.

**Boards.** A board is a profile in `firmware/mote/src/boards/`, picked by its env in `platformio.ini`: its pins, the
kind the firmware feed files its builds under, and `PARTS`, the parts known on its I2C bus, each with `served` false
until the firmware has caps for it. The first is the Waveshare ESP32-S3-LCD-1.47B (ESP32-S3R8, 16 MB flash, 8 MB
octal PSRAM, ST7789 172x320, QMI8658, microSD, battery sense, one RGB LED), kind `mote-waveshare-s3-lcd-147b`. It is
to live in a Wiimote's shell, so its profile already names the button expander (0x20), the PixArt IR camera (0x58)
and the Nunchuk (0x52); `device.info` says which answer on the bus. Not driven yet: the IMU, those three, the RGB
LED, an I2S microphone and amplifier, an IR LED. The microSD slot is never opened, so a card in it
is left as it is.

The second is the Waveshare ESP32-S3-Touch-AMOLED-1.32 (ESP32-S3-PICO-1-N8R8: 8 MB flash, 8 MB octal PSRAM; a round
466x466 AMOLED, CST820 touch, ES8311 codec, battery sense; no IMU, no SD), kind `mote-waveshare-s3-amoled-132`,
env `waveshare-s3-amoled-132`. Two 3.2 MB firmware slots (`default_8MB.csv`). Its pins are from Waveshare's demo and
schematic, named in its profile. What differs from the 1.47B:

- **The screen** is a CO5300 on QSPI, driven by `src/co5300.cpp` through ESP-IDF's SPI master (no library). The
  picture is 233x233, half the glass across, and each of its pixels goes out as a 2x2 block: its text is as large on
  the glass as the 1.47B's (this glass has 1.4 times as many pixels a millimetre). The turn (`rot`) is done on the
  way out, so `screen.shot` is the picture, upright, at 233x233. `device.info`'s `screen.glass` gives the glass.
- **Round.** `ROOK_BOARD_ROUND` keeps the interface inside the circle (`Ui::span`: each band of rows is as wide as
  the circle is there). The bar becomes two pills, the time at the top and the rook, Wi-Fi, bolt and battery at the
  bottom; the strip is under the time; list rows follow the curve. `screen.text` keeps to the square inside the
  circle: 13 characters by 8 lines at size 2.
- **Touch** (CST820 at 0x15, read every 20 ms): let go, a touch is a gesture. A swipe left or right is `next` or
  `prev` (the tab), up or down is `down` or `up` (the row), a press held 0.7 s is `back`, and a tap opens the tab
  under it in the strip, chooses the row under it in a list (on the chosen row: `ok`), and is `ok` anywhere else.
  `device.info`'s `screen.touch` counts touches and names the last gesture and where it was.
- **Keys.** BOOT as on the 1.47B (a press: the next tab; held: down the list). PWR: a press is `back`; held three
  seconds it lets go of the latch (GPIO18) that keeps the board on on battery, so it is off when PWR is let go; on
  USB power the board stays on and takes the latch again. PWR held when the board starts is the press that switched
  it on and is not a key.
- **Battery.** The cell through a divide-by-two into GPIO4; `battery.status` as on the 1.47B. The charger's STAT pin
  drives only its LED, so charging is still worked out from the voltage and USB.
- **Audio.** The ES8311 codec (0x18), its microphone and the speaker amplifier (PA on GPIO46, held off) are fitted;
  this firmware has no voice path, so they are only named: `device.info` `audio` and the `audio` part, served false.
- **J1**, the 12-pin plug: GND, VSYS, 3V3, GPIO0, GPIO1, GPIO2, SCL 48, SDA 47, USB D-, D+, U0TXD 43, U0RXD 44.

| | |
|---|---|
| `worker.ping` | `{pong: true, at, uptime}`; `at` is 0 until the mote has the time from the network (SNTP). |
| `device.info` | Board, chip, memory, firmware kind, version and slot, Wi-Fi, the screen (its size and turn, what it shows as text, the open tab, pictures drawn and pixels sent, Rookie's state and frame), the board's parts and which are present. |
| `screen.text {text, seconds, size, color, background}` | Text on the whole screen, wrapped. `seconds` 0 keeps it until the next call or a key; empty text brings the interface back. ASCII font. |
| `screen.key {key}` | Presses a key of the interface: `next`, `prev` (the tab), `up`, `down` (the row), `ok`, `back`. `{tab, showing}`. |
| `screen.shot {x, y, width, height}` | What the panel was last sent, or a rectangle of it: base64 RGB565, high byte first; at most 8192 pixels a call. `scripts/mote_shot.py` joins the bands into a PNG. |
| `screen.rookie {state, seconds, theme}` | What Rookie is doing: `auto` (he follows the link) or one of his states, for `seconds`; `theme` recolours him and is kept. Lists both. |
| `battery.status` | `{volts, percent, status, usb}`. The board gives no charger signal: `status` is worked out from the voltage and whether a computer is on the USB plug. |
| `firmware.status`, `firmware.begin`, `firmware.write`, `firmware.finish`; event `firmware.ask` | The firmware feed's side, as the remote's (below): two 6.4 MB slots, a new build on trial until a hub answers. |

**The interface** (`src/ui.cpp`) is the 0.5 remote's look (`firmware-remote/src/ui.cpp` on origin/remote/xiao-s3: the
bridge's and the gamepad's wide screen) on a colour screen. A status bar: the time (the Wi-Fi network's name until
the clock is set), a rook for the hub (steady when linked, blinking on its way, struck through and red when not
there), the Wi-Fi's strength in four bars, a bolt when on power, and the battery filled as far as it is charged. Under
it the remote's four tabs with its sliding highlight: **Devices** (the board's parts, each on the bus or not: the
mote controls nothing until it has buttons), **Assistant** (Rookie, the moniker in a frame, the link's state, the
version), **Games** (Tetris, below) and **Settings** (name, moniker, link, hub, Wi-Fi, IP, signal,
battery volts and percent, power, version, kind, slot, screen, Rookie, memory). An update takes the body with a card
and a bar. It opens on Assistant.

**Tetris** (`src/tetris.cpp`) is on the Games tab: `ok` (or a tap) starts it, and it then has the whole screen.
The rules are the bridge's (`firmware/bridge/src/tetris.cpp`: a 10 x 20 well, a bag of seven, a held piece, the
landing place in outline); the drawing is the mote's. On a round screen the well (cells of 10, 100 x 200) stands in
the circle's middle with the score, level and lines at its left and the next and held pieces at its right; on the
1.47B the numbers and pieces go above a well of 13-pixel cells. Keys, so it can be played through `screen.key`:
`prev` and `next` move the piece, `up` turns it, `down` drops it, `ok` holds it (paused: goes on; over: starts
again), `back` leaves the game; the Games tab then shows the last and best score (since the mote started).
With a touch panel, one-handed: drag a finger sideways and the piece goes with it (a cell every 12 pixels of the
picture, as the finger moves); tap left of the well or right of it for one step that way (a dim arrow marks each
side), tap on the well to turn; swipe down to drop, swipe up to hold; press and hold 0.7 s to pause, and once paused
tap to go on or hold again to leave. `screen.key`'s `showing` gives the well as text (`#` settled, `@` the piece,
`+` where it will land).

**Rookie** is not core's: he lives in the Rookie repo, https://github.com/Bake-Ware/rookie. In his pixel style, `node scripts/gen_rookie.js <Rookie checkout>` runs
that checkout's `plugins/agents/shell/rookie.js` under node and writes every frame of every state (175 frames of 32 x 25
cells, 140 KB) and the eight themes' colours to `src/rookie_frames.h`, which is checked in; run it again when
rookie.js changes. He ticks every 110 ms and lives as on the site (bobs, blinks, looks about, turns, stretches, plays
with his yo-yo). Left on `auto` he shows the mote's state: asleep with no Wi-Fi, loading while it reaches its hub,
waiting while it waits for approval, glad for a moment when it links, then idle; downloading during an update.

**Drawing.** Everything is drawn on a picture in PSRAM, and only the rows and columns that differ from what the panel
holds are sent: nothing flickers, a frame of Rookie talking sends about 300 pixels, and `screen.shot` can hand the
picture out.

**Keys.** The interface takes keys (`ui::Key`: next, prev, up, down, ok, back) from `Mote::key`, whatever the
buttons are. Today that is the board's BOOT button (a press: the next tab; held: down the list) and `screen.key`.
The Wiimote's buttons, through the expander at 0x20, are to call the same function; that driver is not written.

Settings are in NVS `rook-mote` (`seed`, `wifi` as JSON `[{ssid, pass}]`, `wifi_last`, `name`, `rot`, `theme`, `tz`)
and `rook-core`, as the remote's. The name is `mote-` and the MAC's last four digits until one is saved. The screen's
turn is the board's `LCD_ROTATION` (the 1.47B's is 2: upright with the USB plug at the top) until `rot` is saved,
and a saved `rot` wins over the profile; the layout, the keys and `screen.shot` all follow the turn, so a shot is
upright whatever it is. The bar's
clock is UTC until a time zone is saved.

**Setting one up** (over USB, 115200 baud): the console takes `wifi <ssid> <password>`, `hub <url>`, `name <name>`,
`token <join token>`, `rot <0-3>`, `theme <name>` (Rookie's), `tz <POSIX TZ>` (such as `CST6CDT,M3.2.0,M11.1.0`),
`forget` (the approval: it knocks again, same key), `status`, `restart`.
`firmware/mote/scripts/mote_setup.py` sends them, with the Wi-Fi password and the join token read from files so
neither is typed on a command line or printed. Mint the token (`worker.join-token`) last: it lasts ten minutes.

**Proof (14 December 2026).** One Waveshare ESP32-S3-LCD-1.47B was flashed over USB, joined Wi-Fi, joined the live
hub with a join token, linked, and answered `worker.ping`, `device.info`, `battery.status`, `screen.text` and
`firmware.status` through the hub; the feed's `firmware.list` names it as a device. **Not verified:** what the
screen looks like (nobody looked at it: colours, rotation and the 34-column offset are the driver's defaults for this
panel), a build sent by the feed and the bootloader's rollback on this board, and a restart without USB power.

**Proof of 0.2.0 (14 December 2026).** The same board, turned 180 degrees (`rot 2`), flashed over USB: it came back
linked under the same moniker; `worker.ping`, `device.info`, `battery.status` and `firmware.status` answered through
the hub; `screen.key` went round the four tabs and down the lists; `screen.text` took the screen and gave it back
(empty text, after its seconds, and on a key); `screen.shot` pictures of every tab were looked at; with Rookie
talking the mote drew 10 pictures a second, about 300 pixels each. **Not verified:** the glass itself (the pictures
are what the panel was sent), the BOOT button (nobody pressed it), a screen held sideways (`rot 1` or `3`: the
layout allows for it, nobody tried it), the update card, and what 0.1.1 left unverified above.

**Proof of 0.2.1 (18 December 2026).** The 1.47B's default turn became 2 (Bake: "rotate the screen 180"). The
build went to the mote through its own `firmware.begin`/`write`/`finish` and came back on app1 with its trial kept;
the feed, still wanting 0.2.0, then sent 0.2.0 back, so 0.2.1 was given to the feed (`firmware.add`, `firmware.want`)
and the mote took it again. Its NVS held `rot 0`, which beat the new default, so `rot 2` was saved over USB
(`mote_setup.py --rot 2`); `device.info` then said turn 2 and `screen.shot` of Assistant and Devices were upright.
**Not verified:** the glass, again.

**Proof of the round AMOLED (18 December 2026).** One Waveshare ESP32-S3-Touch-AMOLED-1.32 was flashed over USB with
0.2.0, set up with `mote_setup.py` (Wi-Fi, time zone, hub, then a join token), and linked as a worker. Through the hub:
`device.info` (board, kind, 8 MB flash and PSRAM, the glass started, touch started, the touch panel and the codec
both present on the bus), `screen.text` (wrapped inside the circle), `screen.key` (round the tabs; a key puts the
text away), `screen.shot` of every tab, looked at under a circle. 0.2.1 went to the feed with `firmware.add`
and `firmware.want`; the feed sent it, the mote came back on app1 with its trial kept, and `firmware.status`
and `firmware.list` say up to date. **Not verified:** the glass itself (nobody looked; the pictures are what the
panel was sent, and the colours and the 6-column offset are Waveshare's), touch by a finger (the panel answers
and reads without errors, but nobody touched it, so the gesture directions and the mirroring are Waveshare's
mapping, untested), BOOT and PWR, power off on battery, and a restart without USB power.

**Proof of Tetris (18 December 2026).** 0.2.2 and then 0.2.3 (the game no longer redrew every loop once the minute
changed) went to the round mote through the feed, and it kept each. Through the hub, `screen.key` started a game,
moved pieces left and right, turned one, held one and dropped several; `showing` followed every move and the score
counted the drops; `back` left it and the Games tab gave last and best. `screen.shot` of a game in progress was
looked at (the well inside the circle, the numbers and pieces either side). During play the mote drew about two
pictures a second. **Not verified:** the touch controls by a finger (drag, taps either side, swipes, the hold to
pause) and the game on the 1.47B (built, not flashed).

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

The gamepad node and the ATOM Echo voice mote (the onn remote bridge is done: "The bridge" above). Of the remote's 0.5 caps: `remote.bt`
(pairing a Bluetooth remote) and voice through it (`remote.voice`; the hub's side is the default plugin
`remote-voice`, which takes 0.5's events as they are: `remote.voice.part {id, seq, data}`, then `remote.voice {id,
parts, codec}`), and `remote.scan`,
`remote.devices`, `remote.device` (the TVs it drove on its own network). The network primitives on ESP32 workers (D3).
