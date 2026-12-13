"""browser (cutover briefs B1, B3): its hub part is its skill, so the house agent and other agents can read
how to drive a worker's browser with `agent.skill {name: browser}`, and `browser.watch.keep`, what a
standing watch is. Every other cap is the worker part's (worker.py): the browser runs on the worker whose
screen it shows.

A standing watch (brief B3; Bake, 10 Dec: what runs for as long as the hub runs is a job people can see).
`browser.watch` on a worker is a stream that lives as long as whoever reads it. A watch that should go on
by itself and wake a job or an agent when it fires is a persistent job (`match: {event: persistent}`) whose
call is `browser.watch.keep` at the hub: it opens the worker's watch, puts each event of it on the hub's
bus as `browser.watch.fired` (as the job's owner, so journaled under them), and returns when the watch
ends (its tab or browser closed); the job then starts it again, as it starts any persistent job again.
Jobs matching `browser.watch.fired` with the watch's label run on each event. Pausing or deleting the job
stops this call, and the worker's watch is ended with browser.unwatch. Nothing here runs unless a person
or an agent made such a job: the plugin ships none."""

import asyncio
import base64
import json

from rook_hub.library import Error

FIRED = "browser.watch.fired"
WAIT = 3600     # seconds each read of the watch's stream may wait; it reads again after, for as long as the watch runs
CONDITION = ("on", "tab", "url", "text", "target", "state", "level", "direction", "js", "cut")


def setup(plugin):
    plugin.skill("browser", "skills/browser.md")

    @plugin.cap("browser.watch.keep",
                "A standing browser watch, for a persistent job: holds browser.watch on worker and puts each event "
                "on the bus as browser.watch.fired (payload: the event, with label), until the watch ends.", {
                    "type": "object", "required": ["worker", "on"], "additionalProperties": False,
                    "properties": {
                        "worker": {"type": "string", "description": "The worker whose browser to watch (moniker or GUID)."},
                        "session": {"type": "string", "description": "The browser's profile name, as browser.open's."},
                        "label": {"type": "string", "description": "Names the watch in each event (match it in jobs); "
                                                                   "default the job's moniker."},
                        **{name: {"description": "As browser.watch takes it (caps tool, on the worker)."}
                           for name in CONDITION}}})
    async def keep(call, args):
        if not isinstance(args.get("worker"), str) or not args["worker"]:
            raise Error("bad_message", "worker is needed: the worker whose browser to watch.",
                        "Call again with worker set to a moniker from the workers list.")
        unknown = sorted(set(args) - {"worker", "session", "label", *CONDITION})
        if unknown:
            raise Error("bad_message", f"browser.watch.keep takes no {', '.join(unknown)}.",
                        "Call again with the arguments in its schema (caps tool).")
        worker = args["worker"]
        label = args.get("label") or call.acting()["job"]
        if not label:
            raise Error("bad_message", "label is needed outside a job: it names the watch in each event.",
                        "Call again with a label, or make this the call of a persistent job (job.create, "
                        "match {event: persistent}), whose moniker is then the label.")
        watch = {name: args[name] for name in ("session", *CONDITION) if name in args}
        watch["label"] = label
        opened = await call.call(worker, "browser.watch", watch,
                                 f"Standing browser watch {label!r}: each event goes on the bus as {FIRED}.")
        stream, position, held, ident, ended, fired = opened["stream"], 0, b"", None, None, 0
        clock, stopped_here = asyncio.get_running_loop().time, True
        try:
            while True:
                asked = clock()
                got = await call.read(stream, position, wait=WAIT)
                if got["open"] and not got["entries"] and clock() - asked < WAIT:
                    # Nothing, early: the hub is stopping (it answers every wait at once). Its next start runs
                    # this job again, and the new watch's label replaces this one on the worker.
                    stopped_here = False
                    await asyncio.Event().wait()        # until the stop cancels this run
                for entry in got["entries"]:
                    position = entry["position"] + 1
                    held += base64.b64decode(entry["data"])
                    *lines, held = held.split(b"\n")
                    for line in lines:
                        event = json.loads(line)
                        if "watching" in event:
                            ident = event["watching"]
                        elif "ended" in event:
                            ended = event["ended"]
                        else:
                            fired += 1
                            call.emit(FIRED, dict(event, worker=worker, stream=stream))
                if not got["open"] and not got["entries"]:
                    stopped_here = False
                    return {"label": label, "stream": stream, "fired": fired,
                            "ended": ended or "its stream was closed"}
        finally:
            if stopped_here and ident is not None:      # stopped here (the job paused, deleted, cancelled): end it there
                unwatch = {"watch": ident, **({"session": args["session"]} if "session" in args else {})}
                call.later(f"unwatch {stream}", lambda: call.call(
                    worker, "browser.unwatch", unwatch, f"Standing browser watch {label!r} was stopped."))
