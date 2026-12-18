"""Huddles and whiteboards on Rook Core (cutover brief P3): the live band's `huddle` and `whiteboard`
plugins as built-ins, with live's caps and arguments, and their importers from a copy of the live hub.

Everything runs on a real hub in this process; callers are a person (Alice, acting directly) and an
agent at the door (a token of hers). The live copy here is made up: the live hub's tables, with
invented rows.

1. huddle.start, post, read (cursor, limit, wait), close, list, get, search, as live answers them.
2. @role and @all: with no plugin serving agent.chat.send (core has none), every role named is in not_told,
   saying so, and the post stands; no one is named twice. (The house agent told: the Rookie repo's tests/test_huddle_house.py.)
3. whiteboard.read, write (text, append), clear; by names the writer; a first write checks the task
   or project with the workbench's task.get / project.get (the tasks plugin, P1).
4. The importers: counts in and out, the same events at the same seqs, the live ids kept, and a
   second run that changes nothing.
"""

import asyncio
import importlib.util
import json
import sqlite3

import pytest

from rook_hub import Hub, records
from rook_hub.library import Call


class Rig:
    def __init__(self, tmp_path):
        self.hub = Hub(tmp_path / "hub")
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        self.agent = self.hub.auth.mint("agent", user=self.alice)

    async def call(self, cap, args, as_agent=False):
        who = {"token": self.agent} if as_agent else {"user": self.alice}
        reply = await self.hub.call("hub", cap, args, "a test of huddles and whiteboards", **who)
        if reply["type"] == "error":
            raise AssertionError(reply)
        return reply["result"]

    async def fails(self, cap, args):
        reply = await self.hub.call("hub", cap, args, "a test of what is refused", user=self.alice)
        assert reply["type"] == "error", reply
        return reply

    def importer(self, plugin):
        path = self.hub.plugins.declared[plugin].folder / "import05.py"      # the installed copy, as I1 finds it
        spec = importlib.util.spec_from_file_location(f"test_import05_{plugin}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        system = self.hub.auth.system
        return lambda live, dry_run, ids: module.run(Call(self.hub, plugin, {"user": system, "token": None}, system,
                                                          None), live, dry_run, ids)


FIELDS = {"id", "created", "updated", "archived", "creator", "person", "title", "roles", "project", "stream", "state"}


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    yield rig
    rig.hub.close()


def test_huddles(rig):
    asyncio.run(huddles(rig))


async def huddles(rig):
    started = await rig.call("huddle.start", {"title": "  Release   notes ", "roles": ["house", "qa", "qa"],
                                              "project": "r_0123456789abcdef"}, as_agent=True)
    hid = started["huddle"]
    assert hid.startswith("r_") and len(hid) == 18
    assert started["title"] == "Release notes" and started["roles"] == ["house", "qa"]
    assert started["project"] == "r_0123456789abcdef" and started["stream"]

    posted = await rig.call("huddle.post", {"huddle": hid, "text": "Draft is up; @qa @house can you check? @nobody"})
    assert posted["seq"] == 2 and posted["told"] == [] and list(posted["not_told"]) == ["qa", "house"]
    assert posted["not_told"]["qa"] == ("No agent takes messages on this hub: no plugin serves agent.chat.send, "
                                        "so @qa was not told. The post is in the huddle.")
    everyone = await rig.call("huddle.post", {"huddle": hid, "text": "@all look"}, as_agent=True)
    assert everyone["told"] == [] and list(everyone["not_told"]) == ["house", "qa"]
    plain = await rig.call("huddle.post", {"huddle": hid, "text": "x" * 20000})      # no length cap of ours
    assert plain["told"] == [] and plain["not_told"] == {}

    got = await rig.call("huddle.read", {"huddle": hid})
    assert [e["seq"] for e in got["events"]] == [1, 2, 3, 4] and got["next"] == 4 and got["closed"] is False
    assert got["title"] == "Release notes" and got["roles"] == ["house", "qa"] and got["state"] == "open"
    opened, first, second = got["events"][:3]
    assert opened["type"] == "status" and opened["by"] == "huddle" and "opened the huddle with house, qa" in opened["data"]["text"]
    assert first["type"] == "text" and first["by"] == "person:Alice" and first["data"]["mentions"] == ["qa", "house"]
    assert second["by"].startswith("agent:") and second["data"] == {"text": "@all look", "mentions": ["house", "qa"]}
    some = await rig.call("huddle.read", {"huddle": hid, "after": 1, "limit": 2})
    assert [e["seq"] for e in some["events"]] == [2, 3] and some["next"] == 3
    waited = asyncio.ensure_future(rig.call("huddle.read", {"huddle": hid, "after": 4, "wait": 5}))
    await asyncio.sleep(0.2)
    assert not waited.done()
    await rig.call("huddle.post", {"huddle": hid, "text": "one more"})
    assert [e["data"]["text"] for e in (await asyncio.wait_for(waited, 5))["events"]] == ["one more"]

    # The record caps live generated: list, get, search.
    other = (await rig.call("huddle.start", {"title": "Design question"}))["huddle"]
    one = await rig.call("huddle.get", {"id": hid})
    assert set(one) == FIELDS                                                         # live's fields, no more
    assert one["id"] == hid and one["title"] == "Release notes" and one["state"] == "open"
    assert one["creator"].startswith("agent:") and one["person"] == "Alice" and one["stream"] == started["stream"]
    guid = next(r["guid"] for r in records.search(rig.hub, type="huddle.huddle") if r["body"]["id"] == hid)
    assert (await rig.call("huddle.get", {"id": guid}))["id"] == hid                 # its GUID works too
    assert [h["id"] for h in await rig.call("huddle.list", {})] == [other, hid]
    assert [h["id"] for h in await rig.call("huddle.list", {"order": "created"})] == [hid, other]
    assert [h["id"] for h in await rig.call("huddle.list", {"where": {"project": "r_0123456789abcdef"}})] == [hid]
    assert [h["id"] for h in await rig.call("huddle.list", {"limit": 1, "offset": 1})] == [hid]
    assert await rig.call("huddle.list", {"archived": True}) == []
    assert [h["id"] for h in await rig.call("huddle.search", {"query": "release NOTES"})] == [hid]
    assert await rig.call("huddle.search", {"query": "release design"}) == []

    # Close: anyone (Core has no owner role); the thread stays readable, a post is refused.
    assert await rig.call("huddle.close", {"huddle": hid}, as_agent=True) == {"huddle": hid, "state": "closed"}
    assert await rig.call("huddle.close", {"huddle": hid}) == {"huddle": hid, "state": "closed"}
    shut = await rig.call("huddle.read", {"huddle": hid, "after": 5, "wait": 30})         # no wait on a closed one
    assert shut["closed"] is True and shut["state"] == "closed"
    assert shut["events"][-1]["type"] == "status" and shut["events"][-1]["data"] == {"state": "closed"}
    assert (await rig.fails("huddle.post", {"huddle": hid, "text": "late"}))["code"] == "huddle_closed"
    assert [h["id"] for h in await rig.call("huddle.list", {"where": {"state": "open"}})] == [other]

    # What is refused, saying what to do.
    assert (await rig.fails("huddle.post", {"huddle": "r_ffffffffffffffff", "text": "hi"}))["code"] == "unknown_huddle"
    assert (await rig.fails("huddle.start", {"title": " "}))["code"] == "bad_message"
    assert (await rig.fails("huddle.start", {"title": "t", "roles": ["Not A Role"]}))["code"] == "bad_message"

    # The stream tool lists the thread (its worker is the hub) and refuses to add to it.
    listed = {s["moniker"]: s for s in rig.hub.streams.list()}
    assert listed[started["stream"]]["worker"] == "hub" and listed[started["stream"]]["title"] == "Release notes"
    refused = None
    try:
        await rig.hub.streams.write(started["stream"], "sneaked in", user=rig.alice)
    except Exception as e:
        refused = e.message["code"]
    assert refused == "plugin_stream"


def test_whiteboards(rig):
    asyncio.run(whiteboards(rig))


async def whiteboards(rig):
    a = (await rig.call("task.create", {"title": "Weed the beds"}))["id"]            # the workbench's tasks (P1)
    c = (await rig.call("task.create", {"title": "Mulch"}))["id"]
    p = (await rig.call("project.create", {"title": "Garden", "slug": "garden"}))["id"]
    assert await rig.call("whiteboard.read", {"task": a}) == {"task": a, "text": "", "by": None, "updated": None}
    wrote = await rig.call("whiteboard.write", {"task": a, "text": "Problem: x\n"}, as_agent=True)
    assert wrote["text"] == "Problem: x\n" and wrote["by"].startswith("agent:") and wrote["updated"]
    more = await rig.call("whiteboard.write", {"task": a, "append": "Plan: y"})
    assert more["text"] == "Problem: x\nPlan: y" and more["by"] == "person:Alice"
    big = "z" * 40000                                                   # no 16,000-character cap of ours
    assert (await rig.call("whiteboard.write", {"project": p, "text": big}))["text"] == big
    assert (await rig.call("whiteboard.read", {"task": a}))["text"] == "Problem: x\nPlan: y"
    assert (await rig.call("whiteboard.read", {"project": p}))["text"] == big
    cleared = await rig.call("whiteboard.clear", {"task": a})
    assert cleared["text"] == "" and cleared["by"] == "person:Alice"
    assert (await rig.call("whiteboard.write", {"task": a, "append": "Fresh"}))["text"] == "Fresh"
    assert await rig.call("whiteboard.clear", {"task": c}) == {"task": c, "text": "", "by": None, "updated": None}  # nothing made
    for bad in ({}, {"task": "a", "project": "b"}, {"task": "a"}, {"task": "a", "text": "t", "append": "u"}):
        assert (await rig.fails("whiteboard.write", bad))["code"] == "bad_message"

    # A first write checks the task or project is there (task.get / project.get), as live's ref did.
    assert (await rig.fails("whiteboard.write", {"task": "r_2222222222222222", "text": "t"}))["code"] == "unknown_task"
    assert (await rig.fails("whiteboard.write", {"project": "r_2222222222222222", "text": "t"}))["code"] == "unknown_project"
    assert (await rig.call("whiteboard.write", {"task": c, "text": "t"}))["text"] == "t"
    assert (await rig.call("whiteboard.write", {"task": a, "append": "on"}))["text"] == "Fresh\non"   # there already


# --------------------------------------------------------------------------- the importers

def made_up_live(folder, taken_task="r_00000000000000t2"):
    """A live copy as I1's copy_live.py writes it: data/records.db and data/stream-events.db with the live
    hub's tables, and invented rows: two huddles (one closed) and three boards."""
    data = folder / "data"
    data.mkdir(parents=True)
    records = sqlite3.connect(data / "records.db")
    records.execute('CREATE TABLE "r:huddle.huddle" (id TEXT PRIMARY KEY, band TEXT NOT NULL, revision INTEGER NOT NULL, '
                    'created REAL NOT NULL, updated REAL NOT NULL, archived REAL, creator TEXT, person TEXT, "title" TEXT, '
                    '"roles" TEXT, "project" TEXT, "stream" TEXT, "state" TEXT)')
    records.execute('CREATE TABLE "r:whiteboard.board" (id TEXT PRIMARY KEY, band TEXT NOT NULL, revision INTEGER NOT NULL, '
                    'created REAL NOT NULL, updated REAL NOT NULL, archived REAL, creator TEXT, person TEXT, "task" TEXT, '
                    '"project" TEXT, "text" TEXT, "by" TEXT)')
    records.executemany('INSERT INTO "r:huddle.huddle" VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', [
        ("r_00000000000000a1", "band", 1, 100.0, 100.0, None, "agent:Pat web", None, "Garden plan", "[]",
         "r_00000000000000p1", "s_000000000000aa01", "open"),
        ("r_00000000000000a2", "band", 2, 200.0, 250.0, None, "user:operator", None, "Fence colours", '["qa"]',
         None, "s_000000000000aa02", "closed")])
    records.executemany('INSERT INTO "r:whiteboard.board" VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', [
        ("r_00000000000000b1", "band", 3, 10.0, 30.0, None, "agent:x", None, "r_00000000000000t1", None,
         "Problem: weeds", "agent:Pat web"),
        ("r_00000000000000b2", "band", 1, 11.0, 11.0, None, "agent:x", None, None, "r_00000000000000p1",
         "Plan: plant", "user:operator"),
        ("r_00000000000000b3", "band", 1, 12.0, 12.0, None, "agent:x", None, taken_task, None,
         "Old board", "agent:y")])
    records.commit()
    records.close()
    streams = sqlite3.connect(data / "stream-events.db")
    streams.execute("CREATE TABLE events (stream TEXT NOT NULL, seq INTEGER NOT NULL, at REAL NOT NULL, type TEXT NOT NULL, "
                    "by TEXT NOT NULL DEFAULT '', body BLOB NOT NULL, text TEXT NOT NULL DEFAULT '', PRIMARY KEY (stream, seq))")
    rows = [("s_000000000000aa01", 1, 101.0, "text", "agent:Pat web", {"text": "Where do the beans go?"}),
            ("s_000000000000aa01", 2, 102.0, "text", "user:operator", {"text": "@pat by the fence", "mentions": []}),
            ("s_000000000000aa01", 3, 103.0, "status", "agent:home", {"text": "planting", "kind04": "status",
                                                                       "data04": {"state": "working"}}),
            ("s_000000000000aa02", 1, 201.0, "text", "role:qa", {"text": "Green?", "expects_reply": True, "mentions": []}),
            ("s_000000000000aa02", 2, 249.0, "status", "import:0.4", {"state": "closed"})]
    streams.executemany("INSERT INTO events (stream, seq, at, type, by, body) VALUES (?,?,?,?,?,?)",
                        [(s, q, a, t, b, json.dumps(d).encode()) for s, q, a, t, b, d in rows])
    streams.commit()
    streams.close()


def test_importers(rig, tmp_path):
    asyncio.run(importers(rig, tmp_path))


async def importers(rig, tmp_path):
    live = tmp_path / "live"
    here = (await rig.call("task.create", {"title": "Made on the new hub"}))["id"]
    made_up_live(live, taken_task=here)
    huddles, boards = rig.importer("huddle"), rig.importer("whiteboard")
    # A board written on this hub already wins over the live one for the same task.
    await rig.call("whiteboard.write", {"task": here, "text": "New board"})

    ids = {}
    dry = huddles(live, True, ids), boards(live, True, ids)
    assert dry[0]["huddle"] == {"live": 2, "new": 2, "skipped": 0} and dry[0]["events"] == {"live": 5, "new": 5, "skipped": 0}
    assert dry[1]["whiteboard"] == {"live": 3, "new": 2, "skipped": 1} and ids == {}
    assert await rig.call("huddle.list", {}) == []                                   # a dry run writes nothing

    ids = {"r_00000000000000t1": "guid-of-task-1", "r_00000000000000p1": "guid-of-project-1"}   # as the workbench left it
    first = huddles(live, False, ids), boards(live, False, ids)
    assert first[0]["huddle"] == {"live": 2, "new": 2, "skipped": 0} and first[0]["events"]["new"] == 5
    assert first[1]["whiteboard"] == {"live": 3, "new": 2, "skipped": 1}
    assert any(here in n for n in first[1]["notes"])
    assert {"r_00000000000000a1", "r_00000000000000a2", "r_00000000000000b1", "r_00000000000000b2"} <= set(ids)

    garden = await rig.call("huddle.read", {"huddle": "r_00000000000000a1"})
    assert [(e["seq"], e["at"], e["type"], e["by"]) for e in garden["events"]] == [
        (1, 101.0, "text", "agent:Pat web"), (2, 102.0, "text", "user:operator"), (3, 103.0, "status", "agent:home")]
    assert garden["events"][2]["data"] == {"text": "planting", "kind04": "status", "data04": {"state": "working"}}
    assert garden["closed"] is False and garden["title"] == "Garden plan"
    fence = await rig.call("huddle.get", {"id": "r_00000000000000a2"})
    assert fence["state"] == "closed" and fence["roles"] == ["qa"] and fence["creator"] == "user:operator"
    assert fence["created"] == 200.0 and fence["updated"] == 250.0 and set(fence) == FIELDS
    assert (await rig.call("huddle.read", {"huddle": "r_00000000000000a2"}))["closed"] is True
    posted = await rig.call("huddle.post", {"huddle": "r_00000000000000a1", "text": "Carried on here"})
    assert posted["seq"] == 4                                                         # the thread goes on where it was

    assert await rig.call("whiteboard.read", {"task": "r_00000000000000t1"}) == {
        "task": "r_00000000000000t1", "text": "Problem: weeds", "by": "agent:Pat web", "updated": 30.0}
    assert (await rig.call("whiteboard.read", {"project": "r_00000000000000p1"}))["text"] == "Plan: plant"
    assert (await rig.call("whiteboard.read", {"task": here}))["text"] == "New board"

    again_ids = {}
    again = huddles(live, False, again_ids), boards(live, False, again_ids)            # a second run changes nothing
    assert again[0]["huddle"] == {"live": 2, "new": 0, "skipped": 2} and again[0]["events"]["new"] == 0
    assert again[1]["whiteboard"] == {"live": 3, "new": 0, "skipped": 3}
    assert {k: v for k, v in ids.items() if k.startswith("r_00000000000000a") or k in ("r_00000000000000b1", "r_00000000000000b2")} \
        == {k: again_ids[k] for k in again_ids if k != "r_00000000000000b3"}
    assert len(await rig.call("huddle.list", {})) == 2
    assert len((await rig.call("huddle.read", {"huddle": "r_00000000000000a1"}))["events"]) == 4
