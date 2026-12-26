"""The lucky plugin's one way in (Bake, 26 Dec 2026): an alert from the cat's bridge to the owner's phone.

On a real hub with a real worker as the phone: a sealed alert rings there in pieces, loud first and quiet
after, and goes on where it stopped when the phone was away; the Telegram message says nothing of what was
said; whatever is not sealed with the key gets the answer of a path that isn't there; the key opens nothing
else at the hub; and the words are nowhere in the hub's data afterwards, failures included."""

import asyncio
import json
import pathlib
import time

import aiohttp
from nacl.secret import SecretBox

from helpers import eventually
from memory_link import connector
from rook_hub import Hub
from rook_worker import Worker

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "lucky"
WORDS = ["made up quokka", "made up wombat", "made up numbat"]
PHONE = '''import json
from rook_worker import Cap


async def post(args):
    if (WORKER.data / "away").exists():
        raise ValueError("The phone would not take it: " + args["title"])
    path = WORKER.data / "posted.json"
    path.write_text(json.dumps((json.loads(path.read_text()) if path.exists() else []) + [args]))
    if "(2 of" in args["title"] and (WORKER.data / "breaks").exists():
        (WORKER.data / "breaks").unlink()
        (WORKER.data / "away").touch()
    return {"posted": True}


CAPS = {"notification.post": Cap("A stand-in phone.", {"type": "object"}, post)}
'''
TELEGRAM = '''import json


def setup(plugin):
    @plugin.cap("telegram.send", "A stand-in.", {"type": "object"})
    async def send(call, args):
        with open(FILE, "a") as f:
            f.write(json.dumps(args) + "\\n")
        return {"sent": True}
'''


def test_an_alert_reaches_the_phone_and_leaves_no_words(tmp_path):
    asyncio.run(scenario(tmp_path))


