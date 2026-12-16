"""agents-claude-code.turn: one agent turn in the Claude Code CLI, on this worker (brief HA2); and
agents-claude-code.run: one agent run, a Claude Code process taking messages as it goes (brief F1, part B; at the
end of this file, and docs/agents.md).

Ported from 0.5 (cbe86a47: rook/plugins/agents-claude-code/scripts/claude.py and plugin.yaml),
the house agent's engine:

    claude -p --output-format stream-json --verbose [--resume ID] [--model M] [--append-system-prompt S]
           [--permission-mode P] [--allowedTools ...] [--mcp-config ...]
           [--setting-sources project,local --strict-mcp-config]

with the prompt on stdin, in this plugin's work folder on the worker. The stream's last line, its
result, carries the reply (`result`), the session id the next turn resumes, and token usage; the
turn's earlier text blocks come before a reply that is only chat markup (`said`, brief S2).

`door`: the token the agents plugin minted for this turn, as the person whose message it
answers. The turn's Rook MCP server is the hub's door with that token, written to a 0600 file
in a temporary folder that goes when the turn ends, so every Rook call the agent makes is
journaled under that person and that token.

The settings 0.5 kept on the worker are this plugin's section of the worker's config (CF1 to
CF3; `config.set {worker, set: {"agents-claude-code": {...}}}`), each with 0.5's default:

    claude           the claude program: a name on PATH or a full path (claude)
    model            the model when the agent names none (opus)
    model_three      model "three" (haiku)
    permission_mode  --permission-mode for agent turns (auto: brief HA2); a run is always auto (F2)
    allowed_tools    --allowedTools, a list (none)
    mcp_config       a further MCP config file for agent turns (none)
    isolate          leave out the signed-in user's own Claude Code settings, hooks and MCP
                     servers: --setting-sources project,local --strict-mcp-config (true)
    door_url         the hub's MCP door as this worker reaches it (the hub this worker links to, /mcp)

Added for a model served elsewhere (brief S1), both optional; with neither set, a turn is as before:

    endpoint         an Anthropic-compatible messages API to send the turn to, such as a model proxy
                     (http://192.168.1.64:1234); blank: Anthropic, with the worker's own Claude sign-in
    endpoint_key     the endpoint's key, where it wants one: a vault reference (secret:<name>), which the
                     hub puts in as it sends the config (CF3); blank: the endpoint takes any key

Added for doing work on such a model (brief S2), optional; unset, a turn is as before:

    tools            Claude Code's own tools a turn is offered (--tools), a list: [] offers none, so the
                     turn works through Rook's door alone; unset: Claude Code's own set. On a local model
                     this is most of each request (57 KB with them, 22 KB without, measured on kaiju), and
                     with them Rook's tools wait behind a tool search.

With an endpoint, the claude process gets ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN for it and none
of the worker's own sign-in (SIGN_IN): Claude Code sends its stored subscription sign-in to whatever
ANTHROPIC_BASE_URL names unless it is given a token, so it is always given one (`endpoint_key`, else
NO_KEY). Every model Claude Code picks on its own (auto mode's classifier, its small fast model, its
subagents: MODEL_VARS) is the turn's model, so nothing reaches the endpoint under a name nobody chose:
a proxy may route a claude-* name to a metered service. The model is the `model` setting as before.

A phone cannot run Claude Code (brief AP6): on the Rook Android app, where Chaquopy's `java` module
imports, this plugin announces nothing, so a phone joining a hub is never a second engine for the house
agent to choose between. Everywhere else it announces the turn as before.

A turn has no timeout (RULES.md). A call that is stopped (its stream closed, brief 59) ends the
claude process at once; nothing else ends it.

Added for the house agent's memory (brief MEM5), each optional, the arguments above unchanged:

    fork        with session: a fork of that session (--fork-session), so nothing the turn says
                reaches the conversation: the memory's dream
    schema      a JSON Schema the answer is held to (--json-schema); the reply's `structured` is it.
                Such a turn is a one-off: its session is not saved (--no-session-persistence)
    precompact  {cap, args}: a hub cap Claude Code's PreCompact hook calls through the door, with the
                turn's token, before it compacts the session, waiting until it has answered (the
                memory dreams first). The hook's timeout is Claude Code's only way to say how long it
                may take; it is set to HOOK_WAIT, which no dream comes near.

Added for the chat as it happens (cutover brief S3; 0.5's PR 490, rook/plugins/agents-claude-code/scripts/
claude.py), optional, the arguments above unchanged:

    progress    the `turn` an agents-claude-code.progress stream was opened with on this worker (the agents
                plugin opens it just before the turn). The turn then runs with --include-partial-messages and
                --thinking-display summarized, and turns Claude Code's lines into progress as they arrive
                (`Turn`): one JSON object a line on that stream, the reply and thinking text so far, each tool
                call and how it went, and token usage. The stream closes when the turn ends. The agents plugin
                copies each into the conversation the turn belongs to (its hub.py). No such stream here: the
                turn runs as before, without reporting.

The reply is made exactly as before, from the whole of Claude Code's output (`parse`).
"""

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
import uuid
from pathlib import Path

