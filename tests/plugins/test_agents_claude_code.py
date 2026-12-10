"""agents-claude-code.turn on the hub against a fake ``claude`` on the PATH of
a worker with only the primitives (port_helpers.on_worker): the argv it
builds, the prompt on stdin, resume, the work folder and MCP config on the
worker, the door token by name, errors and the timeout; and its stream-json
lines (captured from the real CLI, 2.1.336, in tests/fixtures/claude-stream-json)
turned into progress in the agent's session stream."""

import json
from pathlib import Path

import pytest

from port_helpers import CONTRACTS, PLUGINS, on_worker
from rook.kit.ctx import KitError, load_run
from rook.kit.manifest import check, load
from rook.streams import SqliteStore, Streams

FOLDER = PLUGINS / "agents-claude-code"
CAPTURED = Path(__file__).resolve().parent.parent / "fixtures" / "claude-stream-json"
STREAM_JSON = ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
               "--thinking-display", "summarized"]

CLAUDE = """
prompt = sys.stdin.read()
with open(os.path.join(os.path.dirname(sys.argv[0]), "claude.stdin"), "a") as f:
    f.write(prompt + "\\n---\\n")
with open(os.path.join(os.path.dirname(sys.argv[0]), "claude.cwd"), "w") as f:
    f.write(os.getcwd())
mode = os.environ.get("FAKE_CLAUDE", "ok")
if mode == "ok":
    sys.stderr.write("a warning {not json}\\n")
    sid = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-1"
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "hi: " + prompt,
                      "session_id": sid, "usage": {"input_tokens": 5, "output_tokens": 2, "server_tool_use": {}},
                      "cwd": os.getcwd()}))
elif mode == "error":
    print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "Credit balance is too low"}))
elif mode == "crash":
    sys.stderr.write("not logged in\\n")
    sys.exit(1)
elif mode == "slow":
    import time
    time.sleep(30)
elif mode == "replay":                 # lines the real CLI wrote
    sys.stdout.write(open(os.environ["FAKE_CLAUDE_LINES"]).read())
    sys.exit(int(os.environ.get("FAKE_CLAUDE_EXIT", "0")))
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("OS", raising=False)
    return folder


def turn(settings=None, **args):
    return on_worker("agents-claude-code", "agents-claude-code.turn", args,
                     settings={"worker": "w1", **(settings or {})})


def test_a_turn_and_its_resume(home, bins, tmp_path):
    bins.add("claude", CLAUDE)
    out, seen = turn(prompt="hello", system="You are pm.")
    assert out == {"text": "hi: hello", "session": "sess-1", "usage": {"input_tokens": 5, "output_tokens": 2}}
    (call,) = bins.calls("claude")
    assert call["argv"] == [*STREAM_JSON, "--model", "opus",
                            "--append-system-prompt", "You are pm.",
                            "--setting-sources", "project,local", "--strict-mcp-config"]
    work = home / ".rook-plugins" / "agents-claude-code" / "work"
    assert (bins.dir / "claude.cwd").read_text() == str(work)        # the same folder every turn
    (opened,) = [a for c, a in seen if c == "shell.open"]
    assert opened["pty"] is False and opened["stdin"] == "hello" and "env" not in opened
    out, _ = turn({"model": "", "permission_mode": "acceptEdits", "allowed_tools": ["Read", "Bash(git:*)"],
                   "mcp_config": "/etc/rook/mcp.json", "isolate": False},
                  prompt="again", session="sess-9", model="haiku", cwd="~", effort="high")
    assert out["session"] == "sess-9"
    assert bins.calls("claude")[1]["argv"] == [
        *STREAM_JSON, "--resume", "sess-9", "--model", "haiku",
        "--permission-mode", "acceptEdits", "--allowedTools", "Read,Bash(git:*)", "--mcp-config", "/etc/rook/mcp.json"]
    assert (bins.dir / "claude.cwd").read_text() == str(home)          # ~ is the worker's home
    assert (bins.dir / "claude.stdin").read_text() == "hello\n---\nagain\n---\n"


@pytest.mark.parametrize("args", [{"session": "--dangerously-skip-permissions"},
                                  {"session": "--permission-mode=bypassPermissions"},
                                  {"model": "--settings=/tmp/hooks.json"}])
def test_session_and_model_are_never_options(home, bins, args):
    bins.add("claude", CLAUDE)
    with pytest.raises(KitError, match="bad args"):
        turn(prompt="hi", **args)
    assert not bins.calls("claude")


@pytest.mark.parametrize("mode, error", [
    ("error", "Claude Code: Credit balance is too low"),
    ("crash", r"Claude Code failed \(exit 1\): not logged in"),
])
def test_failures_say_why(home, bins, monkeypatch, mode, error):
    bins.add("claude", CLAUDE)
    monkeypatch.setenv("FAKE_CLAUDE", mode)
    with pytest.raises(KitError, match=error):
        turn(prompt="x")


def test_a_slow_turn_is_killed(home, bins, monkeypatch):
    import subprocess
    bins.add("claude", CLAUDE)
    monkeypatch.setenv("FAKE_CLAUDE", "slow")
    with pytest.raises(KitError, match="took longer than 300ms") as e:
        turn(prompt="x", timeout="300ms")
    assert e.value.retry
    ps = subprocess.run(["pgrep", "-f", str(bins.dir / "claude")], capture_output=True, text=True)
    assert ps.stdout.strip() == ""


def test_missing_worker_program_and_folder(home, bins):
    with pytest.raises(KitError, match="set agents-claude-code.worker"):
        on_worker("agents-claude-code", "agents-claude-code.turn", {"prompt": "x"})
    with pytest.raises(KitError, match="nope not found: install Claude Code or set agents-claude-code.claude"):
        turn({"claude": "nope"}, prompt="x")
    with pytest.raises(KitError, match="not found: .*missing"):
        turn(prompt="x", cwd=str(home / "missing"))


def test_it_runs_on_the_hub_and_provides_the_agent_backend_contract():
    data, issues = check(FOLDER, CONTRACTS)
    assert data is not None and [str(i) for i in issues] == []
    m = load(FOLDER, CONTRACTS).data
    assert m["runs_on"] == "hub" and m["provides"] == {"agent.backend": "agents-claude-code.turn"}
    assert json.dumps(m["caps"]["agents-claude-code.turn"]["result"]["fields"]["session"]) == \
        json.dumps({"type": "str", "required": True})


def test_system_three_is_its_model_three_setting(home, bins):
    bins.add("claude", CLAUDE)
    turn(prompt="x", model="three")
    turn({"model_three": "claude-haiku-5-5"}, prompt="x", model="three")
    turn(prompt="x", model="two")
    models = [c["argv"][c["argv"].index("--model") + 1] for c in bins.calls("claude")]
    assert models == ["haiku", "claude-haiku-5-5", "opus"]


def test_a_turn_reaches_rook_with_its_token_by_name(home, bins):
    """The door's token name goes on untouched in the process's environment
    (the hub resolves it on the hop to the worker); the MCP config on the
    worker names the variable, never the token, and Rook's tools are allowed."""
    bins.add("claude", CLAUDE + """
cfg = argv[argv.index("--mcp-config") + 1:]
with open(os.path.join(os.path.dirname(sys.argv[0]), "mcp.seen"), "w") as f:
    json.dump([json.load(open(p)) for p in cfg if p.endswith(".json")], f)
""")
    ref = "{{secret:turn-abc}}"
    _, seen = turn({"mcp_config": "/dev/null", "allowed_tools": ["Read"]}, prompt="hi", door=ref)
    (opened,) = [a for c, a in seen if c == "shell.open"]
    assert opened["env"] == {"ROOK_DOOR_TOKEN": ref}
    argv = bins.calls("claude")[0]["argv"]
    assert argv[argv.index("--allowedTools") + 1] == "Read,mcp__rook"
    i = argv.index("--mcp-config")
    config = home / ".rook-plugins" / "agents-claude-code" / "rook-mcp.json"
    assert argv[i + 1:i + 3] == ["/dev/null", str(config)] and argv[i + 3] == "--setting-sources"
    assert json.loads((bins.dir / "mcp.seen").read_text()) == [{"mcpServers": {"rook": {
        "type": "http", "url": "http://127.0.0.1:8741/mcp",
        "headers": {"Authorization": "Bearer ${ROOK_DOOR_TOKEN}"}}}}]
    assert bins.calls("claude")[0]["env"]["ROOK_DOOR_TOKEN"] == ref        # the fake worker resolves nothing
    with pytest.raises(KitError, match="door_url"):
        turn({"door_url": ""}, prompt="hi", door=ref)


