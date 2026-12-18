"""Notify, Telegram and Discord on the hub (cutover brief P4): 0.5's plugins ported, with their caps,
arguments, settings and behaviour. A real served hub, through the MCP door with an agent token, and
fakes of the two APIs: the Telegram Bot API (getMe, a long-polled getUpdates, sendMessage) and
Discord's REST API and Gateway websocket (hello, identify, READY, heartbeats, MESSAGE_CREATE). No
real chat is messaged and no real bot token is used. Each bot's connection is its plugin's persistent
job (telegram.run, discord.run; brief J1): listed, paused and resumed like any job, ended when the
plugin is installed again, and never two at once on one token."""

import asyncio
import inspect
import json
import sqlite3

import aiohttp
import pytest
from aiohttp import web

from rook_hub import Hub, records
from door_rig import WHY, Rig

TOKEN = "123456:made-up-telegram-token"
DTOKEN = "made.up.discord-token"
NOTICE = __import__("pathlib").Path(__file__).parent / "plugins" / "notice"


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while True:
            value = await check() if inspect.iscoroutinefunction(check) else check()
            if value:
                return value
            await asyncio.sleep(0.02)


class FakeTelegram:
    """The Bot API's three methods the bot uses, for one token. Updates are queued with `write`; a
    getUpdates waits for one up to its timeout, as the real one does. Two getUpdates at once on one
    token get 409, as Telegram answers."""

    def __init__(self, token=TOKEN):
        self.token, self.updates, self.sent, self.polling, self.most, self.polls = token, [], [], 0, 0, 0
        self._new, self._next = asyncio.Event(), 1

    async def start(self):
        app = web.Application()
        app.router.add_post("/bot{token}/{method}", self.method)
        self.runner = web.AppRunner(app, handler_cancellation=True)     # a poll whose client went ends, as at Telegram
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        return self

    async def stop(self):
        await self.runner.cleanup()

    def write(self, text, user=42, chat=None, kind="private", name="alice_tg"):
        self.updates.append({"update_id": self._next, "message": {
            "message_id": 500 + self._next, "text": text, "from": {"id": user, "is_bot": False, "username": name},
            "chat": {"id": chat or user, "type": kind}}})
        self._next += 1
        self._new.set()

    async def method(self, request):
        if request.match_info["token"] != self.token:
            return web.json_response({"ok": False, "error_code": 401, "description": "Unauthorized"}, status=401)
        body = await request.json()
        name = request.match_info["method"]
        if name == "getMe":
            return web.json_response({"ok": True, "result": {"id": 9, "is_bot": True, "username": "rook_test_bot"}})
        if name == "sendMessage":
            self.sent.append(body)
            return web.json_response({"ok": True, "result": {"message_id": 900 + len(self.sent)}})
        if name == "getUpdates":
            if self.polling:
                return web.json_response({"ok": False, "error_code": 409, "description": "Conflict: terminated by "
                                          "other getUpdates request"}, status=409)
            self.polling += 1
            self.polls += 1
            self.most = max(self.most, self.polling)
            try:
                waited = asyncio.get_running_loop().time() + float(body.get("timeout", 0))
                while True:
                    ready = [u for u in self.updates if u["update_id"] >= body.get("offset", 0)]
                    left = waited - asyncio.get_running_loop().time()
                    if ready or left <= 0:
                        return web.json_response({"ok": True, "result": ready})
                    self._new.clear()
                    try:
                        await asyncio.wait_for(self._new.wait(), left)
                    except TimeoutError:
                        pass
            finally:
                self.polling -= 1
        return web.json_response({"ok": False, "error_code": 404, "description": "Not Found"}, status=404)


