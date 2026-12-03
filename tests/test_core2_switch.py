"""The switchover's worker side (rook.core2.worker.switch): asking the hub,
fetching a version, 0.5's own start, and what a start of the unit runs."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tarfile

import pytest

pytest.importorskip("nacl")

from rook.core2.worker import switch  # noqa: E402


def tar(path, files):
    with tarfile.open(path, "w:gz") as t:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o755
            t.addfile(info, io.BytesIO(body.encode()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def as_3_11_2(monkeypatch):
    """tarfile as Debian 12's Python 3.11.2 has it: no extraction filters, so
    extractall takes no ``filter`` and unpacks every member where it says."""
    real = tarfile.TarFile.extractall

    def extractall(self, path=".", members=None, *, numeric_owner=False, **kw):
        if kw:
            raise TypeError(f"TarFile.extractall() got an unexpected keyword argument {next(iter(kw))!r}")
        if hasattr(tarfile, "fully_trusted_filter"):         # this Python has filters: turn them off
            return real(self, path, members, numeric_owner=numeric_owner, filter="fully_trusted")
        return real(self, path, members, numeric_owner=numeric_owner)

    monkeypatch.setattr(tarfile.TarFile, "extractall", extractall)
    monkeypatch.delattr(tarfile, "data_filter", raising=False)


@pytest.fixture(params=["this python", "3.11.2"], autouse=True)
def tarfile_as(request, monkeypatch):
    """Every test here runs both ways: tarfile with its filters, and as 3.11.2 has it."""
    if request.param == "3.11.2":
        as_3_11_2(monkeypatch)
    return request.param


@pytest.fixture
def sw(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "enrollment.json").write_text(json.dumps({"hub": "x", "url": tmp_path.as_uri()}))
    return switch.Switch(data, "kaiju")


def test_no_enrollment_no_address(tmp_path):
    assert switch.Switch(tmp_path, "x").url is None


def test_prepare_fetches_checks_and_runs_the_versions_own_prepare_once_ready(sw, tmp_path):
    sha = tar(tmp_path / "a.tar.gz", {"start": "#!/bin/sh\n", "prepare": '#!/bin/sh\necho "$ROOK_KEY" > made\n'})
    want = {"version": "0.1.0-ab", "url": (tmp_path / "a.tar.gz").as_uri(), "sha256": sha}
    with pytest.raises(ValueError, match="sha256"):
        sw.prepare({**want, "sha256": "0" * 64})
    assert not (sw.versions / "0.1.0-ab").exists()
    assert sw.prepare(want) == "0.1.0-ab"
    assert (sw.versions / "0.1.0-ab" / "made").read_text().strip() == str(sw.data / "worker.key")
    (tmp_path / "a.tar.gz").unlink()
    assert sw.prepare(want) == "0.1.0-ab"         # already on this machine
    with pytest.raises(ValueError, match="no file"):
        sw.prepare({"version": "0.2", "url": ""})
    with pytest.raises(ValueError, match="not a version name"):
        sw.prepare({**want, "version": "../x"})


def test_a_prepare_that_fails_changes_nothing(sw, tmp_path):
    sha = tar(tmp_path / "a.tar.gz", {"start": "#!/bin/sh\n", "prepare": "#!/bin/sh\nexit 1\n"})
    with pytest.raises(subprocess.CalledProcessError):
        sw.prepare({"version": "n", "url": (tmp_path / "a.tar.gz").as_uri(), "sha256": sha})
    assert sw.current() is None


def test_0_5s_start_runs_the_units_command_line_in_the_units_environment(sw, tmp_path, monkeypatch):
    out = tmp_path / "out put"
    monkeypatch.setattr(switch.sys, "orig_argv", ["python", "-c", "import os, sys; open(sys.argv[1], 'w').write("
                        "f'{os.getcwd()} {os.environ.get(\"PYTHONPATH\")}')", str(out)])
    monkeypatch.setenv("PYTHONPATH", "/a b")
    monkeypatch.chdir(tmp_path)
    sw.versions.mkdir(parents=True)
    sw.write_start()
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    subprocess.run([str(sw.start_of("0.5"))], cwd="/", check=True)
    assert out.read_text() == f"{tmp_path} /a b"


def test_resume_runs_the_version_the_machine_was_on_unless_the_hub_wants_0_5(sw, monkeypatch):
    ran = []
    monkeypatch.setattr(sw, "exec", ran.append)
    sw.resume()
    assert ran == []                              # never moved
    sw.versions.mkdir()
    sw.set_current("n")
    monkeypatch.setattr(switch, "ask", lambda url: {"version": "n"})
    sw.resume()
    monkeypatch.setattr(switch, "ask", lambda url: (_ for _ in ()).throw(OSError("down")))
    sw.resume()
    assert ran == ["n", "n"] and sw.current() == "n"
    monkeypatch.setattr(switch, "ask", lambda url: {"version": "0.5"})
    sw.resume()
    assert ran == ["n", "n"] and sw.current() == "0.5"


@pytest.mark.parametrize("answer, moves", [({}, []), ({"version": "0.5"}, []), ({"version": "n"}, ["n"])])
def test_the_follower_moves_only_to_another_version(sw, monkeypatch, answer, moves):
    got = []
    monkeypatch.setattr(switch, "ask", lambda url: answer)
    monkeypatch.setattr(sw, "prepare", lambda want: want["version"])
    f = switch.Follower(sw, lost=lambda: True, move=got.append)
    assert f.once() is bool(moves) and got == moves
    f.heard("0.5"), f.heard(None)
    assert not f.kick.is_set()
    f.heard("n")
    assert f.kick.is_set()


def test_exec_passes_the_new_version_what_it_needs(sw):
    got = []
    sw.exec("n", execve=lambda *a: got.append(a))
    path, argv, env = got[0]
    assert path == str(sw.start_of("n")) and argv == [path] and env["PATH"] == os.environ["PATH"]
    assert {k: env[k] for k in ("ROOK_KEY", "ROOK_NAME", "ROOK_VERSIONS")} == {
        "ROOK_KEY": str(sw.data / "worker.key"), "ROOK_NAME": "kaiju", "ROOK_VERSIONS": str(sw.versions)}


def evil(path, members):
    """A tar.gz of ``(name, kind, link)``: kind is file, dir, sym, hard or fifo."""
    with tarfile.open(path, "w:gz") as t:
        for name, kind, link in members:
            info = tarfile.TarInfo(name)
            info.type = {"file": tarfile.REGTYPE, "dir": tarfile.DIRTYPE, "sym": tarfile.SYMTYPE,
                         "hard": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE}[kind]
            info.linkname, info.mode = link or "", 0o755
            body = b"x" if kind == "file" else b""
            info.size = len(body)
            t.addfile(info, io.BytesIO(body))
    return hashlib.sha256(path.read_bytes()).hexdigest()


START = [("start", "file", None)]
BAD = {
    "absolute name": lambda out: [(str(out / "f"), "file", None)],
    "dot dot": lambda out: [("../outside/f", "file", None)],
    "dot dot inside a path": lambda out: [("a/../../outside/f", "file", None)],
    "symlink to an absolute path": lambda out: [("s", "sym", str(out))],
    "symlink out": lambda out: [("d/s", "sym", "../../outside")],
    "symlink out through a symlink": lambda out: [("p", "sym", "."), ("a", "sym", "p/../outside")],
    "file through a symlink": lambda out: [("p", "sym", "."), ("p/../outside/f", "file", None)],
    "file through a symlink later on": lambda out: [("d/f", "file", None), ("d", "sym", "../outside")],
    "hard link out": lambda out: [("h", "hard", "../outside/f")],
    "fifo": lambda out: [("q", "fifo", None)],
}


@pytest.mark.parametrize("case", sorted(BAD))
def test_a_member_that_would_land_outside_the_version_folder_refuses_the_file(sw, tmp_path, case):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "f").write_text("mine")
    sha = evil(tmp_path / "e.tar.gz", START + BAD[case](out))
    with pytest.raises(ValueError, match="member"):
        sw.prepare({"version": "n", "url": (tmp_path / "e.tar.gz").as_uri(), "sha256": sha})
    assert sorted(p.name for p in out.iterdir()) == ["f"] and (out / "f").read_text() == "mine"
    assert not (sw.versions / "n").exists() and not (sw.versions / "n.new").exists() and sw.current() is None


def test_links_that_stay_inside_unpack(sw, tmp_path):
    sha = evil(tmp_path / "ok.tar.gz", START + [
        ("venv/bin/python3.12", "file", None), ("venv/bin/python", "sym", "python3.12"),
        ("venv/lib", "sym", "../lib"), ("lib/x", "file", None), ("src/a/b", "sym", "../../lib/x"),
        ("h", "hard", "lib/x"), ("./src/./c", "file", None)])
    sw.prepare({"version": "n", "url": (tmp_path / "ok.tar.gz").as_uri(), "sha256": sha})
    v = sw.versions / "n"
    assert (v / "venv/bin/python").resolve() == (v / "venv/bin/python3.12").resolve()
    assert (v / "src/a/b").read_text() == "x" and (v / "h").read_text() == "x" and (v / "src/c").is_file()


def test_unpacking_takes_away_set_id_bits_and_others_write(sw, tmp_path):
    with tarfile.open(tmp_path / "m.tar.gz", "w:gz") as t:
        info = tarfile.TarInfo("start")
        info.mode, info.size = 0o4777, 0
        t.addfile(info, io.BytesIO(b""))
    sha = hashlib.sha256((tmp_path / "m.tar.gz").read_bytes()).hexdigest()
    sw.prepare({"version": "n", "url": (tmp_path / "m.tar.gz").as_uri(), "sha256": sha})
    assert (sw.versions / "n" / "start").stat().st_mode & 0o7777 == 0o755


def test_the_3_11_2_stand_in_really_filters_nothing(tmp_path, tarfile_as):
    """So the refusals above under "3.11.2" are this module's own check, not tarfile's."""
    if tarfile_as != "3.11.2":
        pytest.skip("only the 3.11.2 way")
    evil(tmp_path / "e.tar.gz", [("../escaped", "file", None)])
    (tmp_path / "in").mkdir()
    with tarfile.open(tmp_path / "e.tar.gz") as t:
        with pytest.raises(TypeError, match="unexpected keyword argument 'filter'"):
            t.extractall(tmp_path / "in", filter="data")
        t.extractall(tmp_path / "in")
    assert (tmp_path / "escaped").read_text() == "x"
