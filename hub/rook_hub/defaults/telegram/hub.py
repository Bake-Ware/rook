"""The band's Telegram bot, on the hub (cutover brief P4): 0.5's telegram plugin (origin/live
rook/plugins/telegram, 0.5.1) ported onto core's plugin format, with its caps, arguments, settings
and words.

- `telegram.send {to, text, title}`: a direct message from the bot to a person who linked their
  account. It is the bot's notify channel: notify.send reaches people here (plugin.json `provides`,
  as 0.5's manifest had it).
- `telegram.post {chat, text, reply_to}`: a message to any chat or group the bot is in.
- `telegram.link`: a one-time code; the person sends `/link CODE` to the bot in a direct message and
  the hub knows which Telegram account and chat are theirs. A typed chat id is never taken.
- `telegram.unlink {to}`, `telegram.status {to}`.
- `telegram.run`: the bot's connection, held until it fails. It is the plugin's persistent job
  (plugin.json `persistent_jobs`; Bake, 10 Dec), so the hub keeps it running while it serves, starts
  it again after a failure, and the Jobs page shows it.

**The bot** is one long-poll loop (Bot API getUpdates over HTTPS, no Telegram library) inside
telegram.run. A failed poll ends the run as a failure; the job starts it again after its pause (the
worker link's, 0.5 s doubling to 30 s, in place of 0.5's own 1 s to 60 s), and the journal shows each
one. The token is in the vault: the setting `token` is its vault name (a secret in the hub's scope).
With no token set the run waits, looking again every few seconds, and telegram.status says `setting
not set: token`. The settings are read on every poll, so a new token, api or poll is used from the
next one (0.5's apply: reload). A newer telegram.run (job.run, or a person calling it) makes the
older one end, so the hub never polls one token twice: two pollers would take each other's updates.

**Inbound messages** become `telegram.message` events with 0.5's payload. A `/link CODE` message is
handled here and is no event. When the setting `chat_agent` names an agent (one a plugin answers
through agent.chat.send; blank, the default: none), a linked person's direct message also goes to it,
as that person, in their conversation with it, and its reply comes back to them from the bot: 0.5 did
this in its agents plugin (agents.inbound); on core the bot does it, one message after another per
person (Call.later). With no plugin serving agent.chat.send, the bot answers that the agent couldn't
answer, and why.

**Links** are this plugin's `telegram-link` records (0.5's `link` records): body {person (the user's
GUID), user (Telegram user id), chat, name}, owned by the person. One per person and per account.

Error messages never carry the token (it is in every URL). Nothing of ours bounds a call: no
timeout on a send, no retry count. The long poll alone gives up on a connection silent for `poll`
plus 15 seconds (0.5's figure), which ends the run. An update that cannot be handled is logged and
skipped; it does not end the connection. A message longer than Telegram's 4096 characters is cut there, as 0.5 cut it.

Not ported (core has none of it): approvals and hard stops (0.5's `effects: [sends_as]` on
telegram.post), the `taints` mark on the event, 0.5's 10-minute life of a link code (no expiry of
ours: a code lasts until it is used or the person asks for another), and the owner-only refusal on
unlinking someone else (core has no owner role).
"""

import asyncio
import json
import logging
import os
import re
import secrets

import aiohttp

from rook_hub.library import Error

log = logging.getLogger("rook_hub.plugins.telegram")

LINK_TYPE = "telegram-link"
LIMIT = 4096                   # Telegram's longest message
LINK = re.compile(r"/link(?:@\w+)?\s+([0-9a-f]{8})", re.I)
IDLE = 5.0                     # seconds between looks at the token setting while it is not set
SYSTEM = "hub-system-owner"    # the system owner's moniker on every hub (auth.SYSTEM_MONIKER): not a person
OFF = "setting not set: token"

_state = {"bot": None, "connected": False, "error": OFF}
_held = {"run": None}          # the newest telegram.run: {"ended", "gone"}, two events (one connection a token)
_codes = {}                    # code -> the person's GUID (one live code per person)


def setup(plugin):
    plugin.record_type(LINK_TYPE)
    plugin.setting("token", "The vault name of the bot token from @BotFather (a secret in the hub's scope; "
                            "the name, not secret:<name>).")
    plugin.setting("api", "The Bot API base URL.", default="https://api.telegram.org")
    plugin.setting("poll", "Seconds one getUpdates long poll waits (Telegram takes 1 to 50).", default=25)
    plugin.setting("chat_agent", "The agent that answers people's direct messages to the bot (once they linked "
                                 "their account; an agent a plugin answers through agent.chat.send); blank: none does.")
    plugin.skill("telegram", "skills/telegram.md")
    for name, (handler, description, schema) in CAPS.items():
        plugin.cap(name, description, schema)(handler)


# -- caps -----------------------------------------------------------------------------------------

