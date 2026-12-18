"""A served hub, a person (Alice) with an agent token, one real worker approved over the real carrier,
and calls through the MCP door (POST /mcp) as an agent with her token. It came out of the house agent's
test (now the Rookie repo's tests/test_house_agent.py, whose Rig adds the house agent to this one) when the house
agent left core."""

import asyncio
import json

import aiohttp

from rook_hub import Hub
from rook_worker import Worker

WHY = "Rook's tests through the MCP door."


class Rig:
    """A served hub, an agent token, one worker."""
    WHY = WHY

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.port = 0

    async def start_hub(self):
        self.hub = Hub(self.tmp_path / "hub", vault_key=bytes(32))
        host, self.port = await self.hub.serve("127.0.0.1", self.port)
        self.url = f"http://{host}:{self.port}"

    async def stop_hub(self):
        await self.hub.stop_serving()
        self.hub.close()

    def start_worker(self):
        self.worker = Worker(self.tmp_path / "box", self.url, name="box", macs=[], knock_every=0.02)
        self.task = asyncio.create_task(self.worker.run())

    async def stop_worker(self):
        self.worker.stop()
        await asyncio.gather(self.task, return_exceptions=True)

    async def __aenter__(self):
        await self.start_hub()
        self.user = self.hub.auth.create_user("Alice", "a password", first=True)
        self.token = self.hub.auth.mint("agent", user=self.user["guid"])
        self.http = aiohttp.ClientSession()
        self.start_worker()
        while not (await self.tool("workers"))[1]["knocking"]:
            await asyncio.sleep(0.02)
        key = (await self.tool("workers"))[1]["knocking"][0]["key"]
        self.moniker = (await self.ok("hub", "worker.approve", key=key))["approved"]["moniker"]
        return self

    async def tool(self, name, token=None, **arguments):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        headers = {"Authorization": f"Bearer {token or self.token}"}
        async with self.http.post(self.url + "/mcp", json=body, headers=headers) as reply:
            result = (await reply.json())["result"]
        text = result["content"][0]["text"]
        return result["isError"], (text if result["isError"] else json.loads(text))

    async def ok(self, worker, cap, /, **args):
        failed, reply = await self.tool("call", worker=worker, cap=cap, args=args, why=self.WHY)
        assert not failed, reply
        return reply

    async def __aexit__(self, *exc):
        await self.stop_worker()
        await self.http.close()
        await self.stop_hub()
