"""Persistent jobs (Bake, 10 Dec): a job whose one call is kept running.

Started when the hub starts serving, when the job is made or un-paused, and again whenever its call
ends; after a failed run, after the worker link's own pause. Listed with the plugin and since when it
runs, paused, un-paused and deleted like any job (pausing ends the call), shipped by a plugin's
manifest, and harmless: the hub links a worker and serves calls beside one that always fails and one
that never returns."""

import asyncio
import json
import sys
import time
import types

import pytest

from helpers import Clock, eventually
from memory_link import connector
from rook_hub import Hub, HubError
from rook_hub.jobs import RETRY_FIRST, RETRY_MOST
from rook_worker import Cap, Worker

PROBE = '''
import asyncio
import persist_probe as probe


def setup(plugin):
    @plugin.cap("probe.hold", "Hold on until stopped.", {"type": "object"})
    async def hold(call, args):
        probe.now += 1
        probe.most = max(probe.most, probe.now)
        probe.starts.append(probe.version)
        try:
            await asyncio.Event().wait()
        finally:
            probe.now -= 1

    @plugin.cap("probe.fail", "Fail at once.", {"type": "object"})
    async def fail(call, args):
        probe.failed += 1
        raise RuntimeError("the far end is down")

    @plugin.cap("probe.quick", "Answer at once.", {"type": "object"})
    def quick(call, args):
        probe.quick += 1
        return {"ok": True}
'''


@pytest.fixture
def probe(tmp_path, monkeypatch):
    """The probe plugin's folder, and the state its loads share (old and new code alike)."""
    state = types.SimpleNamespace(now=0, most=0, starts=[], failed=0, quick=0, version="1")
    monkeypatch.setitem(sys.modules, "persist_probe", state)
    folder = tmp_path / "probe"
    folder.mkdir()
    (folder / "hub.py").write_text(PROBE)
    manifest(folder, [{"title": "Probe connection", "description": "Holds the probe's line open.",
                       "cap": "probe.hold"}])
    return folder, state


def manifest(folder, persistent_jobs, version="0.1.0"):
    (folder / "plugin.json").write_text(json.dumps({
        "name": "probe", "version": version, "hub": {"module": "hub.py"}, "persistent_jobs": persistent_jobs}))


def journal(hub, **where):
    rows = [dict(r) for r in hub._db.execute("SELECT * FROM journal ORDER BY id")]
    return [r for r in rows if all(r[k] == v for k, v in where.items())]


def ended_runs(hub, guid):
    return [r for r in journal(hub, kind="job", job=guid) if json.loads(r["result"]).get("type") != "running"]


def completions(hub, guid):
    found = [json.loads(r["result"]) for r in journal(hub, kind="event")]
    return [e for e in found if e["event"] in ("job.success", "job.fail") and e["payload"].get("job") == guid]


async def create(hub, user, title, cap, worker="hub"):
    reply = await hub.call("hub", "job.create", {"title": title, "match": {"event": "persistent"},
                                                 "call": {"worker": worker, "cap": cap}}, "a test", user=user)
    assert reply["type"] == "result", reply
    return reply["result"]["job"]


async def act(hub, user, cap, job):
    reply = await hub.call("hub", cap, {"job": job}, "a test", user=user)
    assert reply["type"] == "result", reply
    return reply["result"]


