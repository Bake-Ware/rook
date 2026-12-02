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
