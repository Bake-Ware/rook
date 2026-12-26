"""Streams (S1 to S5): what stays open on a worker, passed on to everyone attached.

A call on a stream cap answers `stream_open` (S1). The hub then records the
stream as a hub object with a GUID and a moniker (G1), with the worker's title
and description (S3) and who opened it. Agents name streams by moniker or GUID,
never by the worker's own handle.

The worker owns the stream (S2). Everything that passes through it, output from
the worker and input from clients (with who sent it), is kept in order in the
stream's recording, numbered from 0. Clients pull: a client reads from any
position, and may wait a while for more (a hub that stops ends the wait at once,
answering as at its end). Any number of clients read at once,
each from its own position, so a late or returning client misses nothing.

A stream outlives whoever opened it (S2) and never times out (S4). It closes
only when the worker closes it or a client closes it on purpose. A closed
stream can still be read. A worker that restarted has lost the streams it had:
each heartbeat lists the streams it still has open (`open_streams`, D5), and
the hub closes the others that worker opened, as closed by the worker. Closing is journaled with who closed it (L1), and the
hub emits `stream.open` and `stream.close` (J2).

A call that is still running when its client stops waiting (Bake 13 Nov; see
`Hub.call_or_follow`) gets a stream of its own on the called worker, titled with
the cap and the worker, described with the call's why (S3). So does a call whose
result comes in pieces (brief 54), at its first piece: each piece is the stream's
next entry, in order; otherwise the stream stays empty while the call runs. When
the call ends, its reply, as the journal keeps it, is the last entry, and the hub
closes the stream on purpose (S4): the call is over. A reply that came in pieces
says how many (`parts`): the first that many entries, joined, are its result as
JSON. The stream takes no input; it is read like any other. A client that closes
it stops the call (brief 59): the call ends with `call_stopped`, saying who stopped
it and why, which becomes the stream's last entry, and its worker ends the work.

File contents are not kept (Bake, 25 December): for a cap its plugin lists as `unkept`, what
would be recorded here is only a note of how long it was, and the data itself is held aside for
whoever made the call until it has read it; unkept.py says how.

A stream with a process behind it (brief 59): a client sends the process a signal by
name (0.5's: INT, TERM, KILL, HUP, QUIT) with `stream_signal`; it goes to the worker
and is not recorded, as a resize is not. A worker that closes a stream because its
process ended says the exit code; the stream keeps it (`exit_code`), and so do the
journal's close entry and the `stream.close` event.

A client showing a stream as a terminal tells its worker the terminal's size with
a resize (`stream_resize`, Bake 13 Nov). It goes to the worker and nowhere else:
it is not input, it is not in the recording, and the hub keeps no size. When
several clients show one stream, the last resize sent wins.
"""

import asyncio
import base64
import json
import uuid

from rook_protocol import SIGNALS, encode

from . import scrub, unkept
from .errors import HubError
from .journal import iso

HUB = "hub"   # the worker column of a stream a plugin opened at the hub (brief HA2)

SCHEMA = """
CREATE TABLE IF NOT EXISTS streams (
    guid        TEXT PRIMARY KEY,
    moniker     TEXT NOT NULL UNIQUE,
    worker      TEXT NOT NULL REFERENCES workers(guid),
    handle      TEXT NOT NULL,          -- the worker's own name for it; never shown to agents
    title       TEXT NOT NULL,
    description TEXT NOT NULL,
    cap         TEXT NOT NULL,
    user        TEXT,                   -- who opened it
    token       TEXT,
    opened_at   REAL NOT NULL,
    closed_at   REAL,
    closed_by   TEXT,                   -- "worker", or the user who closed it
    exit_code   INTEGER                 -- the exit code of its process, if its worker said (brief 59)
);
CREATE INDEX IF NOT EXISTS streams_worker_handle ON streams (worker, handle);
CREATE TABLE IF NOT EXISTS stream_data (    -- the recording
    stream    TEXT NOT NULL REFERENCES streams(guid),
    position  INTEGER NOT NULL,             -- 0, 1, 2 ... in order, per stream
    at        REAL NOT NULL,
    direction TEXT NOT NULL,                -- out: from the worker; in: to the worker
    user      TEXT,                         -- who sent input
    token     TEXT,
    data      BLOB NOT NULL,
    PRIMARY KEY (stream, position)
);
CREATE TABLE IF NOT EXISTS call_streams (   -- streams that carry the reply of a long call (Bake 13 Nov)
    stream TEXT PRIMARY KEY REFERENCES streams(guid),
    call   TEXT NOT NULL                    -- the call's id
);
CREATE TABLE IF NOT EXISTS plugin_streams ( -- streams a plugin opened at the hub and writes (brief HA2)
    stream TEXT PRIMARY KEY REFERENCES streams(guid),
    plugin TEXT NOT NULL
);
"""

