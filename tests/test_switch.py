"""A worker moves itself to the version its hub wants, and back (brief M2; rook_switch.py, updates.py),
as real processes on localhost. The other version is a stand-in for the live 0.5 worker: a `start` that
writes down what it was given and, told to, starts the version that was left. The real 0.5 worker moving
both ways is in the pull request's proof. Nothing here needs the network: `prepare` is not run."""

import asyncio
import base64
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tarfile

import aiohttp
import aiohttp.web

import rook_build
import rook_switch
import rook_worker
from helpers import Clock, link_fields
from nacl.signing import SigningKey
from rook_hub import Hub
from test_first_run import ROOT, Started
from test_worker_start import NAME, WorkerStarted, approve, ask, pending, set_up, worker_row

OWN = rook_switch.own_version()

# The other version: it says who it is and what it was given, then waits to be told to go back, as the
# live worker does when its hub wants the new version.
OTHER = """#!/bin/sh
env > "$ROOK_VERSIONS/../other.env"
echo $$ > "$ROOK_VERSIONS/../other.pid"
while [ ! -e "$ROOK_VERSIONS/../back" ]; do sleep 0.1; done
echo {own} > "$ROOK_VERSIONS/current"
exec "$ROOK_VERSIONS/{own}/start"
"""


async def cap(client, base, name, args, worker="hub"):
    return (await ask(client, "POST", base + "/api/call", {"worker": worker, "cap": name, "args": args, "why": "a test"}))[1]


async def get(client, url):
    async with client.get(url) as response:
        return response.status, await response.read()


