"""A fake harness for the agent facility's tests (brief F1, part B): the harness contract of docs/agents.md,
with a scripted agent instead of a model, to prove the contract is harness-neutral.

Each message is one turn. What the agent does, by the message (for the first, its last paragraph: the task):
  ask:<q>      reports question <q> through the door, then ends its turn
  finish       reports done ("all finished") through the door, then ends its turn
  stuck        reports stuck through the door
  slow         takes a moment before it answers (so a message can arrive mid-turn)
  error        ends its turn with the harness's own error
  die          the process "crashes": exit code 3, no reply
  spawn:<task> starts a child run through the door (agent.start on this worker, this harness)
  lose         one line of its turn is lost on the way (as over a dropped link): the hub asks again (sync)
  recall       answers with every message this session has had (proves a resume keeps the session)
  hold         ends its turn only once the next message is in, without using it (`taken` counts only the
               messages a turn used, as Claude Code's result names them): the hub must not take that reply as the end
  askwait:<q>  reports question <q>, then ends its turn only once the answer is in, without using it (review 2)
  early        reports question through the door before it says its session (while agent.start waits)
  late         never says its session: agent.start waits until it is stopped
  nap          a turn that goes on until it is stopped (F2)
  any message in SLOW (set by a test) naps the same way, a debrief say
  anything else: "did: <message>"
"""

import asyncio
import json
import urllib.request

from rook_worker import Cap

SESSIONS = {}        # session -> every message it has had
PROMPTS = []         # every run's first message, as the hub built it


def door(token, cap, args):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "call", "arguments": {
        "worker": "hub", "cap": cap, "args": args, "why": "the fake agent says how it is going"}}}).encode()
    request = urllib.request.Request(WORKER.hub_url.rstrip("/") + "/mcp", data=body, method="POST",  # noqa: F821
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request) as reply:
        result = json.loads(reply.read())["result"]
    text = result["content"][0]["text"]
    return {"error": text} if result["isError"] else json.loads(text)


async def run(args, stream):
    if args["prompt"].endswith("FAIL"):
        raise RuntimeError("the fake harness refuses to start: FAIL")
    session = args.get("session") or f"fake-{len(SESSIONS) + 1}"
    SESSIONS.setdefault(session, [])
    if not args.get("session"):
        PROMPTS.append(args["prompt"])
    lines, inbox, losing, taken = [], asyncio.Queue(), [], [0]

    async def emit(body):
        line = json.dumps(dict(body, n=len(lines))) + "\n"
        lines.append(line)
        if losing:
            losing.clear()
            return
        if stream.open:
            await stream.send(line)

    async def agent():
        first = args["prompt"].rsplit("\n\n", 1)[-1]
        if first == "late":
            LATE.append(args["door"])
            await asyncio.Event().wait()             # until the stream is closed
        if first == "early":
            await asyncio.to_thread(door, args["door"], "agent.report", {"state": "question", "note": "early bird?"})
        await emit({"run": "started", "session": session})
        prompt_turn = True
        while (text := await inbox.get()) is not None:
            if not prompt_turn:
                taken[0] += 1                        # this turn uses it (the prompt is not counted)
            prompt_turn = False
            SESSIONS[session].append(text)
            text = text.rsplit("\n\n", 1)[-1]          # a first message is the preface, then the task
            await emit({"progress": "step", "step": str(len(lines)), "tool": "fake", "summary": text[:40]})
            reply, error = f"did: {text}", False
            if text.startswith("ask:"):
                await asyncio.to_thread(door, args["door"], "agent.report", {"state": "question", "note": text[4:]})
                reply = "I asked."
            elif text == "finish":
                await asyncio.to_thread(door, args["door"], "agent.report", {"state": "done", "note": "all finished"})
                reply = "finished"
            elif text == "stuck":
                await asyncio.to_thread(door, args["door"], "agent.report", {"state": "stuck", "note": "no key"})
                reply = "I am stuck."
            elif text == "slow":
                await asyncio.sleep(0.5)
            elif text == "error":
                reply, error = "the fake model is overloaded", True
            elif text == "die":
                await emit({"run": "exited", "code": 3, "output": "fake crash"})
                await stream.close(3)
                return
            elif text.startswith("spawn:"):
                child = await asyncio.to_thread(door, args["door"], "agent.start",
                                                {"task": text[6:], "worker": WORKER.name, "harness": "fake-harness"})  # noqa: F821
                reply = f"started {child.get('run')}"
            elif text == "lose":
                losing.append(True)
                await emit({"progress": "step", "step": "lost", "tool": "lost on the way"})
            elif text == "recall":
                reply = " | ".join(SESSIONS[session])
            elif text == "early":
                reply = "I asked early."
            elif text == "nap" or text in SLOW:
                await asyncio.Event().wait()         # until the stream is closed
            if text == "hold" or text.startswith("askwait:"):
                if text.startswith("askwait:"):
                    await asyncio.to_thread(door, args["door"], "agent.report", {"state": "question", "note": text[8:]})
                    reply = "I asked; I will go on once you answer."
                while inbox.empty():
                    await asyncio.sleep(0.01)
                await emit({"run": "reply", "text": reply, "error": False, "queued": 0, "taken": taken[0],
                            "session": session})
                continue
            await emit({"run": "reply", "text": reply, "error": error, "queued": inbox.qsize(), "taken": taken[0],
                        "session": session})
        await emit({"run": "exited", "code": 0, "output": "bye"})
        await stream.close(0)

    async def hear():
        held = b""
        while (data := await stream.read()) is not None:
            held += data
            *got, held = held.split(b"\n")
            for raw in got:
                message = json.loads(raw)
                if "sync" in message:
                    for line in lines[message["sync"]:]:
                        await stream.send(line)
                elif message.get("end"):
                    inbox.put_nowait(None)
                else:
                    inbox.put_nowait(message["text"])
        going.cancel()                       # the stream was closed: the run is stopped

    inbox.put_nowait(args["prompt"])
    going = asyncio.ensure_future(agent())
    TASKS.update({going, asyncio.ensure_future(hear())})
    return {"title": args.get("title") or "fake run", "description": f"A fake agent run, session {session}."}


TASKS = set()
LATE = []            # the door tokens of runs that never said their session
SLOW = set()         # messages a turn naps on until it is stopped (a test's)
CAPS = {"fake-harness.run": Cap("A fake agent run (tests).", {"type": "object"}, run, opens_stream=True)}
