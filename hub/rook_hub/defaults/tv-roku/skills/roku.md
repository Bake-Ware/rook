---
description: Every cap of a Roku player or Roku TV appliance (the tv-roku plugin).
when: you drive a Roku, or one of its calls failed and you need to know why
---
# Roku (tv-roku)

Call these on the Roku's moniker (`appliance.list` gives it). Roku's control protocol (ECP) is plain
HTTP on port 8060 with no pairing; a worker on its network sends each request.

| Cap | What it does |
|---|---|
| `tv-roku.status` | On, power mode (PowerOn, DisplayOff, Ready...), channel in front, player state, name, model, whether it is a TV. A Roku that does not answer: `reachable: false`. |
| `tv-roku.app.list` | Installed channels `{id, title}`. |
| `tv-roku.app.launch` | A channel by id or by name (`YouTube`, `netflix`); `params` is its deep link, e.g. `{"contentId": "dQw4w9WgXcQ", "mediaType": "movie"}`. |
| `tv-roku.hid.key` | home, back (or escape), up, down, left, right, select (or ok, enter), info, play (play/pause), rewind, fastforward, replay, search, backspace, volumeup, volumedown, mute, channelup, channeldown; or an ECP key name (`InputHDMI2`, `FindRemote`). |
| `tv-roku.hid.type` | Text into the open text field, one character at a time; `enter` presses Enter after it. |
| `tv-roku.set_input` | A Roku TV's input: tuner, hdmi1-hdmi4, av1. |
| `tv-roku.sound.set` | `step` (+3, -2) and/or `mute` (a toggle). No volume level over ECP. |
| `tv-roku.media.play` / `pause` | Play or pause; nothing when it already is. |
| `tv-roku.media.seek` | The remote's skip, by the sign of `by`. |
| `tv-roku.power.on` | A Roku TV on, waiting until it says so, or up to `wait` s when you give one (`wait: 0` only sends); it answers in standby only with Fast TV start on (Settings > System > Power). |
| `tv-roku.power.off` | A Roku TV to standby; already off is not an error. |

The shared names `app.launch`, `hid.key`, `hid.type`, `sound.set`, `media.play`, `media.pause`,
`media.seek` and `power.off` reach the caps above.

**403.** Newer Roku OS refuses ECP until Settings > System > Advanced system settings > Control by mobile
apps > Network access is Default or Permissive. Tell the person that when a call says 403.
