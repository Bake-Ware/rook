"""The agent facility (brief F1, part B): agent.start, agent.runs, agent.send and agent.report, followed by the
persistent job "Agent runs", on a fake harness (tests/plugins/fake-harness) that keeps the harness contract of
docs/agents.md with a scripted agent, through the real MCP door and real rook_workers on in-memory links."""

import asyncio
import json
import pathlib
import sys

import pytest

from helpers import eventually
from memory_link import connector
from rook_hub import Hub, journal, records
from rook_hub.errors import HubError
from rook_worker import Worker
from test_door import mcp_client, tool
from test_plugins import write_plugin

FAKE = pathlib.Path(__file__).parent / "plugins" / "fake-harness"
DEBRIEF = "Say which beds you watered."


def test_agent_runs(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse")
    agent = hub.auth.mint("agent", user=alice["guid"])
    running = []

    async def start_worker(name):
        worker = Worker(tmp_path / name, base, connector(hub), name=name, caps={}, macs=[], knock_every=0.02)
        running.append((worker, asyncio.create_task(worker.run())))
        return worker

    alpha = await start_worker("alpha")
    await eventually(lambda: any(k["key"] == alpha.key for k in hub.list_pending()))
    a = hub.approve(alpha.key, user=alice["guid"])["moniker"]
    await eventually(lambda: hub.get_worker(a)["online"])

    def fake(worker=None):
        return sys.modules[(worker or alpha).plugins["fake-harness"].module]

    def said(session):
        """What a session's agent was told, each message by its last paragraph (a first one's is the task)."""
        return [m.rsplit("\n\n", 1)[-1] for m in fake().SESSIONS[session]]

    def body(run):
        return records.get(hub, run)["body"]

    def events(run):
        return [(e["result"]["event"], e["result"]["payload"].get("note"))
                for e in reversed(journal.read(hub, kind="event", text=run, limit=1000))
                if e["result"]["event"].startswith("agent.run.")]

    try:
        async with mcp_client(f"{base}/mcp", agent) as door:
            async def call(cap, why="agent facility test", **args):
                return await tool(door, "call", worker="hub", cap=cap, args=args, why=why)

            async def ok(cap, **args):
                failed, reply = await call(cap, **args)
                assert not failed, reply
                return reply

            async def finished(run, wanted="done"):
                await eventually(lambda: body(run)["state"] == wanted and body(run)["live"] is False, timeout=10)
                return (await ok("agent.runs", run=run))["run"]

            async def start(task, **more):
                return await ok("agent.start", task=task, worker=a, harness="fake-harness", **more)

            await ok("plugin.install", path=str(FAKE))
            await eventually(lambda: "fake-harness.run" in {c["name"] for c in hub.get_worker(a)["caps"]})

            # 1. A run starts once its harness said its session; with nothing approved, the prompt is the task.
            #    Its turn ends with no report standing: done, with no debrief (none approved), and its process ends.
            started = await start("hello")
            run1 = started["run"]
            assert started["session"] == "fake-1" and started["worker"] == a and started["title"] == "hello"
            assert fake().PROMPTS == ["hello"]
            got = await finished(run1)
            assert got["reply"] == "did: hello" and got["debrief"] is None and got["exit_code"] == 0
            assert got["by"] == "Alice" and got["harness"] == "fake-harness" and got["stream"] == started["stream"]
            assert events(run1) == [("agent.run.started", None), ("agent.run.done", "did: hello")]
            token = hub.auth.list_tokens()
            assert [t for t in token if t["moniker"] == body(run1)["token"]][0]["revoked_at"] is not None

            # 2. House rules, the approved prefaces, then the task. The agent reports done; ONE debrief turn holds
            #    every approved debrief; its answer is kept; the process ends.
            await ok("setting.set", key="house_rules", value="Be kind to the plants.")
            listed = {s["key"]: s for s in (await ok("setting.list", plugin="agent-runs"))["settings"]}
            preface = listed["guidance.preface"]["default"]
            assert listed["guidance.preface"]["pending"] is True
            await ok("setting.set", plugin="agent-runs", key="guidance.preface", value=preface)
            garden = write_plugin(tmp_path / "garden", {"name": "garden", "version": "1", "guidance": {
                "preface": "Read the garden skill.", "debrief": DEBRIEF}})
            await ok("plugin.install", path=garden)
            await ok("setting.set", plugin="garden", key="guidance.debrief", value=DEBRIEF)   # its preface stays pending
            run2 = (await start("finish"))["run"]
            assert fake().PROMPTS[-1] == f"Be kind to the plants.\n\n{preface}\n\nfinish"
            got = await finished(run2)
            assert got["debrief"] == f"did: {DEBRIEF}" and got["report"]["state"] == "done"
            assert fake().SESSIONS[got["session"]] == [fake().PROMPTS[-1], DEBRIEF]
            assert events(run2) == [("agent.run.started", None), ("agent.run.done", "all finished")]

            # 3. agent.send to a run that has ended resumes the same session under the same run, on a new stream.
            resumed = await ok("agent.send", run=run2, text="recall")
            assert resumed["resumed"] is True and resumed["session"] == got["session"] and resumed["stream"] != got["stream"]
            got = await finished(run2)
            assert fake().SESSIONS[got["session"]] == [fake().PROMPTS[-1], DEBRIEF, "recall", DEBRIEF]   # one session
            assert len(got["streams"]) == 2 and got["streams"][-1] == resumed["stream"]
            assert got["turns"] == 4 and got["debrief"] == f"did: {DEBRIEF}"           # it did more: debriefed again

            # 4. A question: the event, the state, and the answer through agent.send, taken by the running process.
            run3 = (await start("ask:which colour?", title="paint the shed"))["run"]
            await eventually(lambda: body(run3)["state"] == "question" and body(run3).get("turns") == 1, timeout=10)
            assert ("agent.run.question", "which colour?") in events(run3)
            sent = await ok("agent.send", run=run3, text="blue")
            assert sent == {"run": run3, "stream": body(run3)["stream"], "sent": True}
            got = await finished(run3)
            assert said(got["session"]) == ["ask:which colour?", "blue", DEBRIEF] and len(got["streams"]) == 1

            # 5. A message mid-turn is taken without stopping it: the turn that ends with it queued is not the end.
            run4 = (await start("slow"))["run"]
            await ok("agent.send", run=run4, text="also this")
            got = await finished(run4)
            assert said(got["session"]) == ["slow", "also this", DEBRIEF] and got["turns"] == 3

            # 6. A process that ends any other way: ended, with its exit code and last output, and an event.
            run5 = (await start("die"))["run"]
            got = await finished(run5, "ended")
            assert (got["exit_code"], got["output"]) == (3, "fake crash")
            assert events(run5)[-1] == ("agent.run.ended", "fake crash")
            run6 = (await start("error"))["run"]
            got = await finished(run6, "ended")
            assert got["output"] == "the fake model is overloaded" and got["debrief"] is None

            # 7. Stopping a run is closing its stream.
            run7 = (await start("ask:shall I go on?"))["run"]
            await eventually(lambda: body(run7)["state"] == "question", timeout=10)
            failed, closed = await tool(door, "stream", action="close", stream=body(run7)["stream"], why="not needed")
            assert not failed, closed
            got = await finished(run7, "ended")
            assert events(run7)[-1] == ("agent.run.ended", f"stopped by {alice['moniker']}")

            # 8. Never a half start: the harness's own error, and no run is left behind.
            before = len(records.search(hub, type="agent-run", limit=-1))
            tokens = {t["moniker"] for t in hub.auth.list_tokens()}
            failed, refused = await call("agent.start", task="FAIL", worker=a, harness="fake-harness")
            assert failed and "refuses to start" in refused
            assert len(records.search(hub, type="agent-run", limit=-1)) == before
            [minted] = [t for t in hub.auth.list_tokens() if t["moniker"] not in tokens]
            assert minted["revoked_at"] is not None

            # 9. A run that starts a run is its parent: the child's done reaches the parent as a message.
            run8 = (await start("spawn:child task"))["run"]
            child = await eventually(lambda: next((r for r in records.search(hub, type="agent-run", limit=-1)
                                                   if r["body"].get("parent") == run8), None), timeout=10)
            await finished(child["moniker"])
            await eventually(lambda: any("('child task') is done" in m for m in fake().SESSIONS[body(run8)["session"]]),
                             timeout=10)

            # 10. A line lost on the way: the hub asks again from it (sync) and misses nothing.
            run9 = (await start("lose"))["run"]
            got = await finished(run9)
            assert said(got["session"]) == ["lose", DEBRIEF] and got["turns"] == 2 and got["debrief"] == f"did: {DEBRIEF}"
            failed, recorded = await tool(door, "stream", action="read", stream=got["stream"], limit=1000)
            assert any(json.loads(e["in"]).get("sync") == 2 for e in recorded["entries"] if "in" in e)

            # 11. Only a run reports; the catalogue is searchable.
            failed, refused = await call("agent.report", state="done")
            assert failed and refused.startswith("not_a_run")
            assert [r["run"] for r in (await ok("agent.runs", query="colour"))["runs"]] == [run3]
            assert {run5, run6, run7} <= {r["run"] for r in (await ok("agent.runs", state="ended"))["runs"]}
            assert {r["title"] for r in (await ok("agent.runs", query="shed"))["runs"]} == {"paint the shed"}

            # 12. A worker restart is never a silent loss: the run shows as ended, and agent.send resumes it.
            run10 = (await start("ask:hold on"))["run"]
            await eventually(lambda: body(run10)["state"] == "question", timeout=10)
            alpha.stop()
            await asyncio.gather(running[0][1], return_exceptions=True)
            alpha = await start_worker("alpha")
            got = await finished(run10, "ended")
            assert events(run10)[-1] == ("agent.run.ended", "its process is gone (the worker or its plugin part restarted)")
            await eventually(lambda: "fake-harness.run" in {c["name"] for c in hub.get_worker(a)["caps"]}, timeout=10)
            assert (await ok("agent.send", run=run10, text="recall"))["resumed"] is True
            got = await finished(run10)
            assert fake().SESSIONS[got["session"]][0] == "recall"     # the new worker's harness, the run's session
    finally:
        for worker, _ in running:
            worker.stop()
        await asyncio.gather(*(t for _, t in running), return_exceptions=True)
        await hub.stop_serving()
        hub.close()


STAND_IN = '''#!/usr/bin/env python3
"""A stand-in for Claude Code's stream-json mode: its argv to the log, the init line, then a turn per message."""
import json, os, sys, time, uuid
log = open(LOG, "a")
log.write(json.dumps({"argv": sys.argv[1:], "pid": os.getpid()}) + "\\n")
log.flush()
args = sys.argv[1:]
session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
config = json.load(open(args[args.index("--mcp-config") + 1]))["mcpServers"]["rook"]
st = os.stat(args[args.index("--mcp-config") + 1]).st_mode & 0o777
open(LOG + ".tokens", "a").write(json.dumps([config["headers"]["Authorization"].split()[-1], oct(st)]) + "\\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": session}), flush=True)
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]
    log.write(json.dumps({"message": text}) + "\\n")
    log.flush()
    if text.endswith("hang"):
        time.sleep(3600)
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "on it"}]}}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "echo: " + text[-12:],
                      "session_id": session, "queued_turn_count": 0}), flush=True)
'''


def test_the_claude_code_harness(tmp_path, monkeypatch):
    """agents-claude-code.run, the first harness, with a stand-in `claude` (no real Claude Code is reached):
    its command line, the token kept out of it, a run to done, a resume, and a killed process."""
    asyncio.run(harness(tmp_path, monkeypatch))


async def harness(tmp_path, monkeypatch):
    log = tmp_path / "claude.log"
    fake = tmp_path / "claude"
    fake.write_text(STAND_IN.replace("LOG", repr(str(log))))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ['PATH']}")    # never a real Claude Code
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse")
    worker = Worker(tmp_path / "box", base, connector(hub), name="box", caps={}, macs=[], knock_every=0.02)
    task = asyncio.create_task(worker.run())
    try:
        await eventually(lambda: any(k["key"] == worker.key for k in hub.list_pending()))
        box = hub.approve(worker.key, user=alice["guid"])["moniker"]
        async with mcp_client(f"{base}/mcp", hub.auth.mint("agent", user=alice["guid"])) as door:
            async def ok(cap, **args):
                failed, reply = await tool(door, "call", worker="hub", cap=cap, args=args, why="harness test")
                assert not failed, reply
                return reply

            await eventually(lambda: "agents-claude-code.run" in {c["name"] for c in hub.get_worker(box)["caps"]}, timeout=10)
            version = (await ok("config.set", worker=box, set={"agents-claude-code": {"claude": str(fake)}}))["config"]["version"]
            await eventually(lambda: hub.get_worker(box)["config_version"] == version, timeout=10)

            def logged():
                return [json.loads(line) for line in log.read_text().splitlines()]

            started = await ok("agent.start", task="count the beds", cwd=str(tmp_path), model="haiku", effort="low")
            run = started["run"]
            await eventually(lambda: records.get(hub, run)["body"]["state"] == "done"
                             and records.get(hub, run)["body"]["live"] is False, timeout=10)
            first = logged()[0]["argv"]
            assert first[:6] == ["-p", "--output-format", "stream-json", "--verbose", "--input-format", "stream-json"]
            assert first[6:8] == ["--effort", "low"] and "--model" in first and first[first.index("--model") + 1] == "haiku"
            assert first[first.index("--permission-mode") + 1] == "auto"          # it never stops to ask
            assert not any("ey" in a and "." in a for a in first)                  # the token is in a 0600 file, not argv
            assert logged()[1] == {"message": "count the beds"}
            got = (await ok("agent.runs", run=run))["run"]
            assert got["reply"] == "echo: unt the beds" and got["exit_code"] == 0 and got["harness"] == "agents-claude-code"

            # Resumed: --resume with the same session, on a new stream.
            assert (await ok("agent.send", run=run, text="and the paths"))["resumed"] is True
            await eventually(lambda: records.get(hub, run)["body"]["live"] is False
                             and records.get(hub, run)["body"]["turns"] == 2, timeout=10)
            again = [e["argv"] for e in logged() if "argv" in e][1]
            assert again[again.index("--resume") + 1] == started["session"]

            # Its process killed from outside: the run is ended, with the exit code, and the bus says so.
            run2 = (await ok("agent.start", task="please hang"))["run"]
            await eventually(lambda: logged()[-1] == {"message": "please hang"}, timeout=10)
            pid = [e["pid"] for e in logged() if "pid" in e][2]
            __import__("os").kill(pid, 9)
            await eventually(lambda: records.get(hub, run2)["body"]["state"] == "ended", timeout=10)
            got = (await ok("agent.runs", run=run2))["run"]
            assert got["state"] == "ended" and got["exit_code"] == -9
            ended = [e["result"]["payload"] for e in journal.read(hub, kind="event", text=run2, limit=50)
                     if e["result"]["event"] == "agent.run.ended"]
            assert ended and ended[0]["run"] == run2

            # Each process had its own token, in a 0600 file; none is in an argument list or in the hub's data folder
            # (journal, records, stream recordings), and every one is revoked now its process has ended.
            tokens = [json.loads(line) for line in (tmp_path / "claude.log.tokens").read_text().splitlines()]
            assert len({t for t, _ in tokens}) == 3 and {mode for _, mode in tokens} == {"0o600"}
            argvs = json.dumps([e["argv"] for e in logged() if "argv" in e])
            stored = b"".join(p.read_bytes() for p in (tmp_path / "hub").rglob("*") if p.is_file())
            for token, _ in tokens:
                assert token not in argvs and token.encode() not in stored
                with pytest.raises(HubError, match="revoked"):
                    hub.auth.verify(token)
    finally:
        worker.stop()
        await asyncio.gather(task, return_exceptions=True)
        await hub.stop_serving()
        hub.close()