def test_shipped_by_a_plugin_listed_paused_resumed_deleted(tmp_path, probe):
    folder, state = probe

    async def go():
        hub = Hub(tmp_path / "hub")
        await hub.serve("127.0.0.1", 0)
        try:
            alice = hub.auth.create_user("Alice", "a password")["guid"]
            hub.plugins.install(folder, {"user": alice, "token": None})

            # The manifest's persistent job is there the moment the plugin is installed, the system
            # owner's, naming its plugin, and its call starts at the next tick.
            [job] = [j for j in (await act_list(hub, alice)) if j["call"]["cap"] == "probe.hold"]
            assert (job["title"], job["description"], job["match"], job["call"]["worker"], job["plugin"]) == (
                "Probe connection", "Holds the probe's line open.", {"event": "persistent", "payload": {}},
                "hub", "probe")
            assert job["owner"] == hub.auth._user(hub.auth.system)["moniker"]
            await eventually(lambda: state.now == 1)
            job = await running(hub, alice, job["moniker"])
            assert job["running"]["since"] and job["running"]["run"]
            [entry] = journal(hub, kind="job", job=job["guid"])
            assert entry["run"] == job["running"]["run"] and entry["cap"] == "probe.hold"
            assert entry["why"] == f"Job {job['moniker']} (Probe connection), kept running."

            # An event named "persistent" starts nothing.
            await hub.call("hub", "event.emit", {"name": "persistent"}, "a test", user=alice)
            await asyncio.sleep(1.5)
            assert len(state.starts) == 1 and state.most == 1

            # Pausing ends the call, naming who; it stays ended. Un-pausing starts it again.
            await act(hub, alice, "job.pause", job["moniker"])
            await eventually(lambda: state.now == 0)
            [stopped] = await eventually(lambda: ended_runs(hub, job["guid"]))
            reply = json.loads(stopped["result"])
            assert reply["code"] == "call_stopped" and "Alice" in reply["message"] and "job.pause" in reply["message"]
            assert [e["event"] for e in completions(hub, job["guid"])] == ["job.fail"]
            await asyncio.sleep(1.5)
            assert state.now == 0 and len(state.starts) == 1
            listed_job = await running(hub, alice, job["moniker"], wanted=False)
            assert listed_job["paused"] and listed_job["running"] is None
            await act(hub, alice, "job.unpause", job["moniker"])
            await eventually(lambda: state.now == 1)
            again = await running(hub, alice, job["moniker"])
            assert again["running"]["run"] != job["running"]["run"]

            # job.cancel on the kept run is a restart: it ends and starts again.
            await hub.call("hub", "job.cancel", {"run": again["running"]["run"]}, "a test", user=alice)
            await eventually(lambda: len(state.starts) == 3 and state.now == 1, timeout=5)
            assert state.most == 1

            # Deleting ends the call for good.
            await act(hub, alice, "job.delete", job["moniker"])
            await eventually(lambda: state.now == 0)
            await asyncio.sleep(1.5)
            assert state.now == 0 and len(state.starts) == 3
            assert job["guid"] not in hub.events.kept
        finally:
            await hub.stop_serving()
            hub.close()
    asyncio.run(go())


async def act_list(hub, user):
    reply = await hub.call("hub", "job.list", {}, "a test", user=user)
    return reply["result"]["jobs"]


async def running(hub, user, moniker, wanted=True):
    """The job as job.list gives it, once its call is (or is not) running."""
    async def check():
        [job] = [j for j in await act_list(hub, user) if j["moniker"] == moniker]
        return job if bool(job["running"]) == wanted else None
    async with asyncio.timeout(5):
        while (job := await check()) is None:
            await asyncio.sleep(0.05)
    return job


def test_reinstalling_ends_the_old_call_before_the_new_one_starts(tmp_path, probe):
    folder, state = probe

    async def go():
        hub = Hub(tmp_path / "hub")
        await hub.serve("127.0.0.1", 0)
        try:
            alice = hub.auth.create_user("Alice", "a password")["guid"]
            hub.plugins.install(folder, {"user": alice, "token": None})
            await eventually(lambda: state.now == 1)
            state.version = "2"
            manifest(folder, [{"title": "Probe connection", "cap": "probe.hold"}], version="0.2.0")
            hub.plugins.install(folder, {"user": alice, "token": None})
            await eventually(lambda: state.starts == ["1", "2"] and state.now == 1)
            assert state.most == 1                      # never two at once
            jobs = [j for j in await act_list(hub, alice) if j["call"]["cap"] == "probe.hold"]
            assert len(jobs) == 1                       # installing again makes no second job
            [old] = ended_runs(hub, jobs[0]["guid"])
            assert "installed again" in json.loads(old["result"])["message"]

            # A job deleted stays deleted until the plugin is installed again.
            await act(hub, alice, "job.delete", jobs[0]["moniker"])
            await eventually(lambda: state.now == 0)
            assert not [j for j in await act_list(hub, alice) if j["call"]["cap"] == "probe.hold"]
            hub.plugins.install(folder, {"user": alice, "token": None})
            await eventually(lambda: state.now == 1)
        finally:
            await hub.stop_serving()
            hub.close()
    asyncio.run(go())


@pytest.mark.parametrize("shipped", [
    [{"title": "x", "cap": "other.cap"}],          # not one of its own hub caps
    [{"cap": "probe.hold"}],                       # no title
    [{"title": "x", "cap": "probe.hold", "args": []}],
    {"title": "x", "cap": "probe.hold"},           # not a list
])
def test_a_bad_persistent_jobs_entry_refuses_the_install(tmp_path, probe, shipped):
    folder, state = probe
    manifest(folder, shipped)
    hub = Hub(tmp_path / "hub")
    try:
        with pytest.raises(HubError) as refused:
            hub.plugins.install(folder, None)
        assert refused.value.message["code"] == "bad_manifest" and refused.value.message["next"]
        assert "probe" not in hub.plugins.loaded and not hub._db.execute(
            "SELECT 1 FROM jobs WHERE event = 'persistent'").fetchone()
    finally:
        hub.close()


