"""Telegram and Discord reaching the house agent (cutover brief P4; core's tests/test_bridges.py has the bots
themselves, with no agent). With `chat_agent` set to `house`, a linked person's direct message goes to the
house agent as them, marked with the bot it came on, and the reply comes back from the bot. A real served
hub with the stand-in engine (test_house_agent's Rig) and core's fakes of the two APIs."""

import asyncio

from test_bridges import FakeDiscord, FakeTelegram, discord_on, events, telegram_on, until
from test_house_agent import Rig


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


def test_a_linked_persons_telegram_message_reaches_the_house_agent(tmp_path):
    async def body(rig, tg, dc):
        await telegram_on(rig, tg)
        await rig.ok("hub", "setting.set", plugin="telegram", key="chat_agent", value="house")
        code = (await rig.ok("hub", "telegram.link"))["code"]
        tg.write(f"/link {code}")
        await until(lambda: tg.sent)
        tg.write("What is on today?")
        await until(lambda: len(tg.sent) == 2, 20)
        mine = events(rig, "telegram.message")[-1]
        assert mine["person"] == "person:Alice" and mine["text"] == "What is on today?"
        reply = tg.sent[-1]
        assert reply["chat_id"] == "42" and reply["text"]
        said = await rig.events()                   # Alice's conversation with the house agent holds it
        assert any(e["type"] == "input" and e["data"]["text"] == "(on Telegram) What is on today?" for e in said["events"])
        await rig.ok("hub", "setting.set", plugin="telegram", key="chat_agent", value="")
        tg.write("no agent now")
        await until(lambda: len(events(rig, "telegram.message")) == 2)
        await asyncio.sleep(0.3)
        assert len(tg.sent) == 2
    run(tmp_path, body)


def test_a_linked_persons_discord_dm_reaches_the_house_agent(tmp_path):
    async def body(rig, tg, dc):
        await discord_on(rig, dc)
        await rig.ok("hub", "setting.set", plugin="discord", key="chat_agent", value="house")
        code = (await rig.ok("hub", "discord.link"))["code"]
        await dc.write(f"!link {code}")
        await until(lambda: dc.sent)
        assert dc.sent[-1]["content"] == "Linked: you are Alice on Rook."
        await dc.write("Are you there?")                       # Alice, in her DM: to the house agent
        await until(lambda: len(dc.sent) == 2, 20)
        assert dc.sent[-1]["chat"] == "555" and dc.sent[-1]["content"]
        assert events(rig, "discord.message")[-1]["person"] == "person:Alice"
        said = await rig.events()
        assert any(e["type"] == "input" and e["data"]["text"] == "(on Discord) Are you there?" for e in said["events"])
    run(tmp_path, body)
