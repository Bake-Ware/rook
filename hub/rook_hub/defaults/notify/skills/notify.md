---
description: Get a message to a person on the channel that reaches them (phone, Telegram, Discord): notify.send.
when: you need to tell a person something while they are not in the chat, or a job or agent asks how to reach someone
---
# Notify

`notify.send` gets a message to a person on a channel that reaches them. It is the hub's one send
service: call it instead of talking to Telegram, Discord or a phone yourself. You decide when and how
to reach someone, and can name the channel.

| Channel | How it reaches the person | What it needs |
|---|---|---|
| `phone` | `notification.post` on their device (any worker that serves it: the phone app, a desktop) | their `phone` setting: the worker's name |
| `telegram` | a direct message from the band's bot | the telegram plugin set up, and the person linked (`telegram.link`) |
| `discord` | a direct message from the band's bot | the discord plugin set up, and the person linked (`discord.link`) |
| any other | a plugin whose plugin.json `provides` `notify.channel.send` (named by the plugin) | that plugin |

## Calling it

```
notify.send {text: "The backup finished.", to: "bake"}
notify.send {text: "Dinner is ready", to: "kid", channel: phone, title: Home}
notify.send {text: "Deploy is waiting on you", channel: all}      # every channel the owner has
```

- `to` is a person's name; blank reaches the hub's owner (its first person).
- Without `channel` the channels are tried in the person's own order (their `reach` setting), else
  the hub's (`channels`), and the first that works takes it. `channel: all` sends on every channel
  that works.
- The result lists `sent` (`{to, channel}`) and `errors` (why a channel didn't go). If nothing went
  anywhere the call fails with those reasons.
- Every channel call runs as you.

`notify.channels {to}` shows the order and, per channel, whether it is installed and can reach that
person now (linked, connected).

## Settings

| Setting | Where | Meaning |
|---|---|---|
| `channels` | hub | the order for people who haven't set one (blank: phone, then every installed channel) |
| `reach` | person | their own order, such as `["telegram", "phone"]` |
| `phone` | person | their phone's worker name |

A person sets their own with `setting.set {plugin: notify, key: phone, value: pixel}`.