from rook_worker import Cap

try:
    import java  # noqa: F401  Chaquopy's: only in the Rook Android app
    ON_ANDROID = True
except ImportError:
    ON_ANDROID = False

# A session id or model name, never an option: --resume takes an optional value, so
# "--dangerously-skip-permissions" there would be read as a flag (0.5's guard).
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,127}")
HOOK_WAIT = 10 * 365 * 24 * 3600     # seconds: Claude Code needs a number; ten years stands for no limit
USAGE = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
DEFAULTS = {"claude": "claude", "model": "opus", "model_three": "haiku", "permission_mode": "auto",
            "allowed_tools": [], "mcp_config": None, "isolate": True, "door_url": None,
            "endpoint": None, "endpoint_key": None, "tools": None}
# The worker's own Claude sign-in, and the switches that send Claude Code to another provider: none of
# these reaches a turn that goes to an endpoint (brief S1).
SIGN_IN = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
           "CLAUDE_CODE_SESSION_ACCESS_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
           "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
MODEL_VARS = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL",
              "CLAUDE_CODE_AUTO_MODE_MODEL", "CLAUDE_CODE_BG_CLASSIFIER_MODEL")
NO_KEY = "none"      # the token sent to an endpoint with no endpoint_key: anything but the worker's sign-in
EVERY = 0.1          # seconds: reply and thinking text go out at most this often (about ten events a second)
SHORT = 160          # characters of a step's input or result in its summary
SERVER = "rook"      # the turn's Rook MCP server's name, so its tools are mcp__rook__call and mcp__rook__stream
_progress = {}       # turn -> the progress stream opened for it (`progress`), until the turn takes it
_held = set()        # the tasks that let a progress stream go when the hub closes it first


class TurnFailed(Exception):
    """A turn that could not run or gave no reply: the call fails with this message (cap_failed)."""


def settings():
    """0.5's settings, from this plugin's section of the worker's config, else their defaults."""
    given = WORKER.config  # noqa: F821 - the worker puts WORKER in this module (docs/plugins.md)
    out = {key: given.get(key, value) for key, value in DEFAULTS.items()}
    if not out["door_url"]:
        out["door_url"] = WORKER.hub_url.rstrip("/") + "/mcp"  # noqa: F821
    return out


def chosen_model(settings, model):
    """The model a turn runs on: `model` as given, three (model_three), else the model setting."""
    if model == "three":                 # System Three; blank or two: System Two
        return settings["model_three"]
    if not model or model == "two":
        return settings["model"]
    return model


def environment(settings, model, base=None):
    """The claude process's environment: None (the worker's own, as before) with no endpoint; with one,
    the worker's without its sign-in (SIGN_IN), with the endpoint, its key and the turn's model."""
    if not settings["endpoint"]:
        return None
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in SIGN_IN}
    env["ANTHROPIC_BASE_URL"] = str(settings["endpoint"])
    env["ANTHROPIC_AUTH_TOKEN"] = str(settings["endpoint_key"] or NO_KEY)
    if model:
        env.update({name: model for name in MODEL_VARS})
    return env


def argv(settings, *, session=None, model=None, system=None, door_config=None, fork=False, schema=None, hook=None,
         partial=False, messages=False, effort=None):
    out = [settings["claude"] or "claude", "-p", "--output-format", "stream-json", "--verbose"]
    if messages:                     # a run (brief F1): user messages on stdin, one JSON object a line, as it runs
        out += ["--input-format", "stream-json"]
    if effort:
        out += ["--effort", effort]
    if partial:                      # text and thinking as they come, for progress (brief S3)
        out += ["--include-partial-messages", "--thinking-display", "summarized"]
    if session:
        out += ["--resume", session]
        if fork:
            out += ["--fork-session"]
    if schema is not None:
        out += ["--json-schema", json.dumps(schema), "--no-session-persistence"]
    model = chosen_model(settings, model)
    if model:
        out += ["--model", model]
    if system:
        out += ["--append-system-prompt", system]
    if settings["permission_mode"]:
        out += ["--permission-mode", settings["permission_mode"]]
    if settings["allowed_tools"]:
        out += ["--allowedTools", ",".join(settings["allowed_tools"])]
    if settings["tools"] is not None:    # Claude Code's own tools the turn is offered; [] none, only the door's (S2)
        out += ["--tools", ",".join(settings["tools"])]
    configs = [str(c) for c in (settings["mcp_config"], door_config) if c]
    if configs:
        out += ["--mcp-config", *configs]
    if settings["isolate"]:          # not the person's own hooks, plugins and MCP servers (another band's, say)
        out += ["--setting-sources", "project,local", "--strict-mcp-config"]
    if hook:                         # the hook before compaction (brief MEM5)
        out += ["--settings", str(hook)]
    return out


