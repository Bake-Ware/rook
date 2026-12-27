# cameras

What every camera on a hub shares, whatever make it is: `camera.look`, `camera.find`, `voice.notify` and `voice.question`.
Pictures and events come from the cameras themselves. Installed by hand: `plugin.install {path: "<checkout>/plugins/cameras"}`, then its three settings
(`setting.set {plugin: cameras, ...}`): `eyes` (the worker at home that looks), `model_url` and `model` (a model at home
that takes pictures; its own address, not that of a router that can fall back to a cloud model). `eyes` needs ffmpeg for
recordings and live views. It refuses an address that is not on a home network.

## Finding the room, telling and asking

`camera.find` looks once through the indoor cameras and says where somebody is seen, the latest motion first. A live view is
opened only on a camera that gives no snapshot and has no battery. `voice.notify` says something in that room and never listens.
`voice.question` asks, listens once in the same call, and goes on to the next room if nobody answers. The words go through the
hub's own `voice.tts` and `voice.stt`. When to use which is in the caps' help and in `skills/cameras.md`.

| Setting | |
|---|---|
| `indoor` | The cameras inside the house, by moniker or name, with commas between. **Only these are searched, and only these may listen.** A camera not named never listens; a doorbell never does, named or not |
| `person` | The name a spoken message opens with |
| `house_notes` | The owner's own words on which speaker reaches which room. Agents get them as they are; nothing here reads them. An edit is in the caps' help from the next use on, and in every answer at once |
| `silence` | Seconds to wait for somebody to start answering; 8 |

What is heard goes to the caller as words, marked as unverified, and starts nothing. The sound is not kept: `cameras.sound` is in
the manifest's `unkept`, so it is not in the journal. `speaker` is `unknown` until the voice server can tell speakers apart.

## Adding a new kind of camera

A camera is anything that serves `camera.` caps: a device behind a plugin's driver (as `plugins/ring` does), or a worker of
its own (a board that runs Rook firmware). Nothing is registered here. Serve the caps the camera really has and leave out
the rest; a camera with `camera.snapshot` alone can be looked at.

| Cap | Arguments | Answers at least |
|---|---|---|
| `camera.snapshot` | none | `address`: a JPEG, at an http address on the home network that needs no header. `at`: when it was taken |
| `camera.status` | none | what it knows of `online`, `battery`, `signal`, `doorbell` (true for one at a door) |
| `camera.live` | none | `address`: a stream other programs can open |
| `camera.events` | `since`, `until`, `kind` | `events`: `[{event, at, kind, recorded, saw}]`, newest first |
| `camera.clip` | `event` | `address`: the recording, any format ffmpeg reads |
| `voice.speak` | `text`, `voice` | `spoken`: true once it was said; else false and `stopped_by` |
| `voice.ask` | `text`, `voice`, `reply_timeout` | as `voice.speak`, and `reply_state`: `received` (with `reply: {text, via, at_ms}`), `none`, `skipped` (not said) or `error` (with `reply_error`) |

- Give an address, never the picture itself: a cap's answer is kept in the hub's journal, and footage must not be.
- Put a key for that one picture into the address if it can be guessed.
- Motion and the doorbell go on the bus as `camera.motion` and `camera.doorbell`, with `camera` (the moniker), `name`,
  `event` (a number `camera.clip` takes, or null), `at` (ISO 8601) and `saw` (`human` or whatever the camera tells, or null).
- Say in the caps' descriptions what costs battery.
- What a camera hears is not listened to, live or recorded (Bake, 27 December 2026). The one exception is `voice.ask`: after it
  has spoken, in the same call, once. Before it listens, its driver calls `camera.may_listen {camera}` at the hub and lets the
  error through. A camera at a door does not serve it. The sound is an address too: `cameras.sound` on a worker fetches it for
  `voice.stt`, and it is gone after that.
- `camera.snapshot` or `camera.live` is enough to be searched by `camera.find`. Without a speaker, leave out `voice.speak`;
  without a microphone, `voice.ask`. A camera that keeps no recordings leaves out `camera.events` and `camera.clip`.

The smallest one, a camera that has a JPEG at an address:

```python
def setup(plugin):
    plain = plugin.driver("plain-camera")

    @plain.cap("camera.snapshot", "A picture from now.", {"type": "object"})
    async def snapshot(device, args):
        return {"address": device.config["address"]}
```