def test_its_models_need_no_worker():
    """The aliases the CLI takes (its own list), and the model setting; the worker isn't asked."""
    out, seen = on_worker("agents-claude-code", "agents-claude-code.models", settings={"worker": ""})
    assert out == {"models": ["sonnet", "opus", "haiku", "fable"], "default": "opus"} and seen == []


# -- progress: stream-json as it arrives ------------------------------------------------------

def lines(name):
    return (CAPTURED / f"{name}.jsonl").read_text().splitlines()


def code(name):
    modules = {}
    load_run(FOLDER, "scripts/claude.py:turn", modules)
    return getattr(next(iter(modules.values())), name)


class Clock:
    def __init__(self, step=0.0):
        self.now, self.step = 100.0, step

    def __call__(self):
        self.now += self.step
        return self.now


def translate(name, step=0.0):
    got = []
    t = code("Turn")(got.append, clock=Clock(step))
    for line in lines(name):
        t.line(line)
    t.flush()
    return t, got


def test_tool_calls_and_their_results_become_steps():
    """A captured turn: Bash, ToolSearch (the CLI loading Rook's tool), a Rook
    call that answered a stream and one that was refused, then the reply."""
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
    assert search["ok"] is True
    assert opened == {"progress": "done", "step": steps[2]["step"], "ok": True, "worker": "cachyrig",
                      "stream": "s_0123456789abcdef", "summary": '{"stream":"s_0123456789abcdef"}'}
    assert refused == {"progress": "done", "step": steps[3]["step"], "ok": False, "summary": "denied: no such cap"}
    # each step is reported before its result, and the result before the next step
    order = [(g["progress"], g.get("step")) for g in got if g["progress"] in ("step", "done")]
    assert order.index(("done", steps[2]["step"])) < order.index(("step", steps[3]["step"]))
    # the reply streamed in full, and is the result's text
    text = "".join(g.get("text", "") for g in got if g["progress"] == "delta")
    assert text == t.result["result"] and text.startswith("Ran the echo")
    # usage as each request starts and ends; the last is the result's totals
    usage = [g for g in got if g["progress"] == "usage"]
    assert len(usage) == 4 * 2 + 1
    assert usage[-1] == {"progress": "usage", "tokens_in": 8 + 8743 + 72158, "tokens_out": 575,
                         "elapsed": usage[-1]["elapsed"]}
    assert all(set(g) == {"progress", "tokens_in", "tokens_out", "elapsed"} for g in usage)
    assert [u["tokens_out"] for u in usage[:-1]] == sorted(u["tokens_out"] for u in usage[:-1])
    out = code("parse")(None, 0, t.result, t.stray)
    assert out["session"] == "b197450b-5679-4184-bcfd-07760efe6c1e" and out["text"] == text


