---
description: Google Cast speakers (Google Home, Nest) as devices: speak through them, volume, what is playing.
when: you want to say something in a room through a Google speaker, or see or stop what one plays
---
# Google Cast speakers

Each is a device (`workers` lists it, driver `cast`). **Read its `note` before you speak** (`cast.status`, or `status` in
`workers`): it says where the speaker stands. In a child's room: no late notices, and nothing private.

To say something, call `voice.speak {text, worker: <the speaker's moniker>}` on worker `hub`, as for a phone. It answers
once it was said, or why not.

- `spoken: false` with a note: something is playing there. `interrupt: true` says it anyway, and that ends the music or
  show for good, so only when it matters.
- `volume` (0-100) is for this message; the old one is put back. Leave it out unless asked.
- The speaker makes a sound of its own first, and starts a second or more later (`started_after`).
- `carried_by` is the machine that handed it the sound.

| Cap, on the speaker | What it does |
|---|---|
| `cast.status` | Reachable, volume, muted, what is playing, its note. |
| `sound.set {level, step, mute}` | The volume, for good. |
| `media.play`, `media.pause`, `media.stop` | What is playing there. `stop` closes the app, or cuts off what Rook says. |

It cannot listen. To add one: `appliance.discover` on a worker of its network shows it under `_googlecast._tcp`; then
`device.add {name, driver: "cast", route: "floating", band, interval: 300, config: {id, note}}`, `id` from its `txt`. Any
worker on the band carries it; when the speaker cannot fetch the sound from one (a firewall), the next is tried.
