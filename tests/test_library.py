"""The library plugin (Bake, 25 Dec 2026; plugins/library): works of any kind, kept with every version, on a real hub
with two real workers, `box` and `box2`, each with folders of its own under the test's. The worker part alone, where a
crash or a reader is what is tested. Git and the file caps are the real ones; every fixture is made up here."""

import asyncio
import json
import os
import pathlib
import shutil
import sqlite3
import struct
import subprocess
import types
import uuid
import zipfile

import pytest

from rook_hub import Hub
from test_default_plugins import until
from test_file_pieces import Two

PLUGIN = pathlib.Path(__file__).resolve().parent.parent / "plugins" / "library"
CAPS = ["add", "archive", "change", "check", "checkout", "compare", "create", "get", "history", "import", "libraries",
        "list", "open", "restore", "save", "search", "update"]


class Shelf(Two):
    """Two workers and the library plugin, with a library `Main` on the first."""

    async def __aenter__(self):
        await super().__aenter__()
        self.hub.plugins.install(PLUGIN, {"user": self.alice, "token": None})
        await until(lambda: all("library.work" in {c["name"] for c in self.hub.get_worker(g)["caps"]} for g in (self.guid, self.guid2)))
        self.top = self.tmp_path / "libraries"
        self.top.mkdir()
        await self.do("create", name="Main", worker=self.guid, folder=str(self.top / "main"))
        return self

    async def reply(self, cap, **args):
        return await self.hub.call("hub", f"library.{cap}", args, "a test of the library", user=self.alice)

    async def do(self, cap, **args):
        reply = await self.reply(cap, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def no(self, cap, code, **args):
        reply = await self.reply(cap, **args)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply

    def files(self, folder, **texts):
        """Files made under the test's folder: {name with __ for a dot: text or bytes}. Returns the folder."""
        top = self.tmp_path / folder
        for name, text in texts.items():
            path = top / name.replace("__", ".")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return top


def run(body, tmp_path):
    async def go():
        async with Shelf(tmp_path) as shelf:
            await body(shelf)
    asyncio.run(asyncio.wait_for(go(), 120))


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def test_a_work_and_its_versions(tmp_path):
    async def body(shelf):
        assert sorted(shelf.hub.plugins.get("library")["caps"]) == [f"library.{c}" for c in CAPS]
        src = shelf.files("src", poem__md="# Rain\n\nIt rains on the roof.\n", cover__txt="blue")
        made = (await shelf.do("add", name="Rain", files=[str(src)], tags=["poem", "poem"], fields={"author": "Bake", "year": 2025},
                               reason="a first try"))["work"]
        assert (made["kind"], made["main"], made["version"], made["versions"], made["tags"]) == ("writing", "poem.md", 1, 1, ["poem"])
        assert [f["name"] for f in made["files"]] == ["cover.txt", "poem.md"] and made["saved_by"] == "person:Alice"
        assert made["files"][1]["details"] == {"title": "Rain", "words": 6, "headings": ["Rain"]}
        assert (src / "poem.md").exists() and "hash" not in json.dumps(made) and "in_place" not in made

        # The same name again is refused; a version with nothing new is none.
        assert made["id"] in (await shelf.no("add", "duplicate", name="rain", files=[str(src)]))["message"]
        same = await shelf.do("save", id="Rain", files=[str(src)], reason="again")
        assert same["saved"] is False and same["version"] == 1 and "no version was made" in same["note"]

        # A version from files given, laid over the others; one from what was edited in the folder; one less a file.
        (src / "poem.md").write_text("# Rain\n\nIt rains on the old roof.\n")
        two = await shelf.do("save", id=made["moniker"], files=[str(src / "poem.md")], reason="the roof is old")
        assert two["saved"] and two["version"] == 2
        folder = pathlib.Path((await shelf.do("get", id="Rain"))["folder"])
        assert folder == shelf.top / "main" / "Rain" and "old roof" in (folder / "poem.md").read_text()
        (folder / "cover.txt").write_text("green")
        (folder / "notes").mkdir()
        (folder / "notes" / "a.md").write_text("later")
        assert (await shelf.do("get", id="Rain", live=True))["edited"] == ["cover.txt", "notes/a.md"]
        assert (await shelf.do("save", id="Rain", reason="edited in place"))["version"] == 3
        assert (await shelf.do("save", id="Rain", remove=["notes/a.md"], reason="no notes"))["version"] == 4
        assert not (folder / "notes").exists()
        assert (await shelf.do("save", id="Rain", only=True, files=[{"path": str(src / "poem.md"), "as": "text/rain.md"}],
                               reason="just the poem"))["version"] == 5
        assert sorted(p.name for p in folder.iterdir()) == [".git", ".rook-library.json", "text"]

        # Its history, newest first, in works and versions.
        history = (await shelf.do("history", id="Rain"))["versions"]
        assert [(v["version"], v["why"], v["who"]) for v in history] == [
            (5, "just the poem", "person:Alice"), (4, "no notes", "person:Alice"), (3, "edited in place", "person:Alice"),
            (2, "the roof is old", "person:Alice"), (1, "a first try", "person:Alice")]
        assert history[2]["changed"] == ["cover.txt"] and history[2]["added"] == ["notes/a.md"] and history[1]["removed"] == ["notes/a.md"]

        # What changed between two: words for writing, sizes and details for the rest.
        [change] = [c for c in (await shelf.do("compare", id="Rain", **{"from": 1}, to=3))["changed"] if c["file"] == "poem.md"]
        assert "the {+old+} roof" in change["text"] and change["details"] == {"words": [6, 7]}

        # An old version read, put elsewhere, and brought back as a new one.
        opened = await shelf.do("open", id="Rain", version=1, file="poem.md")
        [one] = opened["files"]
        assert opened["version"] == 1 and one["media_type"] == "text/markdown" and len(one["sha256"]) == 64
        assert "on the roof" in (await shelf.ok("file.read", path=one["path"]))["content"]
        assert [f["name"] for f in (await shelf.do("get", id="Rain", version=1))["files"]] == ["cover.txt", "poem.md"]
        out = tmp_path / "out"
        assert (await shelf.do("checkout", id="Rain", version=3, to=str(out)))["files"] == ["cover.txt", "notes/a.md", "poem.md"]
        (out / "poem.md").write_text("mine")
        assert "poem.md" in (await shelf.no("checkout", "exists", id="Rain", version=3, to=str(out)))["message"]
        assert (out / "poem.md").read_text() == "mine"
        await shelf.do("checkout", id="Rain", version=3, to=str(out), overwrite=True)
        assert "old roof" in (out / "poem.md").read_text()
        back = await shelf.do("restore", id="Rain", version=1, reason="the first was better")
        assert back["version"] == 6 and "on the roof" in (folder / "poem.md").read_text()
        assert (await shelf.no("restore", "unknown_version", id="Rain", version=9, reason="x"))["message"].endswith("version 9.")

        # What it is called and is, with a history too; a clone of the folder has all of it, without Rook.
        new = await shelf.do("update", id="Rain", name="Rain, again", tags=["poem", "wet"], fields={"year": None, "scale": 0.5}, note="n")
        assert new["version"] == 7 and new["work"]["name"] == "Rain, again"
        work = await shelf.do("get", id="Rain, again")
        assert work["fields"] == {"author": "Bake", "scale": 0.5} and work["folder"].endswith("/Rain, again") and work["note"] == "n"
        assert (await shelf.do("update", id=work["id"], kind="document"))["work"]["kind"] == "document"
        assert (await shelf.do("update", id=work["id"], kind=None))["work"]["kind"] == "writing"
        git(tmp_path, "clone", "-q", work["folder"], str(tmp_path / "clone"))
        assert git(tmp_path / "clone", "tag").split() == [f"v{n}" for n in range(1, 10)]
        assert "on the roof" in git(tmp_path / "clone", "show", "v1:poem.md") and git(work["folder"], "status", "--short") == ""

        # Put away and brought back.
        await shelf.do("archive", id=work["id"])
        assert await shelf.do("list") == [] and [w["name"] for w in await shelf.do("list", archived=True)] == ["Rain, again"]
        assert (await shelf.do("search", query="poem"))["works"] == []
        await shelf.do("archive", id=work["id"], restore=True)
        assert len(await shelf.do("list")) == 1
    run(body, tmp_path)


def test_finding_works(tmp_path):
    async def body(shelf):
        src = shelf.files("src", a__md="# Alpha\n\nA heron stood in the shallows.", b__csv="name,count\nx,1\ny,2\n", c__xyz=b"\0\1\2")
        await shelf.do("add", name="Heron story", files=[str(src / "a.md")], tags=["birds"], fields={"author": "Bake"})
        await shelf.do("add", name="Counts", files=[str(src / "b.csv")], note="from the pond")
        odd = (await shelf.do("add", name="Odd", files=[str(src / "c.xyz")], kind="cad"))["work"]
        assert odd["kind"] == "cad" and odd["files"][0]["kind"] == "other" and odd["files"][0]["media_type"] == "application/octet-stream"

        async def found(query, **more):
            return [w["name"] for w in (await shelf.do("search", query=query, **more))["works"]]
        assert await found("heron") == ["Heron story"] and await found("pond") == ["Counts"] and await found("bake") == ["Heron story"]
        [inside] = (await shelf.do("search", query="shallows"))["works"]
        assert inside["inside"] == [{"file": "a.md", "text": "# Alpha A heron stood in the shallows."}]
        assert await found("count", kind="dataset") == ["Counts"] and await found("count", kind="image") == []
        assert await found("nothing here") == [] and await found('he"ron') == []
        await shelf.no("search", "bad_args", query="  ")
        assert [w["name"] for w in await shelf.do("list", order="-name", limit=2)] == ["Odd", "Heron story"]
        assert [w["name"] for w in await shelf.do("list", tag="BIRDS")] == ["Heron story"]
        assert [w["name"] for w in await shelf.do("list", field="author", value="bake")] == ["Heron story"]
        assert (await shelf.do("get", id="Counts"))["files"][0]["details"] == {"columns": ["name", "count"], "rows": 2}
        (src / "a.md").write_text("Nothing.")
        await shelf.do("save", id="Heron story", files=[str(src / "a.md")], reason="less")
        assert await found("shallows") == []
        # What the caps refuse, saying what to do.
        assert "takes" in (await shelf.no("list", "bad_args", colour="red"))["next"]
        await shelf.no("add", "bad_args", name=" ", files=["/x"])
        await shelf.no("add", "not_found", name="Gone", files=[str(src / "gone")])
        await shelf.no("save", "bad_args", id="Odd", files=[str(src / "a.md")])
        await shelf.no("get", "unknown_work", id="Nobody")
    run(body, tmp_path)


def test_names_and_paths(tmp_path):
    async def body(shelf):
        names = ["James’s First Project", "[draft] a: b*?", "Łódź 日本 (1)", ".hidden/../x", "-rf", "a\nb"]
        src = tmp_path / "odd"
        src.mkdir()
        inside = ["it’s [one].txt", "-x.txt", "%w *?.txt", "日本.txt", "back\\slash.txt", "new\nline.txt", "sp ace /deep.txt"]
        for name in inside:
            (src / name).parent.mkdir(exist_ok=True)
            (src / name).write_text(f"about {name}")
        for name in names:
            work = (await shelf.do("add", name=name, files=[str(src)]))["work"]
            assert work["name"] == name.strip() and sorted(f["name"] for f in work["files"]) == sorted(inside)
            assert pathlib.Path(work["folder"]).parent == shelf.top / "main" and pathlib.Path(work["folder"]).is_dir()
            assert {(f["name"]): pathlib.Path(f["path"]).read_text() for f in (await shelf.do("open", id=work["id"]))["files"]} == \
                {name: f"about {name}" for name in inside}
        for name in ("../out.txt", "/etc/x", "a/../../b", ".git/config", "a/.GIT/x", ".rook-library.json"):
            await shelf.no("save", "bad_name", id="-rf", files=[{"path": str(src / "-x.txt"), "as": name}], reason="out")
        await shelf.no("save", "bad_path", id="-rf", files=["x.txt"], reason="where?")
        # Links to folders and a repository among the files stay out, and it says so.
        (src / "loop").symlink_to(src)
        (src / ".git").mkdir()
        assert sorted(os.path.basename(p) for p in (await shelf.do("add", name="Links", files=[str(src)]))["left_out"]) == [".git", "loop"]
        await shelf.no("checkout", "bad_path", id="Links", to=str(shelf.top / "main" / "new"))
        assert (await shelf.do("check"))["damaged"] == []
    run(body, tmp_path)


def test_many_saves_at_once_and_two_works_at_once(tmp_path):
    async def body(shelf):
        src = shelf.files("src", **{f"f{n}__txt": f"text {n}" for n in range(8)})
        await shelf.do("add", name="Busy", files=[str(src / "f0.txt")])
        said = await asyncio.gather(*(shelf.do("save", id="Busy", files=[str(src / f"f{n}.txt")], reason=f"file {n}") for n in range(1, 8)))
        assert sorted(s["version"] for s in said) == list(range(2, 9))
        work = await shelf.do("get", id="Busy")
        assert work["version"] == 8 and len(work["files"]) == 8       # none lost, whatever order the answers came in
        adds = await asyncio.gather(*(shelf.reply("add", name="Twin", files=[str(src / "f1.txt")]) for _ in range(3)))
        assert sorted(a["type"] for a in adds) == ["error", "error", "result"]
        assert len(git(work["folder"], "log", "--oneline").splitlines()) == 8
    run(body, tmp_path)


def test_import_twice(tmp_path):
    async def body(shelf):
        top = shelf.files("export", **{"James’s First Project/Case/Case__step": "ISO-10303-21;", "James’s First Project/Case/Case__visible__step": "ISO",
                                       "James’s First Project/Case/Case__stl": "solid x", "James’s First Project/Lid__f3d": b"PK", "Other/Lid__f3d": b"PK2"})
        said = await shelf.do("import", path=str(top), every="name", tags=["fusion"])
        assert sorted(said["made"]) == ["Case", "Lid (James’s First Project)", "Lid (Other)"] and said["refused"] == []
        case = await shelf.do("get", id="Case")
        assert [f["name"] for f in case["files"]] == ["Case.step", "Case.stl", "Case.visible.step"] and case["tags"] == ["fusion"]
        assert case["origin"] == "James’s First Project/Case/Case" and case["main"] == "Case.step" and case["kind"] == "cad"
        (top / "Other" / "Lid.f3d").write_bytes(b"PK3")
        shelf.files("export", **{"Other/New__f3d": b"PK"})
        again = await shelf.do("import", path=str(top), every="name", tags=["fusion"])
        assert (again["made"], again["already"], again["different"]) == (["New"], 2, ["Lid (Other)"]) and "library.save" in again["next"]
        assert (await shelf.do("get", id="Case"))["version"] == 1

        # A list of works, by folder, by file, and from the other worker.
        listed = await shelf.do("import", path=str(top), works=[{"name": "Both lids", "files": ["James’s First Project/Lid.f3d", {"path": "Other/Lid.f3d", "as": "other.f3d"}],
                                                                "note": "a pair"}, {"name": "Nothing", "files": ["no.f3d"]}])
        assert listed["made"] == ["Both lids"] and listed["refused"][0]["name"] == "Nothing"
        assert (await shelf.do("get", id="Both lids"))["note"] == "a pair"
        for every, names in (("folder", ["Case", "James’s First Project", "Other"]), ("file", ["Case.visible"])):
            await shelf.do("create", name=every, worker=self_or(shelf), folder=str(shelf.top / every))
            made = (await shelf.do("import", library=every, path=str(top), every=every, worker=shelf.guid2))["made"]
            assert set(names) <= set(made), made
        assert not list((shelf.top / "folder" / ".cache" / "incoming").iterdir())
    run(body, tmp_path)


def self_or(shelf):
    return shelf.hub.get_worker(shelf.guid)["moniker"]


def test_two_workers_and_one_away(tmp_path):
    async def body(shelf):
        src = shelf.files("src", tale__md="Once upon a time.", pic__xyz=b"\1\2")
        await shelf.do("create", name="Far", worker=shelf.guid2, folder=str(shelf.top / "far"), note="on box2")
        await shelf.no("create", "duplicate", name="far", worker=shelf.guid, folder=str(shelf.top / "x"))
        await shelf.no("create", "not_empty", name="Films", worker=shelf.guid, folder=str(src))
        # Files from the worker the library is not on, both ways.
        made = (await shelf.do("add", library="Far", name="Tale", files=[str(src)], worker=shelf.guid))["work"]
        assert made["library"] == "Far" and [f["name"] for f in made["files"]] == ["pic.xyz", "tale.md"]
        await shelf.do("add", name="Near", files=[str(src / "tale.md")])
        (src / "tale.md").write_text("Once upon a time.\n\nOn a hill.")
        assert (await shelf.do("save", id="Tale", files=[{"path": str(src / "tale.md"), "as": "tale.md"}], worker=shelf.guid, reason="hill"))["version"] == 2
        assert not list((shelf.top / "far" / ".cache" / "incoming").iterdir())
        out = await shelf.do("checkout", id="Tale", version=1, to=str(tmp_path / "here"), worker=shelf.guid)
        assert out["files"] == ["pic.xyz", "tale.md"] and (tmp_path / "here" / "tale.md").read_text() == "Once upon a time."
        assert [(x["name"], x["default"], x["works"], x["online"]) for x in await shelf.do("libraries")] == [("Main", True, 1, True), ("Far", False, 1, True)]

        shelf.other.stop()
        await asyncio.wait_for(asyncio.gather(shelf.task2, return_exceptions=True), 5)
        await until(lambda: not shelf.hub.get_worker(shelf.guid2)["online"])
        assert len(await shelf.do("list")) == 2 and (await shelf.do("get", id="Tale"))["version"] == 2
        found = await shelf.do("search", query="hill")
        assert found["works"] == [] and found["not_searched_inside"][0]["library"] == "Far"
        assert [w["name"] for w in (await shelf.do("search", query="tale"))["works"]] == ["Tale", "Near"]
        gone = await shelf.no("open", "worker_offline", id="Tale")
        assert "Far" in gone["message"] and "catalog still answers" in gone["next"]
        await shelf.no("save", "worker_offline", id="Tale", reason="no")
        await shelf.do("archive", id="Tale")                     # the catalog's own
        await shelf.do("change", library="Far", archived=True)
        assert [x["name"] for x in await shelf.do("libraries")] == ["Main"] and (shelf.top / "far" / "Tale" / "tale.md").exists()
    run(body, tmp_path)


def test_a_library_moves_and_comes_back(tmp_path):
    async def body(shelf):
        src = shelf.files("src", a__md="one")
        work = (await shelf.do("add", name="A", files=[str(src)]))["work"]
        new = shelf.top / "elsewhere"
        await shelf.no("change", "library_missing", library="Main", folder=str(new))
        shutil.copytree(shelf.top / "main", new, symlinks=True)
        await shelf.do("save", id="A", files=[str(shelf.files("src2", a__md="two"))], reason="since the copy")
        assert "A is at other versions" in (await shelf.no("change", "not_the_same", library="Main", folder=str(new)))["message"]
        shutil.rmtree(new)
        shutil.copytree(shelf.top / "main", new, symlinks=True)
        assert (await shelf.do("change", library="Main", worker=shelf.guid2, folder=str(new), name="Moved"))["library"]["folder"] == str(new)
        assert (await shelf.do("open", id=work["id"]))["files"][0]["path"] == str(new / "A" / "a.md")
        assert (await shelf.do("save", id="A", files=[str(src)], worker=shelf.guid, reason="there"))["version"] == 3
        # A catalog that lost everything is made again from the folder.
        other = Hub(tmp_path / "hub2")
        other.close()
        await shelf.no("create", "duplicate", name="Twice", worker=shelf.guid2, folder=str(new))
        shutil.rmtree(new / "A")
        checked = await shelf.do("check", library="Moved")
        assert checked["missing"] == [{"id": work["id"], "name": "A"}] and checked["works"] == 0
        await shelf.no("open", "work_missing", id="A")
    run(body, tmp_path)


def test_in_place(tmp_path):
    async def body(shelf):
        films = shelf.files("films", **{"One/one__mkv": b"\1" * 50, "One/one__srt": "1\n00:00:01,000 --> 00:00:02,000\nHello there\n", "Two/two__mkv": b"\2" * 60})

        def state():
            return {str(p): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in [films, *films.rglob("*")]}
        before = state()
        made = await shelf.do("create", name="Films", worker=shelf.guid, folder=str(films), in_place=True)
        assert made["library"]["in_place"] is True and "3 files; none is cataloged yet" in made["next"]
        said = await shelf.do("import", library="Films", path=str(films), every="folder", kind="video")
        assert said["made"] == ["One", "Two"] and said["in_place"] is True
        one = await shelf.do("get", id="One")
        assert one["in_place"] and "no versions" in one["about_in_place"] and "version" not in one and one["main"] == "One/one.mkv"
        assert (await shelf.do("search", query="hello"))["works"][0]["name"] == "One"
        assert (await shelf.do("import", library="Films", path=str(films)))["already"] == 2
        await shelf.do("update", id="One", tags=["seen"], fields={"year": 1999})
        opened = await shelf.do("open", id="One", file="One/one.mkv")
        assert opened["in_place"] and opened["files"][0]["path"] == str(films / "One" / "one.mkv")
        for cap, more in (("save", {"reason": "x"}), ("history", {}), ("compare", {"from": 1}), ("restore", {"version": 1, "reason": "x"}), ("get", {"version": 1})):
            assert "stored library" in (await shelf.no(cap, "in_place", id="One", **more))["next"]
        await shelf.no("add", "bad_path", library="Films", name="Else", files=[str(shelf.files("src", a__md="x"))])
        assert (await shelf.do("check", library="Films"))["same"] == 3
        assert state() == before

        # A file changed and one gone: it says so, and catalogs them so when told to.
        (films / "One" / "one.srt").write_text("1\n\nGoodbye\n")
        (films / "Two" / "two.mkv").unlink()
        checked = await shelf.do("check", library="Films")
        assert [x["file"] for x in checked["changed"]] == ["One/one.srt"] and [x["file"] for x in checked["missing"]] == ["Two/two.mkv"]
        assert "not there any more" in (await shelf.no("open", "not_found", id="Two"))["message"]
        await shelf.do("check", library="Films", accept=True)
        assert (await shelf.do("check", library="Films"))["same"] == 2
        assert [w["name"] for w in await shelf.do("list", library="Films")] == ["One"] and (await shelf.do("get", id="One"))["fields"] == {"year": 1999}
        assert (await shelf.do("search", query="goodbye"))["works"][0]["name"] == "One"
        # To keep one with versions, it is copied into a stored library.
        assert (await shelf.do("add", name="One, kept", files=[str(films / "One")]))["work"]["version"] == 1
    run(body, tmp_path)


# ------------------------------------------------------------------ the worker part alone

class Part:
    def __init__(self, tmp_path):
        self.space = {"WORKER": types.SimpleNamespace(config={}, data=str(tmp_path / "data"), name="box"), "__name__": "library_part"}
        exec(compile((PLUGIN / "worker.py").read_text(), "library/worker.py", "exec"), self.space)
        self.where = {"library": "one", "folder_of_library": str(tmp_path / "lib")}

    def do(self, op, **args):
        said = self.space["_work"]({**self.where, "do": op, "who": "someone", "reason": "a test", **args})
        assert "refused" not in said, said
        return said


def test_a_write_broken_off_anywhere_leaves_the_last_version_or_the_new_one(tmp_path, monkeypatch):
    """The program dies at each step of a save in turn: the next call finds a whole work, at the one version or the
    other, with the folder brought to it and what a person edited still there."""
    part = Part(tmp_path)
    part.do("open")
    src = tmp_path / "src"
    src.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (src / name).write_text(f"{name} one")
    repo_class, real = part.space["Repo"], part.space["Repo"].git

    class Died(BaseException):
        pass
    for step in range(1, 40):
        work = str(uuid.uuid4())
        made = part.do("add", work=work, name=f"W{step}", files=[str(src)])["work"]
        folder, steps = tmp_path / "lib" / made["folder"], [0]
        (folder / "c.txt").write_text("edited by a person")
        new = tmp_path / "new"
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir()
        (new / "a.txt").write_text("a.txt two")
        (new / "d.txt").write_text("d.txt new")

        def dying(self, *args, **more):
            steps[0] += 1
            if steps[0] == step:
                raise Died
            return real(self, *args, **more)
        monkeypatch.setattr(repo_class, "git", dying)
        try:
            part.do("save", work=work, folder=made["folder"], files=[str(new)], remove=["b.txt"])
            finished = True
        except Died:
            finished = False
        monkeypatch.setattr(repo_class, "git", real)
        after = part.do("get", work=work, folder=made["folder"])
        texts = {p.name: p.read_text() for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")}
        if after["work"]["version"] == 1:
            assert texts == {"a.txt": "a.txt one", "b.txt": "b.txt one", "c.txt": "edited by a person"}
        else:
            assert after["work"]["version"] == 2 and texts == {"a.txt": "a.txt two", "d.txt": "d.txt new", "c.txt": "edited by a person"}
        assert after["edited"] == ["c.txt"] and git(folder, "fsck", "--full", "--no-dangling") == ""
        assert part.do("save", work=work, folder=made["folder"])["version"] == after["work"]["version"] + 1
        if finished:
            assert step > 12
            break
    else:
        raise AssertionError("it never came to the end of a save")
    # An add that dies leaves no work behind.
    monkeypatch.setattr(repo_class, "publish", lambda *a: (_ for _ in ()).throw(Died()))
    with pytest.raises(Died):
        part.do("add", work=str(uuid.uuid4()), name="Half", files=[str(src)])
    assert not (tmp_path / "lib" / "Half").exists() and not list((tmp_path / "lib" / ".cache" / "making").iterdir())


def test_a_person_uses_git_in_a_works_folder(tmp_path):
    part = Part(tmp_path)
    part.do("open")
    (tmp_path / "a.md").write_text("one")
    made = part.do("add", work="w", name="Hand", files=[str(tmp_path / "a.md")])["work"]
    folder = tmp_path / "lib" / made["folder"]
    (folder / "a.md").write_text("two")
    (folder / ".gitattributes").write_text("*.md text eol=crlf\n")
    git(folder, "add", "-A")
    git(folder, "-c", "user.name=Bake", "-c", "user.email=b@x", "commit", "-qm", "by hand")
    versions = part.do("history", work="w", folder=made["folder"])["versions"]
    assert [(v["version"], v["who"], v["why"]) for v in versions] == [(2, "Bake", "by hand"), (1, "someone", "a test")]
    part.do("restore", work="w", folder=made["folder"], version=1)
    assert (folder / "a.md").read_bytes() == b"one" and git(folder, "status", "--short") == ""
    os.rename(folder, tmp_path / "lib" / "Renamed by hand")
    assert part.do("get", work="w", folder=made["folder"])["work"]["folder"] == "Renamed by hand"


def _png(width, height):
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"".join(b"\0" + b"\x7f" * width for _ in range(height)))) + chunk(b"IEND", b"")


