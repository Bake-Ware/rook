"""The band's Discord bot, on the hub (cutover brief P4): 0.5's discord plugin (origin/live
rook/plugins/discord, 0.5.1) ported onto core's plugin format, with its caps, arguments, settings
and words.

- `discord.send {to, text, title}`: a direct message from the bot to a person who linked their
  account (the DM channel is made on the first send). It is the bot's notify channel: notify.send
  reaches people here (plugin.json `provides`, as 0.5's manifest had it).
- `discord.post {chat, text, reply_to}`: a message to any channel the bot can write in.
- `discord.link`: a one-time code; the person sends `!link CODE` to the bot in a direct message.
- `discord.unlink {to}`, `discord.status {to}`.
- `discord.run`: one Gateway connection, held until it closes. It is the plugin's persistent job
  (plugin.json `persistent_jobs`; Bake, 10 Dec), so the hub keeps it running while it serves, starts
  it again whenever it ends, and the Jobs page shows it.

**The bot** is one Gateway connection per discord.run (REST and the Gateway websocket over aiohttp,
no discord.py): hello, identify, heartbeat on the server's interval, MESSAGE_CREATE in, a fresh
identify each time, no resume. A connection that got READY and then closed (Discord asks for a
reconnect now and then) ends the run ok, and the job connects again at its next tick; one that
failed before READY, an error, or a close saying the token or intents are wrong ends it as a
failure, and the job tries again after its pause (the worker link's, 0.5 s doubling to 30 s, in place
of 0.5's own 1 s to 300 s). The bot needs the Message Content intent to read messages in servers.
The token is in the vault: the setting `token` is its vault name (a secret in the hub's scope). With
no token set the run waits, looking again every few seconds, and discord.status says `setting not
set: token`. A changed token or api setting is seen at the next heartbeat, which closes the
connection; the next run uses it (0.5's apply: reload). A newer discord.run makes the older one end,
so the hub never holds two connections on one token.

**Inbound messages** become `discord.message` events with 0.5's payload. An `!link CODE` message is
handled here and is no event. When the setting `chat_agent` names an agent (one a plugin answers
through agent.chat.send; blank, the default: none), a linked person's direct message also goes to it,
as that person, and its reply comes back to them from the bot: 0.5 did this in its agents plugin
(agents.inbound); on core the bot does it, one message after another per person (Call.later). With no
plugin serving agent.chat.send, the bot answers that the agent couldn't answer, and why.

**Links** are this plugin's `discord-link` records (0.5's `link` records): body {person (the user's
GUID), user (Discord user id), chat (their DM channel, once made), name}, owned by the person.

Nothing of ours bounds a call: no timeout on a send, no retry count. The Gateway's hello is waited
for 30 s, as 0.5 waited, then it connects again. A message longer than Discord's 2000 characters is
cut there, as 0.5 cut it.

Not ported (core has none of it): approvals and hard stops (0.5's `effects: [sends_as]` on
discord.post), the `taints` mark on the event, 0.5's 10-minute life of a link code (no expiry of
ours), and the owner-only refusal on unlinking someone else (core has no owner role).
"""

import asyncio
import json
import logging
import re
import secrets

import aiohttp

from rook_hub.library import Error

log = logging.getLogger("rook_hub.plugins.discord")

LINK_TYPE = "discord-link"
LIMIT = 2000                   # Discord's longest message
LINK = re.compile(r"!link\s+([0-9a-f]{8})", re.I)
INTENTS = (1 << 9) | (1 << 12) | (1 << 15)      # GUILD_MESSAGES | DIRECT_MESSAGES | MESSAGE_CONTENT
FATAL = {4004, 4010, 4011, 4012, 4013, 4014}    # bad token, intents: trying again soon won't help
AGENT = "DiscordBot (https://github.com/Bake-Ware/rook, 0.5)"
IDLE = 5.0                     # seconds between looks at the token setting while it is not set
HELLO = 30                     # seconds the Gateway's hello is waited for (0.5's)
SYSTEM = "hub-system-owner"    # the system owner's moniker on every hub (auth.SYSTEM_MONIKER): not a person
OFF = "setting not set: token"

_state = {"bot": None, "bot_id": None, "connected": False, "error": OFF}
_held = {"run": None}          # the newest discord.run: {"ended", "gone"}, two events (one connection a token)
_codes = {}                    # code -> the person's GUID (one live code per person)


