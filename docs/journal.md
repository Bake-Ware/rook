# The journal

One flat table at the hub, `journal`, holds what happened (L1): calls, job runs, auth events, band changes, events on the bus, closed streams, and plugin worker parts a worker failed to load. Agents read it with the MCP door's `journal` tool and people on the Data page (L2). Each entry is written scrubbed of vault values and known secret shapes (L4), and `journal.redact` takes a value out of every entry afterwards (L5).

## An entry

| Field | Meaning |
|---|---|
| `at` | When it was written, in seconds. For a call or a job run, when the call **started** (see below); for everything else, when it happened. |
| `kind` | `call`, `job` (a job's run, J8), `auth`, `band`, `event`, `stream` (a stream closed) or `plugin` (a worker part that failed to load). |
| `user`, `token` | Who acted: the user, and the token they acted through, if any (L1). Empty for what the hub does by itself. |
| `worker` | The worker, device or `hub` it concerns. |
| `cap`, `why` | For a call: the cap and the caller's why. For a closed stream: why it was closed. |
| `job`, `run` | For a job's run: the job and the run ID its chain shares (J5). |
| `result` | JSON. For a call: its reply (below). For the other kinds: what happened. |

## Calls: written when they start, completed when they end

A call's entry (kind `call` or `job`) is written as the call starts, with the result `{"type": "running", "id": <call id>}`, so a reader can tell a call that is still running from one that has finished. If the client stopped waiting and was given a stream to follow (Bake 13 Nov), the running result also names that `stream`. When the call ends, the same entry holds its reply: `{"type": "result", "id", "result"}`, `{"type": "error", "id", "code", "message", "next"}` or, for a cap that opens a stream, `{"type": "stream_open", ...}`. So `at` is when the call started, not when it ended.

A call that was running when the hub stopped is ended when a hub next takes over the data directory: its result becomes the error `hub_restarted`, saying what to try next (C3), and so does the last entry of its stream if it had one. An entry that has ended is never changed again by the call it records.

## File contents

Bake, 25 December 2026, asked whether file contents should stay out of the journal: "Yeah, make that change." A plugin lists the caps whose results are file contents (`unkept` in its manifest, `docs/plugins.md`); today they are `file.read` and `file.bytes`, and one that is no file, `cameras.sound`: the sound of an answer to a question asked aloud, since camera sound never reaches the journal (27 December 2026). And `plugin.list` shows them. Such a call has its entry as any other has, with who, when, the worker, the cap, the why and how it ended, and with the contents left out:

`{"type": "result", "id": ..., "result": {"content": "(file contents, not kept: 1,234 long)", "encoding": "utf-8", "size": 1234, "sha256": ...}}`

An error is kept whole. A result that comes in pieces, a reply read off a stream, and a stream that a listed cap opens are treated the same: the stream's own record says only how long each entry was. The event that says a job ended leaves them out too. The arguments of a call, and so what `file.write` is given, have never been in the journal.

Whoever made the call gets all of it. What it has to read off a stream is held for it in a file under `<data>/passing`, never in the database, and deleted once it has been read: when that reader asks for what follows, or has been given the end. Read a second time, the stream says what was there; call again for the contents. What came of a call that failed or was stopped is deleted at once, a job's run holds nothing, and whatever nobody read is deleted when the hub next starts. The folder is in no backup.

Entries written before this are as they were.