def test_thinking_streams_beside_the_reply():
    t, got = translate("thinking")
    deltas = [g for g in got if g["progress"] == "delta"]
    thinking = "".join(g.get("thinking", "") for g in deltas)
    assert thinking.startswith("The arithmetic checks out: 17 times 23 is 391.")
    assert "".join(g.get("text", "") for g in deltas) == t.result["result"]
    assert all(set(g) <= {"progress", "text", "thinking"} for g in deltas)


def test_text_is_coalesced_to_about_ten_events_a_second():
    """One delta per EVERY seconds at most, and pending text always goes out
    before a step or the result, never after them."""
    every = code("EVERY")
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


def test_without_a_reporter_only_the_result_is_kept():
    t = code("Turn")(None)
    for line in lines("tools"):
        t.line(line)
    t.flush()
    assert t.result["type"] == "result" and t.tools == {} and t.text == ""


def test_a_rook_call_still_running_or_held_and_other_rook_tools():
    outcome, step = code("outcome"), code("step")
    call = "mcp__rook__call"
    running = {"content": [{"type": "text", "text": json.dumps(
        {"id": "c_1", "running": True, "worker": "rook", "stream": "s_00000000000000aa"})}]}
    assert outcome(call, {"worker": "kaiju"}, running) == {
        "ok": True, "summary": "still running", "worker": "rook", "stream": "s_00000000000000aa"}
    held = {"content": [{"type": "text", "text": '{"id":"c_2","ok":false,"held":true,"hold":"h_1"}'}],
            "is_error": False}
    assert outcome(call, {}, held) == {"ok": True, "summary": "held: waits for a person (h_1)"}
    assert step("mcp__rook__stream", {"worker": "kaiju", "stream": "s_00000000000000bb", "why": "follow it",
                                      "wait": 40}) == {
        "tool": "rook.stream", "worker": "kaiju", "stream": "s_00000000000000bb", "why": "follow it"}
    assert step("mcp__rook__caps", {"match": "shell."}) == {"tool": "rook.caps", "summary": '{"match":"shell."}'}
    assert step("Read", {"file_path": "/etc/hosts"}) == {"tool": "Read", "summary": "/etc/hosts"}
    assert step("Edit", {}) == {"tool": "Edit"}
    assert step("Bash", {"command": "x" * 400})["summary"] == "x" * 159 + "\u2026"


