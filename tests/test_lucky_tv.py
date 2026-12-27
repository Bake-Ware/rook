"""The lucky plugin's second way in (Bake, 27 Dec 2026): the cat works one TV with fixed words.

On a real hub with a real worker as the TV: each word is the call it stands for and nothing else, with a plain
why in the journal; `open` takes only a name the TV lists at that moment and wakes a sleeping TV first; `search`
makes its link itself; what he learns of a TV that can't be reached; and whatever is not one fresh request
sealed with the TV's own key gets the answer of a path that isn't there, the alert's key included."""

import asyncio
import json
import pathlib
import secrets
import time

import aiohttp
from nacl.secret import SecretBox

from helpers import eventually
from memory_link import connector
from rook_hub import Hub
from rook_worker import Worker

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "lucky"
APPS = [{"label": "Netflix", "package": "com.netflix.ninja"}, {"label": "YouTube", "package": "com.google.android.youtube.tv"},
        {"label": "Play {tv} Store", "package": "com.android.vending"}]
TV = '''import asyncio
import json
from rook_worker import Cap


def cap(name):
    async def run(args):
        state = json.loads((WORKER.data / "state.json").read_text())
        with open(WORKER.data / "calls", "a") as f:
            f.write(json.dumps([name, args]) + "\\\\n")
        if state.get("slow") == name:
            await asyncio.sleep(3)
        if state.get("broken") == name:
            raise ValueError("a made up quokka is in the way")
        return state["answers"].get(name, {})
    return Cap("Of a stand-in TV.", {"type": "object"}, run)


CAPS = {name: cap(name) for name in ("power.on", "power.off", "sound.set", "media.pause", "media.play", "hid.key", "app.list",
                                     "app.launch", "app.open_url", "screen.status", "shell.nothing")}
'''.replace("\\\\n", "\\n")


