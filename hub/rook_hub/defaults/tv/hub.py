"""tv: LG webOS TVs as appliances (brief T1). Ported from 0.5's tv plugin (origin/live
rook/plugins/tv, 0.6.0): the same caps, by the same names, with the same arguments and answers.

A TV is an appliance: a device (D1) whose driver, `tv`, is declared here (D2). The appliance plugin
onboards it (appliance.add, which pairs it first) and agents then call its caps on it by its moniker,
as on a worker:

    call worker=<the TV's moniker> cap=tv.power.off

Each cap goes to the TV through the device's route (D4): the worker it is pinned to, or any worker on
its band (D5, the one that worked last first). There it runs as the tv plugin's worker part, `tv.drive`,
which holds the TV's WebSocket (SSAP), sends Wake-on-LAN and fetches screen captures: things Rook
Core's one-shot primitives cannot do (see worker.py). The device's config holds the instance, as 0.5's
registry did: host, port, client_key (a secret:<name> reference: the vault keeps the key, D7, X2) and
mac. MACs the TV reports while it is on (tv.status) are kept here, at the hub, in the plugin's data
folder, and sent with every call, so tv.power.on can wake it later from any delegate (0.5 kept them on
the delegate).

The TV also answers 0.5's shared device caps: notification.post, app.launch, sound.set, media.play,
media.pause, media.stop, media.seek, hid.key, hid.type, screen.on, screen.capture and power.off reach the
tv.* caps of the same name.

tv.pair on the TV pairs it again (a TV that lost its key): the new key goes into the vault under the
name the TV's config refers to, and is taken out of the journal (journal.redact), since the worker's
answer carried it. Not ported from 0.5: its limits (max lengths, the 60 s and 110 s maxima, the 20-step
maximum, the 8 MiB capture cap) and its timeouts; nothing of ours bounds a call."""

import json
import threading

from rook_hub.library import Error

SHARED = {"notification.post", "app.launch", "sound.set", "media.play", "media.pause", "media.stop",
          "media.seek", "hid.key", "hid.type", "screen.on", "screen.capture", "power.off"}   # 0.5's `provides`

_NONE = {"type": "object", "additionalProperties": False, "properties": {}}


def _args(required=(), **properties):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


_WAIT = {"type": "integer", "minimum": 0, "description": "Your bound, in seconds, on waiting for it to answer as "
                                                         "on; not given: until it is on; 0 only sends."}

CAPS = {
    "tv.status": ("Live state: {on, power, app, app_id, volume, muted, screen, sound_output, reachable, paired, "
                  "wake_on_lan, macs, model}; a sound_output not starting tv_ means a soundbar or receiver.", _NONE),
    "tv.app.list": ("Installed apps the TV can launch: {items: [{id, title}]}.", _NONE),
    "tv.inputs": ("External inputs (HDMI...): {items: [{id, label, app, connected}]}.", _NONE),
    "tv.notification.post": ("Show a short notification on the TV screen.", _args(
        ["text"], text={"type": "string"}, title={"type": "string", "description": "Shown before the text."})),
    "tv.app.launch": ("Launch an app by id or title (\"YouTube\", \"netflix\", \"disney plus\"), with optional launch "
                      "params; a YouTube video: params={\"contentTarget\": \"https://www.youtube.com/tv?v=<id>\"}.",
                      _args(["app"], app={"type": "string"}, params={"type": "object"})),
    "tv.set_input": ("Switch to an external input by id or label (\"HDMI 1\", \"HDMI_2\").",
                     _args(["input"], input={"type": "string"})),
    "tv.sound.set": ("Set the volume to level (0-100) or move it by step (+3, -2); mute=true/false mutes or unmutes.",
                     _args(level={"type": "integer", "minimum": 0, "maximum": 100}, step={"type": "integer"},
                           mute={"type": "boolean"})),
    "tv.media.play": ("Play (or resume) in the current app.", _NONE),
    "tv.media.pause": ("Pause the current app's media.", _NONE),
    "tv.media.stop": ("Stop the current app's media.", _NONE),
    "tv.media.seek": ("The TV's own skip: forward when by is blank or positive, back when negative (webOS has no "
                      "position seek).", _args(by={"type": "integer", "description": "Seconds; only the sign counts."})),
    "tv.hid.key": ("Press a remote button: home, back, up, down, left, right, enter, menu, exit, info, red, green, "
                   "yellow, blue, play, pause, stop, rewind, fastforward, volumeup, volumedown, mute, channelup, "
                   "channeldown, 0-9 (escape is back, ok is enter).",
                   _args(["key"], key={"type": "string"},
                         mods={"type": "array", "items": {"type": "string"}, "description": "Must be empty."})),
    "tv.hid.type": ("Type text into the text field open on the TV (a search box); replace clears it first, enter "
                    "presses Enter, app types only if that app is in front.",
                    _args(text={"type": "string"}, enter={"type": "boolean"}, replace={"type": "boolean"},
                          app={"type": "string"})),
    "tv.app.open_url": ("Open an http(s) URL in the TV's web browser.", _args(["url"], url={"type": "string", "pattern": "^[Hh][Tt][Tt][Pp][Ss]?://"})),
    "tv.screen.capture": ("What the TV shows, as a JPEG {data, mime, name} (960x540 on a CX); protected video may "
                          "be black.", _args(quality={"type": "integer", "description": "Accepted; the TV sets its own."})),
    "tv.screen.on": ("Turn the screen back on after screen.off.", _NONE),
    "tv.screen.off": ("Turn just the screen off; sound keeps playing.", _NONE),
    "tv.power.off": ("Turn the TV off; already off is not an error (force changes nothing).",
                     _args(force={"type": "boolean"})),
    "tv.power.on": ("Turn the TV on with Wake-on-LAN and wait for it to answer, resending meanwhile: until it is "
                    "on, or up to wait seconds when given; needs its MAC (mac, or learned by tv.status) and its Turn on via Wi-Fi setting.",
                    _args(wait=_WAIT)),
    "tv.power.toggle": ("A remote's power button: off when the TV answers as on, else on as tv.power.on does.",
                        _args(wait=_WAIT)),
    "tv.pair": ("Pair with the TV again: without key it shows an \"allow this device?\" prompt a person accepts with "
                "the remote; with key, check a key paired elsewhere. The key goes to the vault.",
                _args(key={"type": "string"}, timeout={"type": "integer", "minimum": 1,
                                                       "description": "Your bound, in seconds, on waiting for the "
                                                                      "prompt; not given: until the TV answers."})),
}


