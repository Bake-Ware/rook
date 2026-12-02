"""TVs and appliances on Rook Core (brief T1), the whole path, through the MCP door as an agent.

Real rook_worker workers X and Y are on band Home and Z is roaming, all on in-memory links; each gets
the built-in plugins' worker parts as any Python worker does (appliance.discover, tv.drive, net.*). The
LG TV is tests/test_tv_appliances.py's fake webOS TV and the Roku its fake ECP server, both on
localhost: no real TV is driven, and nothing here sends to the network outside this machine
(appliance.discover's own search is tested against local responders there, not here).

1. appliance.add pairs a TV through the worker named (someone accepts the prompt), keeps the key in
   the vault and out of the journal, and adds the TV as a device floating on band Home.
2. appliance.list and the workers tool show it; the agent calls its caps by its moniker: tv.status
   (its MACs are learned at the hub), tv.hid.key, the shared hid.key, tv.app.launch.
3. The worker that carried the calls goes offline: the next call goes through the other one (D5).
4. A TV whose prompt is refused is not added: no appliance, no device.
5. A Roku pinned to roaming Z: its keys reach it through Z, and only Z.
6. tv.pair on the TV pairs it again: the new key replaces the vault's, and the journal never holds it.
7. appliance.add of the same name from another worker on its band: a delegate already.
8. The house agent's skills: appliances, tv and roku.
9. appliance.remove forgets it; its device stays, as the reply says.
10. A TV paired on 0.5 moves with its key (put in the vault by hand): checked, kept, no prompt.
11. What appliance.add refuses, saying what to do."""

import asyncio
import json
import os
import threading
from http.server import ThreadingHTTPServer

from websockets.asyncio.server import serve

from helpers import Clock, eventually
from memory_link import connector
from rook_hub import Hub, bands
from rook_worker import Worker
from test_door import mcp_client, tool
from test_tv_appliances import KEY, FakeRoku, FakeTV

HOME_GW, CAFE_GW = "02:aa:00:00:00:01", "02:cc:00:00:00:03"


class Box(Worker):
    """A real rook_worker worker that reports the gateway it is given."""

    def __init__(self, *args, gateway, **kwargs):
        super().__init__(*args, **kwargs)
        self.gateway = gateway

    def heartbeat(self):
        return dict(super().heartbeat(), band={"gateway_mac": self.gateway})