MAX_WAIT = 40    # seconds a read may wait for more; well under the minute MCP clients give a call


def _text(data):
    """Bytes as text for an agent: UTF-8, with any byte that is not shown as \\xNN."""
    return data.decode("utf-8", "backslashreplace")


def migrate(db):
    """A data directory made before brief 59 gains the exit_code column."""
    if "exit_code" not in {row["name"] for row in db.execute("PRAGMA table_info(streams)")}:
        db.execute("ALTER TABLE streams ADD COLUMN exit_code INTEGER")


class Streams:
    def __init__(self, hub):
        self.hub = hub
        self.passing = unkept.Passing(hub.state_dir)    # what is held to be read once and is never recorded
        self._changed = {}   # stream GUID -> an asyncio.Event set when the stream has more, or closes

    # ------------------------------------------------- from the worker's link

    def opened(self, worker, message, actor, cap):
        """A call on `cap` answered stream_open: record the stream. Returns its record."""
        hub, guid = self.hub, str(uuid.uuid4())
        with hub._lock, hub._db:
            hub._db.execute(
                "INSERT INTO streams (guid, moniker, worker, handle, title, description, cap, user, token, opened_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (guid, hub._new_moniker(guid), worker, message["stream"], message["title"], message["description"],
                 cap, actor[0], actor[1], hub.clock()))
            record = self._record(self._row(guid))
        hub.events.emit("stream.open", self._event(record, record["opened_by"]), user=actor[0], token=actor[1],
                        worker=worker)
        return record

    def received(self, worker, message):
        """stream_data from a worker: add it to the recording and wake the readers."""
        row = self._open_by_handle(worker, message["stream"])
        if row is not None:
            data = base64.b64decode(message["data"])
            if self.hub.plugins.unkept(row["cap"]) is None:
                self._append(row["guid"], "out", data, (None, None))
            else:
                self._append(row["guid"], "out", unkept.note(len(data)).encode(), (None, None), held=data)

    def closed_by_worker(self, worker, message):
        row = self._open_by_handle(worker, message["stream"])
        if row is not None:
            self._close(row, "worker", (None, None), None, message.get("exit_code"))

    def still_open(self, worker, handles):
        """A heartbeat's `open_streams` (D5): `handles` are every stream `worker` opened and still has
        open. Close the others it opened, as closed by the worker, exactly as its stream_close would: a
        worker that restarted has lost them. A long call's stream is the hub's own, and a stream on
        another worker is not this worker's, so neither is touched."""
        listed = set(handles)
        with self.hub._lock:
            rows = self.hub._db.execute(
                "SELECT * FROM streams WHERE worker = ? AND closed_at IS NULL "
                "AND guid NOT IN (SELECT stream FROM call_streams)", (worker,)).fetchall()
        for row in rows:
            if row["handle"] not in listed:
                self._close(row, "worker", (None, None), None)

    # ------------------------------------------------ a long call's stream

    def for_call(self, call_id, worker, cap, why, actor):
        """A stream to follow call `call_id` on `worker` (a worker's or device's GUID), which is still
        running. Its handle is never sent to any worker, so no worker can write to it or close it."""
        hub, guid = self.hub, str(uuid.uuid4())
        with hub._lock, hub._db:
            hub._db.execute(
                "INSERT INTO streams (guid, moniker, worker, handle, title, description, cap, user, token, opened_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (guid, hub._new_moniker(guid), worker, uuid.uuid4().hex, f"{cap} on {HUB if worker == HUB else hub._moniker(worker)}",
                 scrub.scrub(why, hub.vault), cap, actor[0], actor[1], hub.clock()))
            hub._db.execute("INSERT INTO call_streams (stream, call) VALUES (?, ?)", (guid, call_id))
            record = self._record(self._row(guid))
        hub.events.emit("stream.open", self._event(record, record["opened_by"]), user=actor[0], token=actor[1],
                        worker=worker)
        return record

    def call_ended(self, stream, reply, whole=None):
        """The call ended: `reply`, already as the journal keeps it, becomes the stream's last entry,
        and the hub closes the stream (S4). A stream already closed is left as it is: nothing is
        ever added after the hub closed it. `whole` is the reply with the file contents that `reply`
        leaves out, for whoever made the call to read once."""
        with self.hub._lock:
            row = self._row(stream)
        if row["closed_at"] is not None:
            return
        text, held = (None if r is None else json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                      for r in (reply, whole))
        self._append(stream, "out", text, (None, None), held=held)
        self._close(row, "hub", (None, None), "The call ended; its reply is the stream's last entry.")

    def piece(self, stream, data, keep=True, hold=True):
        """The next piece of a big result (brief 54), a str of its JSON text, as the stream's next entry.
        Without `keep` it is file contents: only a note is recorded, and with `hold` the piece itself is
        held for whoever made the call."""
        if keep:
            self._append(stream, "out", data.encode("utf-8"), (None, None))
        else:
            self._append(stream, "out", unkept.note(len(data)).encode(), (None, None),
                         held=data.encode("utf-8") if hold else None)

    def pieces(self, stream, parts):
        """The first `parts` entries of a long call's stream joined: a big result's JSON text (brief 54).
        Whoever made the call has it now, so nothing of it is held any longer."""
        with self.hub._lock:
            guid = self._row(stream)["guid"]
            text = b"".join(self._held(r) for r in self.hub._db.execute(
                "SELECT stream, position, data FROM stream_data WHERE stream = ? AND position < ? ORDER BY position",
                (guid, parts))).decode("utf-8")
        self.passing.drop(guid)
        return text

    def _held(self, row):
        """A recorded entry's data for a reader: what is held in its place, if anything is, or what was recorded."""
        held = self.passing.get(row["stream"], row["position"])
        return row["data"] if held is None else held

    def cut_short(self, reply_for):
        """At start: end each long call's stream still open, with `reply_for(call id)` as its last entry."""
        with self.hub._lock:
            rows = self.hub._db.execute("SELECT c.stream, c.call FROM call_streams c JOIN streams s ON s.guid = c.stream "
                                        "WHERE s.closed_at IS NULL").fetchall()
        for row in rows:
            self.call_ended(row["stream"], reply_for(row["call"]))

    # ------------------------------------------- a plugin's stream at the hub (brief HA2)

    def open_for_plugin(self, plugin, title, description, actor):
        """A stream at the hub that plugin `plugin` writes (Call.open_stream): its worker is the
        hub, and no worker or client writes to it; clients read it as any stream (S2). Kept until
        closed (S4)."""
        hub, guid = self.hub, str(uuid.uuid4())
        with hub._lock, hub._db:
            hub._db.execute(
                "INSERT INTO streams (guid, moniker, worker, handle, title, description, cap, user, token, opened_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (guid, hub._new_moniker(guid), HUB, uuid.uuid4().hex, title, description, f"plugin {plugin}",
                 actor[0], actor[1], hub.clock()))
            hub._db.execute("INSERT INTO plugin_streams (stream, plugin) VALUES (?, ?)", (guid, plugin))
            record = self._record(self._row(guid))
        hub.events.emit("stream.open", self._event(record, record["opened_by"]), user=actor[0], token=actor[1])
        return record

    def plugin_append(self, plugin, stream, data, actor):
        """The next entry of plugin `plugin`'s stream: input from `actor` when it names one, else out."""
        with self.hub._lock:
            row = self._row(stream)
        if self._plugin_of(row) != plugin:
            raise HubError("not_plugin_stream", f"Stream {row['moniker']} is not plugin {plugin}'s.",
                           "Append only to a stream the plugin opened with open_stream.")
        if row["closed_at"] is not None:
            raise HubError("stream_closed", f"Stream {row['moniker']} is closed.", "Open a new stream to go on.")
        return self._append(row["guid"], "in" if actor[0] or actor[1] else "out", data, actor)

    async def read_all(self, stream, position=0, wait=0, limit=None, **reader):
        """`read` raw, with `limit` None meaning every entry from `position` on, and a wait as long as
        asked (read waits at most MAX_WAIT seconds at a time; this waits again until it is over)."""
        until = asyncio.get_running_loop().time() + wait
        while True:
            left = max(0.0, until - asyncio.get_running_loop().time())
            got = await self.read(stream, position, min(left, MAX_WAIT), -1 if limit is None else limit, raw=True,
                                  **reader)
            if got["entries"] or not got["open"] or left <= MAX_WAIT or (self.hub._stopping is not None
                                                                         and self.hub._stopping.is_set()):
                return got

    def _plugin_of(self, row):
        """The plugin that writes stream `row`, or None for any other stream."""
        with self.hub._lock:
            found = self.hub._db.execute("SELECT plugin FROM plugin_streams WHERE stream = ?", (row["guid"],)).fetchone()
        return found["plugin"] if found else None

    def _for_plugin(self, row, what):
        """Refuse input, a resize, a signal or a close through the stream tool on a plugin's stream."""
        plugin = self._plugin_of(row)
        if plugin is not None:
            raise HubError("plugin_stream", f"Stream {row['moniker']} is written by plugin {plugin}; {what} goes "
                                            "through that plugin's caps.",
                           f"Read stream {row['moniker']} here; use plugin {plugin}'s caps (caps tool) to add to it.")

    def _call_of(self, row):
        """The id of the call whose reply stream `row` carries, or None for any other stream."""
        with self.hub._lock:
            follows = self.hub._db.execute("SELECT call FROM call_streams WHERE stream = ?", (row["guid"],)).fetchone()
        return follows["call"] if follows else None

    def _for_call(self, row):
        """Refuse input, a resize and a signal on a long call's stream: it carries the call's reply."""
        if self._call_of(row) is not None:
            raise HubError("call_stream", f"Stream {row['moniker']} carries the reply of a call; it takes no input "
                                          "and closes itself when the call ends.",
                           f"Read stream {row['moniker']} with a wait until it is no longer open; its last entry "
                           "is the call's reply. To stop the call, close the stream.")

    def _open_by_handle(self, worker, handle):
        with self.hub._lock:
            return self.hub._db.execute("SELECT * FROM streams WHERE worker = ? AND handle = ? AND closed_at IS NULL",
                                        (worker, handle)).fetchone()

    def _append(self, guid, direction, data, actor, held=None):
        """Record the stream's next entry. `held` is what whoever made the call reads in its place, once."""
        hub = self.hub
        with hub._lock, hub._db:
            position = hub._db.execute("SELECT coalesce(max(position) + 1, 0) FROM stream_data WHERE stream = ?",
                                       (guid,)).fetchone()[0]
            if held is not None:
                self.passing.hold(guid, position, held)
            hub._db.execute("INSERT INTO stream_data (stream, position, at, direction, user, token, data) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)", (guid, position, hub.clock(), direction, *actor, data))
        self._wake(guid)
        return position

    def _wake(self, guid):
        event = self._changed.pop(guid, None)
        if event is not None:
            event.set()

    def _close(self, row, closed_by, actor, why, exit_code=None):
        hub = self.hub
        ended = {} if exit_code is None else {"exit_code": exit_code}
        with hub._lock, hub._db:
            hub._db.execute("UPDATE streams SET closed_at = ?, closed_by = ?, exit_code = ? WHERE guid = ?",
                            (hub.clock(), closed_by, exit_code, row["guid"]))
            hub._journal("stream", actor, row["worker"], {"closed": row["guid"], "title": row["title"],
                                                          "closed_by": closed_by, **ended}, why=why)
            record = self._record(self._row(row["guid"]))
        hub.events.emit("stream.close", dict(self._event(record, record["closed_by"]), **ended), user=actor[0],
                        token=actor[1], worker=row["worker"])
        self._wake(row["guid"])

    # ---------------------------------------------------------- records

    def _row(self, stream):
        """A stream's row by GUID or moniker (G1). The lock is held."""
        row = self.hub._db.execute("SELECT * FROM streams WHERE guid = ? OR moniker = ?", (stream, stream)).fetchone()
        if row is None:
            raise HubError("unknown_stream", f"No stream is called {stream!r}.",
                           "List the streams and use a moniker or GUID from there.")
        return row

    def _who(self, user):
        return None if user is None else self.hub._moniker(user)

    def _record(self, row):
        hub = self.hub
        return {"guid": row["guid"], "moniker": row["moniker"], "title": row["title"],
                "description": row["description"],
                "worker": HUB if row["worker"] == HUB else hub._moniker(row["worker"]), "cap": row["cap"],
                "opened_by": self._who(row["user"]), "opened_at": iso(row["opened_at"]),
                "open": row["closed_at"] is None,
                "closed_by": row["closed_by"] if row["closed_by"] in (None, "worker", "hub") else self._who(row["closed_by"]),
                "closed_at": iso(row["closed_at"]), "exit_code": row["exit_code"]}

    def _event(self, record, by):
        return {"stream": record["guid"], "stream_moniker": record["moniker"], "title": record["title"],
                "worker_moniker": record["worker"], "by": by}

    def list(self, open=None):
        """Every stream, newest first, with its title and description (S5); `open` narrows."""
        with self.hub._lock:
            rows = self.hub._db.execute("SELECT * FROM streams ORDER BY opened_at DESC, rowid DESC").fetchall()
            records = [self._record(row) for row in rows]
        return [r for r in records if open is None or r["open"] == open]

    def search(self, query, worker=None, open=None):
        """Streams whose title, description, cap, worker or opener holds `query`, ignoring case, newest
        first (0.5's stream.search; S5). `worker` (a moniker or GUID) and `open` narrow."""
        if not isinstance(query, str) or not query:
            raise HubError("bad_message", "query is required to search.",
                           "Give the text to look for in the streams' titles and descriptions.")
        if worker is not None:
            with self.hub._lock:
                worker = self.hub._moniker(self.hub._resolve(worker)["guid"])
        query = query.casefold()
        return [r for r in self.list(open) if (worker is None or r["worker"] == worker) and query in " ".join(
            str(r[name] or "") for name in ("title", "description", "cap", "worker", "opened_by")).casefold()]

    def get(self, stream):
        with self.hub._lock:
            return self._record(self._row(stream))

    # ------------------------------------------------------ for clients

    async def read(self, stream, position=0, wait=0, limit=200, raw=False, *, user=None, token=None):
        """Entries from `position` on (at most `limit`), waiting up to `wait` seconds
        for one if there is none yet and the stream is open. Says where to read next.
        Agents get each entry as text (`out` or `in`). With `raw`, for a terminal, each
        entry's bytes come exactly as recorded, base64 in `data`, with its `direction`.
        `user` or `token` says who reads: file contents held for whoever opened the stream go once
        that reader has them, which is when it reads on from a later position, or has been given
        the end of a closed stream."""
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
            raise HubError("bad_message", f"wait {wait!r} is not a number of seconds.",
                           f"Give wait as a number from 0 to {MAX_WAIT}, or leave it out.")
        if isinstance(limit, bool) or not isinstance(limit, int) or (limit < 1 and limit != -1):
            raise HubError("bad_message", f"limit {limit!r} is not a whole number of entries.",
                           "Give limit as a whole number of 1 or more, or leave it out.")
        wait = min(wait, MAX_WAIT)
        while True:
            with self.hub._lock:
                row = self._row(stream)
                end = self.hub._db.execute("SELECT coalesce(max(position) + 1, 0) FROM stream_data WHERE stream = ?",
                                           (row["guid"],)).fetchone()[0]
                if not isinstance(position, int) or position < 0 or position > end:
                    raise HubError("bad_position", f"Stream {row['moniker']} has positions 0 to {end}; "
                                   f"{position!r} is not one of them.", f"Read from a position between 0 and {end}.")
                rows = self.hub._db.execute(
                    "SELECT * FROM stream_data WHERE stream = ? AND position >= ? ORDER BY position LIMIT ?",
                    (row["guid"], position, limit)).fetchall()
                opener = self._opened(row, user, token)
                if opener:
                    self.passing.drop(row["guid"], before=position)     # it asks for what follows: it has these
                data = [self._held(r) for r in rows]
            if rows or row["closed_at"] is not None or wait <= 0:
                break
            changed = asyncio.ensure_future(self._changed.setdefault(row["guid"], asyncio.Event()).wait())
            try:
                more = await self.hub.waiting(changed, wait)   # False: the wait is over, or the hub is stopping
            finally:
                changed.cancel()
            if not more:
                break
            wait = 0   # one wait per read
        if raw:
            entries = [{"position": r["position"], "direction": r["direction"],
                        "data": base64.b64encode(d).decode("ascii"),
                        **({"from": self._who(r["user"])} if r["direction"] == "in" else {})} for r, d in zip(rows, data)]
        else:
            entries = [{"position": r["position"], r["direction"]: _text(d),
                        **({"from": self._who(r["user"])} if r["direction"] == "in" else {})} for r, d in zip(rows, data)]
        if opener and row["closed_at"] is not None and position + len(rows) == end:
            self.passing.drop(row["guid"])                              # it has been given the end
        ended = {} if row["exit_code"] is None else {"exit_code": row["exit_code"]}   # how its process ended
        return {"stream": row["moniker"], "open": row["closed_at"] is None, "entries": entries,
                "next": rows[-1]["position"] + 1 if rows else position, **ended}

    def _opened(self, row, user, token):
        """Whether the reader is who opened stream `row`: the same token, or the same person when a
        person opened it directly. Who reads is not checked, nor recorded as a use of the token."""
        if row["token"] is not None:
            read_by = self.hub.auth._row(token) if token is not None else None
            return read_by is not None and read_by["guid"] == row["token"]
        if token is not None:
            read_by = self.hub.auth._row(token)
            return read_by is not None and read_by["owner"] == row["user"]
        return user is not None and self.hub.auth._user(user)["guid"] == row["user"]

    async def write(self, stream, text, *, user=None, token=None):
        """Send input to the worker, recorded with who sent it."""
        with self.hub._lock, self.hub._db:
            actor = self.hub.auth.actor(user, token)
            row = self._row(stream)
        if row["closed_at"] is not None:
            raise HubError("stream_closed", f"Stream {row['moniker']} is closed.",
                           "Read it to see what it did; open a new stream to go on.")
        self._for_call(row)
        self._for_plugin(row, "input")
        link = self.hub._links.get(row["worker"])
        if link is None:
            raise HubError("worker_offline", f"The worker of stream {row['moniker']} is not connected.",
                           "Wait for the worker to come back online, then write again.")
        data = text.encode("utf-8")
        message = encode({"type": "stream_data", "stream": row["handle"],
                          "data": base64.b64encode(data).decode("ascii")})
        self.hub.check_size(row["worker"], message, "The input")     # docs/protocol.md, "Sizes"
        await self._send(link, row, message, "the input", "write again")
        listed = self.hub.plugins.unkept(row["cap"]) is not None
        self._append(row["guid"], "in", unkept.note(len(data)).encode() if listed else data, actor)
        return {"written": len(data)}

    async def resize(self, stream, cols, rows, *, user=None, token=None):
        """Tell the stream's worker the size of the terminal showing it (Bake 13 Nov). Not recorded."""
        for name, value in (("cols", cols), ("rows", rows)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise HubError("bad_message", f"{name} must be a whole number of 1 or more; it is {value!r}.",
                               "Give the terminal's size in characters, such as cols 120 and rows 40.")
        with self.hub._lock, self.hub._db:
            self.hub.auth.actor(user, token)
            row = self._row(stream)
        if row["closed_at"] is not None:
            raise HubError("stream_closed", f"Stream {row['moniker']} is closed.",
                           "A closed stream draws nothing more; read it to see what it did.")
        self._for_call(row)
        self._for_plugin(row, "a resize")
        link = self.hub._links.get(row["worker"])
        if link is None:
            raise HubError("worker_offline", f"The worker of stream {row['moniker']} is not connected.",
                           "Wait for the worker to come back online, then resize again.")
        await self._send(link, row, encode({"type": "stream_resize", "stream": row["handle"], "cols": cols, "rows": rows}),
                         "the new size", "resize again")
        return {"resized": row["moniker"], "cols": cols, "rows": rows}

    async def signal(self, stream, name, *, user=None, token=None):
        """Send the process behind a stream a signal, by name (brief 59). Not recorded, as a resize is not."""
        if name not in SIGNALS:
            raise HubError("bad_message", f"signal {name!r} is not one of {', '.join(SIGNALS)}.",
                           "Give signal as INT (as Ctrl-C), TERM (ask it to end), KILL (end it), HUP or QUIT.")
        with self.hub._lock, self.hub._db:
            self.hub.auth.actor(user, token)
            row = self._row(stream)
        if row["closed_at"] is not None:
            raise HubError("stream_closed", f"Stream {row['moniker']} is closed.",
                           "Its process has ended; read the stream to see how.")
        self._for_call(row)
        self._for_plugin(row, "a signal")
        link = self.hub._links.get(row["worker"])
        if link is None:
            raise HubError("worker_offline", f"The worker of stream {row['moniker']} is not connected.",
                           "Wait for the worker to come back online, then send the signal again.")
        await self._send(link, row, encode({"type": "stream_signal", "stream": row["handle"], "signal": name}),
                         "the signal", "send it again")
        return {"signalled": row["moniker"], "signal": name}

    async def close(self, stream, why, *, user=None, token=None):
        """Close a stream on purpose: tell its worker, record who closed it. Closing a long call's
        stream stops the call (brief 59), and answers once the call has ended with that."""
        with self.hub._lock, self.hub._db:
            actor = self.hub.auth.actor(user, token)
            row = self._row(stream)
        if row["closed_at"] is not None:
            raise HubError("stream_closed", f"Stream {row['moniker']} is already closed.", "Nothing to do.")
        call = self._call_of(row)
        if call is not None:
            running = self.hub._running.get(call)
            reply = self.hub.stop_call(call, actor, f"closing stream {row['moniker']}: {why}")
            await running["ended"].wait()
            return {"closed": row["moniker"], "stopped": call, "reply": reply}
        self._for_plugin(row, "closing it")
        link = self.hub._links.get(row["worker"])
        if link is None:
            raise HubError("worker_offline", f"The worker of stream {row['moniker']} is not connected.",
                           "Wait for the worker to come back online, then close it.")
        await self._send(link, row, encode({"type": "stream_close", "stream": row["handle"]}),
                         "the close", "close it again")
        self._close(row, actor[0], actor, why)
        return {"closed": row["moniker"]}

    async def _send(self, link, row, message, what, again):
        """Hand `message` to the link of `row`'s worker. A link that closes under the send is the
        caller's `worker_disconnected`, as for a call (C3), not an EOFError out of the door."""
        try:
            await link.send(message)
        except EOFError:
            raise HubError("worker_disconnected", f"The link to the worker of stream {row['moniker']} closed "
                                                  f"before {what} was sent.",
                           f"Check whether the worker is online, then {again}.") from None
