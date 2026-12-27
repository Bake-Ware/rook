# ring

Ring's doorbells and cameras as devices on a hub. Three parts:

- **The bridge** (`bridge/`), a small Node program on one machine at home. It is signed in to Ring and has one HTTP door.
- **The driver** (`hub.py`), which gives each camera its caps and asks the bridge for them.
- **The plugin [`cameras`](../cameras/README.md)**, which knows nothing of Ring and has what all cameras share: `camera.look`,
  finding the room somebody is in, and telling or asking them something there.

## Why ring-client-api

| | Pictures | Live | Events | Recordings | Speech out |
|---|---|---|---|---|---|
| ring-client-api (Node) | yes | yes | yes, pushed | yes | yes |
| go2rtc's Ring source (1.11.0) | yes | yes | no | no | yes |
| python-ring-doorbell | yes | WebRTC offer only | yes, pushed | yes | not by itself |
| ring-mqtt | all of it, on ring-client-api, but needs an MQTT broker | | | | |

One library does everything, so there is one program, no broker and nothing beside it but ffmpeg. It is pinned (15.0.1, and
all it needs in `package-lock.json`), and installed with `--ignore-scripts`, which keeps it from downloading an ffmpeg of its own.

**It is unofficial.** Ring has no public service for this; the library speaks the Ring app's own. When Ring changes something,
a part stops until a newer version of the library is pinned: the sign-in (everything stops, the cameras show as not
reachable), the notifications (`camera.motion` and `camera.doorbell` stop, `camera.events` still works), the live call
(`camera.live`, `voice.speak` and `voice.ask`), the history or the recordings. Nothing at Ring is changed or deleted by the bridge.

## The sign-in

The account's owner opens `http://<machine>:8952/` at home, gives Ring's email, password and the code Ring sends, once.
The password goes from the page through the bridge to Ring. It is not stored or logged, and not held between the steps.
The page is plain http, so do it on a network you trust.

Ring gives a refresh token and **replaces it as it is used**. The bridge writes each new one at once to `state/token.json`:
a new file, flushed to disk and put in place of the old one in one step, readable by its own user only. It is a file and not
the hub's vault because it changes on Ring's word, also while the hub is away; a lost one means signing in again.

## The door

One port (8952), and only addresses of a home network are answered.

- `GET /`: the sign-in page. It needs no key and shows only whether somebody is signed in.
- Everything the driver asks needs the key that `ring.pair` made, in the vault as `ring-door` and in `state/door.key`.
- Addresses it gives out (`camera.snapshot`, `camera.clip`, `camera.live`) hold a key for that one thing, made from the
  door's key. A new `ring.pair` ends them all. The sound of an answer (`voice.ask`) can be fetched once, within a minute. They are in the hub's journal, as any answer is; the footage is not.
- Motion and the doorbell go to the hub's `/ring/event`, signed with the key, tried again for ten minutes if the hub is away.

The camera's sound is dropped: a live view and a kept recording have none, and while `voice.speak` holds a call open what
comes back is not read (Bake, 27 December 2026: nothing goes into Rook through the cameras' microphones).

The one exception is `voice.ask`, on a camera with a speaker that is no doorbell and that the owner marked as indoor (the
setting `indoor` of `cameras`): it calls, asks, ends with a short beep, listens for one answer and hangs up. Until the beep has
passed, what comes back is dropped. The answer ends after a second and a half of quiet, or after 20 seconds. It is held in
memory only, until it is fetched for the hub's `voice.stt`. The bridge refuses it for a doorbell.

`cache/` has the recordings and pictures that were asked for. `ring.clear {worker}` empties it, and so does deleting the files.

## Settings (environment)

| | |
|---|---|
| `RING_ADDRESS` | The bridge as other machines at home reach it: `http://192.168.1.20:8952` |
| `RING_HUB` | The hub's address, for events: `https://hub.example.com` |
| `RING_STATE`, `RING_CACHE`, `RING_PORT` | `./state`, `./cache`, `8952` unless given |

## Putting it up

1. On the machine: `bridge/` in a folder, a `.env` as `compose.yaml` says, `docker compose up -d --build`. Without docker:
   Node 22.19 or newer, ffmpeg, `npm ci --ignore-scripts`, `node server.mjs`.
2. On the hub: `plugin.install` for `plugins/cameras` and `plugins/ring`.
3. `ring.pair {worker, file: "<its folder>/state/door.key"}`.
4. The owner signs in on the page.
5. `ring.add {worker}`: every camera becomes a device by its name at Ring.

## Tests

`tests/test_cameras.py` and `tests/test_ring.py`. The second runs the real bridge and library against `bridge/test/standin.mjs`,
a Ring of our own with real WebRTC calls; it needs node, ffmpeg and the bridge's packages:
`cd plugins/ring/bridge && npm ci --ignore-scripts`, or `RING_NODE_MODULES=<a node_modules folder>`. Without them that part is skipped.
Remove `node_modules` before installing the plugin from the same folder, as the hub copies the folder whole.
