"""appliance: the band's appliances (brief T1). Ported from 0.5's built-in appliance plugin
(origin/live rook/core2/hub/appliance: __init__.py, caps.py, plugin.yaml 0.5.0): its caps, by its
names, appliance.add, appliance.list, appliance.remove and (on workers, worker.py) appliance.discover.

An appliance (a TV, a Roku) runs no worker. On Rook Core it is a device (D1): appliance.add makes
it one with the hub cap device.add, so agents call it the way they call a worker, by its moniker,
and the hub sends each call through its driver (D2):

    call worker=<the appliance's moniker> cap=tv.power.off

**Delegates are the device's route (D4, D5).** 0.5 kept a list of delegate workers, "the known-good
one first; if offline, try other workers with the same reach and remember what worked" (Bake,
castling-workers-appliances). Core's routes are that rule: an appliance added with `band` floats on
that band, so any worker there that serves devices (D8) and carries the plugin's calls takes it, the
one that worked last first, with one retry (D5); one added without `band` is pinned to the worker that
onboarded it (D4). The worker named in appliance.add is the one onboarding proves: the plugin's pair
cap, when it has one, runs through it first, and the device is added only when pairing worked (0.5's
"the route is recorded only when it works").

**The registry** is records of type `appliance` (K5), one per appliance: its name, plugin, driver,
device (GUID and moniker), route, address and settings, who added it and when. The device's config
(D7) holds what its driver needs: host, port, and the settings, a secret one as secret:<vault name>
(the vault keeps the value, X2; `<setting>_secret` names it for the driver). A key the pair cap brings
back goes into the vault as `appliance.<name>.<setting>` (0.5's name) and out of the journal
(journal.redact), where the worker's answer put it.

**What Core cannot do yet, so this does not:** remove a device or change its route (no such hub cap:
brief 12 left both to Bake), so appliance.remove forgets the appliance here and its device stays, and
another delegate cannot be added to a pinned appliance later; call a device by a name (core takes a
GUID or moniker, G1). Each is named where it comes up. Not ported from 0.5: the owner-only check (no
gates), the name's 40-character limit.

The appliance plugins this knows (KINDS): tv (LG webOS) and tv-roku (Roku). Each declares its driver
in its own plugin; this table says, for onboarding, which worker cap carries its calls, which cap
pairs it and which settings it takes."""

import re
import time

from rook_hub.library import Error

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
MAC = r"^([0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5})(, *[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5})*$"
TYPES = {"string": str, "integer": int, "boolean": bool}

# plugin -> its driver, the worker cap that carries its calls (a worker must announce it to be a
# delegate), its pair cap (run through that cap as {appliance, cap, args} at onboarding, answering
# {settings} or {failed}), its default port and its instance settings (0.5's appliance sections).
KINDS = {
    "tv": {"driver": "tv", "carrier": "tv.drive", "pair": "tv.pair", "port": 3000,
           "discover": "SSDP urn:lge-com:service:webos-second-screen:1",
           "settings": {"client_key": {"secret": True, "doc": "The TV's pairing key, written by tv.pair at onboarding."},
                        "mac": {"type": "string", "pattern": MAC,
                                "doc": "MAC address(es) for Wake-on-LAN, comma-separated (wired and Wi-Fi); blank: "
                                       "learned while the TV is on."}}},
    "tv-roku": {"driver": "tv-roku", "carrier": "net.http", "pair": None, "port": 8060,
                "discover": "SSDP roku:ecp",
                "settings": {}},
}