def test_a_failed_run_starts_again_after_the_worker_links_pause(tmp_path, probe):
    # 0.5 s, doubling while runs fail in a row, to 30 s; one job entry and one job.fail per run.
    folder, state = probe
    manifest(folder, [])
    clock = Clock(time.time())

    async def go():
        hub = Hub(tmp_path / "hub", clock=clock)
        hub.plugins.install(folder, None)
        await hub.serve("127.0.0.1", 0)
        try:
            alice = hub.auth.create_user("Alice", "a password")["guid"]
            job = await create(hub, alice, "flaky line", "probe.fail")
            hub.events.tick()
            await eventually(lambda: len(ended_runs(hub, job["guid"])) == 1)
            waits = [RETRY_FIRST]
            while waits[-1] < RETRY_MOST:
                waits.append(min(waits[-1] * 2, RETRY_MOST))
            waits.append(RETRY_MOST)
            for n, wait in enumerate(waits, start=2):
                await eventually(lambda: hub.events.kept[job["guid"]]["run"] is None)
                clock.advance(wait - 0.01)
                hub.events.tick()
                await asyncio.sleep(0.05)
                assert len(ended_runs(hub, job["guid"])) == n - 1, wait     # not yet
                clock.advance(0.01)
                hub.events.tick()
                await eventually(lambda: len(ended_runs(hub, job["guid"])) == n)
            runs = ended_runs(hub, job["guid"])
            assert all(json.loads(r["result"])["code"] == "plugin_failed" for r in runs)
            assert len({r["run"] for r in runs}) == len(runs) == state.failed
            await eventually(lambda: len(completions(hub, job["guid"])) == len(runs))
            assert {e["event"] for e in completions(hub, job["guid"])} == {"job.fail"}

            # A run that went well starts again at the next tick, and the pause starts over.
            reply = await hub.call("hub", "job.update", {"job": job["moniker"], "call": {"worker": "hub",
                                                         "cap": "probe.quick"}}, "a test", user=alice)
            assert reply["type"] == "result"
            await eventually(lambda: hub.events.kept[job["guid"]]["run"] is None)
            clock.advance(RETRY_MOST)
            hub.events.tick()
            await eventually(lambda: state.quick == 1 and hub.events.kept[job["guid"]]["run"] is None)
            assert hub.events.kept[job["guid"]]["wait"] == 0
            hub.events.tick()
            await eventually(lambda: state.quick == 2)
        finally:
            await hub.stop_serving()
            hub.close()
    asyncio.run(go())


def test_the_hub_links_and_serves_beside_one_that_fails_and_one_that_never_returns(tmp_path, probe):
    folder, state = probe
    manifest(folder, [{"title": "Hangs", "cap": "probe.hold"}, {"title": "Always fails", "cap": "probe.fail"}])

    async def go():
        hub = Hub(tmp_path / "hub")
        hub.plugins.install(folder, None)
        started = time.monotonic()
        host, port = await hub.serve("127.0.0.1", 0)
        assert time.monotonic() - started < 5         # start does not wait on them
        worker = None
        try:
            alice = hub.auth.create_user("Alice", "a password")["guid"]
            await eventually(lambda: state.now == 1 and state.failed >= 2)

            async def echo(args):
                return args

            worker = Worker(tmp_path / "w", f"http://{host}:{port}", connector(hub), name="box",
                            caps={"demo.echo": Cap("Echo.", {}, echo)}, macs=[], knock_every=0.02)
            task = asyncio.create_task(worker.run())
            await eventually(hub.list_pending)
            moniker = hub.approve(worker.key, user=alice)["moniker"]
            await eventually(lambda: hub.get_worker(moniker)["online"])
            for n in range(5):
                began = time.monotonic()
                reply = await hub.call(moniker, "demo.echo", {"n": n}, "a test", user=alice)
                assert reply["result"] == {"n": n}
                reply = await hub.call("hub", "job.list", {}, "a test", user=alice)
                assert reply["type"] == "result"
                assert time.monotonic() - began < 1
            assert state.now == 1                       # still hanging, alone
            fails = [j for j in await act_list(hub, alice) if j["call"]["cap"] == "probe.fail"][0]
            assert fails["running"] is None or fails["running"]["since"]
            assert len(ended_runs(hub, fails["guid"])) == state.failed or \
                len(ended_runs(hub, fails["guid"])) == state.failed - 1      # one may be ending now
        finally:
            if worker is not None:
                worker.stop()
                await asyncio.wait_for(task, 10)
            began = time.monotonic()
            await hub.stop_serving()
            assert time.monotonic() - began < 5         # stopping does not wait on them either
            assert state.now == 0
            hub.close()
    asyncio.run(go())
