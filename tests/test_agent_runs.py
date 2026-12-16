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

            # 13. A message that comes just after a turn's last line (review 1, item 4): the harness wrote that turn's
            #     reply before it took the message (`taken` below what the hub gave), so it is not the end. One done,
            #     one debrief, and the debrief's answer is the debrief's.
            run11 = (await start("hold"))["run"]
            await eventually(lambda: body(run11).get("session") and said(body(run11)["session"]) == ["hold"], timeout=10)
            await ok("agent.send", run=run11, text="after")
            got = await finished(run11)
            assert said(got["session"]) == ["hold", "after", DEBRIEF] and got["turns"] == 3
            assert got["debrief"] == f"did: {DEBRIEF}"
            assert [e for e, _ in events(run11)] == ["agent.run.started", "agent.run.done"]

            # 14. A report the agent makes while agent.start (or a resume) waits is kept (review 1, item 5).
            run12 = (await start("early"))["run"]
            assert body(run12)["state"] == "question" and body(run12)["standing"] == "question"
            assert ("agent.run.question", "early bird?") in events(run12)
            await eventually(lambda: body(run12).get("turns") == 1, timeout=10)
            assert body(run12)["state"] == "question"                       # its turn ended: it still waits
            await ok("agent.send", run=run12, text="finish")
            await finished(run12)
            assert (await ok("agent.send", run=run12, text="early"))["resumed"] is True
            assert body(run12)["state"] == "question" and body(run12)["standing"] == "question"
            await ok("agent.send", run=run12, text="finish")
            await finished(run12)

            # 15. A start stopped while it waits for the session (review 1, item 3): no run, the token revoked, and
            #     the stream closed, so the harness ends its process.
            starting = asyncio.ensure_future(hub.call("hub", "agent.start", {"task": "late", "worker": a,
                                                                             "harness": "fake-harness"},
                                                      "a start to stop", user=alice["guid"], call_id="late-start"))
            await eventually(lambda: fake().LATE, timeout=10)
            known = {st for r in records.search(hub, type="agent-run", limit=-1) for st in r["body"].get("streams", [])}
            [late] = [s for s in hub.streams.list(open=True) if s["cap"] == "fake-harness.run" and s["moniker"] not in known]
            hub.stop_call("late-start", (alice["guid"], None), "in a test")
            assert (await starting)["code"] == "call_stopped"
            await eventually(lambda: not hub.streams.get(late["guid"])["open"], timeout=10)
            assert not [r for r in records.search(hub, type="agent-run", limit=-1) if r["title"] == "late"]
            with pytest.raises(HubError, match="revoked"):
                hub.auth.verify(fake().LATE[0])

            # 16. Question reported, answer sent, the asking turn ends (without using the answer), the answering turn
            #     ends (review 2): the end of the asking turn is neither done nor a debrief. One done, one debrief, both
            #     after the answer's turn.
            run13 = (await start("askwait:which bed?"))["run"]
            await eventually(lambda: body(run13)["state"] == "question", timeout=10)
            await ok("agent.send", run=run13, text="north")
            got = await finished(run13)
            assert said(got["session"]) == ["askwait:which bed?", "north", DEBRIEF] and got["turns"] == 3
            assert events(run13) == [("agent.run.started", None), ("agent.run.question", "which bed?"),
                                     ("agent.run.done", "did: north")]
            assert got["debrief"] == f"did: {DEBRIEF}"

            # 17. agent.stop mid-turn (F2): ended now, no debrief, one ended event naming who stopped it and why; its
            #     token revoked and its stream closed, so its process ends.
            def ended_events(run):
                return [e for e in events(run) if e[0] == "agent.run.ended"]

            async def stop(run, why=None):
                failed, reply = await tool(door, "call", worker="hub", cap="agent.stop",
                                           args=dict(run=run, **({"why": why} if why else {})), why="a test stops it")
                assert not failed, reply
                return reply

            nap = (await start("nap"))["run"]
            await eventually(lambda: said(body(nap)["session"]) == ["nap"], timeout=10)
            stopped = await stop(nap, "changed my mind")
            assert stopped["stopped"] is True and stopped["live_children"] == []
            assert stopped["run"]["state"] == "ended" and stopped["run"]["debrief"] is None and stopped["run"]["run"] == nap
            assert stopped["run"]["ended_at"] and not body(nap)["live"]
            assert not hub.streams.get(stopped["run"]["stream"])["open"]
            assert [t for t in hub.auth.list_tokens() if t["moniker"] == body(nap)["token"]][0]["revoked_at"] is not None
            await asyncio.sleep(0.3)                                  # the follow job sees the close too: still one
            assert ended_events(nap) == [("agent.run.ended", f"stopped by {alice['moniker']}: changed my mind")]
            assert said(body(nap)["session"]) == ["nap"]                # no debrief: stopping is not finishing

            # 18. A run that has already ended: said so, with the run; not an error, and no second event.
            again = await stop(nap)
            assert again["stopped"] is False and again["run"]["state"] == "ended" and "already ended" in again["note"]
            assert len(ended_events(nap)) == 1

            # 19. agent.send resumes a stopped run as any ended one.
            assert (await ok("agent.send", run=nap, text="recall"))["resumed"] is True
            got = await finished(nap)
            assert said(got["session"]) == ["nap", "recall", DEBRIEF]

            # 20. While a question stands.
            asking = (await start("ask:shall I?"))["run"]
            await eventually(lambda: body(asking)["state"] == "question" and body(asking).get("turns") == 1, timeout=10)
            stopped = await stop(asking)
            assert stopped["run"]["state"] == "ended" and ended_events(asking) == [
                ("agent.run.ended", f"stopped by {alice['moniker']}")]

            # 21. During the debrief: ended, not done, and no debrief kept.
            fake().SLOW.add(DEBRIEF)
            briefing = (await start("hello"))["run"]
            await eventually(lambda: body(briefing).get("debriefing") is True, timeout=10)
            await eventually(lambda: said(body(briefing)["session"]) == ["hello", DEBRIEF], timeout=10)
            stopped = await stop(briefing, "enough")
            fake().SLOW.discard(DEBRIEF)
            assert stopped["run"]["state"] == "ended" and stopped["run"]["debrief"] is None
            assert [e for e, _ in events(briefing)] == ["agent.run.started", "agent.run.done", "agent.run.ended"]

            # 22. While starting: it does not slip through. agent.start answers run_stopped; the run is kept, ended;
            #     the harness's stream is closed and the token revoked.
            starting = asyncio.ensure_future(hub.call("hub", "agent.start", {"task": "late", "worker": a,
                                                                             "harness": "fake-harness"},
                                                      "a start to stop", user=alice["guid"]))
            await eventually(lambda: len(fake().LATE) == 2, timeout=10)
            [late_run] = [r for r in records.search(hub, type="agent-run", limit=-1) if r["body"]["state"] == "starting"]
            stopped = await stop(late_run["moniker"], "too slow")
            assert stopped["stopped"] is True and stopped["run"]["state"] == "ended"
            assert (await starting)["code"] == "run_stopped"
            assert ended_events(late_run["moniker"]) == [("agent.run.ended", f"stopped by {alice['moniker']}: too slow")]
            with pytest.raises(HubError, match="revoked"):
                hub.auth.verify(fake().LATE[-1])
            assert not [s for s in hub.streams.list(open=True) if s["cap"] == "fake-harness.run"
                        and s["moniker"] not in {st for r in records.search(hub, type="agent-run", limit=-1)
                                                 for st in r["body"].get("streams", [])}]

            # 23. It stops that run only: a child still live is named in the answer, and goes on.
            parent = (await start("spawn:ask:are you there?"))["run"]
            kid = await eventually(lambda: next((r["moniker"] for r in records.search(hub, type="agent-run", limit=-1)
                                                 if r["body"].get("parent") == parent), None), timeout=10)
            await eventually(lambda: body(kid)["state"] == "question", timeout=10)
            await finished(parent)
            await ok("agent.send", run=parent, text="nap")              # the parent live again, working
            await eventually(lambda: said(body(parent)["session"])[-1:] == ["nap"], timeout=10)
            stopped = await stop(parent)
            assert stopped["run"]["state"] == "ended" and stopped["live_children"] == [kid]
            assert body(kid)["live"] is True and body(kid)["state"] == "question"
            await stop(kid)                             # its parent is told, as now: resumed by it
            await eventually(lambda: any("is ended" in m for m in fake().SESSIONS[body(parent)["session"]]), timeout=10)
            await finished(parent)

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


