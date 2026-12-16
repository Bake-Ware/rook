"""Plugin guidance (brief F1, part A): the `guidance` section of plugin.json, made into the plugin's
settings, approved by saving, shown at the door as hints and notes, and the house rules."""

import asyncio

import pytest

from helpers import eventually
from memory_link import connector
from rook_hub import Hub, door as door_module, guidance
from rook_hub.errors import HubError
from rook_worker import Cap, Worker
from test_door import mcp_client, tool
from test_plugins import write_plugin

PREFACE = "Before you touch the garden, read the garden skill."
DEBRIEF = "Say which beds you watered."
NOTE = "This machine waters the garden."
HUB_CODE = '''
def setup(plugin):
    @plugin.cap("guide.hub", "A hub cap of the guide plugin.", {"type": "object"})
    def hub(call, args):
        return {"ok": True}
'''
WORKER_CODE = '''
from rook_worker import Cap


async def water(args):
    return {"watered": True}


CAPS = {"guide.water": Cap("Water the garden.", {"type": "object"}, water)}
'''


async def own(args):
    return {}


def guide(version="1.0.0", preface=PREFACE, **more):
    return {"name": "guide", "version": version, "hub": {"module": "hub.py"},
            "worker": {"python": {"module": "worker.py"}},
            "guidance": {"preface": preface, "debrief": DEBRIEF, "worker": NOTE,
                         "caps": {"guide.hub": "Ask the gardener first.", "guide.water": "Water before noon.",
                                  "demo.own": "Not guide's cap: never shown."}, **more}}