def setup(plugin):
    plugin.record_type(LINK_TYPE)
    plugin.setting("token", "The vault name of the bot token (Discord developer portal > your app > Bot; a "
                            "secret in the hub's scope; the name, not secret:<name>).")
    plugin.setting("api", "The REST API base URL.", default="https://discord.com/api/v10")
    plugin.setting("chat_agent", "The agent that answers people's direct messages to the bot (once they linked "
                                 "their account; an agent a plugin answers through agent.chat.send); blank: none does.")
    plugin.skill("discord", "skills/discord.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


# -- caps -----------------------------------------------------------------------------------------

async def send(call, args):
    person = _person(call, args["to"])
    link = _link(call, person["guid"])
    if not link:
        raise Error("not_linked", f"{person['name']} hasn't linked Discord (discord.link).",
                    f"Ask {person['name']} to call discord.link and send the code to the bot, or reach them "
                    "another way (notify.send).")
    chat = link["body"].get("chat")
    if not chat:
        chat = str((await _api(call, "POST", "/users/@me/channels", {"recipient_id": link["body"]["user"]}))["id"])
        call.update(link["guid"], body=dict(link["body"], chat=chat))
    msg = await _api(call, "POST", f"/channels/{chat}/messages", {"content": _text(args["text"], args.get("title"))})
    return {"to": f"person:{person['name']}", "message": str(msg.get("id", ""))}


async def post(call, args):
    chat, reply_to = args["chat"], args.get("reply_to")
    if not str(chat).isdigit():
        raise Error("bad_message", "chat is a Discord channel id (digits).",
                    "Give the channel's id, as a discord.message event's chat has it.")
    body = {"content": _text(args["text"])}
    if reply_to:
        body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
    msg = await _api(call, "POST", f"/channels/{chat}/messages", body)
    return {"chat": chat, "message": str(msg.get("id", ""))}


async def link(call, args):
    person = call.person()
    if person["moniker"] == SYSTEM:
        raise Error("not_a_person", "Link codes are for a person; the hub's system owner is not one.",
                    "Call discord.link as the person whose account it is (their own token or session).")
    for code in [c for c, p in _codes.items() if p == person["guid"]]:
        del _codes[code]                                   # one live code per person
    code = secrets.token_hex(4)
    _codes[code] = person["guid"]
    return {"code": code, "how": f"Send !link {code} to {_state['bot'] or 'the bot'} in a direct message."}


async def unlink(call, args):
    person = _person(call, args.get("to"))
    found = _link(call, person["guid"])
    if found:
        call.delete(found["guid"])
    return {"person": f"person:{person['name']}", "unlinked": found is not None}


async def status(call, args):
    out = {"connected": _state["connected"], "bot": _state["bot"], "error": _state["error"]}
    person = _person(call, args.get("to"))
    if person["moniker"] != SYSTEM:
        out["linked"] = _link(call, person["guid"]) is not None
    return out


# -- the bot --------------------------------------------------------------------------------------

async def run(call, args):
    """discord.run: one Gateway connection, until it closes, or a newer discord.run starts."""
    mine = {"ended": asyncio.Event(), "gone": asyncio.Event()}
    older, _held["run"] = _held["run"], mine
    work = told = None
    try:
        if older is not None:                    # one connection per token: the older run ends first
            older["ended"].set()
            await older["gone"].wait()
        work = asyncio.ensure_future(_connect(call))
        told = asyncio.ensure_future(mine["ended"].wait())
        await asyncio.wait({work, told}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        started = [task for task in (work, told) if task is not None]
        for task in started:
            task.cancel()
        await asyncio.gather(*started, return_exceptions=True)    # its connection is closed before the next
        if _held["run"] is mine:
            _held["run"] = None
            _state["connected"] = False
        mine["gone"].set()
    if not work.cancelled():
        return work.result()                     # a failed connection raises here
    return {"ended": "a newer discord.run took over"}


async def _connect(call):
    """Wait for a token, then hold one connection: ok if it got READY, else raise."""
    while True:
        try:
            _token(call)
            break
        except Error as e:
            _state.update(connected=False, bot=None, bot_id=None, error=e.message["message"])
            await asyncio.sleep(IDLE)
    ready = {"ready": False}
    try:
        code = await _gateway(call, ready)
    except Exception as e:
        _state.update(connected=False, error=e.message["message"] if isinstance(e, Error) else type(e).__name__)
        raise
    _state["connected"] = False
    if code in FATAL:
        _state["error"] = f"gateway closed {code} (bad token or intents not allowed)"
        raise Error("discord_refused", f"Discord {_state['error']}.",
                    "Check the bot token in the vault and the Message Content intent in Discord's developer portal.")
    if not ready["ready"]:
        _state["error"] = f"gateway closed {code} before READY"
        raise Error("discord_closed", f"Discord's {_state['error']}.", "The job connects again after its pause.")
    return {"closed": code}


async def _gateway(call, ready):
    """One Gateway connection, until it closes; returns the close code. Sets ready["ready"] at READY."""
    used = (_token(call), call.settings["api"])
    url = (await _api(call, "GET", "/gateway/bot"))["url"]
    seq = {"s": None}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None)) as s, \
            s.ws_connect(f"{url}/?v=10&encoding=json", max_msg_size=0) as ws:
        hello = await ws.receive_json(timeout=HELLO)
        interval = float(hello["d"]["heartbeat_interval"]) / 1000
        await ws.send_json({"op": 2, "d": {"token": used[0], "intents": INTENTS,
                                           "properties": {"os": "linux", "browser": "rook", "device": "rook"}}})
        beat = asyncio.get_running_loop().create_task(_heartbeat(call, ws, interval, seq, used))
        try:
            async for m in ws:
                if m.type != aiohttp.WSMsgType.TEXT:
                    break
                ev = json.loads(m.data)
                if ev.get("s") is not None:
                    seq["s"] = ev["s"]
                op = ev.get("op")
                if op == 0 and ev.get("t") == "READY":
                    me = ev["d"].get("user") or {}
                    _state.update(connected=True, error=None, bot=me.get("username"), bot_id=str(me.get("id")))
                    ready["ready"] = True
                elif op == 0 and ev.get("t") == "MESSAGE_CREATE":
                    try:
                        await _inbound(call, ev.get("d") or {})
                    except Error as e:          # one bad message does not end the connection
                        log.warning("discord message not handled: %s", e.message["message"])
                    except Exception:
                        log.exception("discord message not handled")
                elif op == 1:
                    await ws.send_json({"op": 1, "d": seq["s"]})
                elif op in (7, 9):          # reconnect / invalid session: start over
                    break
        finally:
            beat.cancel()
        return ws.close_code


