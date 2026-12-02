"""Which build of the worker a source tree holds, and the artefact made of it (brief M2; U1, U6).

Shared by the hub, which packs the worker it ships with, and the worker, which says which build it
is. A build's version is made from its source alone, so the same source is the same version however
it got onto a machine: a checkout, an installer's copy or the artefact itself.
"""

import gzip
import hashlib
import io
import pathlib
import tarfile

BASE = "0.1.0"
PARTS = ("core/python", "core/linux", "protocol/python", "requirements.txt")   # what a worker's build is made of


def files(tree):
    """The build's files under `tree`, as (path inside the tree, pathlib.Path), in order."""
    tree = pathlib.Path(tree)
    found = []
    for part in PARTS:
        top = tree / part
        for path in [top] if top.is_file() else sorted(top.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                found.append((path.relative_to(tree).as_posix(), path))
    return found


def version(tree):
    """BASE and 12 hex of the hash of the build's source, such as 0.1.0-1f2e3d4c5b6a."""
    whole = hashlib.sha256()
    for name, path in files(tree):
        whole.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return f"{BASE}-{whole.hexdigest()[:12]}"


def pack(tree, to):
    """The artefact: a tar.gz, written to `to`, of `start` and `prepare` (core/linux) at the top and the
    build's source under src/. The same source gives the same bytes."""
    with open(to, "wb") as f, gzip.GzipFile(filename="", fileobj=f, mode="wb", mtime=0) as z, \
            tarfile.open(fileobj=z, mode="w") as tar:
        for name, path in files(tree):
            names = ["src/" + name] + ([path.name] if name.startswith("core/linux/") else [])
            for inside in names:
                entry, data = tarfile.TarInfo(inside), path.read_bytes()
                entry.size, entry.mode = len(data), 0o755 if name.startswith("core/linux/") else 0o644
                tar.addfile(entry, io.BytesIO(data))
