"""browser (cutover briefs B1, B3): its hub part is its skill, so the house agent and other agents can read
how to drive a worker's browser with `agent.skill {name: browser}`, and `browser.watch.keep`, what a
standing watch is. Every other cap is the worker part's (worker.py): the browser runs on the worker whose
screen it shows.

A standing watch (brief B3; Bake, 10 Dec: what runs for as long as the hub runs is a job people can see).
`browser.watch` on a worker is a stream that lives as long as whoever reads it. A watch that should go on
by itself and wake a job or an agent when it fires is a persistent job (`match: {event: persistent}`) whose
call is `browser.watch.keep` at the hub: it opens the worker's watch, puts each event of it on the hub's
bus as `browser.watch.fired` (as the job's owner, so journaled under them), and ends when the watch
ends (its tab or browser closed); the job then starts it again, as it starts any persistent job again.
Jobs matching `browser.watch.fired` with the watch's label run on each event. Pausing or deleting the job
stops this call, and the worker's watch is ended with browser.unwatch. Nothing here runs unless a person
or an agent made such a job: the plugin ships none.

A standing watch stands (brief B5; Bake, 13 Dec: "It should open a browser"). When its session's browser
is not open on the worker, browser.watch.keep opens it with browser.open, as any caller does: headed on
the worker's screen, headless only when the job says `headless: true`, and a worker with no screen
refuses as browser.open refuses. The browser's stream is on the Streams list like any other, its title
saying which standing watch and job opened it. `page` is the address the watch looks at, found or loaded
by the worker's browser.watch without taking a tab in use. A watch that ends by itself (its tab or
browser closed, the worker restarted) ends the run as a failure, so the job's next run, which opens the
browser again, comes after the pause persistent jobs keep after a failed run (0.5 s, doubling to 30 s
while runs keep failing): nothing here times or limits it. Pausing or deleting the job leaves the
browser open (a person may be using it, and its stream closes it with one click); only the watch ends."""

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
                "A standing browser watch, for a persistent job: opens the browser if it is not open, holds "
                "browser.watch on page and puts each event on the bus as browser.watch.fired, until the watch ends.", {
                    "type": "object", "required": ["worker", "on"], "additionalProperties": False,
                    "properties": {
                        "worker": {"type": "string", "description": "The worker whose browser to watch (moniker or GUID)."},
                        "session": {"type": "string", "description": "The browser's profile name, as browser.open's."},
                        "page": {"type": "string", "description": "The address to watch: found open, else loaded in a "
                                                                  "tab nobody is using (browser.watch's page)."},
                        "headless": {"type": "boolean", "default": False,
                                     "description": "Open the browser with no window, if it has to be opened."},
                        "label": {"type": "string", "description": "Names the watch in each event (match it in jobs); "
                                                                   "default the job's moniker."},
                        **{name: {"description": "As browser.watch takes it (caps tool, on the worker)."}
                           for name in CONDITION}}})
    async def keep(call, args):
        if not isinstance(args.get("worker"), str) or not args["worker"]:
            raise Error("bad_message", "worker is needed: the worker whose browser to watch.",
                        "Call again with worker set to a moniker from the workers list.")
        unknown = sorted(set(args) - {"worker", "session", "label", "page", "headless", *CONDITION})
        if unknown:
            raise Error("bad_message", f"browser.watch.keep takes no {', '.join(unknown)}.",
                        "Call again with the arguments in its schema (caps tool).")
        worker = args["worker"]
        label = args.get("label") or call.acting()["job"]
        if not label:
            raise Error("bad_message", "label is needed outside a job: it names the watch in each event.",
                        "Call again with a label, or make this the call of a persistent job (job.create, "
                        "match {event: persistent}), whose moniker is then the label.")
        named = args.get("session") or "default"
        listed = await call.call(worker, "browser.sessions", {},
                                 f"Standing browser watch {label!r}: is browser {named!r} open?")
        if not any(s["session"] == named and s["open"] for s in listed["sessions"]):
            job = call.acting()["job"]
            await call.call(worker, "browser.open", {
                **{name: args[name] for name in ("session", "headless") if name in args},
                "opened_for": f"standing watch {label!r}" + (f", job {job}" if job else "")},
                f"Standing browser watch {label!r} opens browser {named!r}: it was not open.")
        watch = {name: args[name] for name in ("session", "page", *CONDITION) if name in args}
        watch["label"] = label
        # Its own task, so a stop that comes while the worker is still starting the watch leaves it to finish,
        # and the watch it made is ended below rather than left running there.
        watching = asyncio.ensure_future(call.call(
            worker, "browser.watch", watch, f"Standing browser watch {label!r}: each event goes on the bus as {FIRED}."))
        stream, position, held, ident, ended, fired = None, 0, b"", None, None, 0
        clock, stopped_here = asyncio.get_running_loop().time, True
        try:
            try:
                opened = await asyncio.shield(watching)
            except asyncio.CancelledError:
                raise
            except BaseException:
                stopped_here = False                    # the worker refused it: there is no watch to end
                raise
            stream = opened["stream"]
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
                    # It ended by itself: a failed run, so the job's next (which opens the browser again if it
                    # closed) waits out the pause persistent jobs keep after one (brief B5).
                    stopped_here = False
                    raise Error("watch_ended", f"The standing browser watch {label!r} ended: "
                                f"{ended or 'its stream was closed'} (it fired {fired} time(s), stream {stream}).",
                                "Nothing to do: its job starts it again, opening the browser if it is not open. "
                                "Pause or delete the job to stop it.")
        finally:
            if stopped_here:            # stopped here (the job paused, deleted, cancelled): end the watch there
                async def unwatch():
                    try:
                        await watching              # one still starting when the run was stopped: once it has
                    except BaseException:
                        return                      # it never started
                    # By its id once its first line was read; before that by its label, which names one watch in
                    # a browser (a newer one with the label replaces the older).
                    return await call.call(worker, "browser.unwatch", {
                        "watch": ident or label, **({"session": args["session"]} if "session" in args else {})},
                        f"Standing browser watch {label!r} was stopped.")
                call.later(f"unwatch {label}", unwatch)
