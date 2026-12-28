---
description: Lucky, the children's talking desk cat, as a device: speak through him, find him, a song, his state.
when: someone wants Lucky the cat to say, sing or do something, or he is lost
---
# Lucky

Lucky is a small talking cat on a desk; small children talk with him. Call his caps on his device's
moniker (`workers` lists it, driver `lucky`).

| Cap | What it does |
|---|---|
| `lucky.say {text, first, at_night}` | He says it out loud, at most 300 characters, after a `bell` or a `meow` if asked. He waits for his turn. The answer comes once it has sounded: `sounded: true`. If not, the error says why: offline since when, muted, tapped, busy, quiet hours. |
| `lucky.find {minutes, stop, at_night}` | He is lost: he calls out every 15 seconds until somebody taps him or says stop. If he is offline he begins when he is back, for up to 3 hours. |
| `lucky.play {song, stop, at_night}` | One of his songs by its title, or stop. |
| `lucky.set {volume, state}` | Volume 0 to 100 (he never goes below 30), `asleep` or `awake`. |
| `lucky.status` | How he is, and his songs. |

- Children hear every word. Write short, warm, simple sentences; nothing sad, frightening or secret. His word filter
  refuses rude words, phone numbers and anything that spoils Santa.
- An error of `tapped` means that somebody is with him: don't repeat it on your own.
- In his quiet hours (the night) he keeps silent. `at_night: true` is for when a person asks for it, or he is lost.
- He tells a child who asks that a grown-up had him say it through Rook.
- When somebody tells him that they want to die, are being hurt or are in danger, he sends the talk to the owner's phone
  (channel `urgent`: it rings) and by mail, on his own. The hub keeps none of it, and you can't read it here. In
  `lucky.status`, `alerts_waiting` is how many have not arrived everywhere yet; `alerts_phone_ok` and
  `alerts_mail_ok` say whether each way worked the last time. More than 0 for longer than a few minutes, or false: tell
  the owner. Their notify setting `phone` says which phone rings. A new key: `lucky.pair` with `which: alert`.
- When somebody asks him, he can work one TV, the worker in this plugin's setting `tv` (`setting.set`; blank: none): on,
  off, louder, quieter, pause, play, home, back, open an app that TV lists, and look for a title on YouTube or Disney+. Each is in
  the journal with a why that begins "Asked of Lucky". `lucky.status` has `tv_on` (the part is on at his side) and
  `tv_ok` (whether the TV answered the last time). His key for it: `lucky.pair` with `which: tv`.
- What the family says to him can't be read here, and he can't be unmuted from here: a tap does that.
