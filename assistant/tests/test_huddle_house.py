"""Huddles with the house agent in a role (cutover brief P3; core's tests/test_huddle_whiteboard.py has huddles on a
hub with no agent): a post naming @house, or @all, tells the house agent through agent.chat.send as the poster;
a role no agent answers to is in not_told with why; no one is told twice. A real hub in this process."""

import asyncio

from test_huddle_whiteboard import Rig


def test_the_house_agent_is_told_and_a_role_no_agent_answers_is_not(tmp_path):
    rig = Rig(tmp_path)
    try:
        asyncio.run(huddle(rig))
    finally:
        rig.hub.close()


async def huddle(rig):
    started = await rig.call("huddle.start", {"title": "Release notes", "roles": ["house", "qa"]})
    hid = started["huddle"]
    posted = await rig.call("huddle.post", {"huddle": hid, "text": "Draft is up; @qa @house can you check? @nobody"})
    assert posted["told"] == ["house"] and list(posted["not_told"]) == ["qa"]
    assert "qa" in posted["not_told"]["qa"]
    everyone = await rig.call("huddle.post", {"huddle": hid, "text": "@all look"}, as_agent=True)
    assert everyone["told"] == ["house"] and list(everyone["not_told"]) == ["qa"]
    got = await rig.call("agent.chat.read", {"agent": "house"})                 # Alice's conversation holds them
    said = [e["data"]["text"] for e in got["events"] if e["type"] == "input"]
    assert len(said) == 2 and all(f"[huddle {hid}: Release notes]" in t for t in said), said
