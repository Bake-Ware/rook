"""File contents are not kept at the hub (Bake, 25 Dec 2026; unkept.py). A real hub with the door and a real worker
(test_big_results.Band): what a read gives its caller is whole, and is nowhere in hub.db afterwards, nor left in
<data>/passing; the entry says so and keeps the rest; an error, and every cap not listed, is kept as ever."""

import asyncio
import base64
import hashlib
import json
import random

import pytest
from helpers import eventually
from rook_hub import Hub, journal, unkept
from rook_hub.errors import HubError
from rook_hub.plugins import read_manifest
from rook_worker import PIECE
from test_big_results import Band
from test_default_plugins import DEFAULTS
from test_door import tool

MARK = b"KEEPMENOT"          # nine bytes, so its base64 is the same wherever it stands in a file made of it
MARKS = (MARK, base64.b64encode(MARK))

PEEK = '''
import asyncio
from rook_worker import Cap, Text

async def tail(args):
    return {"text": args["text"], "more": 1}

async def odd(args):
    return [args["text"]]

async def slow(args):
    await asyncio.sleep(args["sleep"])
    return {"text": args["text"], "more": 1}

async def endless(args):
    async def pieces():
        yield args["text"] * 300_000
        await asyncio.Event().wait()
    return {"text": Text(pieces())}

async def opened(args, stream):
    async def go():
        await stream.send(args["text"])
        await stream.send(b"heard " + await stream.read())
        await stream.close()
    asyncio.create_task(go())
    return {"title": "a file", "description": "a listed cap's stream"}

CAPS = {
    "peek.tail": Cap("Give text back; listed.", {"type": "object"}, tail),
    "peek.odd": Cap("Give it back in another shape than it is listed with.", {"type": "object"}, odd),
    "peek.slow": Cap("Give text back after a while; listed.", {"type": "object"}, slow),
    "peek.endless": Cap("Start giving text back and never end; listed.", {"type": "object"}, endless),
    "peek.plain": Cap("Give text back; not listed.", {"type": "object"}, tail),
    "peek.open": Cap("A stream of text; listed.", {"type": "object"}, opened, opens_stream=True),
}
'''


class Reads(Band):
    async def __aenter__(self):
        await super().__aenter__()
        folder = self.tmp_path / "peek"
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps({
            "name": "peek", "version": "1.0.0", "worker": {"python": {"module": "worker.py"}},
            "unkept": {"peek.tail": "text", "peek.odd": "text", "peek.slow": "text", "peek.endless": "text",
                       "peek.open": "stream"}}))
        (folder / "worker.py").write_text(PEEK)
        self.hub.plugins.install(folder, {"user": self.alice, "token": None})
        await eventually(lambda: "peek.open" in {c["name"] for c in self.hub.get_worker(self.moniker)["caps"] or []})
        return self

    def nowhere(self, marks=MARKS):
        """None of the marks is in the database's files, and nothing is held any more."""
        for path in self.hub.state_dir.glob("hub.db*"):
            data = path.read_bytes()
            assert not [m for m in marks if m in data], path
        assert self.held() == []

    def held(self):
        return [p for p in self.hub.streams.passing.root.rglob("*") if p.is_file()]


def go(body, tmp_path):
    async def run():
        async with Reads(tmp_path) as band:
            await body(band)
    asyncio.run(asyncio.wait_for(run(), 120))


def test_a_small_read_leaves_its_entry_and_not_its_contents(tmp_path):
    async def body(band):
        path = tmp_path / "small.txt"
        path.write_bytes(MARK * 50)
        for cap, args, field in (("file.read", {}, "content"), ("file.read", {"encoding": "base64"}, "content"),
                                 ("file.bytes", {}, "data"), ("file.file.read", {}, "content")):
            failed, got = await band.call(cap, path=str(path), **args)
            whole = MARK * 50 if field == "content" and not args else base64.b64encode(MARK * 50)
            assert not failed and got[field] == whole.decode()
            [entry] = journal.read(band.hub, kind="call", limit=1)
            assert entry["cap"] == cap.replace("file.file", "file") and entry["why"] == "a test of big results"
            assert entry["worker"] == band.moniker and entry["user"] and entry["token"]
            assert entry["result"]["result"] == dict(got, **{field: f"(file contents, not kept: {len(whole):,} long)"})
            assert entry["result"]["result"]["size"] == 450
            if cap != "file.bytes":
                assert entry["result"]["result"]["sha256"] == hashlib.sha256(MARK * 50).hexdigest()
        assert len(journal.read(band.hub, text="a test of big results", cap="file.read")) == 3   # found by its why
        band.nowhere()

        # A whole read says its hash; a part of a file has none.
        for args in ({"offset": 1}, {"max_bytes": 5}):
            assert "sha256" not in (await band.call("file.read", path=str(path), **args))[1]

        # An error is kept whole. So is what is not listed, contents or not.
        failed, said = await band.call("file.read", path=str(tmp_path / "gone"))
        assert failed and band.journaled("file.read")["result"]["message"] in str(said)
        assert str(tmp_path / "gone") in str(said)
        await band.call("shell.exec", argv=["cat", str(path)])
        assert band.journaled("shell.exec")["result"]["result"]["stdout"] == (MARK * 50).decode()
        await band.call("peek.plain", text="plain words")
        assert band.journaled("peek.plain")["result"]["result"] == {"text": "plain words", "more": 1}
        # Listed, and not of the shape it was listed with: none of it is kept.
        assert (await band.call("peek.odd", text="odd words"))[1] == ["odd words"]
        assert "odd words" not in json.dumps(band.journaled("peek.odd")["result"])
    go(body, tmp_path)


