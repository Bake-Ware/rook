"""agents-claude-code.turn: one agent turn in the Claude Code CLI, run from
the hub on the worker named by the ``worker`` setting.

``claude -p --output-format stream-json --verbose --include-partial-messages
--thinking-display summarized [--resume ID] [--model M]
[--append-system-prompt S] ...`` with the prompt on stdin, a process on that
worker (shell.open), ended when the turn times out or is cancelled. Its last
line, the result, carries the reply (``result``), the session id to resume
and token usage.

``progress``: the agent's session stream (from the agents runtime). The lines
before the result become progress events there as they arrive (``Turn``):
the reply and thinking text so far, each tool call and how it went, and
token usage. Only a session of the agent whose turn this is; anything else
(or none) and the turn runs without reporting.

``door``: the turn's door token by name (``{{secret:turn-...}}``), from the
agents runtime. It goes on untouched as ``ROOK_DOOR_TOKEN`` in the process's
environment; the hub puts the token there on the way to the worker. The
turn's Rook MCP server is the door at ``door_url``, from an MCP config on the
worker (``~/.rook-plugins/agents-claude-code/rook-mcp.json``) that names that
variable, so no file and no command line holds the token.
"""
from __future__ import annotations

import json
import re
import time

from rook.kit.cli import TAIL, Place, itself, stream, worker
from rook.kit.ctx import KitError
from rook.streams import StreamError

# A session id or model name, never an option: ``--resume`` takes an optional
# value, so "--dangerously-skip-permissions" there would be parsed as a flag.
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,127}")
USAGE = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
TOKEN_ENV = "ROOK_DOOR_TOKEN"
SERVER = "rook"
# The aliases the CLI takes (its own list; it has no command that prints them).
MODELS = ["sonnet", "opus", "haiku", "fable"]
EVERY = 0.1          # seconds: reply and thinking text go out at most this often (about ten events a second)
SHORT = 160          # characters of a step's input or result in its summary


def argv(settings, *, program="claude", session=None, model=None, system=None, door_config=None) -> list[str]:
    out = [program, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--thinking-display", "summarized"]
    if session:
        out += ["--resume", session]
    if model == "three":                 # System Three (dream cycles); blank or two: System Two
        model = settings["model_three"]
    elif not model or model == "two":
        model = settings["model"]
    if model:
        out += ["--model", model]
    if system:
        out += ["--append-system-prompt", system]
    if settings["permission_mode"]:
        out += ["--permission-mode", settings["permission_mode"]]
    allowed = list(settings["allowed_tools"] or ())
    if door_config and not any(t == f"mcp__{SERVER}" or t.startswith(f"mcp__{SERVER}__") for t in allowed):
        allowed.append(f"mcp__{SERVER}")         # a turn given Rook may use it
    if allowed:
        out += ["--allowedTools", ",".join(allowed)]
    configs = [str(c) for c in (settings["mcp_config"], door_config) if c]
    if configs:
        out += ["--mcp-config", *configs]
    if settings["isolate"]:          # not the person's own hooks, plugins and MCP servers (another band's, say)
        out += ["--setting-sources", "project,local", "--strict-mcp-config"]
    return out


async def models(ctx):
    return {"models": MODELS, "default": ctx.settings["model"] or ""}


def door_config(url: str) -> str:
    """The turn's Rook MCP server: the door at ``url``, the token from the environment."""
    return json.dumps({"mcpServers": {SERVER: {"type": "http", "url": url,
                                               "headers": {"Authorization": "Bearer ${%s}" % TOKEN_ENV}}}})


async def turn(ctx, prompt, session=None, cwd=None, model=None, effort=None, system=None, timeout="20m",
               door=None, progress=None):
    for name, value in (("session", session), ("model", model)):
        if value and not _WORD.fullmatch(value):
            raise ctx.Error(f"bad args: {name} is an id or a name, not {value[:40]!r}")
    if door and not ctx.settings["door_url"]:
        raise ctx.Error("set agents-claude-code.door_url to the hub's MCP door to give agents Rook")
    seen = Turn(reporter(ctx, progress))
    ctx = itself(ctx)
    w = worker(ctx)
    place = await Place.of(ctx, w)
    work = place.expand(cwd) if cwd else await place.folder("work")
    config = None
    if door:
        config = place.join(await place.folder(), "rook-mcp.json")
        await ctx.call_on(w, "file.write", path=config, content=door_config(ctx.settings["door_url"]))
    cmd = argv(ctx.settings, program=place.expand(ctx.settings["claude"] or "claude"), session=session,
               model=model, system=system, door_config=config)
    code, _ = await stream(ctx, w, cmd, stdin=prompt, cwd=work, timeout=timeout, name="Claude Code",
                           setting="agents-claude-code.claude", env={TOKEN_ENV: door} if door else None,
                           line=seen.line)
    seen.flush()
    return parse(ctx, code, seen.result, seen.stray)


def reporter(ctx, sid):
    """Appends one progress event to ``sid``, the session stream between the
    agent this turn is for and the person it acts for (on the hub, where the
    store is), so a turn never shows in anyone else's session; None when
    there is no such stream here. A stream closed meanwhile just stops the
    reports."""
    if not sid or not ctx.agent:
        return None
    try:
        streams = ctx.streams
        meta = streams.get(sid)
    except (KitError, StreamError):
        return None
    if meta.kind != "session" or not {ctx.agent, ctx.person or ctx.agent} <= set(meta.participants):
        return None

    def report(body: dict) -> None:
        try:
            streams.append(sid, "status", {"state": "working", **body}, by=ctx.plugin)
        except StreamError:
            pass
    return report


class Turn:
    """Claude Code's stream-json lines as they arrive: keeps the result line,
    the last lines that weren't JSON (stderr, for an error) and, with
    ``report``, turns the rest into progress (docs/manual.md has the shapes):
    text and thinking deltas coalesced to one ``delta`` every EVERY seconds
    (and before anything else is reported), a ``step`` per tool call, a
    ``done`` per tool result and ``usage`` as each model request starts and
    ends. A subagent's own events (``parent_tool_use_id``) stay inside its step."""

    def __init__(self, report=None, clock=time.monotonic):
        self.report, self.clock = report, clock
        self.start = self.sent = clock()
        self.result: dict | None = None
        self.stray = ""
        self.text = self.thinking = ""
        self.tools: dict[str, tuple[str, dict]] = {}       # tool_use id -> (name, input)
        self.tokens_in = self.tokens_out = self.message_out = 0

    def line(self, text: str) -> None:
        if not text.startswith("{"):
            self.stray = (self.stray + "\n" + text)[-TAIL:]
            return
        try:
            ev = json.loads(text)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        if ev.get("type") == "result":
            self.result = ev
            if self.report:
                self.flush()
                self.usage(ev.get("usage"))
            return
        if not self.report or ev.get("parent_tool_use_id"):
            return
        if ev.get("type") == "stream_event" and isinstance(ev.get("event"), dict):
            self.event(ev["event"])
        elif ev.get("type") in ("assistant", "user") and isinstance(ev.get("message"), dict):
            content = ev["message"].get("content")
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict):
                    self.block(block)

    def event(self, e: dict) -> None:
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
            self.tokens_in += sum(v for k, v in u.items() if k in ("input_tokens", "cache_read_input_tokens",
                                                                   "cache_creation_input_tokens") and isinstance(v, int))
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

    def block(self, b: dict) -> None:
        if b.get("type") == "tool_use" and isinstance(b.get("id"), str) and b["id"] not in self.tools:
            self.flush()
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            self.tools[b["id"]] = (str(b.get("name") or "tool"), inp)
            self.send("step", step=b["id"], **step(str(b.get("name") or "tool"), inp))
        elif b.get("type") == "tool_result" and b.get("tool_use_id") in self.tools:
            self.flush()
            name, inp = self.tools[b["tool_use_id"]]
            self.send("done", step=b["tool_use_id"], **outcome(name, inp, b))

    def flush(self) -> None:
        body = {k: v for k, v in (("text", self.text), ("thinking", self.thinking)) if v}
        self.text = self.thinking = ""
        self.sent = self.clock()
        if body:
            self.send("delta", **body)

    def usage(self, final: dict | None = None) -> None:
        if isinstance(final, dict):       # the result's totals
            tin = sum(v for k, v in final.items() if k in ("input_tokens", "cache_read_input_tokens",
                                                           "cache_creation_input_tokens") and isinstance(v, int))
            tout = final.get("output_tokens") if isinstance(final.get("output_tokens"), int) else 0
        else:
            tin, tout = self.tokens_in, self.tokens_out + self.message_out
        self.send("usage", tokens_in=tin, tokens_out=tout, elapsed=round(self.clock() - self.start, 1))

    def send(self, kind: str, **body) -> None:
        if self.report:
            self.report({"progress": kind, **body})


