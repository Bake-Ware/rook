"""Compatibility at the flip (cutover brief C1, Bake 11 Dec): what live's callers send keeps working.

1. shell.exec takes `timeout` and shell.open takes `stdin`, as live's shell plugin did: the caller's own
   choice for that one call, applied only when given (no default, no ceiling). Tested in
   test_default_plugins.py beside the shell plugin's other tests.
2. Worker `rook`, live's name for the hub, is the hub: a call to it is a call to `hub`.
3. A hub cap's call still running when the door stops waiting answers as a worker's does,
   {id, running, worker, stream}, and its reply arrives on the stream (it answered HTTP 500).
4. Live's plugin-qualified cap names: `<plugin>.<cap>` is an alias of `<cap>` when that plugin serves it."""

import asyncio
import base64
import json
import os
import sys
import types

import pytest

import rook_hub
from helpers import eventually
from rook_hub import Hub
from test_door import mcp_client, tool
from test_site import ask, browser, login

WAIT = 0.5

PROBE = '''
import asyncio
import compat_probe as probe


def setup(plugin):
    @plugin.cap("probe.slow", "Take as long as the test likes.", {"type": "object"})
    async def slow(call, args):
        probe.runs.append(args)
        try:
            await probe.gate.wait()
        except asyncio.CancelledError:
            probe.cancelled.append(args)
            raise
        if args.get("fail"):
            raise RuntimeError("the far end said no")
        return {"done": args.get("what")}

    @plugin.cap("probe.quick", "Answer at once.", {"type": "object"})
    def quick(call, args):
        return {"quick": True, "args": args}
'''


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """A hub plugin with a slow cap and a quick one, and the state its handler shares with the test."""
    state = types.SimpleNamespace(runs=[], cancelled=[], gate=None)
    monkeypatch.setitem(sys.modules, "compat_probe", state)
    folder = tmp_path / "probe"
    folder.mkdir()
    (folder / "hub.py").write_text(PROBE)
    (folder / "plugin.json").write_text(json.dumps({"name": "probe", "version": "0.1.0", "hub": {"module": "hub.py"}}))
    return folder, state