def setup(plugin):
    plugin.record_type("appliance")
    plugin.skill("appliances", "skills/appliances.md")

    @plugin.cap("appliance.add", "Onboard an appliance (a TV, a Roku) from the worker that reaches it: it pairs "
                                 "first if the plugin pairs, then becomes a device agents call by its moniker.", {
        "type": "object", "required": ["name", "plugin", "worker"], "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "What it is called (living-room-tv)."},
            "plugin": {"type": "string", "enum": sorted(KINDS), "description": "The plugin whose caps it answers."},
            "worker": {"type": "string", "description": "The worker that reaches it (moniker, GUID or name): "
                                                        "pairing runs through it."},
            "band": {"type": "string", "description": "Its band (moniker or GUID): any worker there that serves "
                                                      "devices carries its calls. Blank: always through worker."},
            "host": {"type": "string", "description": "Its address, from appliance.discover."},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "description": "Its port, if not the usual."},
            "settings": {"type": "object", "description": "Instance settings; a secret one is a vault name."},
            "pair": {"type": "object", "description": "Arguments for the plugin's pair cap (tv.pair: key, timeout)."}}})
    async def add(call, args):
        return await _add(call, args)

    @plugin.cap("appliance.list", "Every appliance: its moniker (call it by that), plugin, route and delegates, "
                                  "address and settings (secret ones by vault name, never a value).", {
        "type": "object", "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "Just this one (its name or moniker)."}}})
    def list_(call, args):
        records = _records(call)
        if args.get("name") is not None:
            records = [r for r in records if args["name"] in (r["body"]["name"], r["body"]["moniker"])]
        workers = {w["guid"]: w for w in call.workers()}
        return {"appliances": [_view(r, workers) for r in records]}

    @plugin.cap("appliance.remove", "Forget an appliance: it leaves the registry; its vault secrets stay. Core "
                                    "cannot remove its device yet, so that stays listed.", {
        "type": "object", "required": ["name"], "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "Its name or moniker."},
            "worker": {"type": "string", "description": "Only drop this delegate (not built on Core: see the reply)."}}})
    def remove(call, args):
        record = _one(call, args["name"])
        body = record["body"]
        if args.get("worker") is not None:
            raise Error("not_built", f"Rook Core cannot change a device's route yet, so {body['name']} keeps "
                                     f"its delegates ({_route_words(body)}).",
                        "Remove the whole appliance (leave worker out) and add it again with the route you want.")
        call.delete(record["guid"])
        return {"name": body["name"], "removed": True, "device": body["moniker"],
                "note": f"Its device {body['moniker']} stays: Rook Core cannot remove a device yet. It is no longer "
                        "an appliance here, and its vault secrets stay in the vault."}


# ------------------------------------------------------------------ the registry

def _records(call):
    return sorted(call.search("appliance", limit=-1), key=lambda r: r["body"]["name"].lower())


def _one(call, name):
    for record in _records(call):
        if name in (record["body"]["name"], record["body"]["moniker"]):
            return record
    raise Error("unknown_appliance", f"No appliance is called {name!r}.",
                "List them with appliance.list and use a name or moniker from there.")


def _route_words(body):
    route = body["route"]
    if route["kind"] == "floating":
        return f"any worker on band {route['band']} that serves devices and announces {body['carrier']}"
    return f"always through {route['via_name'] or route['via']}"


def _view(record, workers):
    body = record["body"]
    out = {k: body[k] for k in ("name", "moniker", "plugin", "driver") if k in body}
    for k in ("host", "port"):
        if body.get(k) is not None:
            out[k] = body[k]
    out["settings"] = body.get("settings") or {}
    route = dict(body["route"])
    if route["kind"] == "pinned":
        w = workers.get(route["via"])
        out["delegates"] = [{"id": route["via"], "moniker": w["moniker"] if w else None,
                             "name": w["name"] if w else route.get("via_name"), "online": bool(w and w["online"])}]
    else:
        out["delegates"] = _route_words(body)
    out["route"] = route
    out.update(added=body.get("added"), added_by=body.get("added_by"))
    return out


def _worker(call, given):
    """A worker by GUID, moniker or name (0.5 took a name or an id)."""
    workers = call.workers()
    exact = [w for w in workers if given in (w["guid"], w["moniker"])]
    if exact:
        return exact[0]
    named = [w for w in workers if w["name"] == given]
    if len(named) == 1:
        return named[0]
    if named:
        raise Error("ambiguous", f"Several workers are called {given!r}: "
                                 + ", ".join(w["moniker"] for w in named) + ".", "Give the worker's moniker.")
    raise Error("unknown_worker", f"No worker is called {given!r}.",
                "List the workers and give the moniker of one on the appliance's network.")


# ------------------------------------------------------------------ settings

def _settings(plugin, decls, given):
    """(the setting values for the device's config, what appliance.list shows): a secret one as
    secret:<vault name>, its name beside it as <setting>_secret."""
    config, shown = {}, {}
    for key, value in (given or {}).items():
        decl = decls.get(key)
        if decl is None:
            known = ", ".join(sorted(decls)) or "none"
            raise Error("bad_message", f"{plugin} has no appliance setting {key}.", f"Its settings are: {known}.")
        if decl.get("secret"):
            name = value[len("{{secret:"):-2] if isinstance(value, str) and value.startswith("{{secret:") \
                and value.endswith("}}") else value
            name = name[len("secret:"):] if isinstance(name, str) and name.startswith("secret:") else name
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
                raise Error("bad_message", f"Setting {key} is a secret: give a vault name, not a value.",
                            f"Keep the value with secret.create first, then give its name ({key}: <name>).")
            config[key], config[f"{key}_secret"], shown[key] = f"secret:{name}", name, {"secret": name}
            continue
        kind = TYPES.get(decl.get("type", "string"), str)
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise Error("bad_message", f"Setting {key} must be a {decl.get('type', 'string')}.", decl.get("doc", ""))
        if decl.get("pattern") and not re.fullmatch(decl["pattern"].strip("^$"), value):
            raise Error("bad_message", f"Setting {key} is not in the right form: {decl.get('doc', '')}",
                        f"Give {key} as its description says, or leave it out.")
        config[key] = shown[key] = value
    return config, shown


# ------------------------------------------------------------------ onboarding

async def _add(call, args):
    name, plugin = args["name"], args["plugin"]
    if not isinstance(name, str) or not NAME.match(name):
        raise Error("bad_message", f"{name!r} is not an appliance name: letters and digits, then also . _ and -.",
                    "Give a name such as living-room-tv.")
    kind = KINDS.get(plugin)
    if kind is None:
        raise Error("not_an_appliance_plugin", f"{plugin!r} is not an appliance plugin here.",
                    f"Use one of: {', '.join(sorted(KINDS))}.")
    worker = _worker(call, args["worker"])
    for record in _records(call):
        body = record["body"]
        if body["name"] != name:
            continue
        # 0.5: the same name and plugin with another worker adds that worker as a delegate.
        if body["plugin"] != plugin:
            raise Error("appliance_exists", f"{name} is a {body['plugin']} appliance already.",
                        "Choose another name, or remove that one first (appliance.remove).")
        if any(args.get(k) for k in ("host", "port", "settings", "pair", "band")):
            raise Error("appliance_exists", f"{name} is added already.",
                        "Remove it first (appliance.remove) to onboard it again.")
        if body["route"]["kind"] == "floating" or body["route"]["via"] == worker["guid"]:
            return {"appliance": _view(record, {w["guid"]: w for w in call.workers()}), "added": False,
                    "note": f"{worker['moniker']} is a delegate already: {_route_words(body)}."}
        raise Error("not_built", f"{name} is pinned to {_route_words(body)}; Rook Core cannot change a device's "
                                 "route yet, so another worker cannot be added to it.",
                    "Remove it (appliance.remove) and add it again with band, so any worker on its band carries it.")
    if not worker["online"]:
        raise Error("worker_offline", f"{worker['moniker']} is not connected, so it cannot onboard {name}.",
                    "Bring it online, or name another worker on the appliance's network.")
    if kind["carrier"] not in worker["caps"]:
        raise Error("cannot_carry", f"{worker['moniker']} does not announce {kind['carrier']}, which carries "
                                    f"{plugin}'s calls.",
                    f"Name a worker that announces {kind['carrier']} (the {plugin} plugin's worker part reaches "
                    "Python workers that receive plugins).")
    config, shown = _settings(plugin, kind["settings"], args.get("settings"))
    for k in ("host", "port"):
        if args.get(k) is not None:
            config[k] = args[k]
    paired = None
    if kind["pair"]:
        paired = await _pair(call, name, plugin, kind, worker, config, shown, args.get("pair") or {})
    route = {"kind": "floating", "band": args["band"]} if args.get("band") else \
        {"kind": "pinned", "via": worker["guid"], "via_name": worker["name"]}
    device_args = {"name": name, "driver": kind["driver"], "config": config, "route": route["kind"],
                   **({"band": args["band"]} if args.get("band") else {"via": worker["guid"]})}
    device = (await call.call("hub", "device.add", device_args, f"Appliance {name} onboarded ({plugin}).",))["added"]
    if route["kind"] == "floating":
        route["band"] = (device.get("band") or {}).get("name") or args["band"]
    body = {"name": name, "plugin": plugin, "driver": kind["driver"], "carrier": kind["carrier"],
            "device": device["guid"], "moniker": device["moniker"], "route": route,
            "host": config.get("host"), "port": config.get("port"), "settings": shown,
            "added": time.time(), "added_by": call.person()["name"], "onboarded_by": worker["moniker"]}
    record = call.create("appliance", name, description=f"{plugin} appliance, device {device['moniker']}", body=body)
    out = {"appliance": _view(record, {w["guid"]: w for w in call.workers()}), "added": True}
    if kind["pair"]:
        out["paired"] = paired
    return out


async def _pair(call, name, plugin, kind, worker, config, shown, pair):
    """Run the plugin's pair cap through the onboarding worker. A secret it brings back goes into the
    vault and out of the journal; the config then refers to it. Raises when pairing failed."""
    instance = {"name": name, **{k: v for k, v in config.items() if not k.endswith("_secret")}}
    why = f"Pair {name} at onboarding (appliance.add)."
    answer = await call.call(worker["guid"], kind["carrier"], {"appliance": instance, "cap": kind["pair"],
                                                               "args": pair}, why)
    if isinstance(answer, dict) and isinstance(answer.get("failed"), dict):
        failed = answer["failed"]
        raise Error(failed.get("code") or "pair_failed", f"Pairing {name} failed: {failed.get('message')}",
                    failed.get("next") or "Check the appliance, then call appliance.add again.")
    got = (answer.get("settings") if isinstance(answer, dict) else None) or {}
    for key, value in got.items():
        decl = kind["settings"].get(key)
        if decl is None or value in (None, ""):
            continue
        if decl.get("secret"):
            vault_name = f"appliance.{name}.{key}"
            await call.call("hub", "secret.set", {"scope": "hub", "name": vault_name, "value": str(value)},
                            f"{plugin} {key} of appliance {name}, from {kind['pair']}.")
            await call.call("hub", "journal.redact", {"value": str(value)},
                            f"{name}'s {key} out of the journal: the vault keeps it.")
            config[key], config[f"{key}_secret"], shown[key] = f"secret:{vault_name}", vault_name, \
                {"secret": vault_name}
        else:
            more_config, more_shown = _settings(plugin, kind["settings"], {key: value})
            config.update(more_config)
            shown.update(more_shown)
    return {k: v for k, v in answer.items() if k != "settings"} if isinstance(answer, dict) else answer