def test_a_big_read_is_held_until_it_is_read_and_then_gone(tmp_path):
    async def body(band):
        path = tmp_path / "big.bin"
        path.write_bytes(MARK * 300_000)
        result, reply, parts, _ = await band.big("file.read", path=str(path), encoding="base64")
        assert base64.b64decode(result["content"]) == MARK * 300_000 and parts == 4
        band.nowhere()
        kept = band.journaled("file.read")["result"]
        assert kept["parts"] == parts and kept["stream"] == reply["stream"]
        assert kept["result"] == {"content": "(file contents, not kept: 3,600,000 long)", "encoding": "base64", "size": 2_700_000,
                                  "sha256": hashlib.sha256(MARK * 300_000).hexdigest()}
        # Read again, the stream says what was there.
        entries = await band.follow(reply["stream"])
        assert len(entries) == parts + 1 and all("not kept" in e["out"] for e in entries)
        assert sum(int(e["out"].split(": ")[1].split()[0].replace(",", "")) for e in entries[:-1]) >= 3_600_000

        # Someone else who looks at it as it goes takes nothing from the caller.
        _, answer = await band.call("file.read", path=str(path))
        await eventually(lambda: not band.hub.streams.get(answer["stream"])["open"])
        assert band.held()
        assert band.hub.streams.passing.root.stat().st_mode & 0o777 == 0o700
        bob = band.hub.auth.create_user("Bob", "a password")["guid"]
        await band.hub.streams.read(answer["stream"], 0, 0, -1, user=bob)
        text = json.loads("".join(e["out"] for e in (await band.follow(answer["stream"]))[:-1]))["content"]
        assert text == (MARK * 300_000).decode()
        band.nowhere()

        # One that the hub itself joins, for a plugin or a device.
        got = await band.hub.call(band.moniker, "file.read", {"path": str(path)}, "joined", user=band.alice)
        assert band.hub.joined(got)["size"] == 2_700_000
        band.nowhere()
        # A big result that is not listed stays on its stream.
        _, reply, _, _ = await band.big("big.slow", sleep=0, rows=60_000)
        assert "row 59999" in (await band.follow(reply["stream"]))[-2]["out"]
    go(body, tmp_path)


def test_a_long_read_a_listed_stream_and_a_job(tmp_path):
    async def body(band):
        mark = MARK.decode()
        # A call that outlasts its client's wait: the caller reads the reply off the stream, once.
        reply = asyncio.ensure_future(band.hub.call(band.moniker, "peek.slow", {"sleep": 0.5, "text": mark}, "slow",
                                                    token=band.agent, call_id="c" * 32))
        await eventually(lambda: "c" * 32 in band.hub._running and band.hub._running["c" * 32]["worker"])
        stream = band.hub._follow("c" * 32, band.hub._running["c" * 32])["moniker"]
        await reply
        assert len(band.held()) == 1
        [last] = await band.follow(stream)
        assert json.loads(last["out"])["result"] == {"text": mark, "more": 1}
        assert "not kept" in (await band.follow(stream))[0]["out"]
        band.nowhere()

        # A stream a listed cap opens: its output is read once, what was typed into it is not kept either.
        _, opened = await band.call("peek.open", text=mark * 3)
        failed, first = await tool(band.door, "stream", action="read", stream=opened["stream"], wait=5)
        assert not failed and first["entries"][0]["out"] == mark * 3
        await tool(band.door, "stream", action="write", stream=opened["stream"], text=mark)
        rest = []
        while not rest or "out" not in rest[-1]:
            failed, more = await tool(band.door, "stream", action="read", stream=opened["stream"], wait=5,
                                      **{"from": 1 + len(rest)})
            rest += more["entries"]
        assert rest[-1]["out"] == f"heard {mark}" and rest[0]["in"].startswith("(file contents, not kept: 9 long")
        await eventually(lambda: not band.hub.streams.get(opened["stream"])["open"])
        assert all("not kept" in (e.get("out") or e["in"]) for e in (await band.follow(opened["stream"]))[:2])
        band.nowhere()

        # A job's run: neither its entry nor the event that says it ended keeps them, small or big.
        for size in (10, 200_000):
            (tmp_path / "job.txt").write_bytes(MARK * size)
            actor = {"user": band.alice, "token": None}
            made = await band.hub.call("hub", "job.create", {"title": f"read {size}", "match": {"event": f"go.{size}"},
                                       "call": {"worker": band.moniker, "cap": "file.read",
                                                "args": {"path": str(tmp_path / "job.txt")}}}, "a job", **actor)
            assert made["type"] == "result", made
            band.hub.events.emit(f"go.{size}", {}, user=band.alice)
            await eventually(lambda: [e for e in journal.read(band.hub, kind="event", job=made["result"]["job"]["guid"])
                                      if e["result"]["event"] == "job.success"])
            [ran] = journal.read(band.hub, kind="job", job=made["result"]["job"]["guid"])
            assert ran["result"]["result"]["size"] == 9 * size and "not kept" in ran["result"]["result"]["content"]
        band.nowhere()
    go(body, tmp_path)