async def send(call, args):
    person = _person(call, args["to"])
    link = _link(call, person["guid"])
    if not link:
        raise Error("not_linked", f"{person['name']} hasn't linked Telegram (telegram.link).",
                    f"Ask {person['name']} to call telegram.link and send the code to the bot, or reach them "
                    "another way (notify.send).")
    msg = await _api(call, "sendMessage", {"chat_id": link["body"]["chat"], "text": _text(args["text"], args.get("title")),
                                           "disable_web_page_preview": True})
    return {"to": f"person:{person['name']}", "message": str(msg.get("message_id", ""))}


async def post(call, args):
    chat, reply_to = args["chat"], args.get("reply_to")
    body = {"chat_id": chat, "text": _text(args["text"]), "disable_web_page_preview": True}
    if reply_to:
        body["reply_parameters"] = {"message_id": int(reply_to) if reply_to.isdigit() else reply_to,
                                    "allow_sending_without_reply": True}
    msg = await _api(call, "sendMessage", body)
    return {"chat": chat, "message": str(msg.get("message_id", ""))}


async def link(call, args):
    person = call.person()
    if person["moniker"] == SYSTEM:
        raise Error("not_a_person", "Link codes are for a person; the hub's system owner is not one.",
                    "Call telegram.link as the person whose account it is (their own token or session).")
    for code in [c for c, p in _codes.items() if p == person["guid"]]:
        del _codes[code]                                   # one live code per person
    code = secrets.token_hex(4)
    _codes[code] = person["guid"]
    bot = _state["bot"] or (await _api(call, "getMe")).get("username")
    return {"code": code,
            "how": f"Send /link {code} to @{bot} in a direct message." if bot else f"Send /link {code} to the bot."}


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
    """telegram.run: the long-poll loop until a poll fails (raised: the run fails) or a newer
    telegram.run starts (then it ends ok, saying so)."""
    mine = {"ended": asyncio.Event(), "gone": asyncio.Event()}
    older, _held["run"] = _held["run"], mine
    work = told = None
    try:
        if older is not None:                    # one connection per token: the older run ends first
            older["ended"].set()
            await older["gone"].wait()
        work = asyncio.ensure_future(_poll(call))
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
        return work.result()                     # a failed poll raises here
    return {"ended": "a newer telegram.run took over"}


async def _poll(call):
    """Updates in, offset kept, until a poll fails."""
    offset, using = None, None
    while True:
        try:
            token = _token(call)
        except Error as e:
            _state.update(connected=False, bot=None, error=e.message["message"])
            using = None
            await asyncio.sleep(IDLE)
            continue
        if token != using:
            _state["bot"], using = None, token
        if offset is None:                       # read once a token is set: a hub with no bot keeps no folder
            offset = _load_offset(call)
        try:
            if not _state["bot"]:
                _state["bot"] = (await _api(call, "getMe")).get("username")
            wait = int(call.settings["poll"])
            updates = await _api(call, "getUpdates", {"offset": offset, "timeout": wait,
                                                      "allowed_updates": ["message"]}, silent=wait + 15)
        except Exception as e:                   # the run fails; the job starts it again
            _state.update(connected=False, error=e.message["message"] if isinstance(e, Error) else type(e).__name__)
            raise
        _state.update(connected=True, error=None)
        for u in updates or []:
            offset = max(offset, int(u.get("update_id", 0)) + 1)
            if isinstance(u.get("message"), dict):
                try:
                    await _inbound(call, u["message"])
                except Error as e:                   # one bad update does not end the connection
                    log.warning("telegram update %s not handled: %s", u.get("update_id"), e.message["message"])
                except Exception:
                    log.exception("telegram update %s not handled", u.get("update_id"))
        if updates:
            _save_offset(call, offset)


async def _inbound(call, msg):
    frm, chat = msg.get("from") or {}, msg.get("chat") or {}
    if frm.get("is_bot"):
        return
    text = str(msg.get("text") or msg.get("caption") or "")
    private = chat.get("type") == "private"
    user, where = str(frm.get("id", "")), str(chat.get("id", ""))
    m = LINK.fullmatch(text.strip())
    if m and private:
        guid = _codes.pop(m.group(1).lower(), None)
        person = call.person(guid) if guid else None
        if person:
            _linked(call, person, user, where, _who(frm))
        reply = f"Linked: you are {person['name']} on Rook." if person else "That code is wrong or has expired."
        await _api(call, "sendMessage", {"chat_id": chat.get("id"), "text": reply})
        return
    person = _person_of(call, user)
    call.emit("telegram.message", {"text": text, "chat": where, "private": private, "from": _who(frm),
                                   "from_id": user, "message": str(msg.get("message_id", "")),
                                   **({"person": f"person:{person['name']}"} if person else {})})
    agent = str(call.settings["chat_agent"] or "").strip()
    if agent and person and private and text.strip():
        call.later(f"chat {person['guid']}", lambda: _answer(call, agent, person, text.strip()))


