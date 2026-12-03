---
description: Every cap of an LG webOS TV appliance (the tv plugin), its pairing and Wake-on-LAN.
when: you drive an LG TV, or one of its calls failed and you need to know why
---
# LG webOS TVs (tv)

Call these on the TV's moniker (`appliance.list` gives it). Each goes to the TV through a worker on its
network. A TV that is off answers `tv.status` with `on: false`, never an error.

| Cap | What it does |
|---|---|
| `tv.status` | On/off, power state, app in front, volume, mute, sound output, model, Wake-on-LAN switch and MACs. |
| `tv.app.list` | Installed apps `{id, title}`. |
| `tv.inputs` | External inputs (HDMI...). |
| `tv.app.launch` | An app by id or by name as people say it (`youtube`, `disney plus`), with launch `params` (a YouTube video: `{"contentTarget": "https://www.youtube.com/tv?v=<id>"}`). |
| `tv.set_input` | Switch to an input by id or label (`HDMI 1`). |
| `tv.notification.post` | A toast on the screen (`title: text`). |
| `tv.sound.set` | `level` 0-100, or `step` (+3, -2), and/or `mute`. Says so when the sound goes to a soundbar the TV's volume may not reach. |
| `tv.media.play` / `pause` / `stop` | The current app's playback. |
| `tv.media.seek` | The remote's skip: forward when `by` is blank or positive, back when negative. |
| `tv.hid.key` | A remote button: home, back (or escape), up, down, left, right, enter (or ok), menu, exit, info, red/green/yellow/blue, play, pause, stop, rewind, fastforward, volumeup, volumedown, mute, channelup, channeldown, 0-9. |
| `tv.hid.type` | Text into the field open on the TV (a search box). `replace` clears it first, `enter` submits, `app` types only if that app is in front. |
| `tv.app.open_url` | An http(s) URL in the TV's browser. |
| `tv.screen.capture` | What the TV shows, as a JPEG `{data, mime, name}`. Protected video may be black. |
| `tv.screen.off` / `tv.screen.on` | Just the panel; sound keeps playing. |
| `tv.power.off` | Off. Already off is not an error. |
| `tv.power.on` | Wake-on-LAN, then waits for it to answer, waking it again meanwhile: until it is on, or up to `wait` s when you give one (`wait: 0` only sends). Needs a MAC (the TV's `mac` setting, or learned by `tv.status` while it was on) and the TV's "Turn on via Wi-Fi" setting. |
| `tv.power.toggle` | A remote's power button: off when on, else on as `tv.power.on`. |
| `tv.pair` | Pair again (a TV that forgot its key): someone accepts the prompt on the TV; it waits until the TV answers (accepted or refused), or up to `timeout` s when you give one. The key goes to the vault. |

The shared names `notification.post`, `app.launch`, `sound.set`, `media.play`, `media.pause`,
`media.stop`, `media.seek`, `hid.key`, `hid.type`, `screen.on`, `screen.capture` and `power.off` reach
the caps above.

**Pairing.** The first time, someone has to accept an "allow this device?" prompt on the TV with its
remote. `appliance.add` does it at onboarding; `tv.pair` does it again later. Always tell the person to
watch the TV before you start it.

**Wake-on-LAN.** LG TVs wake only on the interface they use (usually Wi-Fi), and only with "Turn on via
Wi-Fi" (Settings > General > Devices > TV Management) on. The worker that carries the call must be on the
TV's network.
