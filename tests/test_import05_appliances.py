"""The cutover import of the live hub's TVs (brief G4): copy_live.py and import05.py, as the steward runs them,
on a made-up live hub (tests/test_import05.py's, with appliances added) into a scratch hub with a real worker.

The live hub has the office TV (its delegate is the 0.5 net worker rig-net, which does not move: the worker of
its machine, rig, carries it here), the bedroom TV (delegate rig itself), and a Bishop window appliance (no
such appliance plugin here). Its vault holds the office TV's pairing key; its tv plugin learned the office
TV's MACs. Its remote-button job presses ENTER on office-tv.

After the import the remote's job, fired by a remote.button event, presses the key on the fake webOS TV (the
one of tests/test_tv_appliances.py, on localhost) through rig, presenting the key paired on 0.5: the TV
accepts no other and shows no prompt. Every value here is made up, and the key is never printed or reported."""

import asyncio
import base64
import json
import sqlite3

import nacl.hash
import nacl.secret
from nacl.encoding import RawEncoder
from websockets.asyncio.server import serve

from helpers import eventually
from memory_link import connector
from rook_hub import Hub, devices as hub_devices
from rook_worker import Worker
from test_import05 import COPY, IMPORT, T0, make_live, run, snapshot
from test_import05 import counts as _counts
from test_tv_appliances import FakeTV

OFFICE_KEY = "made-up-office-tv-key-paired-on-0.5"
RIG, RIG_NET, BISHOP = "1" * 32, "2" * 32, "3" * 32


def counts(stdout):
    """test_import05's counts, from the count lines alone (a note can have "live" where a count line does)."""
    return _counts("\n".join(line for line in stdout.splitlines() if not line.lstrip().startswith("- ")))


def add_live_secret(live, name, value):
    """Seal one more secret into the made-up live vault, as 0.5 seals it."""
    seed = bytes.fromhex((live / "data" / "keys" / "root.key").read_text())
    root = nacl.secret.SecretBox(nacl.hash.blake2b(b"", key=seed, person=b"rook-vault-v1", digest_size=32,
                                                   encoder=RawEncoder))
    db = sqlite3.connect(live / "data" / "vault.db")
    box = nacl.secret.SecretBox(root.decrypt(db.execute("SELECT box FROM wraps WHERE kind = 'root'").fetchone()[0]))
    db.execute("INSERT INTO secrets VALUES (?, ?, '', ?, ?, 'person:bake')", (name, box.encrypt(value.encode()), T0, T0))
    db.commit()
    db.close()