def plugin(folder, name, **files):
    folder.mkdir()
    (folder / "plugin.json").write_text(json.dumps({"name": name, "version": "9.0.0", **files.pop("manifest")}))
    for file, text in files.items():
        (folder / f"{file}.py").write_text(text)
    return str(folder)


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub", vault_key=bytes(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    hub.auth.create_user("Bob", "another password")
    box = Worker(tmp_path / "box", f"http://{host}:{port}", connector(hub), name="box", macs=[], knock_every=0.02)
    running = asyncio.create_task(box.run())
    base, told = f"http://{host}:{port}", tmp_path / "telegram"
    key_file = tmp_path / "alert.key"

    async def call(target, cap, **args):
        reply = await hub.call(target, cap, args, "a test of Lucky's alerts", user=alice)
        assert reply["type"] == "result", reply
        return hub.joined(reply)

    def alert(id="1", start=0, **more):
        return {"id": id, "sent": time.time(), "test": False, "after": False, "parts": WORDS, "from": start, "telegram": False, **more}

    async def post(body, method="POST", path="/lucky/alert", key=None, **kw):
        if not isinstance(body, bytes):
            body = bytes(SecretBox(bytes.fromhex(key or key_file.read_text())).encrypt(json.dumps(body).encode()))
        async with web.request(method, base + path, data=body, **kw) as r:
            text = await r.text()
            assert not any(w in text for w in WORDS)
            return r.status, json.loads(text) if "json" in r.content_type else None

    nothing = 404, {"why": "not found"}
    try:
        async with aiohttp.ClientSession() as web:
            await eventually(lambda: any(k["key"] == box.key for k in hub.list_pending()))
            hub.approve(box.key, user=alice)
            await eventually(lambda: box.identity and "shell.exec" in {c["name"] for c in hub.get_worker(box.identity["guid"])["caps"] or []})
            phone = box.identity["moniker"]
            await call("hub", "plugin.install", path=str(PLUGIN))
            await call("hub", "plugin.install", path=plugin(tmp_path / "p", "pretend-phone", manifest={"worker": {"python": {"module": "worker.py"}}}, worker=PHONE))
            await call("hub", "plugin.install", path=plugin(tmp_path / "t", "telegram", manifest={
                "hub": {"module": "hub.py"}, "provides": {"notify.channel.send": "telegram.send"}}, hub=f"FILE = {str(told)!r}\n" + TELEGRAM))
            await eventually(lambda: "notification.post" in {c["name"] for c in hub.get_worker(phone)["caps"]})
            data = tmp_path / "box" / "plugins" / "pretend-phone"
            data.mkdir(parents=True, exist_ok=True)      # made by the worker when the plugin first asks for it
            posted = lambda: json.loads((data / "posted.json").read_text()) if (data / "posted.json").exists() else []

            # before there is a key, and then with the wrong ones: as if there were nothing
            assert await post(alert(), key="00" * 32) == nothing
            await call("hub", "lucky.pair", worker=phone, file=str(tmp_path / "door.key"))
            assert await call("hub", "lucky.pair", worker=phone, file=str(key_file), which="alert") == {
                "paired": True, "key": "secret:lucky-alert", "file": str(key_file)}
            assert key_file.read_text() != (tmp_path / "door.key").read_text() and key_file.stat().st_mode & 0o777 == 0o600
            key = key_file.read_text()
            sealed = bytes(SecretBox(bytes.fromhex(key)).encrypt(json.dumps(alert()).encode()))
            for wrong in (b"", b"x" * 100, json.dumps(alert()).encode(), sealed[:-1], sealed[:-1] + bytes([sealed[-1] ^ 1]), b"x" * 70000):
                assert await post(wrong) == nothing
            assert await post(alert(), key=(tmp_path / "door.key").read_text()) == nothing
            assert await post(sealed, method="PUT") == nothing and (await post(b"", method="GET")) == nothing
            for bad in ({"parts": []}, {"parts": ["x"] * 21}, {"parts": [5]}, {"parts": "abc"}, {"parts": ["x" * 4001]}, {"from": 3}, {"from": -1}, {"from": True}, {"id": 5}, {"sent": None}):
                assert await post(alert(**bad)) == nothing, bad
            assert await post([1]) == nothing and await post("words") == nothing
            assert posted() == [] and not told.exists()

            # the owner has no phone yet
            assert await post(alert()) == (200, {"posted": 0, "telegram": False, "why": "no_phone"})
            await call("hub", "setting.set", plugin="notify", key="phone", value=phone)
            assert (await post(alert(sent=time.time() - 7200)))[0] == 409 and posted() == []

            # the phone is away, is there for two pieces, breaks, and is back: each piece once, the first loud
            (data / "away").touch()
            assert await post(alert()) == (200, {"posted": 0, "telegram": False, "why": "cap_failed"}) and not told.exists()
            assert await post(alert(telegram=True)) == (200, {"posted": 0, "telegram": True, "why": "cap_failed"})
            assert [json.loads(x)["text"] for x in told.read_text().splitlines()] == ["Lucky has an urgent message about the kids, please open Rook or call home."]
            (data / "away").unlink()
            (data / "breaks").touch()
            assert await post(alert()) == (200, {"posted": 2, "telegram": False, "why": "cap_failed"})
            (data / "away").unlink()
            assert await post(alert(start=0)) == (200, {"posted": 3, "telegram": False, "why": None})
            assert await post(alert(start=2, telegram=True)) == (200, {"posted": 3, "telegram": False, "why": None})
            assert [(p["text"], p["channel"]) for p in posted()] == list(zip(WORDS, ["urgent", "digest", "digest"]))
            assert [p["title"] for p in posted()] == [f"Lucky: please check on the kids now ({n} of 3)" for n in (1, 2, 3)]
            assert len(told.read_text().splitlines()) == 1

            # the message after it, and a test
            await post(alert("2", after=True, parts=WORDS[:1]))
            await post(alert("3", test=True, parts=WORDS[:1]))
            assert [p["title"] for p in posted()[3:]] == ["Lucky: what was said after that", "TEST Lucky: please check on the kids now"]

            # the key is good for nothing else: no user, no token, no cap, no other path
            for headers in ({"Authorization": f"Bearer {key}"}, {"Cookie": f"session={key}; rook={key}; token={key}"}, {"X-Rook-Token": key}):
                for method, path in (("GET", "/api/workers"), ("GET", "/api/me"), ("GET", "/api/journal"), ("POST", "/api/call"), ("POST", "/mcp"), ("GET", "/events"), ("GET", "/api/secrets")):
                    async with web.request(method, base + path, headers=headers, json={"worker": "hub", "cap": "notify.send", "args": {"text": "x"}, "why": "x"} if method == "POST" else None) as r:
                        assert r.status in (400, 401, 403, 404, 405), (method, path, r.status)
            assert (await post(alert("4", worker="hub", cap="notify.send", args={"text": "x"}, title="Mine", channel="jobs", parts=WORDS[:1])))[0] == 200
            assert posted()[-1] == {"title": "Lucky: please check on the kids now", "text": WORDS[0], "channel": "urgent"}

            # nothing of the words, and no key, is left at the hub, failures included
            hub._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            kept = b"".join(f.read_bytes() for f in (tmp_path / "hub").rglob("*") if f.is_file())
            for word in (*WORDS, "quokka", "wombat", key):
                assert word.encode() not in kept, word
            assert b"notification.post" in kept and b"An alert from Lucky" in kept
    finally:
        box.stop()
        await running
        await hub.stop_serving()