def test_a_read_that_fails_or_that_the_hub_does_not_outlive(tmp_path):
    async def body(band):
        # Stopped half-way: what had come of it goes, and the reply says who stopped it.
        _, answer = await band.call("peek.endless", text=MARK.decode())
        assert band.held()
        failed, closed = await tool(band.door, "stream", action="close", stream=answer["stream"], why="enough of it")
        assert not failed and closed["reply"]["code"] == "call_stopped"
        assert band.journaled("peek.endless")["result"]["code"] == "call_stopped"
        assert json.loads((await band.follow(answer["stream"]))[-1]["out"])["code"] == "call_stopped"
        band.nowhere()

        # Never read, it is held no longer than the hub runs.
        (tmp_path / "big.txt").write_bytes(MARK * 300_000)
        _, answer = await band.call("file.read", path=str(tmp_path / "big.txt"))
        await eventually(lambda: not band.hub.streams.get(answer["stream"])["open"])
        assert band.held()
        await band.hub.stop_serving()
        await band.hub.serve("127.0.0.1", 0)
        band.nowhere()
    go(body, tmp_path)


def test_which_caps_are_listed_is_said_and_is_only_these(tmp_path):
    """Bake's yes is for file contents (25 Dec 2026), and a cap listed anywhere in this repository is one of these. The one
    that is no file is the sound of an answer to a question asked aloud: camera sound never reaches the journal (27 Dec 2026)."""
    listed = {}
    for manifest in [*DEFAULTS.glob("*/plugin.json"), *(DEFAULTS.parents[2] / "plugins").glob("*/plugin.json")]:
        listed.update(json.loads(manifest.read_text("utf-8")).get("unkept", {}))
    assert listed == {"file.read": "content", "file.bytes": "data", "cameras.sound": "audio"}

    hub = Hub(tmp_path / "hub", vault_key=b"k" * 32)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    hub.plugins.install(DEFAULTS / "file", {"user": alice, "token": None})
    assert hub.plugins.get("file")["unkept"] == ["file.bytes", "file.read"]
    assert hub.plugins.unkept("file.stat") is None and hub.plugins.unkept("shell.exec") is None
    hub.close()

    folder = tmp_path / "bad"
    folder.mkdir()
    for wrong in (["bad.read"], {"file.read": "content"}, {"bad.read": ""}, {"bad.read": 1}, {"bad": "x"}):
        (folder / "plugin.json").write_text(json.dumps({"name": "bad", "version": "1", "unkept": wrong}))
        with pytest.raises(HubError) as refused:
            read_manifest(folder)
        assert "unkept must be" in refused.value.message["message"]


def test_the_other_fields_of_a_big_result_are_found_wherever_it_is_cut():
    chance = random.Random(5)
    for turn in range(400):
        text = "".join(chance.choice('ab"\\\n\u00e9{}:,') for _ in range(chance.randrange(30)))
        result = {"a": 'say "content":"x"', "content": text, "size": 3, "z": ["\\"]}
        if turn % 3 == 0:
            result = {"content": text}
        whole = json.dumps(result, ensure_ascii=False)
        pieces, at = unkept.Pieces("content"), 0
        while at < len(whole):
            step = chance.randrange(0, 7)
            pieces.add(whole[at:at + step])
            at += step
        assert pieces.others() == dict(result, content="")
        assert pieces.count == len(json.dumps(text, ensure_ascii=False)) - 2
    cut = unkept.Pieces("content")
    cut.add('{"content":"half a fi')
    assert cut.others() == {} and cut.count == 9
    other = unkept.Pieces("content")            # not of that shape, and too big to remember
    for _ in range(3):
        other.add("x" * PIECE)
    assert other.others() == {} and other.count == 3 * PIECE
