"""What reads or rewrites a lot of the database leaves the event loop free: the loop serves every
worker's link, and a link it leaves unanswered for 15 seconds is dropped by both ends."""

import asyncio
import json
import threading
import time
import types

from rook_hub import Hub, door, history, journal

from test_history_rollup import HOUR, MINUTE, START, Box, Clock, roll_up


def test_the_loop_runs_while_the_journal_is_read(tmp_path, monkeypatch):
    hub = Hub(tmp_path / "hub")
    reading, go = threading.Event(), threading.Event()
    real = journal.rows

    def slow(*args):
        reading.set()
        assert go.wait(10), "the loop never got to run while the journal was read"
        return real(*args)
    monkeypatch.setattr(journal, "rows", slow)

    async def body():
        asked = asyncio.create_task(door.read_journal(hub, None, {"text": "nobody wrote this"}))
        while not reading.is_set():
            await asyncio.sleep(0.001)
        assert hub._lock.acquire(timeout=1)     # and the hub can use its database meanwhile
        hub._lock.release()
        go.set()
        assert json.loads(await asked) == {"entries": []}
    try:
        asyncio.run(body())
    finally:
        hub.close()


def test_a_roll_up_lets_go_of_the_hub_between_pieces(tmp_path, monkeypatch):
    """An hour of one worker's heartbeats at a time, on a thread: between two, the hub serves."""
    clock = Clock(START)
    hub = Hub(tmp_path / "hub", clock=clock)
    between = []
    monkeypatch.setattr(history, "time", types.SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: between.append(
        (threading.current_thread() is threading.main_thread(), hub._lock.locked()))))
    try:
        owner = hub.auth.create_user("Alice", "pw")["guid"]
        box = Box(hub, owner, "laptop")
        for i in range(5 * 60):
            clock.now = START + i * MINUTE + 7
            box.beat({"cpu": i % 100})
        clock.now = START + 24 * HOUR
        done = roll_up(hub, owner)
        assert done["rolled_up"] == 300 and done["minutes"] == 300
        assert between == [(False, False)] * 5
    finally:
        hub.close()