async def _heartbeat(call, ws, interval, seq, used):
    while True:
        await asyncio.sleep(interval)
        try:
            now = (_token(call), call.settings["api"])
        except Error:
            now = None
        if now != used:                 # the token or api setting changed: connect again with it
            await ws.close()
            return
        await ws.send_json({"op": 1, "d": seq["s"]})


async def _inbound(call, d):
    author = d.get("author") or {}
    if author.get("bot") or str(author.get("id")) == _state["bot_id"]:
        return
    text = str(d.get("content") or "")
    private = not d.get("guild_id")
    user, chat = str(author.get("id", "")), str(d.get("channel_id", ""))
    m = LINK.fullmatch(text.strip())
    if m and private:
        guid = _codes.pop(m.group(1).lower(), None)
        person = call.person(guid) if guid else None
        if person:
            _linked(call, person, user, chat, str(author.get("username") or user))
        reply = f"Linked: you are {person['name']} on Rook." if person else "That code is wrong or has expired."
        await _api(call, "POST", f"/channels/{chat}/messages", {"content": reply})
        return
    person = _person_of(call, user)
    call.emit("discord.message", {"text": text, "chat": chat, "private": private,
                                  "from": str(author.get("username") or user), "from_id": user,
                                  "message": str(d.get("id", "")),
                                  **({"guild": str(d["guild_id"])} if d.get("guild_id") else {}),
                                  **({"person": f"person:{person['name']}"} if person else {})})
    agent = str(call.settings["chat_agent"] or "").strip()
    if agent and person and private and text.strip():
        call.later(f"chat {person['guid']}", lambda: _answer(call, agent, person, text.strip()))


async def _answer(call, agent, person, text):
    """A linked person's direct message to `agent`, as them; its reply back to them by the bot
    (0.5's agents.inbound)."""
    try:
        got = await call.as_caller(person["guid"]).call(
            "hub", "agent.chat.send", {"agent": agent, "text": f"(on Discord) {text}"},
            f"{person['name']} wrote to {agent} on Discord")
        reply = (got.get("text") if isinstance(got, dict) else None) or f"({agent} gave no reply)"
    except Error as e:
        reply = f"{agent} couldn't answer: {e.message['message']}"
    try:
        await send(call, {"to": person["guid"], "text": reply})
    except Error as e:
        log.warning("%s's reply to %s not sent on Discord: %s", agent, person["name"], e.message["message"])