def short(text, n: int = SHORT) -> str:
    """One line of at most ``n`` characters."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "\u2026"


# What a tool call is about, by the first of these its input has.
ABOUT = ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt", "skill")


def step(name: str, inp: dict) -> dict:
    """A tool call as a step: a Rook call names its cap, worker and why; a
    Rook stream read its worker and stream; any other tool its name and what
    it is about."""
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


def outcome(name: str, inp: dict, b: dict) -> dict:
    """How a tool call went: ok or not and a short summary. A Rook call that
    answered a stream (a terminal, a process; or a call still running) says
    the worker and stream, so the dock can show its output."""
    content = b.get("content")
    if isinstance(content, list):
        text = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        text = str(content or "")
    out = {"ok": not b.get("is_error")}
    got = None
    if name.startswith(f"mcp__{SERVER}__"):
        try:
            got = json.loads(text)
        except ValueError:
            pass
    if not isinstance(got, dict):
        return {**out, "summary": short(text)} if text.strip() else out
    if got.get("held"):
        return {"ok": True, "summary": short(f"held: waits for a person ({got.get('hold') or 'a hold'})")}
    if got.get("running") and isinstance(got.get("stream"), str):
        return {"ok": True, "summary": "still running", "worker": str(got.get("worker") or "rook"),
                "stream": got["stream"]}
    if got.get("ok") is False:
        return {"ok": False, "summary": short(got.get("error") or "failed")}
    res = got.get("result")
    if isinstance(res, dict) and isinstance(res.get("stream"), str) and isinstance(inp.get("worker"), str) \
            and name == f"mcp__{SERVER}__call":
        out.update(worker=inp["worker"], stream=res["stream"])
    summary = res if isinstance(res, str) else json.dumps(res, separators=(",", ":"), default=str)
    return {**out, "summary": short(summary)} if res is not None else out


def parse(ctx, code, res: dict | None, tail: str) -> dict:
    if res is None:
        raise ctx.Error(f"Claude Code failed (exit {code}): {tail.strip()[-500:] or 'no output'}")
    if res.get("is_error") or res.get("subtype", "success") != "success":
        raise ctx.Error(f"Claude Code: {res.get('result') or res.get('subtype') or 'error'}")
    if not isinstance(res.get("result"), str) or not res.get("session_id"):
        raise ctx.Error("Claude Code answered without a reply or a session id")
    usage = {k: v for k, v in (res.get("usage") or {}).items() if k in USAGE and isinstance(v, int)}
    return {"text": res["result"], "session": res["session_id"], **({"usage": usage} if usage else {})}
