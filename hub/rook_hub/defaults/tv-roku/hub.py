"""tv-roku: Roku players and Roku TVs as appliances (brief T1). Ported from 0.5's tv-roku plugin
(origin/live rook/plugins/tv-roku, 0.6.0): the same caps, by the same names, with the same
arguments and answers.

ECP (External Control Protocol) is plain HTTP on port 8060 with no pairing: ``GET /query/...``
answers XML, ``POST /keypress/<key>`` presses a remote button, ``POST /launch/<id>`` opens a channel.
Newer Roku OS answers 403 while "Control by mobile apps" is limited or off (Settings > System >
Advanced system settings).

A Roku is an appliance: a device (D1) whose driver, `tv-roku`, is declared here (D2). Every request
is the network primitive net.http (D3), carried out by the device's route (D4): the worker it is
pinned to, or any worker on its band (D5). On 0.5 each request went over a TCP stream from the
delegate; one HTTP request is all ECP needs, so this driver has no worker part. The device's config
holds host and port (8060 when not given).

The Roku also answers 0.5's shared device caps: app.launch, hid.key, hid.type, sound.set, media.play,
media.pause, media.seek and power.off reach the tv-roku.* caps of the same name.

Not ported from 0.5: its limits (text at most 200 characters, step within 20, wait within 60) and its
5 s request timeout; nothing of ours bounds a call. The short gap between key presses stays: a Roku
drops keys that come faster."""

import asyncio
import re
import urllib.parse
import xml.etree.ElementTree as ET

from rook_hub.library import Error

PORT = 8060
KEY_GAP = 0.05          # between key presses, so the Roku doesn't drop any (0.5's)
ON_MODES = ("PowerOn",)
SHARED = {"app.launch", "hid.key", "hid.type", "sound.set", "media.play", "media.pause", "media.seek",
          "power.off"}   # 0.5's `provides`
# hid.key's names -> ECP keys (others pass through: InputHDMI2, FindRemote).
KEYS = {"home": "Home", "back": "Back", "escape": "Back", "esc": "Back", "up": "Up", "down": "Down",
        "left": "Left", "right": "Right", "select": "Select", "ok": "Select", "enter": "Select", "info": "Info",
        "play": "Play", "pause": "Play", "rewind": "Rev", "fastforward": "Fwd", "replay": "InstantReplay",
        "search": "Search", "backspace": "Backspace", "volumeup": "VolumeUp", "volumedown": "VolumeDown",
        "mute": "VolumeMute", "channelup": "ChannelUp", "channeldown": "ChannelDown"}
INPUTS = {"tuner": "InputTuner", "hdmi1": "InputHDMI1", "hdmi2": "InputHDMI2", "hdmi3": "InputHDMI3",
          "hdmi4": "InputHDMI4", "av1": "InputAV1"}
_HOST = re.compile(r"\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._~-]+")
_KEY = re.compile(r"[A-Za-z0-9]+")


class _Roku:
    def __init__(self, device):
        self.device = device
        self.host = str(device.config.get("host") or "")
        if not _HOST.fullmatch(self.host):
            raise Error("bad_device", f"{device.name}: its config has no host (or it is not a host name).",
                        "Remove it (appliance.remove) and add it again with appliance.add and its host.")
        self.port = int(device.config.get("port") or PORT)
        self.name = device.name


async def _call(r, method, path):
    try:
        answer = await r.device.http(f"http://{r.host}:{r.port}{path}", method=method)
    except Error as e:
        raise Error("device_unreachable", f"{r.name} is off or unreachable ({e.message['message']})",
                    "Check that the Roku is on and that a worker on its network serves devices, then call again.") \
            from None
    code = answer["status"]
    if code == 403:
        raise Error("refused", f"{r.name} refused ECP (403): set Settings > System > Advanced system settings > "
                               "Control by mobile apps > Network access to Default or Permissive",
                    "Change that setting on the Roku, then call again.")
    if code >= 400:
        raise Error("tv_failed", f"{r.name}: {method} {path.split('?')[0]} answered {code}",
                    "Check the Roku (tv-roku.status), then call again.")
    return answer.get("body") or ""