def test_a_turn_reports_into_the_agents_session(home, bins, monkeypatch, tmp_path):
    """Only into the session between the turn's agent and its person; the
    reply and the session are what they were."""
    bins.add("claude", CLAUDE)
    monkeypatch.setenv("FAKE_CLAUDE", "replay")
    monkeypatch.setenv("FAKE_CLAUDE_LINES", str(CAPTURED / "tools.jsonl"))
    streams = Streams(SqliteStore(str(tmp_path / "stream-events.db")), host="hub")
    mine = streams.open("session", participants=["claude", "bake"]).id       # port_helpers.ME's agent
    other = streams.open("session", participants=["agent:pm", "bake"]).id
    theirs = streams.open("session", participants=["claude", "guest"]).id    # the agent, with someone else
    out, _ = on_worker("agents-claude-code", "agents-claude-code.turn", {"prompt": "hi", "progress": mine},
                       settings={"worker": "w1"}, hub_streams=streams)
    assert out["session"] == "b197450b-5679-4184-bcfd-07760efe6c1e" and out["text"].startswith("Ran the echo")
    import asyncio
    events = asyncio.run(streams.read(mine, 0, 500))["events"]
    assert events and all(e.type == "status" and e.body["state"] == "working" and e.by == "agents-claude-code"
                          for e in events)
    assert [e.body["progress"] for e in events].count("step") == 4
    assert "".join(e.body.get("text", "") for e in events) == out["text"]
    out, _ = on_worker("agents-claude-code", "agents-claude-code.turn", {"prompt": "hi", "progress": other},
                       settings={"worker": "w1"}, hub_streams=streams)
    assert out["text"].startswith("Ran the echo") and streams.get(other).last_seq == 0
    out, _ = on_worker("agents-claude-code", "agents-claude-code.turn", {"prompt": "hi", "progress": theirs},
                       settings={"worker": "w1"}, hub_streams=streams)
    assert out["text"].startswith("Ran the echo") and streams.get(theirs).last_seq == 0
    out, _ = on_worker("agents-claude-code", "agents-claude-code.turn", {"prompt": "hi", "progress": mine},
                       settings={"worker": "w1"})                       # no store here: no reports
    assert out["text"].startswith("Ran the echo")


def test_a_failed_resume_says_why(home, bins, monkeypatch):
    bins.add("claude", CLAUDE)
    monkeypatch.setenv("FAKE_CLAUDE", "replay")
    monkeypatch.setenv("FAKE_CLAUDE_LINES", str(CAPTURED / "badresume.jsonl"))
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    with pytest.raises(KitError, match="Claude Code: error_during_execution"):
        turn(prompt="x", session="00000000-0000-0000-0000-000000000000")
