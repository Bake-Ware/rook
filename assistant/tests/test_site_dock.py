"""The chat dock beside every page (house agent brief HA1), in a real browser: headless Chrome
over the DevTools protocol, as /home/bake/rook/.git/core-briefs/site-render-check.py drives it,
against a real served hub signed in as a person. Skipped where Chrome is not installed.

The agents runtime (brief HA2) is not here yet, so a stand-in answers the three caps the dock
calls, with 0.5's arguments and replies as HA2 builds them: agent.site {dock, ready, look,
setup}; agent.chat.send {agent, text, wait} -> {agent, stream, seq}; agent.chat.read {agent,
after, limit, wait} -> {stream, events: [{seq, at, type, by, data}], next, closed}. It stands in
at the site's call path (Hub.call_or_follow), so its waits are real ones. Each reply it gives
is one the test set for the next message.

With ROOK_DOCK_SHOTS set to a folder, the test leaves screenshots of the dock there."""

import asyncio
import json
import time

import pytest

import chrome
from rook_hub import Hub
from test_site import browser, login

CHROME = chrome.CHROME
pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome to drive the dock with")

LOOK = {"sound": False, "rookie": "pixel", "theme": "stone", "name": "Rookie", "next": None,
        "chosen": {"sound": True, "rookie": True, "theme": True, "name": True},
        "styles": ["pixel", "none"], "themes": ["stone"]}     # 0.5's look_state, all four chosen


class StandIn:
    """The house agent's three caps, as the dock sees them, for one person's conversation."""

    def __init__(self, hub):
        self.hub, self.events, self.sent, self.calls = hub, [], [], []
        self.ready, self.setup_done, self.reply = True, True, None
        self.changed = asyncio.Event()

    def _add(self, type, by, data):
        self.events.append({"seq": len(self.events) + 1, "at": time.time(), "type": type, "by": by, "data": data})
        self.changed.set()
        self.changed = asyncio.Event()

    async def answer(self, cap, args):
        self.calls.append(cap)
        if cap == "agent.site":
            return {"dock": "house", "ready": self.ready, "look": LOOK, "setup": {"done": self.setup_done}}
        if cap == "agent.chat.send":
            assert args["agent"] == "house" and args["wait"] is False, args
            self.sent.append(args["text"])
            self._add("input", "person:alice", {"text": args["text"]})
            seq = len(self.events)
            reply, self.reply = self.reply, None
            if reply is not None:
                asyncio.get_running_loop().call_later(0.2, self._add, "turn", "agent:house", {"role": "reply", "text": reply})
            return {"agent": "house", "stream": "s_house_alice", "seq": seq}
        if cap == "agent.chat.read":
            after, wait = args.get("after", 0), args.get("wait", 0)
            if wait and len(self.events) <= after:
                changed = asyncio.ensure_future(self.changed.wait())
                try:
                    await self.hub.waiting(changed, wait)
                finally:
                    changed.cancel()
            out = self.events[after:after + args.get("limit", len(self.events))]
            return {"stream": "s_house_alice" if self.events else None, "events": out,
                    "next": out[-1]["seq"] if out else after, "closed": False}
        raise AssertionError(f"the dock called {cap}")


class Chrome(chrome.Chrome):
    """Core's headless Chrome (tests/chrome.py), and typing into the dock."""

    async def type(self, text):
        """Type into the dock and send, as a person does (Enter)."""
        await self.js(f"document.querySelector('#dock-text').value = {json.dumps(text)}; "
                      "document.querySelector('#dock-form').requestSubmit(); true")


