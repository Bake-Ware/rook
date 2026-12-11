"""Notify, on the hub (cutover brief P4): 0.5's notify plugin (origin/live rook/plugins/notify,
0.5.1) ported onto core's plugin format, with its caps, arguments, settings and words. The hub's one
send service: agents, jobs and plugins reach a person through it instead of talking to a bot or a
phone themselves.

- `notify.send {text, to, title, channel}`: get the message to the person (blank: the hub's owner)
  on the first channel that reaches them, or on the one named; `channel: all` sends on every channel
  that works. Answers {sent: [{to, channel}], errors: {person: {channel: why}}}; when nothing went
  anywhere the call fails with those reasons.
- `notify.channels {to}`: the order and, per channel, whether it is installed and can reach the
  person now.

**Channels.** `phone` is `notification.post` on the worker in the person's `phone` setting. Every
other channel is a plugin that declares, in its plugin.json, `"provides": {"notify.channel.send":
<its send cap>, "notify.channel.status": <its status cap>}` (0.5's contracts, which its manifests
declared the same way), named by the plugin: `telegram`, `discord`, or any later one, with no change
here. Core has no contract registry, so notify reads that field from each loaded plugin's manifest.
The order is the person's own `reach` setting, else the hub's `channels`, else phone and then every
channel plugin in install order. Every channel call runs as the caller.

**The hub's owner.** 0.5 sent to the band's owners when `to` was blank. Core has no owner role; its
first person (the one who claimed the hub, the oldest user not revoked) is who a blank `to` reaches.

Not ported (core has none of it): 0.5's grants on the channel contracts, risk and scope marks, and
the cap's one-minute timeout (nothing of ours ends a send). An owner setting another person's
`phone` or `reach` is setting.set as that person (core's setting.set has no person argument).
"""

import json

from rook_hub.library import Error

SEND, STATUS = "notify.channel.send", "notify.channel.status"