async def started(tmp_path, folder):
    hub = Hub(tmp_path / "hub", vault_key=os.urandom(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")
    hub.plugins.install(folder, {"user": alice["guid"], "token": None})
    return hub, f"http://{host}:{port}", alice


async def follow(session, name):
    """Read a stream with waits until it closes, as the door tells an agent to."""
    entries, position = [], 0
    while True:
        failed, read = await tool(session, "stream", action="read", stream=name, wait=5, **{"from": position})
        assert not failed, read
        entries, position = entries + read["entries"], read["next"]
        if not read["open"]:
            return entries


# ------------------------------------------------------------- 3. a long hub-cap call

def test_a_long_hub_cap_call_answers_running(tmp_path, monkeypatch, probe):
    monkeypatch.setattr(rook_hub, "CALL_WAIT", WAIT)
    asyncio.run(long_hub_call(tmp_path, *probe))


async def long_hub_call(tmp_path, folder, state):
    state.gate = asyncio.Event()
    hub, base, alice = await started(tmp_path, folder)
    agent = hub.auth.mint("agent", user=alice["guid"])
    try:
        async with mcp_client(f"{base}/mcp", agent) as door:
            # Slower than the wait: answered at once with a stream to follow, and it goes on (once).
            failed, answer = await tool(door, "call", worker="hub", cap="probe.slow", args={"what": "a report"},
                                        why="build the report")
            assert not failed, answer
            assert answer["running"] is True and answer["worker"] == "hub" and len(answer["id"]) == 32
            assert answer["stream"] in answer["next"]
            name = answer["stream"]
            failed, listing = await tool(door, "stream", action="list", open=True)
            [mine] = [s for s in listing["streams"] if s["moniker"] == name]
            assert (mine["title"], mine["worker"], mine["cap"], mine["description"]) == (
                "probe.slow on hub", "hub", "probe.slow", "build the report")
            failed, read = await tool(door, "journal", text=answer["id"])
            assert read["entries"][0]["result"] == {"type": "running", "id": answer["id"], "stream": name}

            # It ends: its reply is the stream's last entry, then the hub closes the stream.
            following = asyncio.create_task(follow(door, name))
            await asyncio.sleep(WAIT)
            assert len(state.runs) == 1 and not following.done()
            state.gate.set()
            reply = json.loads((await following)[-1]["out"])
            assert reply == {"type": "result", "id": answer["id"], "result": {"done": "a report"}}
            failed, read = await tool(door, "journal", text=answer["id"])
            assert read["entries"][0]["result"] == reply and read["entries"][0]["worker"] == "hub"
            assert len(state.runs) == 1

            # One that fails after the wait: the error the tool would have given is the last entry.
            state.gate.clear()
            failed, answer = await tool(door, "call", worker="hub", cap="probe.slow", args={"fail": True},
                                        why="a broken one")
            assert not failed and answer["running"] is True
            state.gate.set()
            reply = json.loads((await follow(door, answer["stream"]))[-1]["out"])
            assert reply["type"] == "error" and reply["code"] == "plugin_failed" and reply["id"] == answer["id"]
            assert "the far end said no" in reply["message"]

            # Closing its stream stops it: the handler is cancelled, the stream's last entry says so.
            state.gate.clear()
            failed, answer = await tool(door, "call", worker="hub", cap="probe.slow", args={"what": "never"},
                                        why="one to stop")
            assert not failed and answer["running"] is True
            failed, closed = await tool(door, "stream", action="close", stream=answer["stream"], why="not needed")
            assert not failed, closed
            await eventually(lambda: state.cancelled == [{"what": "never"}])
            failed, read = await tool(door, "journal", text=answer["id"])
            assert read["entries"][0]["result"]["code"] == "call_stopped"

            # The same through the site's POST /api/call.
            state.gate.clear()
            async with browser() as client:
                assert (await login(client, base, "Alice", "a password"))[0] == 200
                status, answer = await ask(client, "POST", f"{base}/api/call", {
                    "worker": "hub", "cap": "probe.slow", "args": {"what": "from a page"}, "why": "from a page"})
                assert status == 200 and answer["type"] == "running" and answer["worker"] == "hub", answer
                state.gate.set()
                position, last, still = 0, None, True
                while still:
                    status, read = await ask(client, "GET",
                                             f"{base}/api/streams/{answer['stream']}/read?from={position}&wait=5")
                    assert status == 200, read
                    last = read["entries"][-1] if read["entries"] else last
                    position, still = read["next"], read["open"]
                assert json.loads(base64.b64decode(last["data"]))["result"] == {"done": "from a page"}

            # A quick hub cap is unchanged: its result, no stream.
            failed, answer = await tool(door, "call", worker="hub", cap="probe.quick", args={}, why="quick")
            assert not failed and answer == {"quick": True, "args": {}}
    finally:
        state.gate.set()
        await hub.stop_serving()
        hub.close()


# ------------------------------------------------------------ 2. worker rook is the hub

def test_worker_rook_is_the_hub(tmp_path, monkeypatch, probe):
    monkeypatch.setattr(rook_hub, "CALL_WAIT", WAIT)
    asyncio.run(rook_is_hub(tmp_path, *probe))


async def rook_is_hub(tmp_path, folder, state):
    state.gate = asyncio.Event()
    hub, base, alice = await started(tmp_path, folder)
    agent = hub.auth.mint("agent", user=alice["guid"])
    try:
        async with mcp_client(f"{base}/mcp", agent) as door:
            # The same answer for rook as for hub: a plugin's hub cap and a built-in one.
            for cap, args in (("probe.quick", {"n": 1}), ("users.list", {})):
                answers = [await tool(door, "call", worker=name, cap=cap, args=args, why=f"{cap} on {name}")
                           for name in ("hub", "rook")]
                assert answers[0] == answers[1] and not answers[0][0], answers
            # Journaled as calls to the hub, whichever name the caller used.
            failed, read = await tool(door, "journal", cap="probe.quick")
            assert [e["worker"] for e in read["entries"]] == ["hub", "hub"]
            # A cap the hub does not serve: the hub's own refusal, not unknown_worker.
            failed, text = await tool(door, "call", worker="rook", cap="no.such", args={}, why="a wrong cap")
            assert failed and text.startswith("unknown_cap: The hub does not serve no.such."), text
            # A long one answers running on the hub, and ends on its stream.
            failed, answer = await tool(door, "call", worker="rook", cap="probe.slow", args={"what": "late"},
                                        why="a long one on rook")
            assert not failed and answer["running"] is True and answer["worker"] == "hub", answer
            state.gate.set()
            assert json.loads((await follow(door, answer["stream"]))[-1]["out"])["result"] == {"done": "late"}
        # A plugin's or a job's call (Hub.call itself) reaches the hub the same way.
        reply = await hub.call("rook", "probe.quick", {"n": 2}, "from inside the hub", user=alice["guid"])
        assert reply["type"] == "result" and reply["result"] == {"quick": True, "args": {"n": 2}}
    finally:
        state.gate.set()
        await hub.stop_serving()
        hub.close()


# ------------------------------------------------------- 4. <plugin>.<cap> is <cap>

def test_a_plugin_qualified_cap_name_is_an_alias(tmp_path, probe):
    asyncio.run(qualified(tmp_path, *probe))


async def qualified(tmp_path, folder, state):
    from test_default_plugins import Rig
    async with Rig(tmp_path) as rig:
        hub = rig.hub
        hub.plugins.install(folder, {"user": rig.alice, "token": None})

        def journaled(call_id):
            [row] = hub._db.execute("SELECT cap, result FROM journal WHERE json_extract(result, '$.id') = ?",
                                    (call_id,)).fetchall()
            return row["cap"], json.loads(row["result"])

        # A worker's cap: shell.which, served by plugin shell, called as live named it.
        reply = await rig.call("shell.shell.which", name="sh")
        assert reply["type"] == "result" and reply["result"] == (await rig.ok("shell.which", name="sh")), reply
        cap, kept = journaled(reply["id"])
        assert cap == "shell.which" and kept["called"] == "shell.shell.which"     # what ran, and what was called
        # The short name stays the real one: no qualified name in the worker's caps, and a short call
        # is journaled as ever.
        assert "shell.shell.which" not in rig.announced() and "shell.which" in rig.announced()
        reply = await rig.call("shell.which", name="sh")
        assert journaled(reply["id"]) == ("shell.which", reply)
        # Not a plugin the worker holds, or not a cap it serves: refused as before.
        for name in ("nosuch.shell.which", "shell.shell.nothing", "shell.nothing"):
            refused = await rig.refused(name, name="sh")
            assert refused["code"] == "unknown_cap" and name in refused["message"], refused

        # A hub plugin's cap, through the door: probe.quick, served by plugin probe, as probe.probe.quick.
        reply = await hub.call("hub", "probe.probe.quick", {"n": 3}, "qualified", user=rig.alice)
        assert reply["type"] == "result" and reply["result"] == {"quick": True, "args": {"n": 3}}, reply
        cap, kept = journaled(reply["id"])
        assert cap == "probe.quick" and kept["called"] == "probe.probe.quick"
        # A real cap whose own name starts with its plugin (as tv-roku's do) is called as it is.
        reply = await hub.call("hub", "probe.quick", {}, "its own name", user=rig.alice)
        assert reply["type"] == "result" and journaled(reply["id"])[1] == reply
        # The hub knows which plugin serves each of its caps: another plugin's name in front is refused,
        # and so is a built-in hub cap (no plugin serves it).
        for name in ("shell.probe.quick", "probe.users.list"):
            refused = await hub.call("hub", name, {}, "wrong plugin", user=rig.alice)
            assert refused["type"] == "error" and refused["code"] == "unknown_cap", refused
        assert not [c for c in rook_hub.caps.descriptors(hub) if c["name"] == "probe.probe.quick"]
