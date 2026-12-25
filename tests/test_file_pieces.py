"""The file plugin's caps for moving files (Bake, 25 Dec 2026): reading from an offset, writing in pieces that are
put in place whole once the hash matches, hash and media type, copy, move, mkdir, and file.send, which takes files
from one worker to another. A real hub with two real workers. What the older five caps answered, they answer still:
test_file_env_health.py."""

import asyncio
import base64
import hashlib
import os

from rook_worker import Worker
from test_default_plugins import Rig, until

CHUNK = 720_000


def sha(data):
    return hashlib.sha256(data).hexdigest()


def b64(data):
    return base64.b64encode(data).decode()


class Two(Rig):
    """Rig, with a second worker."""

    async def __aenter__(self):
        await super().__aenter__()
        self.other = Worker(self.tmp_path / "box2", self.worker.hub_url, name="box2", macs=[], knock_every=0.02)
        self.task2 = asyncio.create_task(self.other.run())
        await until(lambda: any(p["key"] == self.other.key for p in self.hub.list_pending()))
        self.guid2 = self.hub.approve(self.other.key, user=self.alice)["guid"]
        await until(lambda: all("file.bytes" in {c["name"] for c in self.hub.get_worker(g)["caps"] or []}
                                for g in (self.guid, self.guid2)))
        return self

    async def __aexit__(self, *exc):
        self.other.stop()
        await asyncio.wait_for(asyncio.gather(self.task2, return_exceptions=True), 5)
        await super().__aexit__(*exc)

    async def send(self, path, to, **more):
        reply = await self.hub.call("hub", "file.send", {"worker": self.guid, "path": str(path), "to_worker": self.guid2,
                                                         "to": str(to), **more}, "a test of file.send", user=self.alice)
        return self.hub.joined(reply) if reply["type"] == "result" else reply


def run(body, tmp_path):
    async def go():
        async with Two(tmp_path) as rig:
            await body(rig)
    asyncio.run(asyncio.wait_for(go(), 120))


def test_pieces_hash_copy_move_and_mkdir(tmp_path):
    async def body(rig):
        top = tmp_path / "files"
        assert await rig.ok("file.mkdir", path=str(top)) == {"path": str(top), "created": True}
        assert (await rig.ok("file.mkdir", path=str(top)))["created"] is False
        assert "create_parents" in (await rig.refused("file.mkdir", path=str(top / "a" / "b")))["message"]
        await rig.ok("file.mkdir", path=str(top / "a" / "b"), create_parents=True)

        # Read from an offset.
        (top / "abc.md").write_text("abcdef")
        assert await rig.ok("file.read", path=str(top / "abc.md"), offset=2, max_bytes=2) == {
            "content": "cd", "encoding": "utf-8", "size": 6, "truncated": True}
        assert (await rig.ok("file.read", path=str(top / "abc.md"), offset=9))["content"] == ""

        # Hash and media type, only when asked for.
        stat = await rig.ok("file.stat", path=str(top / "abc.md"), hash=True)
        assert stat["sha256"] == sha(b"abcdef") and stat["media_type"] == "text/markdown"
        assert "only a file has a hash" in (await rig.refused("file.stat", path=str(top), hash=True))["message"]

        # In pieces: the file that is there stays until the last piece, whose sha256 is the whole file's.
        whole, song = b"one two three", top / "song.txt"
        song.write_bytes(b"the old one")
        song.chmod(0o600)
        one = await rig.ok("file.write", path=str(song), content="one ", offset=0)
        assert one["complete"] is False and song.read_bytes() == b"the old one"
        assert "damaged" in (await rig.refused("file.write", path=str(song), content="two ", offset=4,
                                               piece_sha256=sha(b"other")))["message"]
        await rig.ok("file.write", path=str(song), content="tvo ", offset=4)                    # a wrong piece
        wrong = await rig.refused("file.write", path=str(song), content="three", offset=8, sha256=sha(whole))
        assert "was not put in place" in wrong["message"].replace("\n", " ") and song.read_bytes() == b"the old one"
        await rig.ok("file.write", path=str(song), content="two ", offset=4)                    # only that one again
        done = await rig.ok("file.write", path=str(song), content="three", offset=8, sha256=sha(whole))
        assert done["complete"] and done["size"] == 13 and song.read_bytes() == whole
        assert song.stat().st_mode & 0o777 == 0o600 and not [p for p in os.listdir(top) if "unfinished" in p]
        assert "append" in (await rig.refused("file.write", path=str(song), content="x", offset=1, append=True))["message"]

        # Copy and move: nothing is replaced unless asked, nothing goes into itself.
        await rig.ok("file.copy", path=str(song), to=str(top / "a" / "copy.txt"))
        assert (top / "a" / "copy.txt").read_bytes() == whole
        assert "exists" in (await rig.refused("file.copy", path=str(top / "abc.md"), to=str(song)))["message"]
        await rig.ok("file.copy", path=str(top / "abc.md"), to=str(song), overwrite=True)
        assert song.read_text() == "abcdef"
        assert "whole new path" in (await rig.refused("file.move", path=str(song), to=str(top / "a"), overwrite=True))["message"]
        assert "into itself" in (await rig.refused("file.copy", path=str(top), to=str(top / "a" / "again")))["message"]
        assert "same file" in (await rig.refused("file.copy", path=str(song), to=str(song), overwrite=True))["message"]
        assert "not found" in (await rig.refused("file.move", path=str(top / "none"), to=str(top / "x")))["message"]
        await rig.ok("file.move", path=str(top / "a"), to=str(top / "new" / "place"), create_parents=True)
        assert not (top / "a").exists() and (top / "new" / "place" / "copy.txt").read_bytes() == whole
        await rig.ok("file.copy", path=str(top / "new"), to=str(top / "twin"))
        assert (top / "twin" / "place" / "copy.txt").read_bytes() == whole
    run(body, tmp_path)


