"""The house agent's turn as it happens (cutover brief S3; 0.5's PR 490, merged into live as ae1cabf7).

agents-claude-code turns Claude Code's stream-json lines into progress (its `Turn`) on a stream the agents
plugin opens on the engine's worker (agents-claude-code.progress); the agents plugin adds each line to the
conversation the turn belongs to as a `status` event {state: working, progress: ...}, before the reply.

The first part replays lines the real CLI wrote (assistant/tests/fixtures/claude-stream-json, PR 490's captures of
Claude Code 2.1.336, with the two Rook calls' results rewritten to what Core's door answers). The second
runs the real hub, worker, agents and agents-claude-code plugins with a stand-in `claude` that writes those
lines (assistant/tests/test_house_agent.py's rig, through the MCP door). The last drives the dock in a real browser
at a phone's width."""

import asyncio
import json
import os
import sys
import types
from pathlib import Path

import pytest

from rook_hub.plugins import DEFAULTS
from test_house_agent import Rig, _configure, replies

CAPTURED = Path(__file__).resolve().parent / "fixtures" / "claude-stream-json"
WHY = "The chat streaming tests (brief S3)."


def lines(name):
    return (CAPTURED / f"{name}.jsonl").read_text().splitlines()


def engine():
    """agents-claude-code's worker part, run as a worker runs it."""
    saved = sys.modules.pop("java", None)
    try:
        namespace = {}
        exec(compile((DEFAULTS / "agents-claude-code" / "worker.py").read_text(), "worker.py", "exec"), namespace)
        return types.SimpleNamespace(**namespace)
    finally:
        if saved is not None:
            sys.modules["java"] = saved


class Clock:
    def __init__(self, step=0.0):
        self.now, self.step = 100.0, step

    def __call__(self):
        self.now += self.step
        return self.now


def translate(name, step=0.0):
    got = []
    t = engine().Turn(got.append, clock=Clock(step))
    for line in lines(name):
        t.line(line)
    t.flush()
    return t, got


# -- the engine: Claude Code's lines into progress ---------------------------------------------------

def test_tool_calls_and_their_results_become_steps():
    """A captured turn: Bash, ToolSearch (the CLI loading Rook's tool), a Rook call that opened a stream
    and one that was refused, then the reply."""
    t, got = translate("tools")
    steps = [g for g in got if g["progress"] == "step"]
    assert [{k: v for k, v in s.items() if k != "step"} for s in steps] == [
        {"progress": "step", "tool": "Bash", "summary": "echo hello-from-bash"},
        {"progress": "step", "tool": "ToolSearch", "summary": "select:mcp__rook__call"},
        {"progress": "step", "tool": "rook", "cap": "shell.open", "worker": "cachyrig", "why": "Check uptime"},
        {"progress": "step", "tool": "rook", "cap": "nope.cap", "worker": "cachyrig", "why": "Try a missing cap"}]
    done = {g["step"]: g for g in got if g["progress"] == "done"}
    assert set(done) == {s["step"] for s in steps}         # every step ends
    bash, search, opened, refused = (done[s["step"]] for s in steps)
    assert bash == {"progress": "done", "step": steps[0]["step"], "ok": True, "summary": "hello-from-bash"}
    assert search == {"progress": "done", "step": steps[1]["step"], "ok": True}
    assert opened == {"progress": "done", "step": steps[2]["step"], "ok": True, "worker": "cachyrig",
                      "stream": "brisk-amber-otter", "summary": '{"stream":"brisk-amber-otter"}'}
    assert refused == {"progress": "done", "step": steps[3]["step"], "ok": False,
                       "summary": "unknown_cap: cachyrig does not serve nope.cap."}
    # each step is reported before its result, and the result before the next step
    order = [(g["progress"], g.get("step")) for g in got if g["progress"] in ("step", "done")]
    assert order.index(("done", steps[2]["step"])) < order.index(("step", steps[3]["step"]))
    # the reply streamed in full, and is what the turn answers
    text = "".join(g.get("text", "") for g in got if g["progress"] == "delta")
    assert text == t.result["result"] and text.startswith("Ran the echo")
    assert engine().parse(0, "\n".join(lines("tools")).encode(), b"")["text"] == text
    # usage as each request starts and ends; the last is the result's totals
    usage = [g for g in got if g["progress"] == "usage"]
    assert len(usage) == 4 * 2 + 1
    assert usage[-1] == {"progress": "usage", "tokens_in": 8 + 8743 + 72158, "tokens_out": 575,
                         "elapsed": usage[-1]["elapsed"]}
    assert all(set(g) == {"progress", "tokens_in", "tokens_out", "elapsed"} for g in usage)
    assert [u["tokens_out"] for u in usage[:-1]] == sorted(u["tokens_out"] for u in usage[:-1])