# -- helpers --------------------------------------------------------------------------------------

def _token(call):
    """The bot token, from the vault by the name in the setting `token`."""
    name = str(call.settings["token"] or "").strip()
    name = name.removeprefix("{{").removesuffix("}}").removeprefix("secret:")
    if not name:
        raise Error("not_configured", f"Discord is off: {OFF}.",
                    "Keep the bot token in the vault (secret.create {scope: hub, name: discord-bot, value: ...}), "
                    "then setting.set {plugin: discord, key: token, value: discord-bot}.")
    try:
        return call._hub.vault.substitute(f"secret:{name}", "hub")
    except Error as e:
        raise Error(e.message["code"], f"Discord's token: {e.message['message']}", e.message["next"]) from None


async def _api(call, method, path, body=None):
    """One REST call: its JSON object, or Error. Nothing of ours ends it."""
    url = str(call.settings["api"]).rstrip("/") + path
    headers = {"Authorization": f"Bot {_token(call)}", "User-Agent": AGENT}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None)) as s:
            async with s.request(method, url, json=body, headers=headers) as r:
                status = r.status
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = None
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise Error("discord_unreachable", f"discord {method} {path}: {type(e).__name__}",
                    "Check the hub's network and discord's api setting; discord.status says how the bot is.") from None
    if 200 <= status < 300 and isinstance(data, dict):
        return data
    why = (str(data.get("message") or "") if isinstance(data, dict) else "")[:200] or f"HTTP {status}"
    raise Error("discord_failed", f"discord {method} {path}: {why}",
                "Check the channel id, the text and the bot's token; discord.status says how the bot is.")


def _text(text, title=None):
    out = f"**{title}**\n{text}" if title else text
    return out if len(out) <= LIMIT else out[:LIMIT - 1] + "…"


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


def _links(call):
    return call.search(LINK_TYPE, limit=-1)


def _link(call, guid):
    return next((r for r in _links(call) if r["body"].get("person") == guid), None)


def _linked(call, person, user, chat, name):
    """`person` redeemed a code from Discord account `user`: one link per person and per account."""
    for r in _links(call):
        if r["body"].get("person") == person["guid"] or r["body"].get("user") == user:
            call.delete(r["guid"])
    call.create(LINK_TYPE, f"Discord account of {person['name']}", body={
        "person": person["guid"], "user": user, "chat": chat, "name": name}, owner=person["guid"])


def _person_of(call, user):
    found = next((r for r in _links(call) if r["body"].get("user") == user), None)
    if found is None:
        return None
    try:
        return call.person(found["body"]["person"])
    except Error:
        return None


_TO = {"type": "string", "description": "The person (their name); blank: you."}
CAPS = {
    "discord.send": (send, "A direct message from the bot to a person who linked their Discord account.", {
        "type": "object", "required": ["to", "text"], "additionalProperties": False, "properties": {
            "to": {"type": "string", "description": "The person (their name)."},
            "text": {"type": "string"},
            "title": {"type": "string", "description": "A first line, as a heading."}}}),
    "discord.post": (post, "Post to any Discord channel the bot can write in, in the band's name (to people "
                           "outside it).", {
        "type": "object", "required": ["chat", "text"], "additionalProperties": False, "properties": {
            "chat": {"type": "string", "description": "The channel id (a discord.message event's chat)."},
            "text": {"type": "string"},
            "reply_to": {"type": "string", "description": "A message id in that chat to reply to."}}}),
    "discord.link": (link, "A one-time code that links your Discord account; send !link CODE to the bot in a "
                           "direct message.", {"type": "object", "additionalProperties": False, "properties": {}}),
    "discord.unlink": (unlink, "Forget a person's linked Discord account (yours, or anyone's named).", {
        "type": "object", "additionalProperties": False, "properties": {"to": _TO}}),
    "discord.status": (status, "Whether the bot is connected, its name, the last error and whether a person is "
                               "linked.", {"type": "object", "additionalProperties": False, "properties": {"to": _TO}}),
    "discord.run": (run, "Hold one Gateway connection to Discord until it closes: the plugin's persistent job runs "
                         "it. A newer call ends an older one.", {"type": "object", "additionalProperties": False,
                                                                 "properties": {}}),
}