def test_appliances(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub", clock=Clock(), vault_key=os.urandom(32))
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")
    agent = hub.auth.mint("agent", user=alice["guid"])
    tv = FakeTV()
    tv.keys = set()                                     # it knows no key until someone accepts its prompt
    tv.new_key = "lg-key-from-the-prompt-0001"
    server = await serve(tv.handler, "127.0.0.1", 0)
    tv.port = server.sockets[0].getsockname()[1]
    roku = ThreadingHTTPServer(("127.0.0.1", 0), FakeRoku)
    roku.seen, roku.power, roku.player, roku.refuse = [], "PowerOn", "play", False
    threading.Thread(target=roku.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    running = {}

    async def start(name, gateway):
        box = Box(tmp_path / name, f"http://{host}:{port}", connector(hub), name=name, macs=[], knock_every=0.02,
                  gateway=gateway)
        running[name] = (box, asyncio.create_task(box.run()))
        if box.identity is None:
            await eventually(lambda: any(k["key"] == box.key for k in hub.list_pending()))
            hub.approve(box.key, user=alice["guid"])
        await eventually(lambda: box.identity and box.identity["guid"] in hub._links)
        await eventually(lambda: {"tv.drive", "appliance.discover", "net.http"}
                         <= {c["name"] for c in hub.get_worker(box.identity["guid"])["caps"]}, timeout=10)
        return box.identity

    async def stop(name):
        box, task = running.pop(name)
        box.stop()
        await task
        await eventually(lambda: box.identity["guid"] not in hub._links)

    def journal_holds(text):
        return [row[0] for row in hub._db.execute("SELECT result FROM journal") if row[0] and text in row[0]] + \
               [row[0] for row in hub._db.execute("SELECT why FROM journal") if row[0] and text in row[0]]

    try:
        x, y, z = await start("x", HOME_GW), await start("y", HOME_GW), await start("z", CAFE_GW)
        home = bands.create(hub, "Home", HOME_GW, user=alice["guid"])

        async with mcp_client(f"http://{host}:{port}/mcp", agent) as door:
            async def call(target, cap, why, /, **args):
                return await tool(door, "call", worker=target, cap=cap, args=args, why=why)

            async def devices():
                return [w for w in (await tool(door, "workers"))[1]["workers"] if w.get("device")]

            # 1. Onboard the TV from X, on band Home: it pairs first (the fake TV's person accepts).
            failed, added = await call("hub", "appliance.add", "onboard the living room TV", name="living-room-tv",
                                       plugin="tv", worker=x["moniker"], band=home["moniker"], host="127.0.0.1",
                                       port=tv.port, pair={"timeout": 10})
            assert not failed, added
            assert added["added"] is True and added["paired"] == {"paired": True}
            lr = added["appliance"]
            moniker = lr["moniker"]
            assert lr["plugin"] == "tv" and lr["route"]["kind"] == "floating" and lr["route"]["band"] == "Home"
            assert lr["settings"] == {"client_key": {"secret": "appliance.living-room-tv.client_key"}}
            failed, secrets = await call("hub", "secret.list", "see the vault")
            assert "appliance.living-room-tv.client_key" in [s["name"] for s in secrets["secrets"]]
            assert not journal_holds(tv.new_key)                    # the worker's answer had it; redacted

            # 2. Listed, and called by its moniker.
            failed, listed = await call("hub", "appliance.list", "list the appliances")
            assert [a["name"] for a in listed["appliances"]] == ["living-room-tv"]
            [shown] = await devices()
            assert shown["moniker"] == moniker and shown["band"]["name"] == "Home" and "tv.power.on" in shown["caps"]
            assert "hid.key" in shown["caps"] and "tv.drive" not in shown["caps"]
            failed, state = await call(moniker, "tv.status", "is the TV on")
            assert not failed and state["on"] is True and state["app"] == "YouTube", state
            learned = json.loads((tmp_path / "hub" / "plugin-data" / "tv" / "macs.json").read_text())
            assert learned == {shown["guid"]: ["aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"]}
            failed, pressed = await call(moniker, "tv.hid.key", "press home", key="home")
            assert not failed and pressed == {"ok": True, "button": "HOME"}
            failed, pressed = await call(moniker, "hid.key", "press ok, by the shared name", key="ok")
            assert not failed and pressed == {"ok": True, "button": "ENTER"}
            failed, launched = await call(moniker, "tv.app.launch", "open netflix", app="netflix")
            assert not failed and launched["app_id"] == "netflix"
            failed, refused = await call(moniker, "tv.app.launch", "open kodi", app="kodi")
            assert failed and "no app matches 'kodi'" in refused
            failed, refused = await call(moniker, "tv.status", "a wrong argument", loud=True)
            assert failed and "takes no argument loud" in refused
            await eventually(lambda: tv.buttons[-2:] == ["type:button\nname:HOME\n\n", "type:button\nname:ENTER\n\n"])

            # 3. The worker that carried them goes offline: the next call goes through the other (D5).
            failed, read = await tool(door, "journal", cap="tv.drive", limit=1)
            carrier = read["entries"][0]["worker"]
            assert carrier in (x["moniker"], y["moniker"]) and moniker in read["entries"][0]["why"]
            other = {x["moniker"]: "y", y["moniker"]: "x"}[carrier]
            await stop({x["moniker"]: "x", y["moniker"]: "y"}[carrier])
            failed, pressed = await call(moniker, "tv.hid.key", "press back", key="back")
            assert not failed and pressed["button"] == "BACK", pressed
            failed, read = await tool(door, "journal", cap="tv.drive", limit=1)
            assert read["entries"][0]["worker"] == {"x": x, "y": y}[other]["moniker"]

            # 4. A TV whose prompt is refused is not added.
            tv.prompt = "deny"
            failed, refused = await call("hub", "appliance.add", "onboard the bedroom TV", name="bedroom-tv",
                                         plugin="tv", worker={"x": x, "y": y}[other]["moniker"],
                                         band=home["moniker"], host="127.0.0.1", port=tv.port, pair={"timeout": 10})
            assert failed and "Pairing bedroom-tv failed" in refused and "pairing refused" in refused
            failed, listed = await call("hub", "appliance.list", "list the appliances")
            assert [a["name"] for a in listed["appliances"]] == ["living-room-tv"] and len(await devices()) == 1
            tv.prompt = "accept"

            # 5. A Roku pinned to roaming Z (no band): through Z, and only Z.
            failed, added = await call("hub", "appliance.add", "onboard the den Roku", name="den-roku",
                                       plugin="tv-roku", worker="z", host="127.0.0.1", port=roku.server_address[1])
            assert not failed, added
            den = added["appliance"]
            assert den["route"]["kind"] == "pinned" and den["delegates"][0]["moniker"] == z["moniker"]
            assert "paired" not in added
            failed, pressed = await call(den["moniker"], "tv-roku.hid.key", "press home on the Roku", key="home")
            assert not failed and ("POST", "/keypress/Home") in roku.seen
            failed, pressed = await call(den["moniker"], "hid.key", "press ok on the Roku", key="ok")
            assert not failed and ("POST", "/keypress/Select") in roku.seen
            failed, read = await tool(door, "journal", cap="net.http", limit=1)
            assert read["entries"][0]["worker"] == z["moniker"]
            failed, state = await call(den["moniker"], "tv-roku.status", "is the Roku on")
            assert not failed and state["on"] is True and state["device_name"] == "Den Roku"
            await stop("z")
            failed, state = await call(den["moniker"], "tv-roku.status", "is the Roku on, Z gone")
            assert not failed and state["reachable"] is False and z["moniker"] in state["error"]

            # 6. tv.pair on the TV: a new key, into the vault under the same name, never in the journal.
            tv.new_key = "lg-key-after-a-factory-reset"
            failed, paired = await call(moniker, "tv.pair", "pair the TV again", timeout=10)
            assert not failed and paired == {"paired": True, "secret": "appliance.living-room-tv.client_key"}
            assert not journal_holds("lg-key-after-a-factory-reset")
            tv.keys = {"lg-key-after-a-factory-reset"}               # the old key no longer works
            failed, state = await call(moniker, "tv.status", "is the TV on, with the new key")
            assert not failed and state["paired"] is True and state["on"] is True, state

            # 7. The same name from another worker on its band: a delegate already.
            failed, again = await call("hub", "appliance.add", "add another delegate", name="living-room-tv",
                                       plugin="tv", worker={"x": x, "y": y}[other]["moniker"])
            assert not failed and again["added"] is False and "delegate already" in again["note"]

            # 8. The house agent finds and drives them with its skills.
            for name, says in (("appliances", "appliance.add"), ("tv", "tv.power.on"), ("roku", "tv-roku.hid.key")):
                failed, skill = await call("hub", "agent.skill", f"read the {name} skill", name=name)
                assert not failed and says in json.dumps(skill), (name, skill)

            # 9. Removed: no longer an appliance; its device stays (Core cannot remove one yet). One of its
            #    delegates alone cannot be dropped: Core cannot change a device's route.
            failed, refused = await call("hub", "appliance.remove", "drop z", name="den-roku", worker="z")
            assert failed and "cannot change a device's route" in refused
            failed, gone = await call("hub", "appliance.remove", "forget the den Roku", name="den-roku")
            assert not failed and gone["removed"] is True and "stays" in gone["note"]
            failed, listed = await call("hub", "appliance.list", "list the appliances")
            assert [a["name"] for a in listed["appliances"]] == ["living-room-tv"]

            # 10. A TV paired on 0.5 moves without its prompt: its key, put in the vault by hand, is checked
            #     (tv.pair key=) through the worker and kept as the appliance's; nobody is at the TV.
            office_key = "lg-key-paired-on-the-old-hub"
            tv.keys, tv.prompt = {office_key}, "ignore"
            failed, made = await call("hub", "secret.create", "the office TV's key from 0.5", scope="hub",
                                      name="moved.office-tv", value=office_key)
            assert not failed, made
            living = {"x": x, "y": y}[other]["moniker"]
            failed, added = await call("hub", "appliance.add", "move the office TV", name="office-tv", plugin="tv",
                                       worker=living, band=home["moniker"], host="127.0.0.1", port=tv.port,
                                       settings={"client_key": "moved.office-tv", "mac": "AA:BB:CC:DD:EE:03"},
                                       pair={"key": "secret:moved.office-tv"})
            assert not failed, added
            office = added["appliance"]
            assert office["settings"] == {"client_key": {"secret": "appliance.office-tv.client_key"},
                                          "mac": "AA:BB:CC:DD:EE:03"}
            failed, state = await call(office["moniker"], "tv.status", "is the office TV on")
            assert not failed and state["paired"] is True and "aa:bb:cc:dd:ee:03" in state["macs"], state
            assert not journal_holds(office_key)

            # 11. What appliance.add refuses, saying what to do.
            for args, says in (({"name": "bad name"}, "not an appliance name"),
                               ({"plugin": "kvm"}, "not an appliance plugin"),
                               ({"worker": "nobody"}, "No worker is called 'nobody'"),
                               ({"settings": {"mac": "not-a-mac"}}, "not in the right form"),
                               ({"settings": {"volume": 3}}, "no appliance setting volume")):
                failed, refused = await call("hub", "appliance.add", "a bad onboarding",
                                             **{"name": "porch-tv", "plugin": "tv", "worker": living,
                                                "host": "127.0.0.1", "port": tv.port, **args})
                assert failed and says in refused, (args, refused)
            failed, listed = await call("hub", "appliance.list", "list the appliances")
            assert [a["name"] for a in listed["appliances"]] == ["living-room-tv", "office-tv"]
    finally:
        for name in list(running):
            await stop(name)
        server.close()
        await server.wait_closed()
        roku.shutdown()
        roku.server_close()
        await hub.stop_serving()
        hub.close()