def alive(pid):
    """Whether process `pid` is running (a zombie, ended but not yet waited for, is not)."""
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"
    except (OSError, IndexError):
        return False


STAND_IN = '''#!/usr/bin/env python3
"""A stand-in for Claude Code's stream-json mode: its argv to the log, the init line, then a turn per message.
Each result names the messages its turn used (user_message_uuids) with queued_turn_count 0, as Claude Code
2.1.346 writes them. `ask:<q>` reports question <q> through the door, then ends its turn only once the answer is
on its input, without using it (review 2)."""
import json, os, select, sys, time, urllib.request, uuid
log = open(LOG, "a")
mod = os.environ.get("ROOK_CCMOD_DIR")
log.write(json.dumps({"argv": sys.argv[1:], "pid": os.getpid(), "mod": mod,
                      "mod_rules": bool(mod) and os.path.exists(os.path.join(mod, "rules.json"))}) + "\\n")
log.flush()
args = sys.argv[1:]
if os.path.exists(LOG + ".nostart"):
    time.sleep(3600)                     # never says its session
if "--input-format" not in args:         # agents-claude-code.turn: the prompt as text, one result
    sys.stdin.read()
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "a turn",
                      "session_id": str(uuid.uuid4())}), flush=True)
    sys.exit(0)
session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
config = json.load(open(args[args.index("--mcp-config") + 1]))["mcpServers"]["rook"]
st = os.stat(args[args.index("--mcp-config") + 1]).st_mode & 0o777
open(LOG + ".tokens", "a").write(json.dumps([config["headers"]["Authorization"].split()[-1], oct(st)]) + "\\n")
print(json.dumps({"type": "system", "subtype": "init", "session_id": session}), flush=True)
held = b""


def pending():
    return b"\\n" in held or bool(select.select([0], [], [], 0)[0])


def next_line():
    global held
    while b"\\n" not in held:
        data = os.read(0, 65536)
        if not data:
            return None
        held += data
    line, held = held.split(b"\\n", 1)
    return line


def report(state, note):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "call", "arguments": {
        "worker": "hub", "cap": "agent.report", "args": {"state": state, "note": note}, "why": "the stand-in asks"}}})
    request = urllib.request.Request(config["url"], data=body.encode(), method="POST",
                                     headers=dict(config["headers"], **{"Content-Type": "application/json"}))
    urllib.request.urlopen(request).read()


while (line := next_line()) is not None:
    given = json.loads(line)
    text = given["message"]["content"][0]["text"]
    log.write(json.dumps({"message": text}) + "\\n")
    log.flush()
    if text.endswith("hang"):
        time.sleep(3600)
    answer = "echo: " + text[-12:]
    if text.rsplit("\\n\\n", 1)[-1].startswith("ask:"):
        report("question", text.rsplit("\\n\\n", 1)[-1][4:])
        while not pending():                 # the answer comes while this turn still writes its last words
            time.sleep(0.01)
        answer = "I asked; I will go on once you answer."
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "on it"}]}}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer,
                      "session_id": session, "queued_turn_count": 0,
                      "user_message_uuids": [given["uuid"]] if given.get("uuid") else []}), flush=True)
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
            version = (await ok("config.set", worker=box, set={"agents-claude-code": {
                "claude": str(fake), "permission_mode": "bypassPermissions"}}))["config"]["version"]   # the house agent's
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
            assert first[first.index("--permission-mode") + 1] == "auto"   # always auto, whatever the setting (F2)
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

            # A turn of the house agent's keeps the setting (F2).
            failed, reply = await tool(door, "call", worker=box, cap="agents-claude-code.turn", args={"prompt": "hi"},
                                       why="a turn")
            assert not failed, reply
            turn = [e["argv"] for e in logged() if "argv" in e][-1]
            assert "--input-format" not in turn and turn[turn.index("--permission-mode") + 1] == "bypassPermissions"

            # The Rook mod for Claude Code finds no rules in a run (review 1, item 2): ROOK_CCMOD_DIR is the run's own
            # temporary folder, the one its door config is in, which holds no rules.json.
            for e in (e for e in logged() if "argv" in e and "--input-format" in e["argv"]):
                assert e["mod"] == str(pathlib.Path(e["argv"][e["argv"].index("--mcp-config") + 1]).parent)
                assert e["mod_rules"] is False

            # Stopped while it starts (review 1, item 3): its process and its door config go.
            (tmp_path / "claude.log.nostart").touch()
            calling = asyncio.ensure_future(hub.call(box, "agents-claude-code.run", {"prompt": "hi", "door": "x"},
                                                     "a start to stop", user=alice["guid"], call_id="stop-me"))
            def runs():
                return [e for e in logged() if "argv" in e and "--input-format" in e["argv"]]

            await eventually(lambda: len(runs()) == 4, timeout=10)
            last = runs()[-1]
            folder = pathlib.Path(last["mod"])
            assert folder.is_dir()
            hub.stop_call("stop-me", (alice["guid"], None), "in a test")
            assert (await calling)["code"] == "call_stopped"
            await eventually(lambda: not alive(last["pid"]) and not folder.exists(), timeout=10)
            (tmp_path / "claude.log.nostart").unlink()

            # Each process had its own token, in a 0600 file; none is in an argument list or in the hub's data folder
            # (journal, records, stream recordings), and every one is revoked now its process has ended.
            tokens = [json.loads(line) for line in (tmp_path / "claude.log.tokens").read_text().splitlines()]
            assert len({t for t, _ in tokens}) == 3 and {mode for _, mode in tokens} == {"0o600"}   # not the stopped one
            argvs = json.dumps([e["argv"] for e in logged() if "argv" in e])
            stored = b"".join(p.read_bytes() for p in (tmp_path / "hub").rglob("*") if p.is_file())
            for token, _ in tokens:
                assert token not in argvs and token.encode() not in stored
                with pytest.raises(HubError, match="revoked"):
                    hub.auth.verify(token)

            # The same order on Claude Code's own lines (review 2): question reported, answer sent, the asking turn's
            # result (user_message_uuids without the answer, queued_turn_count 0), then the answering turn's.
            # One done, after the answer's turn, then one debrief.
            debrief = "Say which beds."
            plugin = write_plugin(tmp_path / "garden", {"name": "garden", "version": "1", "guidance": {"debrief": debrief}})
            await ok("plugin.install", path=plugin)
            await ok("setting.set", plugin="garden", key="guidance.debrief", value=debrief)
            run3 = (await ok("agent.start", task="ask:which bed?"))["run"]
            await eventually(lambda: records.get(hub, run3)["body"]["state"] == "question", timeout=10)
            await ok("agent.send", run=run3, text="north")
            await eventually(lambda: records.get(hub, run3)["body"]["state"] == "done"
                             and records.get(hub, run3)["body"]["live"] is False, timeout=10)
            got = (await ok("agent.runs", run=run3))["run"]
            assert [e["message"].rsplit("\n\n", 1)[-1] for e in logged()[-3:]] == ["ask:which bed?", "north", debrief]
            assert got["turns"] == 3 and got["debrief"] == "echo: " + debrief[-12:]
            said = [(e["result"]["event"], e["result"]["payload"]["note"])
                    for e in reversed(journal.read(hub, kind="event", text=run3, limit=50))
                    if e["result"]["event"].startswith("agent.run.")]
            assert said == [("agent.run.started", None), ("agent.run.question", "which bed?"),
                            ("agent.run.done", "echo: north")]
    finally:
        worker.stop()
        await asyncio.gather(task, return_exceptions=True)
        await hub.stop_serving()
        hub.close()