def setup(plugin):
    tv = plugin.driver("tv")
    learned = _Learned(plugin)
    held = {}

    @plugin.on_load
    def loaded(call):
        held["call"] = call         # as the hub's system owner: to vault a key tv.pair brings back

    def serve(cap, description, schema):
        @tv.cap(cap, description, schema)
        async def handler(device, args):
            known = set(schema["properties"])
            extra = sorted(set(args) - known)
            if extra:
                raise Error("bad_message", f"{cap} takes no argument {', '.join(extra)}",
                            f"It takes {', '.join(sorted(known)) or 'none'}.")
            missing = [name for name in schema.get("required", []) if name not in args]
            if missing:
                raise Error("bad_message", f"{cap} needs {', '.join(missing)}",
                            f"Call {cap} again with the arguments in its schema (caps tool).")
            return await drive(device, cap, args, learned, held)

    for cap, (description, schema) in CAPS.items():
        serve(cap, description, schema)
        if cap.removeprefix("tv.") in SHARED:
            serve(cap.removeprefix("tv."), description, schema)
    plugin.skill("tv", "skills/tv.md")


class _Learned:
    """MACs each TV reported while it was on (tv.status), by device GUID: <plugin data>/macs.json."""

    def __init__(self, plugin):
        self.plugin, self.lock = plugin, threading.Lock()

    def _path(self):
        return self.plugin.data / "macs.json"

    def get(self, guid):
        try:
            return json.loads(self._path().read_text(encoding="utf-8")).get(guid) or []
        except (OSError, ValueError):
            return []

    def keep(self, guid, macs):
        with self.lock:
            try:
                known = json.loads(self._path().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                known = {}
            if known.get(guid) != macs:
                known[guid] = macs
                self._path().write_text(json.dumps(known, indent=1), encoding="utf-8")


async def drive(device, cap, args, learned, held):
    """One of the TV's caps, carried out by tv.drive on a worker by the device's route (D4, D5)."""
    real = cap if cap.startswith("tv.") else "tv." + cap
    config = device.config
    instance = {"name": device.name, "host": config.get("host"), "port": config.get("port"),
                "client_key": config.get("client_key"), "mac": config.get("mac"), "learned": learned.get(device.guid)}
    # Device._send is the device's route for any cap a worker announces (library.Device; its http, tcp and
    # udp use it for net.*). tv.drive is the tv plugin's worker part: see worker.py for why.
    result = await device._send("tv.drive", {"appliance": instance, "cap": real, "args": args})
    if isinstance(result, dict) and isinstance(result.get("failed"), dict):
        failed = result["failed"]
        raise Error(failed.get("code") or "tv_failed", failed.get("message") or f"{device.name}: {real} failed",
                    failed.get("next") or "Check the TV with tv.status, then call again.")
    if real == "tv.status" and isinstance(result, dict) and result.get("reachable") and result.get("macs"):
        learned.keep(device.guid, result["macs"])
    if real == "tv.pair" and isinstance(result, dict):
        return await _keep_key(device, result, held)
    return result


async def _keep_key(device, result, held):
    """A key tv.pair brought back goes into the vault under the name the TV's config refers to
    (secret:<name>, D7), and out of the journal, where the worker's answer put it (L5)."""
    key = (result.get("settings") or {}).get("client_key")
    name = device.config.get("client_key_secret")
    call = held.get("call")
    if not key or not name or call is None:
        raise Error("not_kept", f"{device.name} paired, but its key could not be kept: the TV's config names no "
                                "vault secret for it.",
                    "Remove the TV (appliance.remove) and add it again with appliance.add, which pairs and keeps "
                    "its key.")
    why = f"The key {device.name} gave when it paired, kept for it."
    await call.call("hub", "secret.set", {"scope": "hub", "name": name, "value": key}, why)
    await call.call("hub", "journal.redact", {"value": key}, f"{device.name}'s pairing key out of the journal.")
    return {"paired": True, "secret": name}