def door_config(folder, url, token):
    """The turn's Rook MCP server: the door at `url` with `token`, in a 0600 file."""
    path = Path(folder) / "rook-mcp.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": {SERVER: {"type": "http", "url": url,
                                           "headers": {"Authorization": f"Bearer {token}"}}}}, f)
    return path


HOOK = """import json, sys, urllib.request
config = json.load(open(sys.argv[1]))["mcpServers"]["rook"]
cap, args = json.load(open(sys.argv[2]))


def door(name, arguments):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode()
    request = urllib.request.Request(config["url"], data=body, method="POST",
                                     headers=dict(config["headers"], **{"Content-Type": "application/json",
                                                                        "User-Agent": "rook-agents-claude-code"}))
    with urllib.request.urlopen(request) as reply:
        result = json.loads(reply.read())["result"]
    return json.loads(result["content"][0]["text"]) if not result["isError"] else {"error": result["content"][0]["text"]}


got = door("call", {"worker": "hub", "cap": cap, "args": args,
                    "why": "Claude Code is about to compact the house agent's session: memory dreams first."})
place = 0
while isinstance(got, dict) and got.get("running"):          # a long call: follow its stream until it ends
    read = door("stream", {"action": "read", "stream": got["stream"], "from": place, "wait": 40})
    place = read.get("next", place)
    if not read.get("open", True):
        break
"""


def hook_settings(folder, door_file, precompact):
    """Claude Code settings holding one PreCompact hook: the cap `precompact` names, through the door."""
    folder = Path(folder)
    (folder / "precompact.json").write_text(json.dumps([precompact["cap"], precompact.get("args") or {}]))
    (folder / "precompact.py").write_text(HOOK)
    command = " ".join(f"'{p}'" for p in (sys.executable, folder / "precompact.py", door_file, folder / "precompact.json"))
    path = folder / "hook-settings.json"
    path.write_text(json.dumps({"hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": command,
                                                                     "timeout": HOOK_WAIT}]}]}}))
    return path


async def turn(args):
    given = set(args) - {"prompt", "session", "cwd", "model", "effort", "system", "door", "fork", "schema", "precompact",
                         "progress"}
    if given:
        raise TurnFailed(f"agents-claude-code.turn takes prompt, session, cwd, model, effort, system, door, fork, schema, "
                         f"precompact and progress; not {', '.join(sorted(given))}")
    if args.get("fork") and not args.get("session"):
        raise TurnFailed("fork needs session: the session to fork")
    precompact = args.get("precompact")
    if precompact is not None and not (isinstance(precompact, dict) and isinstance(precompact.get("cap"), str)
                                       and args.get("door")):
        raise TurnFailed("precompact is {cap, args}, a hub cap the hook calls through the door: it needs door too")
    prompt = args.get("prompt")
    if not isinstance(prompt, str):
        raise TurnFailed("prompt is required: the text of the turn")
    session, model, cwd = args.get("session"), args.get("model"), args.get("cwd")
    for name, value in (("session", session), ("model", model)):
        if value and not (isinstance(value, str) and _WORD.fullmatch(value)):
            raise TurnFailed(f"{name} is an id or a name, not {str(value)[:40]!r}")
    work = Path(cwd).expanduser() if cwd else WORKER.data / "work"  # noqa: F821
    if not cwd:
        work.mkdir(parents=True, exist_ok=True)
    elif not work.is_dir():
        raise TurnFailed(f"no folder {work}")
    chosen = settings()
    shown = _progress.pop(args["progress"], None) if isinstance(args.get("progress"), str) else None
    outbox = []
    seen = Turn(outbox.append) if shown is not None else None
    temp = tempfile.mkdtemp(prefix="rook-turn-")
    try:
        door = door_config(temp, chosen["door_url"], args["door"]) if args.get("door") else None
        cmd = argv(chosen, session=session, model=model, system=args.get("system"), door_config=door,
                   fork=bool(args.get("fork")), schema=args.get("schema"),
                   hook=hook_settings(temp, door, precompact) if precompact else None, partial=seen is not None)
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(work), stdin=asyncio.subprocess.PIPE,
                                                        stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE,
                                                        env=environment(chosen, chosen_model(chosen, model)))
        except FileNotFoundError:
            raise TurnFailed(f"{cmd[0]} not found: install Claude Code on this worker, or set its path with "
                             "config.set {worker, set: {\"agents-claude-code\": {\"claude\": \"/path/to/claude\"}}}") from None
        try:
            if seen is None:
                out, err = await proc.communicate(prompt.encode("utf-8"))
            else:
                out, err = await _as_it_comes(proc, prompt.encode("utf-8"), seen, outbox, shown)
        finally:
            if proc.returncode is None:      # the call was stopped: no orphan turn
                proc.kill()
                await proc.wait()
        return parse(proc.returncode, out, err, structured=args.get("schema") is not None)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
        if shown is not None:
            try:
                await shown.close()          # the turn is over: so is its progress
            except Exception:                # noqa: BLE001 - a link gone meanwhile: the hub closes it (D5)
                pass


