# cameras

What every camera on a hub shares, whatever make it is. `camera.look` is here; pictures and events come from the cameras
themselves. Installed by hand: `plugin.install {path: "<checkout>/plugins/cameras"}`, then its three settings
(`setting.set {plugin: cameras, ...}`): `eyes` (the worker at home that looks), `model_url` and `model` (a model at home
that takes pictures; its own address, not that of a router that can fall back to a cloud model). `eyes` needs ffmpeg for
recordings. It refuses an address that is not on a home network.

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

- Give an address, never the picture itself: a cap's answer is kept in the hub's journal, and footage must not be.
- Put a key for that one picture into the address if it can be guessed.
- Motion and the doorbell go on the bus as `camera.motion` and `camera.doorbell`, with `camera` (the moniker), `name`,
  `event` (a number `camera.clip` takes, or null), `at` (ISO 8601) and `saw` (`human` or whatever the camera tells, or null).
- Say in the caps' descriptions what costs battery.
- What a camera hears is not listened to, live or recorded (Bake, 27 December 2026).

The smallest one, a camera that has a JPEG at an address:

```python
def setup(plugin):
    plain = plugin.driver("plain-camera")

    @plain.cap("camera.snapshot", "A picture from now.", {"type": "object"})
    async def snapshot(device, args):
        return {"address": device.config["address"]}
```
