"""access-android: what Rook may do on the phone the Rook Android app runs on (brief AP9), shipped as a
plugin installed by default. New names (0.5 had none of these): access.list says every permission and
special access the app's caps use, what each is for and whether it is given now; access.ask brings up
Android's own prompt or settings page for one, by name, now, and answers once the person is back. The
phone's settings section on the hub's site (Settings > This phone, and a phone's card on the Workers
page) is built on them.

The work is the app's (systems.bake.rook.core.worker.Access, in the app): it reads each state from
Android at the moment it is asked, never from what was asked before, and asks as every cap's ask does
(Bridge): at once over what is on screen where Android allows it, else as a notification that opens
it. Nothing of ours is in front of Android's prompt, and access.ask waits for the person as long as
that takes.

Off the app it announces nothing: CAPS is empty wherever Chaquopy's `java` module does not import,
which is everywhere but the app."""

import asyncio
import json

from rook_worker import Cap

try:
    from java import jclass     # Chaquopy's: only in the Rook Android app
except ImportError:
    jclass = None


def _check(args, cap, allowed, required=()):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed) or 'none'}")
    for name in required:
        if args.get(name) is None:
            raise ValueError(f"{cap} needs {name}")


def _access():
    return jclass("systems.bake.rook.core.worker.Access")


async def list_access(args):
    _check(args, "access.list", ())
    return json.loads(str(await asyncio.to_thread(_access().list)))


async def ask(args):
    _check(args, "access.ask", ("name",), ("name",))
    if not isinstance(args["name"], str):
        raise ValueError("access.ask: name must be a string, one of the names access.list gives")
    said = json.loads(str(await asyncio.to_thread(_access().ask, args["name"], "access.ask")))
    if "error" in said:
        raise ValueError(said["error"])
    return said


ENTRY = ("{name, label, for, given (true, false, or null where Android does not say), needs (another entry Android "
         "wants given first), note}")

CAPS = {} if jclass is None else {
    "access.list": Cap(
        "What Rook may do on this phone: every permission and special access its caps use, each " + ENTRY +
        " as it is now; and app: {version, code, android, sdk, unlocked}.",
        {"type": "object", "additionalProperties": False, "properties": {}},
        list_access),
    "access.ask": Cap(
        "Bring up Android's own prompt for one of access.list's entries on the phone now (its settings page for a "
        "special access, for one given already, or for a permission Android no longer prompts for), and answer once "
        "the person is back: the entry " + ENTRY + " as it is then.",
        {"type": "object", "additionalProperties": False, "required": ["name"],
         "properties": {"name": {"type": "string", "description": "An entry's name from access.list, such as texts, "
                                                                 "location_always or accessibility."}}},
        ask),
}
