"""The switchover as real processes (docs/castling-switch-version.md): the hub
wants another version, the worker fetches it, becomes it in its own process
(same pid), survives a restart as it, and comes back when the hub wants 0.5.
The other version here is a stand-in that only asks the hub's version route."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import urllib.request

from harness import until

START = '''#!/bin/sh
export PYTHONPATH=/nowhere VIRTUAL_ENV=/nowhere
exec python3 "$ROOK_VERSIONS/new-1/new.py"
'''
NEW = '''import json, os, pathlib, time, urllib.request
v = pathlib.Path(os.environ["ROOK_VERSIONS"])
(v / "ran.json").write_text(json.dumps({"pid": os.getpid(), **{k: os.environ[k] for k in
    ("ROOK_HUB_URL", "ROOK_KEY", "ROOK_NAME", "ROOK_VERSIONS")}}))
while True:
    with urllib.request.urlopen(os.environ["ROOK_HUB_URL"] + "/worker/version") as r:
        if json.load(r)["version"] == "0.5":
            (v / "current").write_text("0.5\\n")
            os.execv(v / "0.5" / "start", [str(v / "0.5" / "start")])
    time.sleep(0.3)
'''
PREPARE = '#!/bin/sh\necho "$ROOK_NAME" > "$ROOK_VERSIONS/prepared"\n'


def artefact(path):
    with tarfile.open(path, "w:gz") as t:
        for name, body, mode in (("start", START, 0o755), ("prepare", PREPARE, 0o755), ("new.py", NEW, 0o644)):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), mode
            t.addfile(info, io.BytesIO(body.encode()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version_of(band) -> dict:
    with urllib.request.urlopen(band.url + "/worker/version") as r:        # no token
        return json.loads(r.read())


def want(band, **args) -> dict:
    out = band.owner.call("update.want", args, worker="rook")
    assert out.get("ok"), out
    return out["result"]


def follow(band) -> None:
    """The e2e door's port is only known now; a real hub's address is its enroll.url."""
    path = band.worker_dir / "data" / "enrollment.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "url": band.url}))


def test_a_worker_becomes_the_version_its_hub_wants_and_comes_back(fresh, tmp_path):
    band = fresh
    band.start_hub()
    band.enroll()
    follow(band)
    band.start_worker()
    band.wait_caps("e2e.ping")
    pid, versions = band.worker.pid, band.worker_dir / "data" / "versions"
    assert version_of(band) == {"version": "0.5", "url": "", "sha256": ""}
    assert band.owner.call("worker.status")["result"]["follows"] == band.url
    assert band.kid.call("update.want", {"version": "x"}, worker="rook").get("ok") is not True

    sha = artefact(tmp_path / "new.tar.gz")
    got = want(band, version="new-1", file=str(tmp_path / "new.tar.gz"))
    assert got == version_of(band) == {"version": "new-1", "url": "/worker/artefact", "sha256": sha}
    ran = until(lambda: (versions / "ran.json").exists() and json.loads((versions / "ran.json").read_text()),
                40, "the new version to run")
    assert ran == {"pid": pid, "ROOK_HUB_URL": band.url, "ROOK_NAME": "e2e-worker", "ROOK_VERSIONS": str(versions),
                   "ROOK_KEY": str(band.worker_dir / "data" / "worker.key")}
    assert (versions / "prepared").read_text() == "e2e-worker\n"
    assert (versions / "current").read_text() == "new-1\n"

    # The unit starting again (a reboot) runs the version this machine was on.
    (versions / "ran.json").unlink()
    band.worker.stop()
    band.worker = band._spawn("worker", band.worker.p.args, band.worker_dir)
    pid = band.worker.pid
    until(lambda: (versions / "ran.json").exists(), 20, "the new version after a restart")
    assert json.loads((versions / "ran.json").read_text())["pid"] == pid

    want(band)
    band.worker.wait_log("hub contact")
    assert band.worker.pid == pid and (versions / "current").read_text() == "0.5\n"
    until(lambda: band.owner.call("worker.ping").get("ok"), 30, "the 0.5 worker to answer")
    assert os.readlink(f"/proc/{pid}/cwd") == str(band.worker_dir.resolve())


def test_a_version_that_cannot_run_leaves_0_5_running(fresh, tmp_path):
    band = fresh
    band.start_hub()
    band.enroll()
    follow(band)
    band.start_worker()
    band.wait_caps("e2e.ping")
    artefact(tmp_path / "new.tar.gz")
    want(band, version="new-1", url="/worker/artefact", sha256="0" * 64)      # no file on the hub
    band.worker.wait_log("version not ready")
    assert band.owner.call("worker.ping").get("ok")
    # A version that crashes at every start is left by wanting 0.5 again.
    versions = band.worker_dir / "data" / "versions"
    (versions / "new-1").mkdir(parents=True)
    (versions / "new-1" / "start").write_text("#!/bin/sh\nexit 3\n")
    (versions / "new-1" / "start").chmod(0o755)
    want(band, version="new-1")
    until(lambda: band.worker.p.poll() == 3, 40, "the bad version to end")
    want(band)
    band.worker = band._spawn("worker", band.worker.p.args, band.worker_dir)
    band.worker.wait_log("hub contact")
    assert (versions / "current").read_text() == "0.5\n"