def test_thinking_streams_beside_the_reply():
    t, got = translate("thinking")
    deltas = [g for g in got if g["progress"] == "delta"]
    assert "".join(g.get("thinking", "") for g in deltas).startswith("The arithmetic checks out: 17 times 23 is 391.")
    assert "".join(g.get("text", "") for g in deltas) == t.result["result"]
    assert all(set(g) <= {"progress", "text", "thinking"} for g in deltas)


def test_text_is_coalesced_to_about_ten_events_a_second():
    """One delta per EVERY seconds at most, and pending text always goes out before a step or the result."""
    every = engine().EVERY
    assert every == 0.1
    _, still = translate("tools", step=0.0)        # no time passes: one delta per run of text
    assert len([g for g in still if g["progress"] == "delta"]) == 1
    _, fast = translate("tools", step=every / 4)   # a line every 25 ms
    deltas = [g for g in fast if g["progress"] == "delta"]
    text_lines = sum('"text_delta"' in line for line in lines("tools"))
    assert 1 < len(deltas) <= text_lines / 4 + 1
    kinds = [g["progress"] for g in fast]
    last_text = max(i for i, k in enumerate(kinds) if k == "delta")
    assert "delta" not in kinds[last_text + 1:] and kinds[-1] == "usage"      # nothing held back
    assert "".join(g.get("text", "") for g in deltas) == "".join(g.get("text", "") for g in still)


def test_rook_calls_still_running_and_other_tools():
    e = engine()
    call = "mcp__rook__call"
    running = {"content": [{"type": "text", "text": json.dumps(
        {"id": "c1", "running": True, "worker": "kaiju", "stream": "quiet-red-heron", "next": "Follow it ..."})}]}
    assert e.outcome(call, {"worker": "kaiju"}, running) == {
        "ok": True, "summary": "still running", "worker": "kaiju", "stream": "quiet-red-heron"}
    answered = {"content": [{"type": "text", "text": '{"code": 0, "out": "up 3 days"}'}]}
    assert e.outcome(call, {"worker": "kaiju"}, answered) == {"ok": True, "summary": '{"code":0,"out":"up 3 days"}'}
    assert e.step("mcp__rook__stream", {"action": "read", "stream": "quiet-red-heron", "wait": 40}) == {
        "tool": "rook.stream", "stream": "quiet-red-heron"}
    assert e.step("mcp__rook__caps", {"match": "shell."}) == {"tool": "rook.caps", "summary": '{"match":"shell."}'}
    assert e.step("Read", {"file_path": "/etc/hosts"}) == {"tool": "Read", "summary": "/etc/hosts"}
    assert e.step("Edit", {}) == {"tool": "Edit"}
    assert e.step("Bash", {"command": "x" * 400})["summary"] == "x" * 159 + "…"


def test_a_turn_only_asks_for_partial_messages_when_it_reports():
    """Without progress the command line is what it was (dreams, and an engine nobody watches)."""
    e = engine()
    settings = dict(e.DEFAULTS, door_url="http://hub/mcp")
    assert "--include-partial-messages" not in e.argv(settings)
    assert e.argv(settings, partial=True)[5:9] == ["--include-partial-messages", "--thinking-display", "summarized",
                                                   "--model"]


# -- the hub: progress into the turn's own conversation --------------------------------------------