def _zip(path, **files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name.replace("__", "."), text)


def test_details_of_each_kind(tmp_path):
    part = Part(tmp_path)
    details, kind_of = part.space["details"], part.space["kind_of"]

    def of(name, data=None):
        if data is not None:
            (tmp_path / name).write_bytes(data if isinstance(data, bytes) else data.encode())
        return details(tmp_path / name, name)
    assert of("a.md", "---\ntitle: The Book\n---\n# One\n\nIt's two words\n\n## Two\n")[0] == {"title": "The Book", "words": 8, "headings": ["One", "Two"]}
    assert of("b.html", "<title>Page</title><h1>Top <b>x</b></h1><p>hi")[0]["headings"] == ["Top x"]
    triangle = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 0, 0, 20, 5, 0)
    assert of("c.stl", b"\0" * 80 + struct.pack("<I", 1) + triangle)[0] == {"format": "STL, binary", "triangles": 1, "size": [10.0, 20.0, 5.0]}
    assert of("d.stl", "solid x\nfacet\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 2 3e0\n")[0]["size"] == [1.0, 2.0, 3.0]
    assert of("e.step", "ISO-10303-21;\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 }'));\n#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
              "#2=MANIFOLD_SOLID_BREP('a',#3);\n#4=MANIFOLD_SOLID_BREP('b',#5);")[0] == {"format": "STEP, AUTOMOTIVE_DESIGN", "bodies": 2, "unit": "mm"}
    _zip(tmp_path / "f.3mf", **{"3D/3dmodel__model": '<model unit="millimeter" xmlns="x"><resources><object id="1"><mesh><vertices><vertex x="0" y="0" z="0"/>'
                                '<vertex x="3" y="4" z="5"/></vertices></mesh></object></resources><build><item objectid="1"/></build></model>'})
    assert of("f.3mf")[0] == {"format": "3MF", "bodies": 1, "unit": "millimeter", "size": [3.0, 4.0, 5.0]}
    assert of("g.dxf", "0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1015\n9\n$EXTMIN\n10\n0\n20\n1\n30\n0\n9\n$EXTMAX\n10\n5\n20\n4\n30\n0\n0\nENDSEC\n")[0] == \
        {"format": "DXF, AC1015", "size": [5.0, 3.0]}
    assert of("h.obj", "v 0 0 0\nv 1 1 2\nv 0 1 0\nf 1 2 3\n")[0] == {"format": "OBJ", "faces": 1, "size": [1.0, 1.0, 2.0]}
    _zip(tmp_path / "i.docx", **{"docProps/core__xml": '<p xmlns:dc="d"><dc:title>Letter</dc:title></p>', "docProps/app__xml": "<p><Pages>3</Pages></p>"})
    assert of("i.docx")[0] == {"title": "Letter", "pages": 3}
    assert of("j.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 40"/>')[0] == {"width": 30.0, "height": 40.0, "format": "SVG"}
    with sqlite3.connect(tmp_path / "k.sqlite") as db:
        db.execute("CREATE TABLE birds (name TEXT)")
    assert of("k.sqlite")[0] == {"tables": ["birds"]}
    assert of("l.step", b"\xff\xfe not a step")[0]["format"] == "STEP" and "unreadable" in of("m.3mf", b"not a zip")[0]
    assert of("n.weird", b"\0")[0] == {}
    if shutil.which("identify") or shutil.which("magick"):
        assert of("o %w [1].png", _png(6, 4))[0] == {"width": 6, "height": 4, "format": "PNG"}
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", "-metadata", "title=Hum", "-metadata", "artist=Bake", str(tmp_path / "p.flac")], check=True)
        said = of("p.flac")[0]
        assert (said["title"], said["artist"], said["seconds"], said["codec"]) == ("Hum", "Bake", 1.0, "flac")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:duration=1:rate=5", "-metadata", "location=+51.5000-000.1200/", str(tmp_path / "q.mp4")], check=True)
        said = of("q.mp4")[0]
        assert (said["width"], said["height"]) == (64, 48) and said["position"] == {"latitude": 51.5, "longitude": -0.12}
        # Where it was taken stays out of the catalog, unless the caller asks for it.
        part.do("open")
        for name, more, key in (("Clip", {}, "has_position"), ("Clip, with its place", {"position": True}, "position")):
            work = part.do("add", work=name, name=name, files=[str(tmp_path / "q.mp4")], **more)["work"]
            assert key in work["files"][0]["details"] and ("51.5" in json.dumps(work)) == bool(more)
    if shutil.which("pdfinfo"):
        assert "unreadable" in of("r.pdf", "%PDF-1.4 broken")[0]
    assert [kind_of(n) for n in (["a.md"], ["a.flac", "b.flac", "cover.jpg"], ["x.f3d", "readme.md"], ["b.zip"], ["n.py", "p.png"], [])] == \
        ["writing", "audio", "cad", "other", "image", "other"]


def test_a_missing_tool_keeps_the_file_and_is_named(tmp_path, monkeypatch):
    part = Part(tmp_path)
    part.do("open")
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4")
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda tool, *a, **k: None if tool == "pdfinfo" else which(tool, *a, **k))
    work = part.do("add", work="w", name="Paper", files=[str(tmp_path / "a.pdf")])["work"]
    assert work["tools_missing"] == ["pdfinfo"] and work["files"][0]["details"] == {} and work["kind"] == "document"
    monkeypatch.setattr(shutil, "which", which)
    if which("pdfinfo"):
        assert "unreadable" in part.do("check")["works"][0]["files"][0]["details"]      # read once the tool is there


def test_no_caps_on_a_phone_or_without_git(tmp_path, monkeypatch):
    assert list(Part(tmp_path).space["CAPS"]) == ["library.work"]
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert Part(tmp_path).space["CAPS"] == {}
