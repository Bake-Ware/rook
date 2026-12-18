"""The inventory plugin (plugins/inventory, Bake 18 Dec 2026): counts of things on hand, the kind of
inventory a tag, every change kept with who, when and why.

On a real hub with the plugin installed by hand (plugin.install, as plugins/scripts is): add and the
near-duplicate refusal, adjust by delta and by set, reason required, a stale revision refused, history per
change with actor and reason, the low list and inventory.low firing once on crossing, expires and
in_use_by (Bake's two fields: set, cleared with null, listed by), search, archive and restore, a name as
the id and an ambiguous one, and the index read back after a restart.

Every fixture is made up."""

import asyncio
import pathlib

from rook_hub import Hub

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "inventory"
WHY = "a test of the inventory plugin"


class Rig:
    def __init__(self, tmp_path):
        self.path = tmp_path / "hub"
        self.events = []

    def open(self):
        self.hub = Hub(self.path, vault_key=bytes(32))
        users = self.hub.auth.list_users()
        self.alice = users[0]["guid"] if users else self.hub.auth.create_user("Alice", "a password", first=True)["guid"]
        emit = self.hub.events.emit

        def kept(name, payload, **kw):
            self.events.append((name, payload))
            return emit(name, payload, **kw)
        self.hub.events.emit = kept
        return self

    async def install(self):
        reply = await self.hub.call("hub", "plugin.install", {"path": str(PLUGIN)}, WHY, user=self.alice)
        assert reply["type"] == "result", reply
        return self

    async def call(self, cap, token=None, **args):
        actor = {"token": token} if token else {"user": self.alice}
        return await self.hub.call("hub", cap, args, WHY, **actor)

    async def ok(self, cap, token=None, **args):
        reply = await self.call(cap, token, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def refused(self, cap, code, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply["message"]

    def named(self, name):
        return [p for n, p in self.events if n == name]


def run(body):
    asyncio.run(body())


def test_eight_caps_each_with_a_line_and_a_schema(tmp_path):
    async def body():
        rig = await Rig(tmp_path).open().install()
        caps = {c["name"]: c for c in rig.hub.plugins.descriptors() if c["name"].startswith("inventory.")}
        assert sorted(caps) == ["inventory.add", "inventory.adjust", "inventory.archive", "inventory.get",
                                "inventory.history", "inventory.list", "inventory.search", "inventory.update"]
        assert all(c["description"] and "\n" not in c["description"] for c in caps.values())
        assert set(caps["inventory.add"]["schema"]["properties"]) == {
            "name", "quantity", "unit", "tags", "location", "low_at", "note", "expires", "in_use_by"}
        assert set(caps["inventory.list"]["schema"]["properties"]) == {
            "tag", "location", "in_use_by", "expiring_before", "low", "archived", "limit", "offset", "order"}
        await rig.refused("inventory.list", "bad_args", bogus=1)
        rig.hub.close()
    run(body)


def test_add_adjust_set_history_and_refusals(tmp_path):
    async def body():
        rig = await Rig(tmp_path).open().install()
        r = await rig.ok("inventory.add", name="10k resistor", quantity=50, tags=["parts", "resistor"],
                         location="garage bin 4", note="1/4 W")
        assert (r["quantity"], r["unit"], r["revision"], r["creator"], r["archived"]) == (50, "pcs", 1, "person:Alice", None)
        assert r["id"] and r["moniker"] and r["low_at"] is None and r["expires"] is None and r["in_use_by"] is None
        assert rig.named("inventory-item.created")[0]["id"] == r["id"]

        # The same name in the same place, case and spaces aside, is refused with the way on.
        msg = await rig.refused("inventory.add", "duplicate", name=" 10K Resistor", location="Garage bin 4")
        assert r["id"] in msg
        reply = await rig.call("inventory.add", name="10k resistor", location="garage bin 4")
        assert f"inventory.adjust id={r['id']}" in reply["next"]
        # Somewhere else is another item.
        other = await rig.ok("inventory.add", name="10k resistor", location="desk drawer", quantity=5)

        # adjust by delta: the item and the change.
        used = await rig.ok("inventory.adjust", id=r["id"], delta=-3, reason="porch light")
        assert used["item"]["quantity"] == 47 and used["item"]["revision"] == 2
        assert {k: used["change"][k] for k in ("op", "delta", "quantity", "reason", "actor", "revision")} == {
            "op": "adjust", "delta": -3, "quantity": 47, "reason": "porch light", "actor": "person:Alice", "revision": 2}
        # adjust by set, after a count; fractional counts are kept without float noise.
        counted = await rig.ok("inventory.adjust", id=r["id"], set=40.1, reason="counted the bin")
        assert counted["item"]["quantity"] == 40.1 and counted["change"]["op"] == "set"
        assert counted["change"]["delta"] == -6.9
        tidy = await rig.ok("inventory.adjust", id=r["id"], delta=0.2, reason="found two tenths")
        assert tidy["item"]["quantity"] == 40.3

        # Refusals.
        await rig.refused("inventory.adjust", "bad_args", id=r["id"], delta=1)                      # no reason
        await rig.refused("inventory.adjust", "bad_args", id=r["id"], delta=1, reason="   ")
        await rig.refused("inventory.adjust", "bad_args", id=r["id"], reason="both", delta=1, set=2)
        await rig.refused("inventory.adjust", "bad_args", id=r["id"], reason="neither")
        await rig.refused("inventory.adjust", "below_zero", id=r["id"], delta=-100, reason="too many")
        assert "revision 4" in await rig.refused("inventory.adjust", "changed", id=r["id"], delta=1, reason="x", revision=2)
        ok = await rig.ok("inventory.adjust", id=r["id"], delta=1, reason="with the revision", revision=4)
        assert ok["item"]["revision"] == 5
        # A count change does not need the revision, even after someone changed the note.
        await rig.ok("inventory.update", id=r["id"], revision=5, note="1/4 W, 5%")
        assert (await rig.ok("inventory.adjust", id=r["id"], delta=-1, reason="no revision given"))["item"]["revision"] == 7
        # set may go below zero; a delta may not.
        neg = await rig.ok("inventory.adjust", id=other["id"], set=-2, reason="owed to the box")
        assert neg["item"]["quantity"] == -2
        assert (await rig.ok("inventory.adjust", id=other["id"], delta=1, reason="paid back one"))["item"]["quantity"] == -1

        # update: fields, not the count; needs the revision; no twin by rename.
        await rig.refused("inventory.update", "bad_args", id=r["id"], revision=7, quantity=3)
        await rig.refused("inventory.update", "changed", id=r["id"], revision=1, note="x")
        await rig.refused("inventory.update", "bad_args", id=r["id"], revision=7)
        await rig.refused("inventory.update", "duplicate", id=other["id"], revision=3, location="GARAGE BIN 4")
        await rig.refused("inventory.add", "bad_args", name="x", quantity="three")
        await rig.refused("inventory.adjust", "unknown_item", id="nowhere", delta=1, reason="x")

        # history: every change with who and why; get: the last ten, newest first, and how many.
        history = await rig.ok("inventory.history", id=r["id"])
        assert [h["op"] for h in history] == ["add", "adjust", "set", "adjust", "adjust", "update", "adjust"]
        assert [h["revision"] for h in history] == list(range(1, 8))
        assert all(h["actor"] == "person:Alice" for h in history)
        assert [h["reason"] for h in history][:3] == ["added", "porch light", "counted the bin"]
        assert history[5]["data"]["note"] == "1/4 W, 5%" and history[5]["delta"] is None
        for n in range(5):
            await rig.ok("inventory.adjust", id=r["id"], delta=1, reason=f"restock {n}")
        got = await rig.ok("inventory.get", id=r["id"])
        assert got["changes_count"] == 12 and len(got["changes"]) == 10 and got["changes"][0]["reason"] == "restock 4"
        assert len((await rig.ok("inventory.get", id=r["id"], all=True))["changes"]) == 12

        # As an agent, the change names the agent.
        token = rig.hub.auth.mint("agent", user=rig.alice)
        by_agent = await rig.ok("inventory.adjust", token=token, id=r["id"], delta=-1, reason="agent used one")
        assert by_agent["change"]["actor"].startswith("agent:")
        rig.hub.close()
    run(body)


def test_low_list_and_inventory_low_fires_once_on_crossing(tmp_path):
    async def body():
        rig = await Rig(tmp_path).open().install()
        beans = await rig.ok("inventory.add", name="Black beans", quantity=6, unit="cans", tags=["pantry"],
                             location="pantry top shelf", low_at=2)
        rice = await rig.ok("inventory.add", name="Rice", quantity=1, unit="kg", tags=["pantry"], low_at=2)
        await rig.ok("inventory.add", name="PLA white", quantity=3, unit="spools", tags=["filament"])
        assert [i["name"] for i in await rig.ok("inventory.list", low=True)] == ["Rice"]       # added low: no event
        assert [i["name"] for i in await rig.ok("inventory.list", low=False)] == ["Black beans", "PLA white"]
        await rig.ok("inventory.adjust", id=beans["id"], delta=-3, reason="chili")            # 3: not yet
        assert rig.named("inventory.low") == []
        await rig.ok("inventory.adjust", id=beans["id"], delta=-1, reason="lunch")            # 2: crosses
        assert rig.named("inventory.low") == [{"id": beans["id"], "name": "Black beans", "quantity": 2,
                                               "unit": "cans", "low_at": 2, "tags": ["pantry"]}]
        await rig.ok("inventory.adjust", id=beans["id"], delta=-1, reason="still low")
        await rig.ok("inventory.adjust", id=beans["id"], set=0, reason="counted")
        await rig.ok("inventory.adjust", id=rice["id"], delta=-0.5, reason="dinner")
        assert len(rig.named("inventory.low")) == 1                                            # not again while low
        await rig.ok("inventory.adjust", id=beans["id"], delta=12, reason="shopping")
        await rig.ok("inventory.adjust", id=beans["id"], set=1, reason="counted")              # crosses again
        assert len(rig.named("inventory.low")) == 2
        assert [i["name"] for i in await rig.ok("inventory.list", low=True)] == ["Black beans", "Rice"]
        assert [i["name"] for i in await rig.ok("inventory.list", tag="Pantry")] == ["Black beans", "Rice"]
        assert [i["name"] for i in await rig.ok("inventory.list", location="pantry")] == ["Black beans"]
        assert [i["name"] for i in await rig.ok("inventory.list", order="-quantity", limit=2, offset=1)] == ["Black beans", "Rice"]
        await rig.refused("inventory.list", "bad_args", order="colour")
        rig.hub.close()
    run(body)


def test_expires_and_in_use_by_set_cleared_and_listed(tmp_path):
    async def body():
        rig = await Rig(tmp_path).open().install()
        milk = await rig.ok("inventory.add", name="Milk", quantity=1, unit="l", tags=["pantry"], expires="2026-12-24")
        eggs = await rig.ok("inventory.add", name="Eggs", quantity=12, tags=["pantry"], expires="2026-12-20")
        await rig.ok("inventory.add", name="Salt", quantity=1, unit="kg", tags=["pantry"])
        pi = await rig.ok("inventory.add", name="Raspberry Pi 4", quantity=1, tags=["parts"], in_use_by="kitchen display")
        await rig.ok("inventory.add", name="ESP32", quantity=4, tags=["parts"], in_use_by="Bake")
        assert milk["expires"] == "2026-12-24" and pi["in_use_by"] == "kitchen display"
        await rig.refused("inventory.add", "bad_args", name="Bread", expires="24/12/2026")
        await rig.refused("inventory.add", "bad_args", name="Bread", expires="2026-02-30")
        await rig.refused("inventory.list", "bad_args", expiring_before="soon")

        # expiring_before: on or before the date, soonest first; nothing without a date.
        assert [i["name"] for i in await rig.ok("inventory.list", expiring_before="2026-12-24")] == ["Eggs", "Milk"]
        assert [i["name"] for i in await rig.ok("inventory.list", expiring_before="2026-12-23")] == ["Eggs"]
        assert await rig.ok("inventory.list", expiring_before="2026-12-01") == []
        assert [i["name"] for i in await rig.ok("inventory.list", in_use_by="kitchen")] == ["Raspberry Pi 4"]
        assert [i["name"] for i in await rig.ok("inventory.list", in_use_by="bake")] == ["ESP32"]
        # Searchable.
        assert [i["name"] for i in await rig.ok("inventory.search", query="kitchen display")] == ["Raspberry Pi 4"]
        assert [i["name"] for i in await rig.ok("inventory.search", query="2026 12 20")] == ["Eggs"]

        # Set by update, then cleared with null; each kept in the change's data.
        up = await rig.ok("inventory.update", id=eggs["id"], revision=1, expires="2027-01-02", in_use_by="baking")
        assert (up["expires"], up["in_use_by"]) == ("2027-01-02", "baking")
        assert [i["name"] for i in await rig.ok("inventory.list", expiring_before="2026-12-31")] == ["Milk"]
        cleared = await rig.ok("inventory.update", id=eggs["id"], revision=2, expires=None, in_use_by=None)
        assert (cleared["expires"], cleared["in_use_by"]) == (None, None)
        await rig.ok("inventory.update", id=pi["id"], revision=1, in_use_by=None)
        assert await rig.ok("inventory.list", in_use_by="kitchen") == []
        assert await rig.ok("inventory.search", query="kitchen") == []
        data = [h["data"] for h in await rig.ok("inventory.history", id=eggs["id"])]
        assert [(d["expires"], d["in_use_by"]) for d in data] == [("2026-12-20", None), ("2027-01-02", "baking"), (None, None)]
        rig.hub.close()
    run(body)


def test_search_archive_names_as_ids_and_the_index_after_a_restart(tmp_path):
    async def body():
        rig = await Rig(tmp_path).open().install()
        a = await rig.ok("inventory.add", name="M3 screw", quantity=100, tags=["parts", "fasteners"], location="red box")
        b = await rig.ok("inventory.add", name="M3 screw", quantity=20, tags=["parts"], location="blue box")
        pla = await rig.ok("inventory.add", name="PLA black", quantity=750, unit="g", tags=["filament"],
                           location="dry box", note="Bambu basic")

        # search: every word, over name, tags, location and note.
        assert [i["name"] for i in await rig.ok("inventory.search", query="filament")] == ["PLA black"]
        assert [i["name"] for i in await rig.ok("inventory.search", query="bambu dry")] == ["PLA black"]
        assert [i["location"] for i in await rig.ok("inventory.search", query="m3 fasteners")] == ["red box"]
        assert await rig.ok("inventory.search", query="m3 nothing") == []
        await rig.refused("inventory.search", "bad_args", query="  ")

        # A name is an id when only one item has it; else refused, listing the matches.
        assert (await rig.ok("inventory.get", id="pla BLACK"))["id"] == pla["id"]
        assert (await rig.ok("inventory.get", id=pla["moniker"]))["id"] == pla["id"]
        msg = await rig.refused("inventory.get", "ambiguous", id="M3 screw")
        assert a["id"] in msg and b["id"] in msg and "red box" in msg

        # archive and restore, with the revision; an archived item leaves the name to the live one.
        gone = await rig.ok("inventory.archive", id=b["id"], revision=1)
        assert gone["archived"] and gone["revision"] == 2
        await rig.refused("inventory.archive", "changed", id=b["id"], revision=1, restore=True)
        assert (await rig.ok("inventory.get", id="m3 screw"))["id"] == a["id"]
        assert [i["id"] for i in await rig.ok("inventory.list", archived=True)] == [b["id"]]
        assert b["id"] not in [i["id"] for i in await rig.ok("inventory.list")]
        assert [i["location"] for i in await rig.ok("inventory.search", query="m3")] == ["red box"]
        # A twin added while it is archived blocks the restore, saying so.
        twin = await rig.ok("inventory.add", name="m3 screw", location="Blue box", quantity=5)
        await rig.refused("inventory.archive", "duplicate", id=b["id"], revision=2, restore=True)
        await rig.ok("inventory.archive", id=twin["id"], revision=1)
        back = await rig.ok("inventory.archive", id=b["id"], revision=2, restore=True)
        assert back["archived"] is None and back["revision"] == 3
        assert [h["op"] for h in await rig.ok("inventory.history", id=b["id"])] == ["add", "archive", "restore"]
        assert len(rig.named("inventory-item.archived")) == 2
        await rig.ok("inventory.adjust", id=pla["id"], delta=-120, reason="calibration cube")
        rig.hub.close()

        # Everything is read back from the records after a restart.
        rig.open()
        again = await rig.ok("inventory.get", id=pla["id"])
        assert again["quantity"] == 630 and again["revision"] == 2 and again["changes_count"] == 2
        assert again["changes"][0]["reason"] == "calibration cube"
        assert [i["name"] for i in await rig.ok("inventory.search", query="bambu")] == ["PLA black"]
        await rig.refused("inventory.get", "ambiguous", id="M3 screw")
        assert len(await rig.ok("inventory.history", id=b["id"])) == 3
        assert [i["id"] for i in await rig.ok("inventory.list", archived=True)] == [twin["id"]]
        await rig.refused("inventory.add", "duplicate", name="PLA black", location="dry box")
        rig.hub.close()
    run(body)