STAND_IN = """#!{python}
import json, os, sys, time
argv = sys.argv[1:]
sys.stdin.read()
with open({log!r}, "a") as f:
    f.write(json.dumps(argv) + "\\n")
spec = json.load(open({spec!r}))
for i, line in enumerate(open(spec["lines"]).read().splitlines()):
    if spec.get("hold") and i == spec.get("at", 0):
        while not os.path.exists(spec["hold"]):
            time.sleep(0.02)
    print(line, flush=True)
    time.sleep(spec.get("gap", 0))
"""


class Claude:
    """A stand-in `claude` on the worker that writes the lines of a capture, as the real CLI did; `hold`
    stops it before line `at` until `release()`."""

    def __init__(self, tmp_path):
        self.path, self.log, self.spec = tmp_path / "claude", tmp_path / "claude.log", tmp_path / "claude.json"
        self.hold = tmp_path / "release"
        self.path.write_text(STAND_IN.format(python=sys.executable, log=str(self.log), spec=str(self.spec)))
        self.path.chmod(0o755)

    def plays(self, name, gap=0.0, at=None):
        self.hold.unlink(missing_ok=True)
        spec = {"lines": str(CAPTURED / f"{name}.jsonl"), "gap": gap}
        if at is not None:
            spec.update(hold=str(self.hold), at=at)
        self.spec.write_text(json.dumps(spec))

    def release(self):
        self.hold.write_text("go")

    def argv(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


def run(tmp_path, body):
    async def main():
        async with Rig(tmp_path) as rig:
            claude = Claude(tmp_path)
            await _configure(rig, {"claude": str(claude.path)})
            await rig.ok("hub", "setting.set", plugin="agents", key="backend", value=None)   # agents-claude-code
            await body(rig, claude)
    asyncio.run(main())


def working(events):
    return [e for e in events if e["type"] == "status" and e["data"].get("state") == "working"]


def turn_of(events, reply_seq):
    """The events of the turn whose reply is at reply_seq: from its prompt to its reply."""
    prompt = max(e["seq"] for e in events if e["type"] == "turn" and e["data"]["role"] == "prompt"
                 and e["seq"] < reply_seq)
    return [e for e in events if prompt <= e["seq"] <= reply_seq]


def test_a_turn_reports_into_its_conversation_before_the_reply(tmp_path):
    """The whole path: the house agent opens agents-claude-code.progress on the engine's worker, the turn
    reports there, and every line lands in the conversation as a status event between the prompt and an
    unchanged reply. working is true while the turn runs and false after; the progress stream is closed.
    Once the reply is in, the turn's deltas and all its usage but the last are gone (Bake's ruling, live PR
    501): its steps, their results and that last usage stay, and a reader's cursor holds."""
    async def body(rig, claude):
        claude.plays("tools", at=82)                    # held after the reply's text, before the result
        await rig.say("show me", wait=False)
        mid = await rig.until(lambda got: "".join(e["data"].get("text", "") for e in working(got)).endswith("as expected."))
        assert (await rig.events())["working"] is True
        assert not replies(mid)
        live = working(mid)
        kinds = [e["data"]["progress"] for e in live]
        assert kinds.count("step") == 4 and kinds.count("done") == 4 and kinds.count("usage") > 1
        streamed = "".join(e["data"].get("text", "") for e in live if e["data"]["progress"] == "delta")
        on_a_delta = next(e["seq"] for e in live if e["data"]["progress"] == "delta")
        claude.release()
        events = await rig.until(lambda got: len(replies(got)) == 1)
        assert (await rig.events())["working"] is False
        reply = next(e for e in events if e["type"] == "turn" and e["data"]["role"] == "reply")
        assert reply["data"]["text"] == streamed and streamed.startswith("Ran the echo")
        assert reply["data"]["usage"]["output_tokens"] == 575
        turn = turn_of(events, reply["seq"])
        assert [e["type"] for e in turn[1:-1]] == ["status"] * (len(turn) - 2)     # only progress in between
        shown = working(turn)
        assert {e["by"] for e in shown} == {"agents-claude-code"}
        kept = [e["data"]["progress"] for e in shown]
        assert sorted(kept) == ["done"] * 4 + ["step"] * 4 + ["usage"] and kept[-1] == "usage"   # no delta, one usage
        assert [e for e in live if e["data"]["progress"] in ("step", "done")] == shown[:-1]          # as they were
        assert shown[-1]["data"] == {"state": "working", "progress": "usage", "tokens_in": 8 + 8743 + 72158,
                                     "tokens_out": 575, "elapsed": shown[-1]["data"]["elapsed"]}
        assert [e["seq"] for e in events] == sorted(e["seq"] for e in events) and events[-1] == reply   # holes only
        # a reader whose cursor sat on a deleted delta reads on from there
        after = await rig.events(after=on_a_delta)
        assert after["events"] and after["events"][-1] == reply and all(e["seq"] > on_a_delta for e in after["events"])
        assert "--include-partial-messages" in claude.argv()[-1]
        # the progress stream: one per turn, opened as the person, closed by the engine, its recording gone
        found = (await rig.tool("stream", action="search", query="agents-claude-code.progress"))[1]["streams"]
        assert len(found) == 1 and not found[0]["open"] and found[0]["closed_by"] == "worker"
        assert found[0]["opened_by"] == rig.hub.auth.get_user(rig.user["guid"])["moniker"]
        assert (await rig.tool("stream", action="read", stream=found[0]["moniker"]))[1]["entries"] == []
        # the next turn resumes the session, reports again, and numbers on after the last
        await rig.say("again", wait=False)
        events = await rig.until(lambda got: len(replies(got)) == 2)
        assert len(working(events)) == 2 * len(shown) and events[-1]["seq"] > reply["seq"]
        assert "b197450b-5679-4184-bcfd-07760efe6c1e" in claude.argv()[-1]
    run(tmp_path, body)


def test_progress_goes_to_the_conversation_the_turn_belongs_to(tmp_path):
    """Live's fault (brief S3, 1): its engine reported only where the turn's person sat in the session,
    so a turn for a message from someone else (in 0.5, another agent) showed nothing. Here the agents
    plugin writes progress into the conversation it queued the turn for, whoever sent the message: a job's
    message here, and nothing reaches anyone else's conversation."""
    async def body(rig, claude):
        claude.plays("thinking")                           # thinking and one step: step, done, usage stay
        bob = rig.hub.auth.create_user("Bob", "his password")
        bobs = rig.hub.auth.mint("agent", user=bob["guid"])
        failed, sent = await rig.tool("call", token=bobs, worker="hub", cap="agent.chat.send",
                                      args={"agent": "house", "text": "Bob here"}, why=WHY)
        assert not failed, sent
        await rig.ok("hub", "job.create", title="Tell the house agent", match={"event": "house.ping"},
                     call={"worker": "hub", "cap": "agent.chat.send", "args": {"agent": "house", "text": "from a job"}})
        await rig.ok("hub", "event.emit", name="house.ping", payload={})
        events = await rig.until(lambda got: len(replies(got)) == 1)
        assert events[0]["data"]["from"].startswith("job:")
        # its thinking streamed here and went once the reply landed (Bake's ruling): its last usage stays
        assert [e["data"]["progress"] for e in working(events)] == ["step", "done", "usage"]
        assert working(events)[-1]["data"]["tokens_out"] > 0
        failed, bobs_own = await rig.tool("call", token=bobs, worker="hub", cap="agent.chat.read",
                                          args={"agent": "house"}, why=WHY)
        assert not failed
        bobs_reply = next(e for e in bobs_own["events"] if e["type"] == "turn" and e["data"]["role"] == "reply")
        assert len(working(turn_of(bobs_own["events"], bobs_reply["seq"]))) == len(working(events))
        assert len(working(bobs_own["events"])) == len(working(events))      # his turn's, and only his
    run(tmp_path, body)


def test_an_engine_that_does_not_report_runs_as_before(tmp_path):
    """echo-engine's turn takes no progress and it has no progress stream: no stream is opened, the turn
    gets no progress argument and the conversation is what it was."""
    async def body(rig, claude):
        await rig.ok("hub", "setting.set", plugin="agents", key="backend", value="echo-engine.turn")
        sent = await rig.say("plain")
        assert sent["text"].startswith("echo 1: plain")
        events = (await rig.events())["events"]
        assert [e["type"] for e in events] == ["input", "turn", "turn"] and not working(events)
        assert (await rig.tool("stream", action="search", query="progress"))[1]["streams"] == []
        journal = (await rig.tool("journal", cap="agents-claude-code.progress"))[1]["entries"]
        assert journal == []
    run(tmp_path, body)


def test_stopping_a_turn_ends_its_progress(tmp_path):
    """Closing the call a prompt names stops the turn, as before: its progress stream closes too, what it
    reported stays, the error follows it, working is false."""
    async def body(rig, claude):
        claude.plays("tools", at=40)
        await rig.say("then stop", wait=False)
        events = await rig.until(lambda got: len(working(got)) >= 2 and any(e["data"].get("call") for e in got))
        call = next(e["data"]["call"] for e in events if e["data"].get("call"))
        failed, closed = await rig.tool("stream", action="close", stream=call, why="Enough.")
        assert not failed, closed
        events = await rig.until(lambda got: got[-1]["type"] == "status" and got[-1]["data"]["state"] == "error")
        assert "stopped this call" in events[-1]["data"]["error"] and working(events)
        assert (await rig.events())["working"] is False
        found = (await rig.tool("stream", action="search", query="agents-claude-code.progress"))[1]["streams"]
        assert len(found) == 1 and not found[0]["open"]
    run(tmp_path, body)


def test_a_hub_restart_mid_turn_still_says_send_it_again(tmp_path):
    """A message left unanswered when the hub stopped is answered with an error, as before, even when the
    turn had reported progress after its prompt."""
    async def body(rig, claude):
        claude.plays("tools", at=50)
        await rig.say("interrupted", wait=False)
        await rig.until(lambda got: len(working(got)) >= 3)
        await rig.stop_hub()
        await rig.start_hub()
        await rig.linked()
        events = (await rig.events())["events"]
        assert events[-1]["type"] == "status" and "send it again" in events[-1]["data"]["error"]
        assert working(events) and not [e for e in working(events) if e["data"]["progress"] == "delta"]   # tidied
        assert [e["data"]["progress"] for e in working(events)].count("usage") == 1
        claude.release()
    run(tmp_path, body)


def test_chat_tail_reads_a_steps_terminal_as_plain_text(tmp_path):
    """agent.chat.tail: a terminal a step opened, read after a cursor, colours gone."""
    async def body(rig, claude):
        opened = await rig.ok(rig.moniker, "shell.open", cmd="printf '\\033[32mgreen\\033[0m line\\r\\nnext\\n'",
                              pty=False)
        got, text = {"next": 0, "closed": False}, ""
        while not got["closed"]:
            got = await rig.ok("hub", "agent.chat.tail", worker=rig.moniker, stream=opened["stream"],
                               after=got["next"], wait=5)
            text += got["text"]
        assert text == "green line\nnext\n"
        again = await rig.ok("hub", "agent.chat.tail", worker=rig.moniker, stream=opened["stream"], after=got["next"])
        assert again == {"text": "", "next": got["next"], "closed": True}
    run(tmp_path, body)


# -- the dock, in a real browser at a phone's width ----------------------------------------------

LIVE = """#!{python}
import json, os, sys, time, urllib.request
argv = sys.argv[1:]
prompt = sys.stdin.read()
spec = json.load(open({spec!r}))
if "backup" not in prompt:                 # any other message: a short answer at once
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "Hello.",
                      "session_id": "s-live", "usage": {{"input_tokens": 900, "output_tokens": 3}}}}), flush=True)
    sys.exit(0)
door = json.load(open(argv[argv.index("--mcp-config") + 1]))["mcpServers"]["rook"]


def out(o):
    print(json.dumps(o), flush=True)


def ev(e):
    out({{"type": "stream_event", "event": e, "parent_tool_use_id": None}})


def words(kind, text):
    for w in text.split(" "):
        ev({{"type": "content_block_delta", "delta": {{"type": kind + "_delta", kind: w + " "}}}})
        time.sleep(0.04)


def call(cap, args, why):
    body = json.dumps({{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {{"name": "call", "arguments": {{
        "worker": spec["worker"], "cap": cap, "args": args, "why": why}}}}}}).encode()
    request = urllib.request.Request(door["url"], data=body, method="POST",
                                     headers=dict(door["headers"], **{{"Content-Type": "application/json"}}))
    with urllib.request.urlopen(request) as reply:
        result = json.loads(reply.read())["result"]
    return result["content"][0]["text"], result["isError"]


ev({{"type": "message_start", "message": {{"usage": {{"input_tokens": 1200, "cache_read_input_tokens": 36000}}}}}})
words("thinking", "The person wants last night's backup log. I'll follow it on a terminal.")
use = {{"worker": spec["worker"], "cap": "shell.open", "args": {{"cmd": spec["cmd"], "pty": False}},
       "why": "Follow last night's backup log"}}
out({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "id": "toolu_live1", "name": "mcp__rook__call",
                                                  "input": use}}]}}, "parent_tool_use_id": None}})
text, failed = call("shell.open", use["args"], use["why"])
out({{"type": "user", "message": {{"content": [{{"type": "tool_result", "tool_use_id": "toolu_live1", "is_error": failed,
                                             "content": [{{"type": "text", "text": text}}]}}]}}, "parent_tool_use_id": None}})
ev({{"type": "message_delta", "usage": {{"output_tokens": 60}}}})
ev({{"type": "message_stop"}})
while not os.path.exists(spec["hold"]):
    time.sleep(0.02)
ev({{"type": "message_start", "message": {{"usage": {{"input_tokens": 400, "cache_read_input_tokens": 37000}}}}}})
words("text", spec["reply"])
ev({{"type": "message_delta", "usage": {{"output_tokens": 152}}}})
ev({{"type": "message_stop"}})
out({{"type": "result", "subtype": "success", "is_error": False, "result": spec["reply"].strip(), "session_id": "s-live",
     "usage": {{"input_tokens": 1600, "cache_read_input_tokens": 73000, "output_tokens": 212}}}})
"""

REPLY = ("The backup box is fine. /srv is at 67 percent (610 GB free), and last night's backup finished at 02:14 "
         "with no errors; its log is folded under this message if you want to look.")


@pytest.mark.skipif(__import__("shutil").which("google-chrome-stable") is None, reason="no Chrome to drive the dock with")
def test_the_dock_shows_the_turn_as_it_happens_at_a_phones_width(tmp_path):
    """The real agents and agents-claude-code plugins with a stand-in `claude` that makes a real Rook call
    through the turn's door (shell.open on the worker, a slow log with colours), then writes its reply a
    word at a time. In headless Chrome at 390 by 844: the live block shows the thinking, the step with the
    terminal's last lines, the reply as it streams and the meter; when the reply lands it folds into one
    line under it, which opens to the step; nothing is wider than the screen at any point."""
    from test_site import browser, login
    from test_site_dock import Chrome
    import yarl
    PHONE = {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True, "screenWidth": 390, "screenHeight": 844}
    FITS = "(() => { const l = document.querySelector('#dock-log'); return l.scrollWidth <= l.clientWidth && document.documentElement.scrollWidth <= innerWidth; })()"
    TEXTS = "[...document.querySelectorAll('#dock-log .msg.them > .text')].map(t => t.textContent)"

    async def main():
        async with Rig(tmp_path) as rig:
            stand_in, spec, hold = tmp_path / "claude", tmp_path / "live.json", tmp_path / "release"
            stand_in.write_text(LIVE.format(python=sys.executable, spec=str(spec)))
            stand_in.chmod(0o755)
            log = "for n in 1 2 3 4 5 6 7 8 9 10; do printf '\\033[32m==\\033[0m backup step %s of 10\\n' $n; sleep 0.3; done"
            spec.write_text(json.dumps({"worker": rig.moniker, "cmd": log, "hold": str(hold), "reply": REPLY}))
            await _configure(rig, {"claude": str(stand_in)})
            await rig.ok("hub", "setting.set", plugin="agents", key="backend", value=None)
            await rig.say("hello")                          # a first turn, so the dock opens on a conversation
            async with browser() as client:
                assert (await login(client, rig.url, "Alice", "a password"))[0] == 200
                cookie = client.cookie_jar.filter_cookies(yarl.URL(rig.url))["rook_session"].value
            async with Chrome() as page:
                await page.cmd("Emulation.setDeviceMetricsOverride", **PHONE)
                await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=rig.url)
                await page.cmd("Page.navigate", url=rig.url + "/workers")
                await page.until("document.body.classList.contains('dock-open') && !document.querySelector('#dock').hidden")
                await page.until(f"{TEXTS}.length === 1")
                await page.type("How did last night's backup go?")
                # live: thinking, the step running then done, its terminal's last lines, the meter
                await page.until("!!document.querySelector('#dock-wait.doing .think:not([hidden])')")
                await page.until("[...document.querySelectorAll('#dock-wait .step .what')].some(w => w.textContent === "
                                 f"'shell.open on {rig.moniker}')")
                await page.until("document.querySelector('#dock-wait .step .why').textContent === \"Follow last night's backup log\"")
                await page.until("!!document.querySelector('#dock-wait .step.ok')")
                await page.until("(document.querySelector('#dock-wait .step .tail') || {}).textContent?.includes('backup step 3 of 10')")
                tail = await page.js("document.querySelector('#dock-wait .step .tail').textContent")
                assert "\x1b" not in tail and "[32m" not in tail and tail.startswith("== backup step")
                assert await page.js("document.querySelector('#dock-wait .meter').textContent.includes('in')")
                assert await page.js(FITS)
                await page.shot("phone-live-step.png")
                await page.until("document.querySelector('#dock-wait .step .tail').textContent.includes('backup step 10 of 10')")
                assert await page.js("document.querySelector('#dock-wait .step .tail').textContent") == "\n".join(
                    f"== backup step {n} of 10" for n in range(4, 11))     # its last lines, as 0.5 kept them
                hold.write_text("go")
                # the reply streams into the live block before it lands
                await page.until("(t => t && !t.hidden && t.textContent.length > 0 && t.textContent.length < "
                                 f"{len(REPLY) - 10})(document.querySelector('#dock-wait > .text'))")
                assert await page.js(FITS)
                await page.shot("phone-live-reply.png")
                # landed: the block is gone, the reply is whole and the fold sits under it
                await page.until("!document.querySelector('#dock-wait')")
                assert (await page.js(TEXTS))[-1] == REPLY
                summary = await page.js("[...document.querySelectorAll('#dock-log .msg.them details.did > summary')].pop().textContent")
                assert summary.startswith("1 step · ") and summary.endswith(" · 212 tokens"), summary
                await page.js("[...document.querySelectorAll('#dock-log details.did')].pop().open = true; true")
                await page.until("(b => b.scrollTop > 0 && b.scrollTop + b.clientHeight >= b.scrollHeight - 1)"
                                 "(document.querySelector('#dock-log details.did[open] .tail'))")    # its last line in view
                assert await page.js("[...document.querySelectorAll('#dock-log details.did')].pop()"
                                     ".querySelector('.step.ok .what').textContent") == f"shell.open on {rig.moniker}"
                assert await page.js(FITS)
                await page.shot("phone-folded.png")
                # a fresh load: everything folded, nothing live
                await page.cmd("Page.reload")
                await page.until(f"{TEXTS}.length === 2 && !document.querySelector('#dock-wait')")
                assert await page.js("document.querySelectorAll('#dock-log details.did').length") == 2      # each turn's
                assert [e for e in page.errors if "WebGL" not in e] == []
    asyncio.run(main())