async def _xml(r, path):
    body = await _call(r, "GET", path)
    if "<!DOCTYPE" in body or "<!ENTITY" in body:
        raise Error("tv_failed", f"{r.name}: unexpected reply to {path}", "Check that the device is a Roku.")
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        raise Error("tv_failed", f"{r.name}: unreadable reply to {path}", "Check that the device is a Roku.") from None


async def _key(r, key):
    await _call(r, "POST", "/keypress/" + urllib.parse.quote(key, safe=""))


def _text(el, tag):
    found = el.find(tag) if el is not None else None
    return (found.text or "").strip() or None if found is not None else None


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower().replace("+", "plus"))


async def _apps(r):
    root = await _xml(r, "/query/apps")
    return {a.get("id"): (a.text or "").strip() or a.get("id") for a in root.findall("app") if a.get("id")}


def _match(apps, app):
    """Channel ids for ``app``: its id, else the best tier of name matches."""
    if app in apps:
        return [app]
    want = _norm(app)
    if not want:
        return []
    names = {k: _norm(v) for k, v in apps.items()}
    for test in (lambda t: t == want, lambda t: t.startswith(want), lambda t: want in t):
        hits = [k for k, t in names.items() if test(t)]
        if hits:
            return hits
    return []


# ------------------------------------------------------------------ the caps

async def status(r, args):
    out = {"name": r.name, "host": r.host}
    try:
        info = await _xml(r, "/query/device-info")
    except Error as e:
        return {**out, "on": False, "reachable": False, "error": e.message["message"]}
    power = _text(info, "power-mode")
    is_tv = _text(info, "is-tv") == "true"
    app = app_id = player = None
    try:
        active = (await _xml(r, "/query/active-app")).find("app")
        if active is not None:
            app, app_id = (active.text or "").strip() or None, active.get("id")
        player = (await _xml(r, "/query/media-player")).get("state")
    except Error:
        pass
    out.update(reachable=True, power=power, on=power in ON_MODES if power else True, is_tv=is_tv,
               app=app, app_id=app_id, player=player,
               device_name=_text(info, "user-device-name") or _text(info, "friendly-device-name"),
               model=_text(info, "friendly-model-name") or _text(info, "model-name"))
    return {k: v for k, v in out.items() if v is not None}


async def app_list(r, args):
    apps = await _apps(r)
    return {"items": [{"id": k, "title": v} for k, v in sorted(apps.items(), key=lambda kv: kv[1].lower())]}


async def launch(r, args):
    app, params = args["app"], args.get("params")
    if params is not None and not isinstance(params, dict):
        raise Error("bad_message", "params must be an object", "Give params as a JSON object, or leave it out.")
    apps = await _apps(r)
    hits = _match(apps, app)
    if len(hits) > 1:
        raise Error("ambiguous", f"{app!r} matches several channels: "
                    + ", ".join(f"{apps[k]} ({k})" for k in hits), "Call again with one of those ids.")
    if not hits:
        raise Error("not_found", f"no channel matches {app!r}; tv-roku.app.list lists them",
                    "Call tv-roku.app.list and use an id or name from there.")
    query = urllib.parse.urlencode({str(k): str(v) for k, v in (params or {}).items()})
    await _call(r, "POST", f"/launch/{urllib.parse.quote(hits[0], safe='')}" + (f"?{query}" if query else ""))
    return {"ok": True, "app_id": hits[0], "app": apps[hits[0]]}


async def type_text(r, args):
    text, enter = args["text"], args.get("enter", False)
    for ch in text:
        await _key(r, "Lit_" + ch)
        await asyncio.sleep(KEY_GAP)
    if enter:
        await _key(r, "Enter")
    return {"ok": True, "typed": len(text), "enter": enter}