def add_live_appliances(live, tv_port):
    data = live / "data"
    add_live_secret(live, "appliance.office-tv.client_key", OFFICE_KEY)
    (data / "workers.json").write_text(json.dumps([
        {"id": RIG, "name": "rig", "band": "b", "key": "ed25519:" + base64.b64encode(b"r" * 32).decode()},
        {"id": RIG_NET, "name": "rig-net", "band": "b", "key": None},
        {"id": BISHOP, "name": "rig-bishop", "band": "b", "key": None}]))
    (data / "appliances.json").write_text(json.dumps([
        {"name": "office-tv", "plugin": "tv", "delegates": [RIG_NET], "host": "127.0.0.1", "port": tv_port,
         "settings": {"mac": "AA:BB:CC:DD:EE:03", "client_key": "appliance.office-tv.client_key"},
         "added": T0, "added_by": "person:bake"},
        {"name": "bedroom-tv", "plugin": "tv", "delegates": [RIG], "host": "127.0.0.1", "port": 1,
         "settings": {"client_key": "appliance.bedroom-tv.client_key"}, "added": T0 + 1, "added_by": "person:bake"},
        {"name": "rig-apps", "plugin": "window", "delegates": [BISHOP], "settings": {}, "added": T0 + 2,
         "added_by": "person:bake"}]))
    (data / "plugins" / "tv").mkdir(parents=True)
    (data / "plugins" / "tv" / "macs.json").write_text(json.dumps({"office-tv": ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"]}))


def test_the_tvs_come_over_with_their_keys_and_the_remote_jobs_drive_them(tmp_path):
    asyncio.run(scenario(tmp_path))


async def scenario(tmp_path):
    tv = FakeTV()
    tv.keys, tv.prompt = {OFFICE_KEY}, "ignore"       # only the key paired on 0.5 opens it; nobody is at the TV
    server = await serve(tv.handler, "127.0.0.1", 0)
    tv.port = server.sockets[0].getsockname()[1]
    live, data, key, out = tmp_path / "live", tmp_path / "hub", tmp_path / "vault.key", tmp_path / "out"
    make_live(live)
    add_live_appliances(live, tv.port)

    async def up():
        """The new hub serving, and the worker rig (moved from the live hub) linked, with tv.drive."""
        hub = Hub(data, vault_key_file=key)
        host, port = await hub.serve("127.0.0.1", 0)
        users = {u["name"]: u["guid"] for u in hub.auth.list_users()}
        bake = users.get("bake") or hub.auth.create_user("bake", "a password")["guid"]
        rig = Worker(tmp_path / "rig", f"http://{host}:{port}", connector(hub), name="rig", macs=[], knock_every=0.02)
        task = asyncio.create_task(rig.run())
        if rig.identity is None:
            await eventually(lambda: any(k["key"] == rig.key for k in hub.list_pending()))
            hub.approve(rig.key, user=bake)
        await eventually(lambda: rig.identity and rig.identity["guid"] in hub._links)
        await eventually(lambda: "tv.drive" in {c["name"] for c in hub.get_worker(rig.identity["guid"])["caps"]},
                         timeout=10)

        async def down():
            rig.stop()
            await task
            await hub.stop_serving()
            hub.close()
        return hub, bake, rig, down

    try:
        hub, bake, rig, down = await up()
        await down()

        # The copy for testing (no keys: the TVs' key settings are hidden) gives the dry run its answer.
        run(COPY, "--hub", live, "--to", tmp_path / "copy")
        assert json.loads((tmp_path / "copy" / "data" / "plugins" / "tv" / "macs.json").read_text())["office-tv"]
        base = ["--data", data, "--vault-key", key]
        before = snapshot(data)
        dry = run(IMPORT, "--live", tmp_path / "copy", *base)
        assert snapshot(data) == before                                  # a dry run writes nothing
        seen = counts(dry)
        assert seen[("appliance", "appliances")] == (3, 2, 0)
        assert seen[("tv", "learned-macs")] == (1, 1, 0)
        assert seen[("jobs", "jobs")] == (9, 3, 0)                       # on-button too: office-tv will be here; not the assistant's two (agent.chat.send, remote-voice.hear)
        assert "appliance office-tv (tv): pinned to rig" in dry and "rig-net stays on 0.5" in dry
        assert "appliance.office-tv.client_key in the live vault" in dry
        assert "appliance.bedroom-tv.client_key NOT in the live vault" in dry      # never paired on the made-up hub
        assert "Rook Core has no window appliance plugin" in dry
        assert "worker office-tv is not on this hub yet" not in dry

        # The steward's copy, with the keys: the import itself.
        run(COPY, "--hub", live, "--to", tmp_path / "keys-copy", "--keys")
        first = run(IMPORT, "--live", tmp_path / "keys-copy", *base, "--apply", "--out", out)
        assert counts(first)[("appliance", "appliances")] == (3, 2, 0)
        assert counts(first)[("jobs", "jobs")] == (9, 3, 0)
        assert OFFICE_KEY not in first and OFFICE_KEY not in dry
        for path in out.iterdir():
            assert OFFICE_KEY not in path.read_text()
        report = json.loads((out / "report.json").read_text())
        listed = {a["name"]: a for a in report["steps"]["appliance"]["appliances_listed"]}
        assert listed["office-tv"]["jobs"] == 1 and listed["rig-apps"]["state"] == "not imported"
        again = run(IMPORT, "--live", tmp_path / "keys-copy", *base, "--apply", "--out", out)
        assert all(new == 0 for _, new, _ in counts(again).values()), again

        hub, bake, rig, down = await up()
        try:
            devices = {d["name"]: d for d in hub_devices.list_devices(hub)}
            office = devices["office-tv"]
            assert office["route"] == {"kind": "pinned", "via": rig.identity["moniker"]} and office["owner"] == bake
            row = hub_devices.find(hub, office["guid"])
            config = json.loads(row["config"])
            assert config["client_key"] == "secret:appliance.office-tv.client_key" and OFFICE_KEY not in row["config"]
            assert config["mac"] == "AA:BB:CC:DD:EE:03" and config["port"] == tv.port
            learned = json.loads((data / "plugin-data" / "tv" / "macs.json").read_text())
            assert learned == {office["guid"]: ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"]}
            [job] = [j for j in hub._db.execute("SELECT * FROM jobs WHERE title = 'on-button'")]
            assert job["worker"] in (office["guid"], office["moniker"]) and job["cap"] == "tv.hid.key"
            listed = (await hub.call("hub", "appliance.list", {}, "the TVs", user=bake))["result"]["appliances"]
            assert [a["name"] for a in listed] == ["bedroom-tv", "office-tv"]

            # The remote's button: the job presses ENTER on the office TV, through rig, with the 0.5 key.
            hub.events.emit("remote.button", {"button": "ok", "action": "press", "target": "tv"}, user=bake)
            await eventually(lambda: "type:button\nname:ENTER\n\n" in tv.buttons, timeout=10)
            assert not [r for r in hub._db.execute("SELECT result FROM journal") if r[0] and OFFICE_KEY in r[0]]
        finally:
            await down()
    finally:
        server.close()