async def _as_it_comes(proc, prompt, seen, outbox, shown):
    """communicate(), reading Claude Code's output a line at a time as it comes: each line goes to `seen`
    (Turn), and what it reports goes on the progress stream `shown`, one JSON object a line. Returns
    (stdout, stderr) whole, as communicate() does."""
    async def write():
        try:
            proc.stdin.write(prompt)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                             # it ended without reading: its output says why
        finally:
            proc.stdin.close()

    async def read_err():
        return await proc.stderr.read()

    feeding = asyncio.ensure_future(write())
    erring = asyncio.ensure_future(read_err())
    try:
        out, line = bytearray(), bytearray()
        while chunk := await proc.stdout.read(65536):
            out += chunk
            line += chunk
            while (end := line.find(b"\n")) != -1:
                seen.line(line[:end].decode("utf-8", "replace"))
                del line[:end + 1]
                await _send(shown, outbox)
        if line:
            seen.line(line.decode("utf-8", "replace"))
        seen.flush()
        await _send(shown, outbox)
        err = await erring
        await feeding
        await proc.wait()
        return bytes(out), err
    finally:
        feeding.cancel()
        erring.cancel()


async def _send(shown, outbox):
    """What Turn reported, onto the progress stream, in order."""
    while outbox:
        body = outbox.pop(0)
        if shown.open:
            await shown.send(json.dumps(body, ensure_ascii=False) + "\n")


async def progress(args, stream):
    """agents-claude-code.progress: the stream a turn given `progress: <turn>` reports on (brief S3)."""
    turn_id = args.get("turn")
    if not isinstance(turn_id, str) or not turn_id:
        raise TurnFailed("turn is required: the name the turn's progress argument will give")
    _progress[turn_id] = stream

    async def let_go():                      # closed by the hub before a turn took it: forget it
        while await stream.read() is not None:
            pass
        if _progress.get(turn_id) is stream:
            del _progress[turn_id]
    task = asyncio.ensure_future(let_go())
    _held.add(task)
    task.add_done_callback(_held.discard)
    return {"title": "Claude Code turn", "description": "What a Claude Code turn does as it goes, one JSON object "
                                                         "a line, for the agents plugin; it closes when the turn ends."}


class Turn:
    """Claude Code's stream-json lines as they arrive (0.5's, PR 490), turned into progress for `report`
    (the shapes are in the agents plugin's hub.py): text and thinking deltas coalesced to one `delta` every
    EVERY seconds (and before anything else is reported), a `step` per tool call, a `done` per tool result
    and `usage` as each model request starts and ends, then the result's totals. A subagent's own events
    (`parent_tool_use_id`) stay inside its step."""

    def __init__(self, report, clock=time.monotonic):
        self.report, self.clock = report, clock
        self.start = self.sent = clock()
        self.result = None
        self.text = self.thinking = ""
        self.tools = {}                  # tool_use id -> (name, input)
        self.tokens_in = self.tokens_out = self.message_out = 0

    def line(self, text):
        if not text.startswith("{"):
            return
        try:
            ev = json.loads(text)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        if ev.get("type") == "result":
            self.result = ev
            self.flush()
            self.usage(ev.get("usage"))
            return
        if ev.get("parent_tool_use_id"):
            return
        if ev.get("type") == "stream_event" and isinstance(ev.get("event"), dict):
            self.event(ev["event"])
        elif ev.get("type") in ("assistant", "user") and isinstance(ev.get("message"), dict):
            content = ev["message"].get("content")
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict):
                    self.block(block)

    def event(self, e):
        kind = e.get("type")
        if kind == "content_block_delta":
            d = e.get("delta") or {}
            if d.get("type") == "text_delta" and isinstance(d.get("text"), str):
                self.text += d["text"]
            elif d.get("type") == "thinking_delta" and isinstance(d.get("thinking"), str):
                self.thinking += d["thinking"]
            if self.clock() - self.sent >= EVERY:
                self.flush()
            return
        self.flush()
        if kind == "message_start":
            u = (e.get("message") or {}).get("usage") or {}
            self.tokens_in += _tokens_in(u)
            self.message_out = 0
            self.usage()
        elif kind == "message_delta":
            out = (e.get("usage") or {}).get("output_tokens")
            if isinstance(out, int):
                self.message_out = out
            self.usage()
        elif kind == "message_stop":
            self.tokens_out += self.message_out
            self.message_out = 0

    def block(self, b):
        if b.get("type") == "tool_use" and isinstance(b.get("id"), str) and b["id"] not in self.tools:
            self.flush()
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            self.tools[b["id"]] = (str(b.get("name") or "tool"), inp)
            self.send("step", step=b["id"], **step(str(b.get("name") or "tool"), inp))
        elif b.get("type") == "tool_result" and b.get("tool_use_id") in self.tools:
            self.flush()
            name, inp = self.tools[b["tool_use_id"]]
            self.send("done", step=b["tool_use_id"], **outcome(name, inp, b))

    def flush(self):
        body = {k: v for k, v in (("text", self.text), ("thinking", self.thinking)) if v}
        self.text = self.thinking = ""
        self.sent = self.clock()
        if body:
            self.send("delta", **body)

    def usage(self, final=None):
        if isinstance(final, dict):       # the result's totals
            tin = _tokens_in(final)
            tout = final.get("output_tokens") if isinstance(final.get("output_tokens"), int) else 0
        else:
            tin, tout = self.tokens_in, self.tokens_out + self.message_out
        self.send("usage", tokens_in=tin, tokens_out=tout, elapsed=round(self.clock() - self.start, 1))

    def send(self, kind, **body):
        self.report({"progress": kind, **body})