def test_the_cat_works_one_tv_with_fixed_words(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub", vault_key=bytes(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    box = Worker(tmp_path / "box", f"http://{host}:{port}", connector(hub), name="Pretend TV", macs=[], knock_every=0.02)
    running = asyncio.create_task(box.run())
    base, key_file = f"http://{host}:{port}", tmp_path / "tv.key"
    data = tmp_path / "box" / "plugins" / "pretend-tv"
    state = {"answers": {"app.list": {"apps": APPS, "truncated": False}, "screen.status": {"screen_on": True}}}

    async def call(target, cap, **args):
        reply = await hub.call(target, cap, args, "a test of Lucky's TV", user=alice)
        assert reply["type"] == "result", reply
        return hub.joined(reply)

    def tell(**more):
        state.update(more)
        data.mkdir(parents=True, exist_ok=True)
        (data / "state.json").write_text(json.dumps(state))

    def calls():
        file = data / "calls"
        got = [json.loads(x) for x in file.read_text().splitlines()] if file.exists() else []
        file.unlink(missing_ok=True)
        return got

    def seal(body, key=None):
        return bytes(SecretBox(bytes.fromhex(key or key_file.read_text())).encrypt(json.dumps(body).encode()))

    def want(do, **more):
        return {"id": secrets.token_hex(16), "sent": time.time(), "do": do, **more}

    async def post(body, method="POST", path="/lucky/tv", key=None):
        async with web.request(method, base + path, data=body if isinstance(body, bytes) else seal(body, key)) as r:
            return r.status, json.loads(await r.text())

    def whys():
        return [r[0] for r in hub._db.execute("SELECT why FROM journal WHERE why LIKE 'Asked of Lucky%' ORDER BY id")]

    nothing = 404, {"why": "not found"}
    try:
        async with aiohttp.ClientSession() as web:
            await eventually(lambda: any(k["key"] == box.key for k in hub.list_pending()))
            hub.approve(box.key, user=alice)
            await eventually(lambda: box.identity and "shell.exec" in {c["name"] for c in hub.get_worker(box.identity["guid"])["caps"] or []})
            tv = box.identity["moniker"]
            folder = tmp_path / "t"
            folder.mkdir()
            (folder / "plugin.json").write_text('{"name": "pretend-tv", "version": "1.0.0", "worker": {"python": {"module": "worker.py"}}}')
            (folder / "worker.py").write_text(TV)
            tell()
            await call("hub", "plugin.install", path=str(PLUGIN))
            await call("hub", "plugin.install", path=str(folder))
            await eventually(lambda: "power.on" in {c["name"] for c in hub.get_worker(tv)["caps"]})
            rate = next(c.cell_contents for c in hub.plugins.paths["/lucky/tv"][1].__closure__ if type(c.cell_contents) is list)

            # off until there is a key and a TV in the setting; the alert's key does not open it, nor the other way round
            assert await post(want("on"), key="00" * 32) == nothing
            for which in ("tv", "alert"):
                assert (await call("hub", "lucky.pair", worker=tv, file=str(tmp_path / f"{which}.key"), which=which))["key"] == f"secret:lucky-{which}"
            other = (tmp_path / "alert.key").read_text()
            assert key_file.read_text() != other and key_file.stat().st_mode & 0o777 == 0o600
            assert await post(want("on")) == nothing
            await call("hub", "setting.set", plugin="lucky", key="tv", value=tv)
            assert await post(want("on"), key=other) == nothing
            alert = {"id": "1", "sent": time.time(), "test": False, "after": False, "parts": ["made up"], "from": 0, "telegram": False}
            assert await post(alert, path="/lucky/alert") == nothing and (await post(alert, path="/lucky/alert", key=other))[0] == 200
            assert await post(alert) == nothing and calls() == [] and whys() == []

            # each word is one call, and nothing in the request changes which
            for do, cap, args, why in (("on", "power.on", {}, "turn on Pretend TV"), ("off", "power.off", {}, "turn off Pretend TV"),
                                       ("louder", "sound.set", {"step": 2}, "make Pretend TV louder"),
                                       ("quieter", "sound.set", {"step": -2}, "make Pretend TV quieter"),
                                       ("pause", "media.pause", {}, "pause Pretend TV"), ("play", "media.play", {}, "play on Pretend TV"),
                                       ("home", "hid.key", {"key": "home"}, "go to the home screen of Pretend TV"),
                                       ("back", "hid.key", {"key": "back"}, "go back on Pretend TV")):
                assert await post(want(do, worker="hub", cap="notify.send", args={"text": "x"})) == (200, {"ok": True, "already": False})
                assert calls() == [[cap, args]] and whys()[-1] == f"Asked of Lucky: {why}."
            tell(answers={**state["answers"], "power.on": {"ok": True, "on": True, "already_on": True},
                          "sound.set": {"streams": {"media": {"pct": 87, "level": 13, "max": 15}}}})
            assert await post(want("on")) == (200, {"ok": True, "already": True})
            assert await post(want("louder")) == (200, {"ok": True, "already": False, "level": 87})
            calls(), rate.clear()

            # apps: only what it lists now, by that very name; a sleeping TV is woken first
            assert await post(want("apps")) == (200, {"ok": True, "apps": [a["label"] for a in APPS], "search": ["YouTube"]})
            assert await post(want("open", app="Netflix")) == (200, {"ok": True})
            assert calls() == [["app.list", {}], ["app.list", {}], ["screen.status", {}], ["app.launch", {"app": "com.netflix.ninja"}]]
            tell(answers={**state["answers"], "screen.status": {"screen_on": False}})
            assert (await post(want("open", app="Play {tv} Store")))[1] == {"ok": True}
            assert [c[0] for c in calls()] == ["app.list", "screen.status", "power.on", "app.launch"]
            assert whys()[-2:] == ["Asked of Lucky: turn on Pretend TV.", "Asked of Lucky: open Play tv Store on Pretend TV."]
            for app in ("netflix", "com.netflix.ninja", "Settings", "", "made up quokka"):
                assert await post(want("open", app=app)) == nothing, app
            assert {c[0] for c in calls()} == {"app.list"}
            tell(answers={**state["answers"], "app.list": {"apps": APPS[1:], "truncated": False}, "screen.status": {"screen_on": True}})
            assert await post(want("open", app="Netflix")) == nothing and await post(want("search", app="Netflix", title="Bluey")) == nothing
            calls(), rate.clear()

            # a title: into the plugin's own link and nowhere else
            assert await post(want("search", app="YouTube", title="Tom & Jerry's 1: cat, no?")) == (200, {"ok": True})
            assert calls()[-1] == ["app.open_url", {"url": "https://www.youtube.com/results?search_query=Tom%20%26%20Jerry%27s%201%3A%20cat%2C%20no%3F"}]
            assert whys()[-1] == "Asked of Lucky: look for Tom & Jerry's 1: cat, no? in YouTube on Pretend TV."
            assert await post(want("search", app="Play {tv} Store", title="Bluey")) == nothing
            for title in ("", " ", "?!", "x" * 61, "a/b", "a\nb", "<b>", "x=1", "{tv}", "a_b", "https://x", 5, None, ["Bluey"]):
                assert await post(want("search", app="YouTube", title=title)) == nothing, title
            assert "app.open_url" not in {c[0] for c in calls()}
            rate.clear()

            # everything else: as if there were nothing
            for bad in (want("mute"), want("on", app="Netflix"), want("on", title="x"), want("open"), want("open", app=5), want("search", app="YouTube"),
                        want("hid.key"), want(["on"]), want(None), want({}), want("open", app="YouTube", title="x"), {"do": "on"}, [1], "on",
                        {**want("on"), "id": "short"}, {**want("on"), "id": 5}, {**want("on"), "sent": time.time() - 61}, {**want("on"), "sent": time.time() + 61},
                        {**want("on"), "sent": "now"}, {**want("on"), "sent": True}, {**want("on"), "sent": float("nan")}):
                assert await post(bad) == nothing, bad
            sealed = seal(want("on"))
            for wrong in (b"", b"x" * 100, json.dumps(want("on")).encode(), sealed[:-1], b"x" * 70000):
                assert await post(wrong) == nothing
            assert await post(sealed, method="PUT") == nothing and calls() == []
            again = want("on")
            assert (await post(seal(again)))[0] == 200 and await post(seal(again)) == nothing and len(calls()) == 1
            assert (await post(sealed))[0] == 200 and await post(sealed) == nothing and len(calls()) == 1
            async with web.get(base + "/api/workers", headers={"Authorization": f"Bearer {key_file.read_text()}"}) as r:
                assert r.status in (401, 403, 404)

            # what was in the way, in words of the plugin's own
            tell(broken="power.off")
            assert await post(want("off")) == (200, {"ok": False, "why": "failed"})
            tell(broken="screen.status")
            assert await post(want("open", app="YouTube")) == (200, {"ok": False, "why": "failed"})
            tell(broken=None, answers={"app.list": {"none": 1}})
            assert await post(want("apps")) == (200, {"ok": False, "why": "failed"})
            globs = hub.plugins.paths["/lucky/tv"][1].__globals__
            globs["TV_PATIENCE"] = 0.4
            tell(slow="power.on")
            slow = asyncio.create_task(post(want("on")))
            await asyncio.sleep(0.15)
            assert await post(want("off")) == (200, {"ok": False, "why": "busy"})
            assert await slow == (200, {"ok": False, "why": "timeout"})
            globs["TV_PATIENCE"] = 10
            tell(slow=None)
            calls(), rate.clear()

            # a child says it forty times
            got = [(await post(want("louder")))[1].get("why") for _ in range(40)]
            assert got == [None] * 20 + ["busy"] * 20 and len(calls()) == 20
            rate.clear()

            # another worker or none in the setting, and a TV that is gone
            await call("hub", "setting.set", plugin="lucky", key="tv", value="no-such-worker")
            assert await post(want("on")) == (200, {"ok": False, "why": "offline"})
            await call("hub", "setting.set", plugin="lucky", key="tv", value=tv)
            box.stop()
            await running
            await eventually(lambda: not hub.get_worker(tv)["online"])
            assert await post(want("on")) == (200, {"ok": False, "why": "offline"})
            for off in ("", None):
                await call("hub", "setting.set", plugin="lucky", key="tv", value=off)
                assert await post(want("on")) == nothing

            # nothing at the hub of what was refused, and no key
            hub._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            kept = b"".join(f.read_bytes() for f in (tmp_path / "hub").rglob("*") if f.is_file())
            assert key_file.read_text().encode() not in kept and b"x" * 61 not in kept and b"Jerry" in kept
    finally:
        box.stop()
        await running
        await hub.stop_serving()
