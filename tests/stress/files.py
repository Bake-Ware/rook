"""Files from one worker to another through the hub (Bake, 25 Dec 2026): a folder of many files, then one
big one, with file.send. Records the time, the hub's CPU and memory, how much `hub.db` grew, and how long a
small call to the sending worker took meanwhile.
`python tests/stress/files.py [--folder-mb 640] [--file-mb 2000]`; 0 leaves one out."""

import asyncio
import os
import sys
import time

import rig


def option(name, default):
    """Read and remove this round's own option before rig reads the rest."""
    if name in sys.argv:
        at = sys.argv.index(name)
        value = int(sys.argv[at + 1])
        del sys.argv[at:at + 2]
        return value
    return default


FOLDER, FILE = option("--folder-mb", 640), option("--file-mb", 2000)


def fill(path, mb):
    with open(path, "wb") as f:
        for _ in range(mb):
            f.write(os.urandom(1_000_000))


async def body(band):
    here, there = band.base / "here", band.base / "there"
    here.mkdir()
    (here / "folder").mkdir()
    each = max(FOLDER // 350, 1)                 # as many files as Bake's Fusion export has
    for n in range(FOLDER // each if FOLDER else 0):
        fill(here / "folder" / f"part {n}.step", each)
    fill(here / "film.mkv", FILE)
    first, second = band.monikers[:2]

    def journal():
        return sum(p.stat().st_size for p in (band.base / "hub").glob("hub.db*")) / 1e6

    for what, mb in [pair for pair in (("folder", FOLDER), ("film.mkv", FILE)) if pair[1]]:
        before, cpu, started, pings = journal(), rig.stats(band.hub.pid)["cpu_s"], time.monotonic(), []
        sending = asyncio.ensure_future(band.door.call("hub", "file.send", {
            "worker": first, "path": str(here / what), "to_worker": second, "to": str(there / what), "create_parents": True}))
        while not sending.done():
            asked = time.monotonic()
            await band.door.call(first, "worker.ping", {})
            pings.append(time.monotonic() - asked)
            await asyncio.wait({sending}, timeout=1)
        code, reply, _ = await sending
        secs, now = time.monotonic() - started, rig.stats(band.hub.pid)
        band.log("sent", sub=what, mb=mb, code=code, reply=reply, seconds=round(secs, 1), mb_per_s=round(mb / secs, 1),
                 hub_cpu_s=round(now["cpu_s"] - cpu, 1), hub_rss_mb=now["rss_mb"], hub_peak_mb=now["peak_mb"],
                 hub_db_grew_mb=round(journal() - before, 1), slowest_ping_s=round(max(pings), 2))


if __name__ == "__main__":
    rig.main("files", body, n=2)