class FakeDiscord:
    """Discord's REST (gateway/bot, DM channels, messages) and its Gateway websocket, for one token."""

    def __init__(self, token=DTOKEN):
        self.token, self.sent, self.identified, self.beats, self.sockets = token, [], [], 0, []

    async def start(self):
        app = web.Application()
        app.router.add_get("/api/v10/gateway/bot", self.gateway_bot)
        app.router.add_post("/api/v10/users/@me/channels", self.dm)
        app.router.add_post("/api/v10/channels/{chat}/messages", self.message)
        app.router.add_get("/gw/", self.gateway)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.url = self.base + "/api/v10"
        return self

    async def stop(self):
        for ws in list(self.sockets):
            await ws.close()
        await self.runner.cleanup()

    def _authorized(self, request):
        return request.headers.get("Authorization") == f"Bot {self.token}"

    async def gateway_bot(self, request):
        if not self._authorized(request):
            return web.json_response({"message": "401: Unauthorized"}, status=401)
        return web.json_response({"url": self.base.replace("http", "ws") + "/gw"})

    async def dm(self, request):
        if not self._authorized(request):
            return web.json_response({"message": "401: Unauthorized"}, status=401)
        body = await request.json()
        return web.json_response({"id": f"7{body['recipient_id']}"})

    async def message(self, request):
        if not self._authorized(request):
            return web.json_response({"message": "401: Unauthorized"}, status=401)
        self.sent.append({"chat": request.match_info["chat"], **(await request.json())})
        return web.json_response({"id": str(800 + len(self.sent))})

    async def gateway(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        try:
            await ws.send_json({"op": 10, "d": {"heartbeat_interval": 100}})
            async for m in ws:
                ev = json.loads(m.data)
                if ev["op"] == 2:
                    if ev["d"]["token"] != self.token:
                        await ws.close(code=4004)
                        break
                    self.identified.append(ev["d"])
                    await ws.send_json({"op": 0, "s": 1, "t": "READY",
                                        "d": {"user": {"id": "99", "username": "rook-test-bot"}}})
                elif ev["op"] == 1:
                    self.beats += 1
        finally:
            self.sockets.remove(ws)
        return ws

    async def write(self, text, user="42", chat="555", guild=None, name="alice_dc"):
        d = {"id": str(len(self.sent) + 1000), "content": text, "channel_id": chat,
             "author": {"id": user, "username": name}}
        if guild:
            d["guild_id"] = guild
        for ws in self.sockets:
            await ws.send_json({"op": 0, "s": 2, "t": "MESSAGE_CREATE", "d": d})


def run(tmp_path, body):
    async def main():
        tg, dc = await FakeTelegram().start(), await FakeDiscord().start()
        try:
            async with Rig(tmp_path) as rig:
                await body(rig, tg, dc)
        finally:
            await tg.stop()
            await dc.stop()
    asyncio.run(main())


async def refused(rig, cap, **args):
    failed, reply = await rig.tool("call", worker="hub", cap=cap, args=args, why=WHY)
    assert failed, reply
    return reply


def events(rig, name):
    rows = rig.hub._db.execute("SELECT result FROM journal WHERE kind = 'event'").fetchall()
    return [r["payload"] for r in (json.loads(row["result"]) for row in rows) if r["event"] == name]


async def telegram_on(rig, tg):
    await rig.ok("hub", "secret.create", scope="hub", name="telegram-bot", value=TOKEN)
    await rig.ok("hub", "setting.set", plugin="telegram", key="api", value=tg.url)
    await rig.ok("hub", "setting.set", plugin="telegram", key="poll", value=1)
    await rig.ok("hub", "setting.set", plugin="telegram", key="token", value="telegram-bot")
    async def connected():
        return (await rig.ok("hub", "telegram.status"))["connected"]
    await until(connected)


async def discord_on(rig, dc):
    await rig.ok("hub", "secret.create", scope="hub", name="discord-bot", value=DTOKEN)
    await rig.ok("hub", "setting.set", plugin="discord", key="api", value=dc.url)
    await rig.ok("hub", "setting.set", plugin="discord", key="token", value="discord-bot")
    async def connected():
        return (await rig.ok("hub", "discord.status"))["connected"]
    await until(connected)


# ------------------------------------------------------------------ telegram

def test_telegram_is_off_until_its_token_names_a_vault_secret_then_polls(tmp_path):
    async def body(rig, tg, dc):
        status = await rig.ok("hub", "telegram.status")
        assert status == {"connected": False, "bot": None, "error": "Telegram is off: setting not set: token.",
                          "linked": False}
        assert "not_configured" in await refused(rig, "telegram.post", chat="1", text="hi")
        await rig.ok("hub", "setting.set", plugin="telegram", key="token", value="no-such-secret")
        async def says_missing():
            return "no-such-secret" in ((await rig.ok("hub", "telegram.status"))["error"] or "")
        await until(says_missing)
        await telegram_on(rig, tg)
        assert (await rig.ok("hub", "telegram.status"))["bot"] == "rook_test_bot"
        await until(lambda: tg.polls >= 2)          # the long poll goes round
        assert tg.most == 1                         # one poller on the token, never two
        listed = await rig.ok("hub", "setting.list", plugin="telegram")
        assert TOKEN not in json.dumps(listed)
        # A wrong api: the error says which method and why, never the URL (the token is in it).
        await rig.ok("hub", "setting.set", plugin="telegram", key="api", value="http://127.0.0.1:9")
        reply = await refused(rig, "telegram.post", chat="1", text="x")
        assert "telegram sendMessage: ClientConnectorError" in reply and TOKEN not in reply
    run(tmp_path, body)


def test_telegram_links_an_account_by_code_and_sends_to_the_person(tmp_path):
    async def body(rig, tg, dc):
        await telegram_on(rig, tg)
        assert "hasn't linked Telegram" in await refused(rig, "telegram.send", to="Alice", text="hi")
        code = await rig.ok("hub", "telegram.link")
        assert code["how"] == f"Send /link {code['code']} to @rook_test_bot in a direct message."
        tg.write("/link deadbeef")                                      # a wrong code
        await until(lambda: tg.sent)
        assert tg.sent[-1] == {"chat_id": 42, "text": "That code is wrong or has expired."}
        tg.write(f"/link {code['code']}", chat=None, kind="group", user=43)   # not in a direct message: an event
        tg.write(f"/link {code['code']}")
        await until(lambda: len(tg.sent) == 2)
        assert tg.sent[-1] == {"chat_id": 42, "text": "Linked: you are Alice on Rook."}
        assert (await rig.ok("hub", "telegram.status"))["linked"] is True
        sent = await rig.ok("hub", "telegram.send", to="alice", text="The backup finished.", title="Backup")
        assert sent["to"] == "person:Alice" and sent["message"] == "903"
        assert tg.sent[-1] == {"chat_id": "42", "text": "Backup\nThe backup finished.", "disable_web_page_preview": True}
        await rig.ok("hub", "telegram.send", to="person:Alice", text="x" * 5000)
        assert len(tg.sent[-1]["text"]) == 4096 and tg.sent[-1]["text"].endswith("…")   # Telegram's longest
        posted = await rig.ok("hub", "telegram.post", chat="-100", text="Hello group", reply_to="7")
        assert posted == {"chat": "-100", "message": "905"}
        assert tg.sent[-1]["reply_parameters"] == {"message_id": 7, "allow_sending_without_reply": True}
        # The code was used: it links nobody again.
        tg.write(f"/link {code['code']}", user=44)
        await until(lambda: len(tg.sent) == 6)
        assert tg.sent[-1]["text"] == "That code is wrong or has expired."
        assert (await rig.ok("hub", "telegram.unlink")) == {"person": "person:Alice", "unlinked": True}
        assert (await rig.ok("hub", "telegram.status"))["linked"] is False
        group = events(rig, "telegram.message")
        assert group and group[0]["private"] is False and "person" not in group[0]
    run(tmp_path, body)


def test_telegram_messages_are_events_and_reach_an_agent_only_when_one_is_set(tmp_path):
    """chat_agent is blank by default: a linked person's message is an event and nothing answers it. Set to an
    agent with no plugin serving agent.chat.send (core has none), the bot says it couldn't answer, and why.
    The house agent answering it: the Rookie repo's tests/test_bridges_house.py."""
    async def body(rig, tg, dc):
        await telegram_on(rig, tg)
        tg.write("hello from a stranger", user=77, name="stranger")
        await until(lambda: events(rig, "telegram.message"))
        stranger = events(rig, "telegram.message")[0]
        assert stranger == {"text": "hello from a stranger", "chat": "77", "private": True, "from": "stranger",
                            "from_id": "77", "message": "501"}
        await asyncio.sleep(0.3)
        assert tg.sent == []                        # not linked: an event for jobs, no answer
        code = (await rig.ok("hub", "telegram.link"))["code"]
        tg.write(f"/link {code}")
        await until(lambda: tg.sent)
        tg.write("What is on today?")
        await until(lambda: len(events(rig, "telegram.message")) == 2)
        mine = events(rig, "telegram.message")[-1]
        assert mine["person"] == "person:Alice" and mine["text"] == "What is on today?"
        await asyncio.sleep(0.3)
        assert len(tg.sent) == 1                    # chat_agent blank (the default): no answer
        await rig.ok("hub", "setting.set", plugin="telegram", key="chat_agent", value="house")
        tg.write("anyone there?")
        await until(lambda: len(tg.sent) == 2, 20)
        assert tg.sent[-1]["chat_id"] == "42"
        assert tg.sent[-1]["text"] == "house couldn't answer: The hub does not serve agent.chat.send."
    run(tmp_path, body)


# ------------------------------------------------------------------ discord

def test_discord_gateway_links_sends_posts_and_answers(tmp_path):
    async def body(rig, tg, dc):
        assert (await rig.ok("hub", "discord.status"))["error"] == "Discord is off: setting not set: token."
        await discord_on(rig, dc)
        assert (await rig.ok("hub", "discord.status"))["bot"] == "rook-test-bot"
        assert dc.identified[-1]["intents"] == (1 << 9) | (1 << 12) | (1 << 15)
        await until(lambda: dc.beats >= 2)          # heartbeats on the server's interval
        code = (await rig.ok("hub", "discord.link"))["code"]
        await dc.write("!link 00000000")
        await until(lambda: dc.sent)
        assert dc.sent[-1] == {"chat": "555", "content": "That code is wrong or has expired."}
        await dc.write(f"!link {code}")
        await until(lambda: len(dc.sent) == 2)
        assert dc.sent[-1]["content"] == "Linked: you are Alice on Rook."
        sent = await rig.ok("hub", "discord.send", to="Alice", text="Dinner", title="Home")
        assert sent["to"] == "person:Alice" and dc.sent[-1] == {"chat": "555", "content": "**Home**\nDinner"}
        assert "digits" in await refused(rig, "discord.post", chat="general", text="x")
        await rig.ok("hub", "discord.post", chat="321", text="Hi all", reply_to="12")
        assert dc.sent[-1] == {"chat": "321", "content": "Hi all",
                               "message_reference": {"message_id": "12", "fail_if_not_exists": False}}
        await dc.write("in a server", user="43", chat="321", guild="1")
        await until(lambda: events(rig, "discord.message"))
        assert events(rig, "discord.message")[0] == {"text": "in a server", "chat": "321", "private": False,
                                                     "from": "alice_dc", "from_id": "43", "message": "1004",
                                                     "guild": "1"}
        await dc.write("Are you there?")                       # Alice, in her DM: chat_agent blank, so no answer
        await until(lambda: len(events(rig, "discord.message")) == 2)
        assert events(rig, "discord.message")[-1]["person"] == "person:Alice"
        await asyncio.sleep(0.3)
        assert len(dc.sent) == 4
    run(tmp_path, body)


def test_discord_sends_make_the_dm_channel_and_a_new_token_reconnects(tmp_path):
    async def body(rig, tg, dc):
        await discord_on(rig, dc)
        code = (await rig.ok("hub", "discord.link"))["code"]
        await dc.write(f"!link {code}")
        await until(lambda: dc.sent)
        found = records.search(rig.hub, type="discord-link")[0]
        records.update(rig.hub, found["guid"], body=dict(found["body"], chat=""))
        await rig.ok("hub", "discord.send", to="Alice", text="one")     # no DM channel yet (an imported link, say): made now
        assert records.search(rig.hub, type="discord-link")[0]["body"]["chat"] == "742"
        assert dc.sent[-1] == {"chat": "742", "content": "one"}
        before = len(dc.identified)
        dc.token = "another.made-up-token"
        await rig.ok("hub", "secret.set", scope="hub", name="discord-bot", value=dc.token)
        await until(lambda: len(dc.identified) > before)        # seen at a heartbeat: connected again with it
        assert dc.identified[-1]["token"] == dc.token
    run(tmp_path, body)


# ------------------------------------------------------------------ notify

def test_notify_reaches_a_person_in_their_order_and_says_why_not(tmp_path):
    async def body(rig, tg, dc):
        await rig.ok("hub", "plugin.install", path=str(NOTICE))
        shown = await rig.ok("hub", "notify.channels")
        assert shown["order"] == ["phone", "discord", "telegram"]     # phone, then channel plugins as installed
        assert [c["channel"] for c in shown["channels"]] == ["phone", "discord", "telegram"]
        assert shown["channels"][0] == {"channel": "phone", "installed": True, "linked": False, "worker": None}
        assert shown["channels"][2]["connected"] is False
        reply = await refused(rig, "notify.send", text="hi")
        assert "couldn't reach Alice: person:Alice phone: no phone set" in reply and "telegram" in reply

        await rig.ok("hub", "setting.set", plugin="notify", key="phone", value=rig.moniker)
        async def announced():
            return "notification.post" in {c["name"] for c in rig.hub.get_worker(rig.moniker)["caps"] or []}
        await until(announced)
        sent = await rig.ok("hub", "notify.send", text="The backup finished.", title="Backup")
        assert sent == {"sent": [{"to": "person:Alice", "channel": "phone"}], "errors": {}}
        posted = json.loads((tmp_path / "box" / "plugins" / "notice" / "posted.json").read_text())
        assert posted == [{"text": "The backup finished.", "title": "Backup"}]

        await telegram_on(rig, tg)
        code = (await rig.ok("hub", "telegram.link"))["code"]
        tg.write(f"/link {code}")
        await until(lambda: tg.sent)
        await rig.ok("hub", "setting.set", plugin="notify", key="reach", value=["discord", "telegram", "phone"])
        sent = await rig.ok("hub", "notify.send", text="Deploy is waiting", to="Alice")
        assert sent["sent"] == [{"to": "person:Alice", "channel": "telegram"}]
        assert "hasn't linked Discord" in sent["errors"]["person:Alice"]["discord"]
        assert tg.sent[-1]["text"] == "Deploy is waiting"
        every = await rig.ok("hub", "notify.send", text="All of them", channel="all")
        assert [s["channel"] for s in every["sent"]] == ["telegram", "phone"]
        only = await rig.ok("hub", "notify.send", text="Phone only", channel="phone")
        assert only["sent"] == [{"to": "person:Alice", "channel": "phone"}]
        assert "no plugin provides the sms channel" in await refused(rig, "notify.send", text="x", channel="sms")
        shown = await rig.ok("hub", "notify.channels", to="Alice")
        assert shown["order"] == ["discord", "telegram", "phone"]
        assert next(c for c in shown["channels"] if c["channel"] == "telegram")["linked"] is True
        await rig.ok("hub", "setting.set", plugin="notify", key="reach", value=None)
        await rig.ok("hub", "setting.set", plugin="notify", key="channels", value=["telegram"])
        sent = await rig.ok("hub", "notify.send", text="Hub order", to="Alice")
        assert sent["sent"] == [{"to": "person:Alice", "channel": "telegram"}]
    run(tmp_path, body)


# ------------------------------------------------------------------ the bots as persistent jobs (J1)

async def bot_job(rig, cap):
    [job] = [j for j in (await rig.ok("hub", "job.list"))["jobs"] if j["call"]["cap"] == cap]
    return job


def test_each_bot_is_its_plugins_persistent_job_paused_resumed_and_replaced(tmp_path):
    async def body(rig, tg, dc):
        job = await bot_job(rig, "telegram.run")
        assert (job["title"], job["plugin"], job["match"]["event"], job["paused"]) == (
            "Telegram bot", "telegram", "persistent", False)
        assert job["running"]["since"]                  # waiting for a token, held all the same
        assert (await bot_job(rig, "discord.run"))["plugin"] == "discord"
        await telegram_on(rig, tg)

        # Paused: the connection ends and stays ended. Resumed: it polls again.
        await rig.ok("hub", "job.pause", job=job["moniker"])
        await until(lambda: tg.polling == 0)
        assert (await rig.ok("hub", "telegram.status"))["connected"] is False
        polls = tg.polls
        await asyncio.sleep(2.5)
        assert tg.polls == polls and (await bot_job(rig, "telegram.run"))["running"] is None
        await rig.ok("hub", "job.unpause", job=job["moniker"])
        await until(lambda: tg.polls > polls)

        # Installed again: the old code's connection ends before the new one polls.
        folder = __import__("rook_hub").plugins.DEFAULTS / "telegram"
        before = (await bot_job(rig, "telegram.run"))["running"]["run"]
        await rig.ok("hub", "plugin.install", path=str(folder))
        async def replaced():
            running = (await bot_job(rig, "telegram.run"))["running"]
            return running and running["run"] != before and tg.polling == 1
        await until(replaced)
        assert len([j for j in (await rig.ok("hub", "job.list"))["jobs"] if j["call"]["cap"] == "telegram.run"]) == 1

        # A second telegram.run (a person calling it) makes the older one end: one poller, never two.
        polls = tg.polls
        extra = asyncio.ensure_future(rig.hub.call("hub", "telegram.run", {}, WHY, user=rig.user["guid"]))
        reply = await asyncio.wait_for(extra, 10)       # the job's run starts again and takes over
        assert reply.get("result") == {"ended": "a newer telegram.run took over"}, reply
        await until(lambda: tg.polls > polls + 1)
        assert tg.most == 1 and tg.polling == 1
    run(tmp_path, body)


def test_a_discord_close_after_ready_reconnects_and_a_bad_token_fails_the_run(tmp_path):
    async def body(rig, tg, dc):
        await discord_on(rig, dc)
        job = await bot_job(rig, "discord.run")
        first = job["running"]["run"]
        await dc.sockets[0].close(code=1001)            # Discord asks the bot to connect again
        async def again():
            running = (await bot_job(rig, "discord.run"))["running"]
            return running and running["run"] != first and dc.sockets and \
                (await rig.ok("hub", "discord.status"))["connected"]
        await until(again)
        rows = rig.hub._db.execute("SELECT result FROM journal WHERE kind = 'job' AND run = ?", (first,)).fetchall()
        assert json.loads(rows[0]["result"])["result"] == {"closed": 1001}

        dc.token = "not.the.bots.token"                 # the vault's token is now wrong: Discord says 401
        await dc.sockets[0].close(code=1001)
        def failed_runs():
            rows = rig.hub._db.execute("SELECT result FROM journal WHERE kind = 'job' AND job = ?",
                                       (job["guid"],)).fetchall()
            return [r for r in (json.loads(row["result"]) for row in rows) if r.get("type") == "error"]
        await until(lambda: len(failed_runs()) >= 2)    # each try fails, and is tried again after the pause
        assert all("401" in r["message"] for r in failed_runs())
        assert "401" in (await rig.ok("hub", "discord.status"))["error"]
    run(tmp_path, body)


# ------------------------------------------------------------------ the cutover import of links (with I1)

def _live(folder, plugin, rows):
    """A made-up copy of a live hub's records: 0.5's kit table r:<plugin>.link."""
    (folder / "data").mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "data" / "records.db")
    db.execute(f'CREATE TABLE "r:{plugin}.link" (id TEXT PRIMARY KEY, band TEXT NOT NULL, revision INTEGER NOT NULL, '
               'created REAL NOT NULL, updated REAL NOT NULL, archived REAL, creator TEXT, person TEXT, '
               'user TEXT, chat TEXT, name TEXT)')
    for i, (person, user, archived) in enumerate(rows):
        db.execute(f'INSERT INTO "r:{plugin}.link" VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (f"rec{i}", "b1", i, i, archived, person, person, user, f"c{user}", f"handle{i}"))
    db.commit()
    db.close()


@pytest.mark.parametrize("plugin", ["telegram", "discord"])
def test_the_cutover_import_carries_links_once(tmp_path, plugin):
    import importlib.util
    from rook_hub.library import Call
    live = tmp_path / "live"
    _live(live, plugin, [("person:bake", "111", None), ("person:nobody", "222", None),
                         ("person:Autumn", "333", 5.0), ("person:kid", "444", None)])
    hub = Hub(tmp_path / "hub")
    bake = hub.auth.create_user("Bake", "a password")["guid"]
    kid = hub.auth.create_user("Kid", "a password")["guid"]
    folder = hub.plugins.declared[plugin].folder
    spec = importlib.util.spec_from_file_location(f"imp_{plugin}", folder / "import05.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    call = Call(hub, plugin, {"user": hub.auth.system, "token": None}, hub.auth.system, None)
    kind = f"{plugin}-link"
    dry = module.run(call, live, True, {"person:bake": bake})
    assert dry[kind] == {"live": 3, "new": 2, "skipped": 1} and records.search(hub, type=kind) == []
    assert dry["notes"] == [f"nobody: no such person here; they link again ({plugin}.link)"]
    done = module.run(call, live, False, {"person:bake": bake})       # kid found by name, any case
    assert done[kind] == {"live": 3, "new": 2, "skipped": 1}
    made = {r["body"]["person"]: r for r in records.search(hub, type=kind)}
    assert set(made) == {bake, kid} and made[bake]["owner"] == bake
    assert {k: made[bake]["body"][k] for k in ("user", "chat", "from05")} == {"user": "111", "chat": "c111", "from05": "rec0"}
    again = module.run(call, live, False, {"person:bake": bake})
    assert again[kind] == {"live": 3, "new": 0, "skipped": 3} and len(records.search(hub, type=kind)) == 2
    hub.close()