def setup(plugin):
    plugin.setting("channels", "The channels to try, first choice first, for people who haven't set their own: "
                               "phone or a channel plugin's name (telegram, discord, ...); blank: phone, then every "
                               "installed channel.", default=[])
    plugin.setting("reach", "How you want to be reached, first choice first; blank: the hub's order.", where="person")
    plugin.setting("phone", "Your phone's worker name (or any device that takes notification.post), for the phone "
                            "channel.", where="person")
    plugin.skill("notify", "skills/notify.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


async def send(call, args):
    text, to, title, channel = args["text"], args.get("to"), args.get("title"), args.get("channel")
    people = [_person(call, to)] if to else _owners(call)
    have = _channels(call)
    sent, errors = [], {}
    for person in people:
        who = f"person:{person['name']}"
        for ch in _order(call, person, channel, have):
            try:
                await _deliver(call, have, ch, person, text, title)
            except Error as e:
                errors.setdefault(who, {})[ch] = e.message["message"]
                continue
            sent.append({"to": who, "channel": ch})
            if channel != "all":
                break
    if not sent:
        detail = "; ".join(f"{p} {ch}: {why}" for p, chs in errors.items() for ch, why in chs.items())
        names = ", ".join(p["name"] for p in people) or "anyone"
        raise Error("not_reached", f"couldn't reach {names}: {detail or 'no channel to try'}",
                    "notify.channels {to} shows each channel and whether it can reach them; set their phone "
                    "(setting.set {plugin: notify, key: phone, value: <worker>}) or have them link a bot "
                    "(telegram.link, discord.link).")
    return {"sent": sent, "errors": errors}


async def channels(call, args):
    person = _person(call, args.get("to"))
    have = _channels(call)
    out = []
    for ch in _order(call, None, None, have):
        row = {"channel": ch}
        if ch == "phone":
            phone = _mine(call, person, "phone")
            row.update(installed=True, linked=bool(phone), worker=phone)
        elif ch not in have:
            row.update(installed=False, error=f"no plugin provides the {ch} channel")
        else:
            try:
                got = await _call(call, have[ch].get(STATUS), {"to": person["name"]}, f"notify: can {ch} reach "
                                  f"{person['name']}")
                row.update(installed=True, **(got if isinstance(got, dict) else {}))
            except Error as e:
                row.update(installed=True, error=e.message["message"])
        out.append(row)
    return {"person": f"person:{person['name']}", "order": _order(call, person, None, have), "channels": out}


# -- helpers --------------------------------------------------------------------------------------

def _channels(call):
    """{channel: {contract: cap}}: phone, then every loaded plugin whose manifest provides
    notify.channel.send, first installed first."""
    hub = call._hub
    with hub._lock:
        rows = hub._db.execute("SELECT name, manifest FROM plugins ORDER BY installed_at, rowid").fetchall()
    have = {"phone": {}}
    for row in rows:
        provides = json.loads(row["manifest"]).get("provides")
        if row["name"] in hub.plugins.loaded and isinstance(provides, dict) and isinstance(provides.get(SEND), str):
            have[row["name"]] = {k: v for k, v in provides.items() if k in (SEND, STATUS) and isinstance(v, str)}
    return have


def _order(call, person, channel, have):
    if channel and channel != "all":
        return [channel]
    mine = _mine(call, person, "reach") if person else None
    return list(mine or call.settings["channels"] or have)


async def _deliver(call, have, ch, person, text, title):
    heading = {"title": title} if title else {}
    if ch == "phone":
        worker = _mine(call, person, "phone")
        if not worker:
            raise Error("no_phone", "no phone set (their notify phone setting)", "")
        await call.call(worker, "notification.post", {"text": text, **heading},
                        f"notify: a message for {person['name']}")
    elif ch not in have:
        raise Error("no_channel", f"no plugin provides the {ch} channel", "")
    else:
        await _call(call, have[ch][SEND], {"to": person["name"], "text": text, **heading},
                    f"notify: a message for {person['name']} on {ch}")


async def _call(call, cap, args, why):
    if not cap:
        raise Error("no_channel", "the channel has no notify.channel.status", "")
    return await call.call("hub", cap, args, why)


def _mine(call, person, name):
    """A where="person" setting of `person`'s own."""
    return call.as_caller(person["guid"]).settings[name]


def _person(call, name):
    """A user {guid, moniker, name}: the one named (name in any case, moniker, GUID or person:<name>,
    as 0.5's agents write `bake` for Bake), or the caller."""
    name = str(name or "").strip().removeprefix("person:")
    try:
        return call.person(name or None)
    except Error:
        same = [u for u in call._hub.auth.list_users() if u["name"].casefold() == name.casefold()]
        if len(same) != 1:
            raise
        return call.person(same[0]["guid"])


def _owners(call):
    """Who a blank `to` reaches: the hub's first person not revoked (0.5: the band's owners)."""
    hub = call._hub
    first = next((u for u in hub.auth.list_users() if not u.get("revoked_at")), None)
    return [call.person(first["guid"])] if first else []


_CHANNEL = {"type": "string", "description": "Only this channel (phone or a channel plugin's name; all: every channel "
                                             "they have); blank: the first that works."}
CAPS = {
    "notify.send": (send, "Get a message to a person (blank: the hub's owner) on the first channel that reaches them, "
                          "or the one named.", {
        "type": "object", "required": ["text"], "additionalProperties": False, "properties": {
            "text": {"type": "string", "description": "The message."},
            "to": {"type": "string", "description": "The person to reach (their name); blank: the hub's owner."},
            "title": {"type": "string", "description": "A short heading, where the channel shows one."},
            "channel": _CHANNEL}}),
    "notify.channels": (channels, "The hub's channels in order and whether each can reach a person now (linked, "
                                  "connected).", {
        "type": "object", "additionalProperties": False, "properties": {
            "to": {"type": "string", "description": "The person (their name); blank: you."}}}),
}
