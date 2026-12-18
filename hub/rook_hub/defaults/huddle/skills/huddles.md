---
description: Huddles: group threads where people and agents in roles work something out (start, post, read, close).
when: someone asks for a huddle, or to talk something through with other agents in roles, or names a huddle by its id
---
# Huddles

A **huddle** is a group thread where people and agents in roles work something out: release notes with
the writer and QA, a design question with the lead and the PM. It is a stream kept for good: everything
said stays readable. All of it is caps on worker `hub`.

```
huddle.start title="Release notes for 0.5" roles=[writer, qa] project=rook
huddle.post huddle=<id> text="Draft is up; @qa can you check the install steps?"
huddle.read huddle=<id> after=0        → {events, next, closed}; pass next back
huddle.close huddle=<id>
```

- `roles` are agent names. A post that names one (`@qa`), or `@all`, also goes to those agents
  (`agent.chat.send`), sent as you, so they act with no more than you may. The reply says who was told
  (`told`) and who could not be (`not_told`, with why). On a hub where no plugin serves `agent.chat.send`,
  no agent takes messages: every named role is in `not_told`, and the post still stands for people to read.
- `huddle.list`, `huddle.get` and `huddle.search` find huddles. A huddle's id is `r_` and 16 hex digits;
  a huddle from the live band keeps the id it had there.
- `huddle.read` gives the thread's events `{seq, at, type, by, data}`: `text` (a post) and `status`
  (opened, closed, and the 0.4 posts carried over, which keep `kind04` and `data04`). `wait` holds an empty
  read that many seconds. The stream tool reads the same thread raw.

There are no chairs, pins or votes. Work lands by sign-off on its task.