async def _answer(call, agent, person, text):
    """A linked person's direct message to `agent`, as them; its reply back to them by the bot
    (0.5's agents.inbound)."""
    try:
        got = await call.as_caller(person["guid"]).call(
            "hub", "agent.chat.send", {"agent": agent, "text": f"(on Telegram) {text}"},
            f"{person['name']} wrote to {agent} on Telegram")
        reply = (got.get("text") if isinstance(got, dict) else None) or f"({agent} gave no reply)"
    except Error as e:
        reply = f"{agent} couldn't answer: {e.message['message']}"
    try:
        await send(call, {"to": person["guid"], "text": reply})
    except Error as e:
        log.warning("%s's reply to %s not sent on Telegram: %s", agent, person["name"], e.message["message"])


# -- helpers --------------------------------------------------------------------------------------

def _token(call):
    """The bot token, from the vault by the name in the setting `token`."""
    name = str(call.settings["token"] or "").strip()
    name = name.removeprefix("{{").removesuffix("}}").removeprefix("secret:")
    if not name:
        raise Error("not_configured", f"Telegram is off: {OFF}.",
                    "Keep the bot token in the vault (secret.create {scope: hub, name: telegram-bot, value: ...}), "
                    "then setting.set {plugin: telegram, key: token, value: telegram-bot}.")
    try:
        return call._hub.vault.substitute(f"secret:{name}", "hub")
    except Error as e:
        raise Error(e.message["code"], f"Telegram's token: {e.message['message']}", e.message["next"]) from None


async def _api(call, method, payload=None, silent=None):
    """One Bot API call: its result, or Error. `silent`: seconds the connection may stay quiet (the
    long poll's); else nothing of ours ends it."""
    url = f"{str(call.settings['api']).rstrip('/')}/bot{_token(call)}/{method}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_read=silent)) as s:
            async with s.post(url, json=payload or {}) as r:
                status = r.status
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = None
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:     # no str(e): it may hold the URL
        raise Error("telegram_unreachable", f"telegram {method}: {type(e).__name__}",
                    "Check the hub's network and telegram's api setting; telegram.status says how the bot is.") from None
    if isinstance(data, dict) and data.get("ok"):
        return data.get("result")
    data = data if isinstance(data, dict) else {}
    why = str(data.get("description") or f"HTTP {status}")[:200]
    raise Error("telegram_failed", f"telegram {method}: {why}",
                "Check the chat id, the text and the bot's token; telegram.status says how the bot is.")


def _text(text, title=None):
    out = f"{title}\n{text}" if title else text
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
    """`person` redeemed a code from Telegram account `user`: one link per person and per account."""
    for r in _links(call):
        if r["body"].get("person") == person["guid"] or r["body"].get("user") == user:
            call.delete(r["guid"])
    call.create(LINK_TYPE, f"Telegram account of {person['name']}", body={
        "person": person["guid"], "user": user, "chat": chat, "name": name}, owner=person["guid"])


def _person_of(call, user):
    found = next((r for r in _links(call) if r["body"].get("user") == user), None)
    if found is None:
        return None
    try:
        return call.person(found["body"]["person"])
    except Error:
        return None


def _load_offset(call):
    try:
        return int(json.loads((call.data / "offset.json").read_text(encoding="utf-8"))["offset"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _save_offset(call, offset):
    path = call.data / "offset.json"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"offset": offset}), encoding="utf-8")
    os.replace(tmp, path)


def _who(frm):
    return str(frm.get("username") or frm.get("first_name") or frm.get("id", ""))


_TO = {"type": "string", "description": "The person (their name); blank: you."}
CAPS = {
    "telegram.send": (send, "A direct message from the bot to a person who linked their Telegram account.", {
        "type": "object", "required": ["to", "text"], "additionalProperties": False, "properties": {
            "to": {"type": "string", "description": "The person (their name)."},
            "text": {"type": "string"},
            "title": {"type": "string", "description": "A first line, as a heading."}}}),
    "telegram.post": (post, "Post to any Telegram chat or group the bot is in, in the band's name (to people "
                            "outside it).", {
        "type": "object", "required": ["chat", "text"], "additionalProperties": False, "properties": {
            "chat": {"type": "string", "description": "The chat id (a telegram.message event's chat)."},
            "text": {"type": "string"},
            "reply_to": {"type": "string", "description": "A message id in that chat to reply to."}}}),
    "telegram.link": (link, "A one-time code that links your Telegram account; send /link CODE to the bot in a "
                            "direct message.", {"type": "object", "additionalProperties": False, "properties": {}}),
    "telegram.unlink": (unlink, "Forget a person's linked Telegram account (yours, or anyone's named).", {
        "type": "object", "additionalProperties": False, "properties": {"to": _TO}}),
    "telegram.status": (status, "Whether the bot is connected, its name, the last error and whether a person is "
                                "linked.", {"type": "object", "additionalProperties": False, "properties": {"to": _TO}}),
    "telegram.run": (run, "Hold the bot's connection to Telegram until it fails: the plugin's persistent job runs "
                          "it. A newer call ends an older one.", {"type": "object", "additionalProperties": False,
                                                                  "properties": {}}),
}