async def sound(r, args):
    level, step, mute = args.get("level"), args.get("step"), args.get("mute")
    if level is not None:
        raise Error("bad_message", "a Roku has no volume level over ECP; give step (+3, -2) instead",
                    "Call again with step.")
    if not step and mute is None:
        raise Error("bad_message", "give step or mute", "Call again with step (+3, -2) or mute.")
    for _ in range(abs(step or 0)):
        await _key(r, "VolumeUp" if step > 0 else "VolumeDown")
        await asyncio.sleep(KEY_GAP)
    out = {"ok": True}
    if step:
        out["stepped"] = step
    if mute is not None:
        await _key(r, "VolumeMute")
        out["note"] = "mute pressed: a Roku toggles mute and doesn't report which way it went"
    return out


def media(want):
    async def handler(r, args):
        state = (await _xml(r, "/query/media-player")).get("state")
        if (want == "play") == (state == "play"):
            return {"ok": True, "state": state, "unchanged": True}
        if want == "play" and state not in ("pause", "buffer"):
            raise Error("tv_failed", f"{r.name}: nothing to play (the player is {state or 'idle'})",
                        "Open something to play first (tv-roku.app.launch).")
        await _key(r, "Play")      # one key toggles play and pause
        return {"ok": True, "state": want}
    return handler


async def key(r, args):
    name, mods = args["key"], args.get("mods")
    if mods:
        raise Error("bad_message", "a remote has no modifier keys", "Call again without mods.")
    if not _KEY.fullmatch(name):
        raise Error("bad_message", f"{name!r} is not a key name", "Use a name such as home, select or InputHDMI2.")
    await _key(r, KEYS.get(name, name))
    return {"ok": True, "key": KEYS.get(name, name)}


async def set_input(r, args):
    if args["input"] not in INPUTS:
        raise Error("bad_message", f"no input {args['input']!r}; one of {', '.join(INPUTS)}",
                    "Call again with one of those inputs.")
    await _key(r, INPUTS[args["input"]])
    return {"ok": True, "input": args["input"]}


async def seek(r, args):
    back = args.get("by") is not None and args["by"] < 0
    await _key(r, "Rev" if back else "Fwd")
    return {"ok": True, "action": "rewind" if back else "fast_forward"}


async def _power(r):
    return _text(await _xml(r, "/query/device-info"), "power-mode")


async def power_off(r, args):
    try:
        mode = await _power(r)
    except Error:
        return {"ok": True, "already_off": True}
    if mode and mode not in ON_MODES:
        return {"ok": True, "already_off": True}
    await _key(r, "PowerOff")
    return {"ok": True}


async def power_on(r, args):
    wait = args.get("wait")       # not given: no end of ours, until it is on; given: the caller's bound
    try:
        if await _power(r) in ON_MODES:
            return {"ok": True, "on": True, "already_on": True}
    except Error as e:
        raise Error("device_unreachable", f"{e.message['message']}. A Roku TV answers in standby only with Fast TV "
                                          "start on (Settings > System > Power)",
                    "Turn Fast TV start on, or turn the Roku on with its own remote.") from None
    await _key(r, "PowerOn")
    loop = asyncio.get_running_loop()
    start = loop.time()
    while wait is None or loop.time() - start < wait:
        await asyncio.sleep(1.0)
        try:
            if await _power(r) in ON_MODES:
                return {"ok": True, "on": True, "waited": round(loop.time() - start, 1)}
        except Error:
            pass
    if not wait:
        return {"ok": True}
    raise Error("not_on", f"{r.name} did not come on within {wait} s", "Wait longer (wait), or check the Roku.")


_NONE = {"type": "object", "additionalProperties": False, "properties": {}}


def _args(required=(), **properties):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


