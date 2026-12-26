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
- What the family says to him can't be read here, and he can't be unmuted from here: a tap does that.