def test_guidance(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse")
    agent = hub.auth.mint("agent", user=alice["guid"])
    running = []

    async def start(name):
        worker = Worker(tmp_path / name, base, connector(hub), name=name,
                        caps={"demo.own": Cap("A worker's own cap.", {"type": "object"}, own)}, macs=[], knock_every=0.02)
        running.append((worker, asyncio.create_task(worker.run())))
        await eventually(lambda: any(k["key"] == worker.key for k in hub.list_pending()))
        moniker = hub.approve(worker.key, user=alice["guid"])["moniker"]
        await eventually(lambda: hub.get_worker(moniker)["online"])
        return moniker

    a, b = await start("alpha"), await start("beta")
    hub.plugins.set_receives(b, False, user=alice["guid"])          # beta gets no worker parts: guide does not apply
    folder = write_plugin(tmp_path / "src" / "guide", guide(), HUB_CODE, **{"worker.py": WORKER_CODE})

    def worker(moniker):
        return hub.get_worker(moniker)

    try:
        async with mcp_client(f"{base}/mcp", agent) as door:
            async def call(cap, why="guidance test", **args):
                failed, reply = await tool(door, "call", worker="hub", cap=cap, args=args, why=why)
                assert not failed, reply
                return reply

            await call("plugin.install", path=folder)
            await eventually(lambda: any(p["name"] == "guide" and "guide.water" in p.get("caps", [])
                                         for p in worker(a)["plugins"] or []))

            # 1. Each text is a setting of the plugin, its manifest text the default. A preface and a debrief
            #    are pending until chosen; a worker note and cap hints are in use at once.
            listed = {s["key"]: s for s in (await call("setting.list", plugin="guide"))["settings"]}
            assert set(listed) == {"guidance.preface", "guidance.debrief", "guidance.worker", "guidance.cap.guide.hub",
                                   "guidance.cap.guide.water", "guidance.cap.demo.own"}
            assert listed["guidance.preface"] == dict(listed["guidance.preface"], guidance="preface", default=PREFACE,
                                                           value=PREFACE, chosen=False, pending=True, default_changed=False)
            assert listed["guidance.worker"]["pending"] is False and listed["guidance.worker"]["value"] == NOTE
            assert listed["guidance.cap.guide.water"]["cap"] == "guide.water"
            [mine] = [p for p in (await call("plugin.list"))["plugins"] if p["name"] == "guide"]
            shown = {g["key"]: g for g in mine["guidance"]}
            assert shown["guidance.preface"]["pending"] and shown["guidance.preface"]["text"] is None
            assert shown["guidance.worker"]["text"] == NOTE
            assert "caps" not in mine["loaded_on"][0]                    # plugin.list stays as small as it was

            # 2. Nothing pending is used: the preface is only the house rules, and there are none yet.
            assert guidance.preface(hub, worker(a)) == "" and guidance.debriefs(hub, worker(a)) == []

            # 3. The door: a hint on each cap guide serves, naming the plugin; none on a cap it does not serve.
            failed, caps = await tool(door, "caps")
            by = {g["worker"]: {c["name"]: c for c in g["caps"]} for g in caps["caps"]}
            assert by["hub"]["guide.hub"]["hint"] == {"plugin": "guide", "text": "Ask the gardener first."}
            assert by[a]["guide.water"]["hint"] == {"plugin": "guide", "text": "Water before noon."}
            assert "hint" not in by[a]["demo.own"] and "guide.water" not in by[b]
            assert set(by["hub"]["plugin.list"]) == {"name", "description", "returns", "schema"}    # no guidance: as before
            failed, workers = await tool(door, "workers")
            notes = {w["moniker"]: w.get("notes") for w in workers["workers"]}
            assert notes[a] == [{"plugin": "guide", "text": NOTE}] and notes[b] is None

            # 4. Approving is saving the text as it stands; editing is approving the edit.
            await call("setting.set", plugin="guide", key="guidance.preface", value=PREFACE)
            await call("setting.set", plugin="guide", key="guidance.debrief", value="Say which beds, and how wet.")
            assert guidance.preface(hub, worker(a)) == PREFACE
            assert guidance.debriefs(hub, worker(a)) == [("guide", "Say which beds, and how wet.")]
            assert guidance.preface(hub, worker(b)) == "" and guidance.debriefs(hub, worker(b)) == []

            # 5. House rules: a hub setting, blank by default, at the head of every preface and in the door's
            #    initialize instructions.
            hub_settings = {s["key"]: s["value"] for s in (await call("setting.list"))["settings"] if s["section"] == "hub"}
            assert hub_settings["house_rules"] == ""
            await call("setting.set", key="house_rules", value="Never reboot the router.")
            assert guidance.preface(hub, worker(a)) == "Never reboot the router.\n\n" + PREFACE
            assert guidance.preface(hub, worker(b)) == "Never reboot the router."
        assert door_module.instructions(hub).endswith("House rules, from this hub's owner:\nNever reboot the router.")
        assert door_module.instructions(hub).startswith(door_module.INSTRUCTIONS)

        async with mcp_client(f"{base}/mcp", agent) as door:
            async def call(cap, why="guidance test", **args):
                failed, reply = await tool(door, "call", worker="hub", cap=cap, args=args, why=why)
                assert not failed, reply
                return reply

            # 6. An update never replaces a chosen text; the settings say the default changed since.
            folder2 = write_plugin(tmp_path / "src2" / "guide", guide("1.1.0", preface="A new preface."), HUB_CODE,
                                   **{"worker.py": WORKER_CODE})
            await call("plugin.install", path=folder2)
            listed = {s["key"]: s for s in (await call("setting.list", plugin="guide"))["settings"]}
            assert listed["guidance.preface"]["value"] == PREFACE and listed["guidance.preface"]["default"] == "A new preface."
            assert listed["guidance.preface"]["default_changed"] is True and listed["guidance.debrief"]["default_changed"] is False
            await eventually(lambda: any(p["name"] == "guide" and p["version"] == "1.1.0" for p in worker(a)["plugins"] or []))
            assert guidance.preface(hub, worker(a)) == "Never reboot the router.\n\n" + PREFACE

            # 7. Forgetting it (null) makes it pending again, at the new default.
            await call("setting.set", plugin="guide", key="guidance.preface", value=None)
            listed = {s["key"]: s for s in (await call("setting.list", plugin="guide"))["settings"]}
            assert listed["guidance.preface"]["pending"] is True and listed["guidance.preface"]["default_changed"] is False
            assert guidance.preface(hub, worker(a)) == "Never reboot the router."
            await call("setting.set", key="house_rules", value="")
            assert door_module.instructions(hub) == door_module.INSTRUCTIONS

            # 8. A guidance text is text: anything else is refused where it is set, and the door keeps working
            #    (review 1, item 1).
            for key in ("guidance.worker", "guidance.cap.guide.hub", "guidance.preface"):
                for value in (5, ["a"], {"a": 1}, True):
                    failed, reply = await tool(door, "call", worker="hub", cap="setting.set",
                                               args={"plugin": "guide", "key": key, "value": value}, why="not text")
                    assert failed and "bad_message" in reply, reply
            failed, listing = await tool(door, "workers")
            assert not failed and any(n["plugin"] == "guide" for w in listing["workers"] for n in w.get("notes", []))
            failed, listing = await tool(door, "caps", worker="hub")
            assert not failed and listing
            assert guidance.preface(hub, worker(a)) == ""
    finally:
        for w, _ in running:
            w.stop()
        await asyncio.gather(*(t for _, t in running), return_exceptions=True)
        await hub.stop_serving()
        hub.close()


@pytest.mark.parametrize("section", [
    "not an object", {"preface": 3}, {"caps": ["guide.hub"]}, {"caps": {"guide.hub": None}}, {"motd": "hello"}])
def test_a_bad_guidance_section_is_refused(tmp_path, section):
    hub = Hub(tmp_path / "hub")
    folder = write_plugin(tmp_path / "guide", {"name": "guide", "version": "1", "guidance": section})
    with pytest.raises(HubError) as refused:
        hub.plugins.install(folder, None)
    assert refused.value.message["code"] == "bad_manifest" and "guidance" in refused.value.message["message"]


def test_a_code_setting_may_not_take_a_guidance_name(tmp_path):
    hub = Hub(tmp_path / "hub")
    folder = write_plugin(tmp_path / "guide", {"name": "guide", "version": "1", "hub": {"module": "hub.py"},
                                               "guidance": {"preface": "hello"}},
                          "def setup(plugin):\n    plugin.setting('guidance.preface', 'mine')\n")
    with pytest.raises(HubError) as refused:
        hub.plugins.install(folder, None)
    assert refused.value.message["code"] == "bad_plugin"


def test_no_section_behaves_as_before(tmp_path):
    hub = Hub(tmp_path / "hub")
    hub.plugins.install(write_plugin(tmp_path / "plain", {"name": "plain", "version": "1"}), None)
    assert "guidance" not in hub.plugins.get("plain") and guidance.listing(hub, "plain") == []
    assert all(h["plugin"] != "plain" for h in guidance.hints(hub).values())