CAPS = {
    "tv-roku.status": (status, "Live state: {on, power, app, app_id, player, device_name, model, is_tv, reachable}; "
                               "power is the Roku's power-mode (PowerOn, DisplayOff, Ready...).", _NONE),
    "tv-roku.app.list": (app_list, "Installed channels (apps): {items: [{id, title}]}.", _NONE),
    "tv-roku.app.launch": (launch, "Launch a channel by id or by name (\"YouTube\", \"netflix\", \"prime video\"); "
                                   "params are its deep-link query, e.g. {\"contentId\": \"dQw4w9WgXcQ\", "
                                   "\"mediaType\": \"movie\"}.",
                           _args(["app"], app={"type": "string"}, params={"type": "object"})),
    "tv-roku.hid.key": (key, "Press a remote button: home, back (or escape), up, down, left, right, select (or ok, "
                             "enter), info, play, rewind, fastforward, replay, search, backspace, volumeup, volumedown, "
                             "mute, channelup, channeldown; or an ECP key name (InputHDMI2, FindRemote).",
                        _args(["key"], key={"type": "string"},
                              mods={"type": "array", "items": {"type": "string"}, "description": "Must be empty."})),
    "tv-roku.hid.type": (type_text, "Type text into the text field open on the Roku (a search box), one character "
                                    "at a time; enter presses Enter after it.",
                         _args(["text"], text={"type": "string"}, enter={"type": "boolean"})),
    "tv-roku.set_input": (set_input, "Switch a Roku TV to an input: tuner, hdmi1, hdmi2, hdmi3, hdmi4 or av1 (a "
                                     "player has none).",
                          _args(["input"], input={"type": "string", "enum": list(INPUTS)})),
    "tv-roku.sound.set": (sound, "Move a Roku TV's volume by step (+3, -2), and/or press mute (a toggle); ECP has no "
                                 "volume level, so level is refused.",
                          _args(level={"type": "integer"}, step={"type": "integer"}, mute={"type": "boolean"})),
    "tv-roku.media.play": (media("play"), "Play (or resume) the current channel's media; nothing when it is "
                                          "already playing.", _NONE),
    "tv-roku.media.pause": (media("pause"), "Pause the current channel's media; nothing when it isn't playing.",
                            _NONE),
    "tv-roku.media.seek": (seek, "The remote's skip: forward when by is blank or positive, back when negative (ECP "
                                 "has no position seek).",
                           _args(by={"type": "integer", "description": "Seconds; only the sign counts."})),
    "tv-roku.power.on": (power_on, "Turn a Roku TV on and wait for it to say so: until it is on, or up to wait "
                                   "seconds when given; it answers in standby only with Fast TV start on.",
                         _args(wait={"type": "integer", "minimum": 0,
                                     "description": "Your bound, in seconds; not given: until it is on; 0 only "
                                                    "sends."})),
    "tv-roku.power.off": (power_off, "Turn a Roku TV off (to standby); already off is not an error (force changes "
                                     "nothing).", _args(force={"type": "boolean"})),
}


def setup(plugin):
    roku = plugin.driver("tv-roku")

    def serve(cap, handler, description, schema):
        @roku.cap(cap, description, schema)
        async def run(device, args):
            known = set(schema["properties"])
            extra = sorted(set(args) - known)
            if extra:
                raise Error("bad_message", f"{cap} takes no argument {', '.join(extra)}",
                            f"It takes {', '.join(sorted(known)) or 'none'}.")
            missing = [name for name in schema.get("required", []) if name not in args]
            if missing:
                raise Error("bad_message", f"{cap} needs {', '.join(missing)}",
                            f"Call {cap} again with the arguments in its schema (caps tool).")
            return await handler(_Roku(device), args)

    for cap, (handler, description, schema) in CAPS.items():
        serve(cap, handler, description, schema)
        short = cap.removeprefix("tv-roku.")
        if short in SHARED:
            serve(short, handler, description, schema)
    plugin.skill("roku", "skills/roku.md")