def a_tar(path, start):
    with tarfile.open(path, "w:gz") as tar:
        entry = tarfile.TarInfo("start")
        entry.size, entry.mode = len(start), 0o755
        tar.addfile(entry, io.BytesIO(start.encode()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def there(path, timeout=20):
    async with asyncio.timeout(timeout):
        while not (path.exists() and path.read_text().strip()):
            await asyncio.sleep(0.05)
    return path.read_text()


def test_the_hub_says_what_it_wants_and_serves_it(tmp_path):
    asyncio.run(the_hub(tmp_path))


async def the_hub(tmp_path):
    async with Started(tmp_path / "data", tmp_path / "vault.key") as hub:
        client = await set_up(hub)
        try:
            # Nothing is wanted until someone says so; no token is needed to ask.
            async with aiohttp.ClientSession() as anyone:
                assert await get(anyone, hub.base + "/worker/version") == (200, b"{}")
                reply = await cap(client, hub.base, "setting.set", {"key": "worker", "value": "this"})
                wanted = reply["result"]["value"]
                assert wanted["version"] == OWN and wanted["url"] == f"/worker/{OWN}.tar.gz"
                async with anyone.get(hub.base + "/worker/version") as response:
                    assert await response.json() == wanted and response.headers["Cache-Control"] == "no-store"
                status, body = await get(anyone, hub.base + wanted["url"])
                assert status == 200 and hashlib.sha256(body).hexdigest() == wanted["sha256"]
                assert (await get(anyone, hub.base + "/worker/other.tar.gz"))[0] == 404
                assert (await get(anyone, hub.base + "/worker/..%2fhub.db.tar.gz"))[0] == 404

            # The artefact is a version folder: start and prepare at its top, runnable, and its source, which
            # is the same build.
            with tarfile.open(fileobj=io.BytesIO(body)) as tar:
                tar.extractall(tmp_path / "unpacked", filter="data")
            for script in ("start", "prepare"):
                assert os.access(tmp_path / "unpacked" / script, os.X_OK)
            assert rook_build.version(tmp_path / "unpacked" / "src") == OWN

            listed = (await cap(client, hub.base, "setting.list", {}))["result"]["settings"]
            assert next(s for s in listed if s["key"] == "worker" and s["section"] == "hub")["value"] == wanted
            elsewhere = {"version": "0.5", "url": "", "sha256": ""}
            assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": elsewhere}))["result"]["value"] == elsewhere
            assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": OWN}))["result"]["value"] == wanted
            for bad in ("9.9", {"version": "../x"}, 5):
                assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": bad}))["type"] == "error"
            assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": ""}))["result"]["value"] == {}
            assert await get(client, hub.base + "/worker/version") == (200, b"{}")
        finally:
            await client.close()


def test_a_linked_worker_moves_to_the_version_its_hub_wants_and_back(tmp_path):
    asyncio.run(there_and_back(tmp_path))


async def there_and_back(tmp_path):
    home = tmp_path / "home"
    state = home / ".rook-worker"
    worker = None
    async with Started(tmp_path / "data", tmp_path / "vault.key") as hub:
        client = await set_up(hub)
        try:
            worker = await WorkerStarted(home, hub.base).start()
            await worker.said("Waiting for approval")
            _, moniker = await approve(client, hub, worker)
            assert (await worker_row(client, hub.base, moniker))["facts"]["version"] == OWN    # its build, not a constant
            await cap(client, hub.base, "worker.interval", {"worker": moniker, "seconds": 1})

            # A version that cannot be had, or is not what the hub said: said, and nothing changes.
            await cap(client, hub.base, "setting.set", {"key": "worker", "value": {"version": "0.5"}})
            assert "0.5" in await worker.said("The hub wants worker version 0.5 (this is") and "no download" in worker.lines[-1]
            sha = a_tar(tmp_path / "other.tar.gz", OTHER.format(own=OWN))
            kept = tmp_path / "data" / "worker"
            kept.mkdir()
            (kept / "0.5.tar.gz").write_bytes((tmp_path / "other.tar.gz").read_bytes())
            await cap(client, hub.base, "setting.set", {"key": "worker", "value": {
                "version": "0.5", "url": "/worker/0.5.tar.gz", "sha256": "0" * 64}})
            async with asyncio.timeout(20):
                while not any("has sha256" in line for line in worker.lines):
                    await asyncio.sleep(0.05)
            assert not (state / "versions" / "0.5").exists() and not (state / "versions" / "current").exists()

            # The real thing: the same process becomes the other version, given all it needs.
            reply = await cap(client, hub.base, "setting.set", {"key": "worker", "value": "0.5"})
            assert reply["result"]["value"] == {"version": "0.5", "url": "/worker/0.5.tar.gz", "sha256": sha}
            assert int(await there(state / "other.pid")) == worker.process.pid
            given = dict(line.split("=", 1) for line in (state / "other.env").read_text().splitlines() if "=" in line)
            assert given["ROOK_HUB_URL"] == hub.base and given["ROOK_NAME"] == NAME
            assert given["ROOK_KEY"] == str(state / "key") and given["ROOK_STATE"] == str(state)
            assert given["ROOK_VERSIONS"] == str(state / "versions")
            assert (state / "versions" / "current").read_text() == "0.5\n"
            assert os.access(state / "versions" / OWN / "start", os.X_OK)

            # And back: the version left is started again, still the same process, with the same key and identity.
            await cap(client, hub.base, "setting.set", {"key": "worker", "value": ""})
            worker.lines.clear()
            (state / "back").touch()
            await worker.said(f"Linked to {hub.base} as {moniker}.")
            assert (await worker_row(client, hub.base, moniker))["online"] and await pending(client, hub.base) == []
            environ = pathlib.Path(f"/proc/{worker.process.pid}/environ").read_bytes()
            assert b"ROOK_KEY" not in environ and b"ROOK_VERSIONS" not in environ
        finally:
            await client.close()
            if worker:
                worker.kill()


def test_a_worker_that_cannot_link_asks_for_the_version_and_moves(tmp_path):
    asyncio.run(link_fails(tmp_path))


async def link_fails(tmp_path):
    """The address is now a hub that does not speak this worker's link, as the live hub does not: the
    worker, approved before or still knocking, asks for the version there."""
    sha = a_tar(tmp_path / "other.tar.gz", OTHER.format(own=OWN))

    async def answer(request):
        if request.path == "/worker/version":
            return aiohttp.web.json_response({"version": "0.5", "url": "/get", "sha256": sha})
        if request.path == "/get":
            return aiohttp.web.FileResponse(tmp_path / "other.tar.gz")
        return aiohttp.web.json_response({"error": "denied: no token"}, status=401)

    app = aiohttp.web.Application()
    app.router.add_route("*", "/{path:.*}", answer)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = "http://127.0.0.1:%d" % runner.addresses[0][1]
    workers = []
    try:
        for name in ("knocking", "approved"):
            state = tmp_path / name / ".rook-worker"
            if name == "approved":
                state.mkdir(parents=True)
                hub_key = SigningKey.generate().verify_key.encode().hex()
                (state / "identity.json").write_text(json.dumps({"guid": "g", "moniker": "a-b-c", "signature": "", "hub_key": hub_key}))
            worker = await WorkerStarted(tmp_path / name, base).start()
            workers.append(worker)
            assert int(await there(state / "other.pid")) == worker.process.pid
    finally:
        for worker in workers:
            worker.kill()
            await worker.process.wait()
        await runner.cleanup()


def a_switch(tmp_path, monkeypatch, wanted):
    switch = rook_switch.Switch("http://127.0.0.1:9", tmp_path / "versions", OWN, tmp_path / "state", "forge")
    monkeypatch.setattr(switch, "wanted", lambda: wanted)
    return switch


def test_a_start_is_for_the_version_the_machine_is_on(tmp_path, monkeypatch):
    versions = tmp_path / "versions"
    (versions / "other").mkdir(parents=True)
    (versions / "other" / "start").touch()
    switch = a_switch(tmp_path, monkeypatch, None)
    assert not switch.elsewhere()                                # no current: the core the unit starts
    (versions / "current").write_text("gone\n")
    assert not switch.elsewhere()                                # its start is not on the disk
    (versions / "current").write_text("other\n")
    assert switch.elsewhere() and switch.next == "other"         # also when the hub cannot be asked
    back = a_switch(tmp_path, monkeypatch, {"version": OWN, "url": "", "sha256": ""})
    assert not back.elsewhere() and back.moved                   # the hub wants this one again: a bad version is left
    (versions / "current").write_text(OWN + "\n")
    assert not switch.elsewhere()


def test_a_worker_with_no_switch_ignores_the_wanted_version(tmp_path):
    worker = rook_worker.Worker(tmp_path, "http://127.0.0.1:9", name="phone", macs=[])
    assert worker.switch is None and worker.heartbeat()["facts"]["version"] == rook_worker.VERSION
    assert asyncio.run(worker._look()) is False


def test_start_takes_the_key_it_is_given_once_and_owner_only(tmp_path):
    """core/linux/start with a python that writes down how it was run."""
    folder, versions = tmp_path / "v", tmp_path / "versions"
    (folder / "venv" / "bin").mkdir(parents=True)
    versions.mkdir()
    (folder / "start").write_bytes((ROOT / "core" / "linux" / "start").read_bytes())
    python = folder / "venv" / "bin" / "python"
    python.write_text('#!/bin/sh\necho "$*"\necho "PYTHONPATH=$PYTHONPATH"\nenv | grep ^ROOK_ || true\n')
    (tmp_path / "worker.key").write_text("ab" * 32 + "\n")
    for p in (folder / "start", python):
        p.chmod(0o755)
    env = dict(os.environ, ROOK_HUB_URL="https://hub.example", ROOK_KEY=str(tmp_path / "worker.key"), ROOK_NAME="my machine",
               ROOK_VERSIONS=str(versions))
    env.pop("ROOK_STATE", None)
    out = subprocess.run([str(folder / "start")], env=env, capture_output=True, text=True, check=True).stdout.splitlines()
    state = versions / ".state"
    assert out == [f"-m rook_worker https://hub.example --state {state} --versions {versions} --name my machine",
                   f"PYTHONPATH={folder}/src/protocol/python:{folder}/src/core/python"]
    assert (state / "key").read_text() == "ab" * 32 + "\n" and stat.S_IMODE((state / "key").stat().st_mode) == 0o600
    (tmp_path / "worker.key").write_text("cd" * 32)
    subprocess.run([str(folder / "start")], env=env, capture_output=True, check=True)
    assert (state / "key").read_text() == "ab" * 32 + "\n"


def test_a_key_put_there_before_its_first_knock_takes_the_knocks_link_key(tmp_path):
    hub = Hub(tmp_path / "hub", clock=Clock())
    alice = hub.auth.create_user("Alice", "a password")
    signing = SigningKey.generate()
    knock = {"type": "knock", "protocol": 1, "name": "forge", "key": signing.verify_key.encode().hex(), "macs": [],
             "caps": [], **link_fields(signing)}
    hub.knock(knock)
    hub.approve(knock["key"], user=alice["guid"])
    hub._db.execute("UPDATE keys SET link_key = NULL")
    assert hub.knock(knock)["status"] == "approved"
    assert hub._db.execute("SELECT link_key FROM keys").fetchone()[0] == knock["link_key"]
    other = dict(knock, **link_fields(signing))
    assert hub.knock(other)["status"] == "approved"              # one it has is never replaced by a knock
    assert hub._db.execute("SELECT link_key FROM keys").fetchone()[0] == knock["link_key"]
    hub.close()


def test_a_watching_sweep_outlives_a_request_that_never_returns(tmp_path):
    """Brief M4: at the first flip test the watching sweep sat in one request for 20 minutes and printed
    nothing. Here the hub's first answer never comes and its second is a 500: the sweep says so, looks
    again, approves both workers as they knock, and its log shows a line a beat while it waits."""
    asyncio.run(stalled_sweep(tmp_path))


async def stalled_sweep(tmp_path):
    hub = Hub(tmp_path / "hub", clock=Clock())
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")
    signing = {name: SigningKey.generate() for name in ("forge", "anvil", "stranger")}
    keys = {name: s.verify_key.encode().hex() for name, s in signing.items()}

    def knock(name):
        hub.knock({"type": "knock", "protocol": 1, "name": name, "key": keys[name], "macs": [], "caps": [],
                   **link_fields(signing[name])})
    knock("forge")
    knock("stranger")
    (tmp_path / "workers.json").write_text(json.dumps(
        [{"name": n, "key": "ed25519:" + base64.b64encode(bytes.fromhex(keys[n])).decode()} for n in ("forge", "anvil")]))
    seen, never = [], asyncio.Event()

    async def front(request):           # the hub, as reached through a path that fails twice
        seen.append(request.path)
        if len(seen) == 1:
            await never.wait()          # no answer, ever
        if len(seen) == 2:
            return aiohttp.web.Response(status=500, text="the edge had a bad moment")
        async with aiohttp.ClientSession() as session, session.post(
                f"http://{host}:{port}{request.path}", data=await request.read(), headers=request.headers) as r:
            return aiohttp.web.Response(body=await r.read(), status=r.status, content_type=r.content_type)
    app = aiohttp.web.Application()
    app.router.add_post("/mcp", front)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    front_port = site._server.sockets[0].getsockname()[1]
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "deploy" / "move" / "approve_moved.py"), f"http://127.0.0.1:{front_port}",
        "--workers", str(tmp_path / "workers.json"), "--watch", "--every", "0.2", "--timeout", "1", "--beat", "1",
        env=dict(os.environ, ROOK_TOKEN=hub.auth.mint("agent", user=alice["guid"])),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    for _ in range(200):
        if [w["name"] for w in hub.list_workers()] == ["forge"]:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(1.5)            # a beat with nothing new
    knock("anvil")
    out = (await asyncio.wait_for(process.communicate(), 60))[0].decode()
    assert process.returncode == 0, out
    lines = [line.split(" ", 1) for line in out.splitlines()]
    assert all(len(t) == 9 and t.endswith("Z") for t, _ in lines), out
    said = [text for _, text in lines]
    events = [t for t in said if not t.startswith("watching: ")]
    assert events[0].startswith("no good answer from the hub: TimeoutError: timed out; looking again"), out
    assert events[1].startswith("no good answer from the hub: HTTPError: HTTP Error 500"), out
    assert any(t.startswith("approved forge ") for t in said) and any(t.startswith("approved anvil ") for t in said)
    assert "knocking: stranger (not in the file). approved: forge. not here yet: 1" in said, out
    assert any(t.startswith("watching: 1 of the file's 2 approved by this sweep, last answer from the hub ")
               for t in said), out
    assert said[-1] == "2 approved now; not here yet: none"
    assert sorted(w["name"] for w in hub.list_workers()) == ["anvil", "forge"]
    assert [k["name"] for k in hub.list_pending()] == ["stranger"]
    never.set()
    await runner.cleanup()
    await hub.stop_serving()
    hub.close()


def test_the_sweep_approves_the_live_hubs_workers_and_no_one_else(tmp_path):
    asyncio.run(sweep(tmp_path))


async def sweep(tmp_path):
    hub = Hub(tmp_path / "hub", clock=Clock())
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")
    keys = {}
    for name in ("forge", "anvil", "stranger"):
        signing = SigningKey.generate()
        keys[name] = signing.verify_key.encode().hex()
        if name != "anvil":
            hub.knock({"type": "knock", "protocol": 1, "name": name, "key": keys[name], "macs": [], "caps": [], **link_fields(signing)})
    (tmp_path / "workers.json").write_text(json.dumps(
        [{"id": "1", "name": "forge", "key": "ed25519:" + base64.b64encode(bytes.fromhex(keys["forge"])).decode()},
         {"id": "2", "name": "anvil", "key": keys["anvil"]},
         {"id": "3", "name": "old", "key": None}]))
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "deploy" / "move" / "approve_moved.py"), f"http://{host}:{port}", "--workers",
        str(tmp_path / "workers.json"), env=dict(os.environ, ROOK_TOKEN=hub.auth.mint("agent", user=alice["guid"])),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out = (await process.communicate())[0].decode()
    assert process.returncode == 0, out
    assert "approved forge" in out and f"left knocking: stranger {keys['stranger']}" in out
    assert out.splitlines()[-1].split(" ", 1)[1] == "1 approved now; not here yet: anvil"
    assert [w["name"] for w in hub.list_workers()] == ["forge"] and hub.list_workers()[0]["owner"] == alice["guid"]
    assert [k["name"] for k in hub.list_pending()] == ["stranger"]
    await hub.stop_serving()
    hub.close()