def test_send_a_file_and_a_folder_to_another_worker(tmp_path):
    async def body(rig):
        here, there = tmp_path / "here", tmp_path / "there"
        here.mkdir()
        data = os.urandom(CHUNK * 2 + 17)
        big = here / "James’s [first] part.f3d"
        big.write_bytes(data)
        missing = await rig.send(big, there / "part.f3d")
        assert missing["type"] == "error" and "create_parents" in missing["message"]
        sent = await rig.send(big, there / "part.f3d", create_parents=True)
        assert sent == {"to_worker": rig.guid2, "to": str(there / "part.f3d"), "size": len(data), "sha256": sha(data),
                        "sent": len(data), "via": "hub"}
        assert (there / "part.f3d").read_bytes() == data

        # Again: it is there, so nothing travels. A different file is replaced only when asked.
        assert (await rig.send(big, there / "part.f3d"))["sent"] == 0
        big.write_bytes(data[:-1])
        refused = await rig.send(big, there / "part.f3d")
        assert refused["type"] == "error" and refused["code"] == "exists" and "overwrite" in refused["next"]
        assert (await rig.send(big, there / "part.f3d", overwrite=True))["size"] == len(data) - 1
        assert (there / "part.f3d").read_bytes() == data[:-1]

        # A folder: its files at their places, an empty file and an empty folder too; links are left and named.
        tree = here / "tree"
        (tree / "sub" / "empty folder").mkdir(parents=True)
        (tree / "sub" / "a.txt").write_text("a")
        (tree / "nothing").write_bytes(b"")
        (tree / "link").symlink_to(big)
        got = await rig.send(tree, there / "tree")
        assert got["files"] == 2 and got["size"] == 1 and got["skipped"] == ["link"]
        assert (there / "tree" / "sub" / "a.txt").read_text() == "a" and (there / "tree" / "nothing").read_bytes() == b""
        assert (there / "tree" / "sub" / "empty folder").is_dir()

        gone = await rig.send(here / "none", there / "x")
        assert gone["code"] == "not_found" and gone["next"]
        rig.other.stop()
        await until(lambda: not rig.hub.get_worker(rig.guid2)["online"])
        away = await rig.send(big, there / "x")
        assert away["code"] == "worker_offline" and away["next"]
    run(body, tmp_path)


def test_a_send_broken_off_halfway_goes_on_from_the_chunks_it_has(tmp_path):
    async def body(rig):
        source, to = tmp_path / "film.mkv", tmp_path / "there.mkv"
        data = os.urandom(CHUNK * 4 + 5)
        source.write_bytes(data)
        to.write_bytes(b"what was there")
        writes, call = [], rig.hub.call

        async def breaking(worker, cap, args, why, **kw):
            if cap == "file.write":
                if len(writes) == 2:
                    rig.other.stop()
                    await until(lambda: not rig.hub.get_worker(rig.guid2)["online"])
                writes.append(args["offset"])
            return await call(worker, cap, args, why, **kw)
        rig.hub.call = breaking
        broken = await rig.send(source, to, overwrite=True)
        assert broken["type"] == "error" and to.read_bytes() == b"what was there"
        rig.hub.call = call

        await asyncio.gather(rig.task2, return_exceptions=True)
        rig.other = Worker(tmp_path / "box2", rig.worker.hub_url, name="box2", macs=[], knock_every=0.02)
        rig.task2 = asyncio.create_task(rig.other.run())
        await until(lambda: rig.hub.get_worker(rig.guid2)["online"]
                    and "file.bytes" in {c["name"] for c in rig.hub.get_worker(rig.guid2)["caps"] or []})
        again = await rig.send(source, to, overwrite=True)
        assert again["sent"] == len(data) - 2 * CHUNK and to.read_bytes() == data          # the two it had stayed
    run(body, tmp_path)
