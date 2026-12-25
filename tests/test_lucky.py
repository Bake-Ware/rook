"""The lucky plugin (plugins/lucky, Bake 25 Dec 2026): a talking desk cat as a device, on a pinned route.

On a real hub with a real worker: installed by hand, paired (the key goes into the vault and the bridge's key
file, and is in no answer and nowhere in the journal), added as a device with the key as a secret reference;
every cap reaches the cat's door with that key, his answers come back as they are, what was in his way comes
back as an error with a next step, the status poll keeps the latest, and an install over it takes the caps
away again (the way out). The cat's bridge is a stand-in that checks the key as the real one does."""

import asyncio
import http.server
import json
import pathlib
import stat
import threading

from helpers import eventually
from memory_link import connector
from rook_hub import Hub, devices
from rook_worker import Worker

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "lucky"
WHY = "a test of the lucky plugin"


class Door:
    """The cat's door: a key from a file, an answer for each path, every request kept."""

    def __init__(self, key_file):
        self.seen, self.answers = [], {}
        door = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                door.seen.append((self.command, self.path, json.loads(self.rfile.read(size)) if size else None))
                if self.headers.get("Authorization") != f"Bearer {key_file.read_text()}":
                    status, body = 401, {"ok": False, "code": "no_key", "why": "The key is missing or wrong."}
                else:
                    status, body = door.answers.get(self.path, (200, {"ok": True}))
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = answer

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_lucky(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub", vault_key=bytes(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    box = Worker(tmp_path / "box", f"http://{host}:{port}", connector(hub), name="box", macs=[], knock_every=0.02)
    running = asyncio.create_task(box.run())
    key_file = tmp_path / "it's the bridge" / "door.key"
    key_file.parent.mkdir()
    door = Door(key_file)

    async def call(target, cap, **args):
        reply = await hub.call(target, cap, args, WHY, user=alice)
        assert reply["type"] == "result", reply
        return hub.joined(reply)

    async def refused(target, cap, code, **args):
        reply = await hub.call(target, cap, args, WHY, user=alice)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply["message"]

    try:
        await eventually(lambda: any(k["key"] == box.key for k in hub.list_pending()))
        hub.approve(box.key, user=alice)
        await eventually(lambda: box.identity and hub.get_worker(box.identity["guid"])["online"])
        await eventually(lambda: {"net.http", "shell.exec"} <= {c["name"] for c in hub.get_worker(box.identity["guid"])["caps"]})
        worker = box.identity["moniker"]

        installed = (await call("hub", "plugin.install", path=str(PLUGIN)))["installed"]
        assert installed["drivers"] == ["lucky"] and installed["caps"] == ["lucky.pair"]

        # the key: in the vault and the file, 0600, and shown nowhere
        paired = await call("hub", "lucky.pair", worker=worker, file=str(key_file))
        first = key_file.read_text()
        assert paired == {"paired": True, "key": "secret:lucky-door", "file": str(key_file)} and len(first) == 64
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600 and [p.name for p in key_file.parent.iterdir()] == ["door.key"]
        await refused("hub", "lucky.pair", "pair_failed", worker=worker, file=str(tmp_path / "nowhere" / "door.key"))
        await call("hub", "lucky.pair", worker=worker, file=str(key_file))
        key = key_file.read_text()
        assert key != first

        added = (await call("hub", "device.add", name="Lucky", driver="lucky", route="pinned", via=worker, interval=60,
                            config={"port": door.port, "key": "secret:lucky-door"}))["added"]
        cat = added["moniker"]
        assert [c["name"] for c in added["caps"]] == ["lucky.find", "lucky.play", "lucky.say", "lucky.set", "lucky.status"]

        # each cap is one request, with the arguments as they are
        door.answers["/say"] = 200, {"ok": True, "sounded": True, "seconds": 1.5, "of": 1.5}
        assert await call(cat, "lucky.say", text="Dinner!", first="bell") == {"sounded": True, "seconds": 1.5, "of": 1.5}
        await call(cat, "lucky.find", minutes=5)
        await call(cat, "lucky.play", stop=True)
        await call(cat, "lucky.set", volume=60)
        assert door.seen == [("POST", "/say", {"text": "Dinner!", "first": "bell"}), ("POST", "/find", {"minutes": 5}),
                             ("POST", "/play", {"stop": True}), ("POST", "/set", {"volume": 60})]

        # what is in his way comes back as an error, with what to do next
        door.answers["/say"] = 409, {"ok": False, "code": "offline", "why": "He is not on the network, since 17:18."}
        assert "since 17:18" in await refused(cat, "lucky.say", "offline", text="Hello")
        door.answers["/say"] = 200, {"ok": False, "code": "tapped", "why": "Somebody tapped him.", "seconds": 2.0, "of": 6.1}
        assert "2.0 of 6.1 seconds" in await refused(cat, "lucky.say", "tapped", text="Hello")
        for strange in (b"<html>", b"[1]", b"{}", b""):
            door.answers["/say"] = 200, strange
            await refused(cat, "lucky.say", "cat_failed", text="Hello")
        good = key_file.read_text()
        key_file.write_text("another")
        assert good not in await refused(cat, "lucky.status", "no_key")
        key_file.write_text(good)

        # the status poll (D6) keeps the latest answer; without his bridge he is not reachable
        door.answers["/status"] = 200, {"ok": True, "online": True, "volume": 60}
        assert await call(cat, "lucky.status") == {"online": True, "volume": 60}
        row = devices.find(hub, cat)
        assert [d["moniker"] for d in devices.due(hub, row["created_at"] + 61)] == [cat]
        await devices.poll(hub, row)
        shown = devices.record(hub, devices.find(hub, cat))
        assert shown["reachable"] is True and shown["status"] == {"online": True, "volume": 60}
        door.server.shutdown()
        door.server.server_close()
        await devices.poll(hub, row)
        assert devices.record(hub, devices.find(hub, cat))["reachable"] is False
        await refused(cat, "lucky.status", "device_unreachable")

        # neither key is anywhere in the hub's data, the journal and the device's config included
        hub._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        kept = b"".join(f.read_bytes() for f in (tmp_path / "hub").rglob("*") if f.is_file())
        assert first.encode() not in kept and key.encode() not in kept and b"secret:lucky-door" in kept

        # the way out: an empty plugin of the same name takes the caps and the driver away
        empty = tmp_path / "empty"
        empty.mkdir()
        (empty / "plugin.json").write_text('{"name": "lucky", "version": "0.0.0", "hub": {"module": "hub.py"}}')
        (empty / "hub.py").write_text("def setup(plugin):\n    pass\n")
        await call("hub", "plugin.install", path=str(empty))
        assert devices.record(hub, devices.find(hub, cat))["caps"] == []
        await refused(cat, "lucky.say", "driver_missing", text="Hello")
    finally:
        box.stop()
        await running
        await hub.stop_serving()