def _tokens_in(usage):
    """Tokens in, cache read and cache creation included."""
    return sum(v for k, v in usage.items() if k in ("input_tokens", "cache_read_input_tokens",
                                                    "cache_creation_input_tokens") and isinstance(v, int))


def short(text, n=SHORT):
    """One line of at most `n` characters."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "\u2026"


# What a tool call is about, by the first of these its input has.
ABOUT = ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt", "skill")


def step(name, inp):
    """A tool call as a step: a Rook call names its cap, worker and why; a Rook stream read its stream;
    any other tool its name and what it is about."""
    prefix = f"mcp__{SERVER}__"
    if name.startswith(prefix):
        tool = name[len(prefix):]
        out = {"tool": "rook" if tool == "call" else f"rook.{tool}"}
        for key in ("cap", "worker", "stream", "why"):
            if isinstance(inp.get(key), str) and inp[key]:
                out[key] = short(inp[key])
        if tool not in ("call", "stream") and inp:
            out["summary"] = short(json.dumps(inp, separators=(",", ":")))
        return out
    about = next((inp[k] for k in ABOUT if isinstance(inp.get(k), str) and inp[k].strip()), None)
    if about is None:
        about = next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
    return {"tool": name, **({"summary": short(about)} if about else {})}


def outcome(name, inp, b):
    """How a tool call went: ok or not and a short summary. Core's door answers a call with the cap's result
    itself; an error as the tool's error ("<code>: <message> Next: ..."); a call that opened a stream with
    {stream, title, description}; one still running after 45 s with {running, worker, stream}. A Rook call
    that answered a stream says the worker and stream, so the chat can show its output."""
    content = b.get("content")
    if isinstance(content, list):
        text = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        text = str(content or "")
    out = {"ok": not b.get("is_error")}
    got = None
    if name.startswith(f"mcp__{SERVER}__"):
        if not out["ok"]:
            text = text.split(" Next: ")[0]          # the door's advice to the agent is not for the chat
        else:
            try:
                got = json.loads(text)
            except ValueError:
                pass
    if isinstance(got, dict):
        if got.get("running") and isinstance(got.get("stream"), str):
            return {"ok": True, "summary": "still running", "worker": str(got.get("worker") or "hub"),
                    "stream": got["stream"]}
        if isinstance(got.get("stream"), str) and name == f"mcp__{SERVER}__call" and isinstance(inp.get("worker"), str):
            out.update(worker=inp["worker"], stream=got["stream"])
        if isinstance(got.get("stream"), str) and "title" in got:      # it opened a stream: its name says enough
            got = {"stream": got["stream"]}
        text = json.dumps({k: v for k, v in got.items() if k != "next"}, separators=(",", ":"), ensure_ascii=False)
    return {**out, "summary": short(text)} if text.strip() else out


def objects(text):
    """Every JSON object in Claude Code's output, in order: its stream (stream-json, one per line) and
    any line printed among it, such as `[claude-code:unrecognized_model] {...}` for a model it does not
    know (brief S1), which is JSON too."""
    found, decoder, at = [], json.JSONDecoder(), text.find("{")
    while at != -1:
        try:
            got, end = decoder.raw_decode(text, at)
        except ValueError:
            at = text.find("{", at + 1)
            continue
        if isinstance(got, dict):
            found.append(got)
        at = text.find("{", end)
    return found


def result(found):
    """Claude Code's result: the last object of type result; failing that, the last with a type or
    session id; failing those, the first JSON object, as before."""
    ends = [d for d in found if d.get("type") == "result"]
    whole = [d for d in found if "type" in d or "session_id" in d]
    return (ends or whole or found[:1] or [None])[-1]


DIRECTIVE = re.compile(r"\[\[[^\[\]]*\]\]")     # the chat markup: [[open: account]], [[choices: a | b]] (HA3)


def said(found, final):
    """The reply. Claude Code's result is the turn's last text block only; when that is nothing but
    chat markup ([[open: account]] alone, say), the words the turn wrote before it, in its own earlier
    text blocks, come first, so the chat does not show an empty reply (brief S2)."""
    if DIRECTIVE.sub("", final).strip():
        return final
    texts = [c.get("text") for d in found if d.get("type") == "assistant" and not d.get("parent_tool_use_id")
             for c in (d.get("message") or {}).get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    texts = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    if texts and texts[-1] == final.strip():
        texts.pop()
    return "\n\n".join(texts + [final.strip()]) if texts else final


def parse(code, out, err, structured=False):
    text = out.decode("utf-8", "replace").strip()
    found = objects(text)
    res = result(found)
    if not isinstance(res, dict):
        tail = (err.decode("utf-8", "replace").strip() or text)[-500:]
        raise TurnFailed(f"Claude Code failed (exit {code}): {tail or 'no output'}")
    if res.get("is_error") or res.get("subtype", "success") != "success":
        raise TurnFailed(f"Claude Code: {res.get('result') or res.get('subtype') or 'error'}")
    if not isinstance(res.get("result"), str) or not res.get("session_id"):
        raise TurnFailed("Claude Code answered without a reply or a session id")
    usage = {k: v for k, v in (res.get("usage") or {}).items() if k in USAGE and isinstance(v, int)}
    out = {"text": said(found, res["result"]), "session": res["session_id"], **({"usage": usage} if usage else {})}
    if structured:
        if not isinstance(res.get("structured_output"), dict):
            raise TurnFailed("Claude Code answered without the structured answer the schema asked for")
        out["structured"] = res["structured_output"]
    return out


# ------------------------------------------------------------------ a run (brief F1, part B)
#
# agents-claude-code.run is this plugin's side of the harness contract (docs/agents.md): one Claude Code
# process that lives as long as its stream, taking messages as it runs. Its first message is `prompt`;
# with `session` it resumes that session. It answers only once Claude Code has said its session id, or
# fails with Claude Code's own error: never a half start. Then:
#
#   out  one JSON object a line: {"run": "started", "session"}, the progress a turn writes (delta, step,
#        done, usage), {"run": "reply", "text", "error", "queued", "taken", "session"} as each turn ends
#        (`taken`: how many messages from the stream Claude Code's turns have used by then, from each result's
#        `user_message_uuids`), and
#        {"run": "exited", "code", "output"} once the process has ended, before the stream closes with its
#        exit code. Every line has `n`, its place (0, 1, 2 ...).
#   in   one JSON object a line: {"text": ...} a message for it, taken at once, even mid-turn (Claude Code
#        queues it); {"end": true} closes its input, so it ends when its turn does; {"sync": n} sends every
#        line from n again (lines written while the link was down are lost on the way). A line that is not
#        JSON is a message as it stands.
#
# Closing the stream ends the process (and everything it started) at once, as does this worker stopping or its
# plugin part being dropped (which closes the stream). Its permission mode is always auto (RUN_MODE), so it never
# stops to ask; the plugin's `permission_mode` setting is the house agent's.

RUN_ARGS = ("prompt", "session", "cwd", "model", "effort", "door", "title")
GROUP = {"start_new_session": True} if os.name == "posix" else {}     # its own process group: ended as one
_going = set()       # the runs going now
# The Rook mod for Claude Code (a hook in the person's Claude Code settings) reads its rules from the folder this
# names, else its own. A run's points at its temporary folder, which holds none, so the mod adds nothing to a run
# (no end-of-turn ask in place of the agent's answer, review 1) and the person's own sessions keep it.
NO_MOD = "ROOK_CCMOD_DIR"
# A run always starts in Claude Code's automatic permission mode (brief F1; F2), whatever this plugin's
# permission_mode setting says: that setting is the house agent's turns' (`agents-claude-code.turn`).
RUN_MODE = "auto"


def message(text, uid=None):
    """One user message, as Claude Code's stream-json input takes it. With `uid`, its uuid: the result of the turn
    that uses it names it in `user_message_uuids`."""
    body = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
    return (json.dumps(dict(body, uuid=uid) if uid else body, ensure_ascii=False) + "\n").encode("utf-8")


async def run(args, stream):
    given = set(args) - set(RUN_ARGS)
    if given:
        raise TurnFailed(f"agents-claude-code.run takes {', '.join(RUN_ARGS)}; not {', '.join(sorted(given))}")
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise TurnFailed("prompt is required: the run's first message")
    for name in ("session", "model", "effort"):
        value = args.get(name)
        if value and not (isinstance(value, str) and _WORD.fullmatch(value)):
            raise TurnFailed(f"{name} is an id or a name, not {str(value)[:40]!r}")
    cwd = args.get("cwd")
    work = Path(cwd).expanduser() if cwd else WORKER.data / "work"  # noqa: F821
    if not cwd:
        work.mkdir(parents=True, exist_ok=True)
    elif not work.is_dir():
        raise TurnFailed(f"no folder {work}")
    chosen = settings()
    temp = tempfile.mkdtemp(prefix="rook-run-")
    door = door_config(temp, chosen["door_url"], args["door"]) if args.get("door") else None
    cmd = argv(dict(chosen, permission_mode=RUN_MODE), session=args.get("session"), model=args.get("model"),
               door_config=door, messages=True,
               effort=args.get("effort"))
    env = environment(chosen, chosen_model(chosen, args.get("model"))) or dict(os.environ)
    env[NO_MOD] = temp                   # the Rook mod's hook finds no rules here: none of its end-of-turn asks
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(work), stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    env=env, **GROUP)
    except FileNotFoundError:
        shutil.rmtree(temp, ignore_errors=True)
        raise TurnFailed(f"{cmd[0]} not found: install Claude Code on this worker, or set its path with "
                         "config.set {worker, set: {\"agents-claude-code\": {\"claude\": \"/path/to/claude\"}}}") from None
    going = Going(proc, stream, temp)
    try:
        await going.tell(prompt)
        session = await going.start()
    except BaseException:                # stopped while it starts (or it failed): no process or door config stays
        going.abandon()
        raise
    return {"title": args.get("title") or "Claude Code agent run",
            "description": f"A Claude Code agent run on this worker (session {session}). Out: what it does, one JSON "
                           "object a line; in: {\"text\": ...} a message for it. Closing the stream ends it."}


class Going:
    """One Claude Code process of a run, and its stream."""

    def __init__(self, proc, stream, temp):
        self.proc, self.stream, self.temp = proc, stream, temp
        self.lines = []                  # every line written on the stream, by its n, for a sync
        self.session = None
        self.started = asyncio.Event()
        self.err = bytearray()
        self.said = ""                   # the last text Claude Code wrote: the run's last output
        self.outbox = []
        self.turn = Turn(self.outbox.append)
        self.idle = False                # between turns, with nothing queued
        self.taken = 0                   # messages from the stream a turn has used, by its result (not the prompt)
        self.waiting = set()             # the uuids of messages from the stream that no turn has used yet
        self.erring = asyncio.ensure_future(self._read_err())
        self.out = asyncio.ensure_future(self._read_out())
        self.into = None
        _going.add(self)

    async def start(self):
        """The session id once Claude Code says it; else its own error, with the process gone."""
        said = asyncio.ensure_future(self.started.wait())
        await asyncio.wait({said, self.out}, return_when=asyncio.FIRST_COMPLETED)
        said.cancel()
        if self.session is None:
            self.kill()
            code = await self.proc.wait()
            await asyncio.gather(self.out, self.erring, return_exceptions=True)
            self._gone()
            why = self.err.decode("utf-8", "replace").strip() or self.said or "no output"
            raise TurnFailed(f"Claude Code did not start (exit {code}): {why}")
        self.into = asyncio.ensure_future(self._read_in())
        return self.session

    async def tell(self, text, counted=False):
        """A message for Claude Code, at once, mid-turn or not. `counted`: one from the stream, which `taken` counts
        once a turn's result says it used it (review 2)."""
        if self.proc.stdin.is_closing():
            return
        if self.idle:                    # a new turn starts now: its elapsed time counts from here
            self.turn, self.idle = Turn(self.outbox.append), False
        uid = str(uuid.uuid4())
        if counted:
            self.waiting.add(uid)
        try:
            self.proc.stdin.write(message(text, uid))
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                         # it has ended: its output says why

    async def emit(self, body):
        line = json.dumps({**body, "n": len(self.lines)}, ensure_ascii=False) + "\n"
        self.lines.append(line)
        if self.stream.open:
            await self.stream.send(line)

    async def _read_err(self):
        while chunk := await self.proc.stderr.read(65536):
            self.err += chunk

    async def _read_out(self):
        held = bytearray()
        while chunk := await self.proc.stdout.read(65536):
            held += chunk
            while (end := held.find(b"\n")) != -1:
                await self._take(held[:end].decode("utf-8", "replace"))
                del held[:end + 1]
        if held:
            await self._take(held.decode("utf-8", "replace"))
        if self.session is None:
            return                       # it never started: start() says why, and no stream opens
        code = await self.proc.wait()
        await asyncio.gather(self.erring, return_exceptions=True)
        await self.emit({"run": "exited", "code": code,
                         "output": self.err.decode("utf-8", "replace").strip() or self.said})
        try:
            await self.stream.close(code)
        finally:
            self._gone()

    async def _take(self, text):
        try:
            ev = json.loads(text) if text.startswith("{") else None
        except ValueError:
            ev = None
        if not isinstance(ev, dict):
            if text.strip():
                self.said = text.strip()
            return
        if ev.get("type") == "system" and ev.get("subtype") == "init" and self.session is None \
                and isinstance(ev.get("session_id"), str):
            self.session = ev["session_id"]
            self.started.set()
            await self.emit({"run": "started", "session": self.session})
            return
        if ev.get("type") == "assistant" and not ev.get("parent_tool_use_id"):
            for block in (ev.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text") or "").strip():
                    self.outbox.append({"progress": "delta", "text": block["text"]})
                    self.said = block["text"]
        self.turn.line(text)
        while self.outbox:
            await self.emit(self.outbox.pop(0))
        if ev.get("type") == "result":
            reply = ev.get("result") if isinstance(ev.get("result"), str) else ""
            self.said = reply or self.said
            queued = ev.get("queued_turn_count") if isinstance(ev.get("queued_turn_count"), int) else 0
            used = ev.get("user_message_uuids")
            used = set(used) & self.waiting if isinstance(used, list) else set(self.waiting)  # no list: an older
            self.taken += len(used)                                        # Claude Code, which used all it had
            self.waiting -= used
            self.turn, self.idle = Turn(self.outbox.append), not queued and not self.waiting   # each turn's own
            await self.emit({"run": "reply", "text": reply,
                             "error": bool(ev.get("is_error")) or ev.get("subtype", "success") != "success",
                             "queued": queued, "taken": self.taken,
                             "session": ev.get("session_id") or self.session})

    async def _read_in(self):
        held = b""
        try:
            while (data := await self.stream.read()) is not None:
                held += data
                *lines, held = held.split(b"\n")
                for line in lines:
                    await self._given(line.decode("utf-8", "replace"))
        finally:
            self.kill()                  # its stream is closed, or this worker is stopping: the run is stopped
            shutil.rmtree(self.temp, ignore_errors=True)     # and its door config goes, even if nothing else runs

    async def _given(self, text):
        try:
            got = json.loads(text)
        except ValueError:
            got = None
        if isinstance(got, dict) and isinstance(got.get("sync"), int) and not isinstance(got["sync"], bool):
            for line in self.lines[max(got["sync"], 0):]:
                if self.stream.open:
                    await self.stream.send(line)
        elif isinstance(got, dict) and got.get("end") is True:
            self.proc.stdin.close()
        elif isinstance(got, dict) and isinstance(got.get("text"), str):
            await self.tell(got["text"], counted=True)
        elif text.strip():
            await self.tell(text, counted=True)

    def kill(self):
        if self.proc.returncode is None:
            try:
                if GROUP:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                else:
                    self.proc.kill()
            except (ProcessLookupError, PermissionError):
                pass

    def abandon(self):
        """A start that did not finish: the process, its readers and its door config go."""
        self.kill()
        for task in (self.out, self.erring):
            task.cancel()
        self._gone()

    def _gone(self):
        shutil.rmtree(self.temp, ignore_errors=True)
        _going.discard(self)
        if self.into is not None and self.into is not asyncio.current_task():
            self.into.cancel()


CAPS = {
    "agents-claude-code.turn": Cap(
        "One agent turn in Claude Code on this worker; pass session back to continue the conversation.",
        {"type": "object", "required": ["prompt"], "properties": {
            "prompt": {"type": "string", "description": "The turn's text, given to Claude Code on stdin."},
            "session": {"type": "string", "description": "The Claude Code session id to resume; blank: a new session."},
            "cwd": {"type": "string", "description": "The folder Claude Code works in; blank: this plugin's work folder."},
            "model": {"type": "string", "description": "A model, or two/three; blank: the model setting."},
            "effort": {"type": "string", "description": "Not used: Claude Code sets its own reasoning effort."},
            "system": {"type": "string", "description": "Appended to Claude Code's system prompt."},
            "door": {"type": "string", "description": "The turn's door token: the turn's Rook MCP server uses it."},
            "fork": {"type": "boolean", "description": "With session: fork it, so nothing said reaches the conversation."},
            "schema": {"type": "object", "description": "A JSON Schema the answer is held to; the reply's structured."},
            "precompact": {"type": "object", "description": "{cap, args}: the hub cap the hook before compaction calls, "
                                                            "through the door, and waits for."},
            "progress": {"type": "string", "description": "The turn an agents-claude-code.progress stream was opened "
                                                          "with: what the turn does goes there as it goes. Blank: none."}}},
        turn),
    "agents-claude-code.progress": Cap(
        "A stream a turn given progress: <turn> reports on as it goes (the reply and thinking so far, each tool call, "
        "tokens), one JSON object a line; it closes when that turn ends. The agents plugin opens it.",
        {"type": "object", "required": ["turn"], "properties": {
            "turn": {"type": "string", "description": "A name for the turn, given again as the turn's progress."}}},
        progress, opens_stream=True),
    "agents-claude-code.run": Cap(
        "Start (or, with session, resume) a Claude Code agent that runs as long as its stream: it answers once the "
        "session has started; messages go in, what it does comes out, one JSON object a line. Closing it ends it.",
        {"type": "object", "required": ["prompt"], "properties": {
            "prompt": {"type": "string", "description": "The run's first message."},
            "session": {"type": "string", "description": "A Claude Code session id to resume; blank: a new session."},
            "cwd": {"type": "string", "description": "The folder it works in; blank: this plugin's work folder."},
            "model": {"type": "string", "description": "A model, or two/three; blank: the model setting."},
            "effort": {"type": "string", "description": "Claude Code's --effort: low, medium, high, xhigh or max."},
            "door": {"type": "string", "description": "The run's door token: its Rook MCP server uses it."},
            "title": {"type": "string", "description": "The stream's title."}}},
        run, opens_stream=True),
}

if ON_ANDROID:
    CAPS = {}
