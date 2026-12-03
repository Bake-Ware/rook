"""The switchover: this worker moves itself to the version its hub wants
(docs/castling-switch-version.md). Only between the two Rook code lines: this
one, always called ``0.5`` here whatever core release it runs, and the new one.
Core releases inside 0.5 stay with :mod:`.update`.

The hub says what it wants in ``GET <hub>/worker/version``::

    {"version": "...", "url": "...", "sha256": "..."}

A worker asks when its home hub is out of contact, and when the hub's signed
announce names another version (``worker_version``). When the answer is not
``0.5`` it fetches that version into ``<data>/versions/<version>/``, writes
how to start itself again into ``<data>/versions/0.5/start``, stops, and execs
the other version's ``start``: same process, same unit, never two workers.
``<data>/versions/current`` is what a restart of the unit runs (:func:`resume`).
The new version comes back the same way, through ``0.5/start``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

log = logging.getLogger("rook.worker.switch")

VERSION = "0.5"              # this code line; opaque: equal or not equal is the only test
ASK_SECS = 30.0              # how often a worker that lost its hub, or whose hub wants another version, asks
HTTP_SECS = 10.0             # a read that hears nothing this long is a stalled connection (the new side's HTTP_TIMEOUT)
NAME = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*")     # a version is a folder name
OWN_ENV = ("ROOK_HUB_URL", "ROOK_KEY", "ROOK_NAME", "ROOK_VERSIONS", "ROOK_STATE")   # only for start and prepare
KEEP_ENV = ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")      # put back by 0.5/start


def hub_url(data: Path) -> str | None:
    """The hub's HTTPS address, as enrollment kept it."""
    try:
        return json.loads((Path(data) / "enrollment.json").read_text(encoding="utf-8")).get("url") or None
    except (OSError, ValueError, AttributeError):
        return None


def get(url: str):
    """A GET that notices a silent connection: each connect and read that hears
    nothing for ``HTTP_SECS`` raises (a slow download that keeps coming is fine).
    Pianobar, 2 Dec: a ClientHello never answered held the switch for ever."""
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rook-worker"}),
                                  timeout=HTTP_SECS)


def ask(url: str) -> dict:
    """What the hub wants; ``{}`` when it wants nothing. Raises when it can't be reached."""
    with get(url.rstrip("/") + "/worker/version") as r:
        got = json.load(r)
    return got if isinstance(got, dict) else {}


def unpack(tar: Path, into: Path) -> None:
    """Unpack the artefact into ``into``, refusing the whole file when any
    member would land outside it: an absolute name, ``..`` above the top, a
    path through a link, a link pointing out, or a device. The same check runs
    on every Python; where tarfile has extraction filters (3.12, 3.11.4 up)
    its ``data`` filter runs too. Debian 12's Python, 3.11.2, has none."""
    with tarfile.open(tar) as t:
        members = t.getmembers()
        checked(members)
        for m in members:      # what the data filter does too: no set-id bits, no group/other write, our owner
            m.mode = (m.mode or 0) & 0o755
            m.uid, m.gid, m.uname, m.gname = os.getuid(), os.getgid(), "", ""
        if hasattr(tarfile, "data_filter"):
            t.extractall(into, members=members, filter="data")
        else:
            t.extractall(into, members=members)


def checked(members) -> None:
    """Raise ValueError naming the first member that could write outside the folder it is unpacked into."""
    links = {posixpath.normpath(m.name) for m in members if m.issym() or m.islnk()}

    def walk(path: str, at: list[str], what: str) -> None:
        # Part by part, as the file system goes: never above the top, never on through a link.
        for part in path.split("/"):
            if part in ("", "."):
                continue
            if at and "/".join(at) in links:
                raise ValueError(f"{what} goes through the link {'/'.join(at)!r}")
            if part != "..":
                at.append(part)
            elif at:
                at.pop()
            else:
                raise ValueError(f"{what} goes above the folder")

    for m in members:
        what = f"member {m.name!r}"
        if posixpath.isabs(m.name):
            raise ValueError(f"{what} has an absolute name")
        if not (m.isreg() or m.isdir() or m.issym() or m.islnk()):
            raise ValueError(f"{what} is not a file, folder or link")
        walk(m.name, [], what)
        if m.issym() or m.islnk():
            if posixpath.isabs(m.linkname):
                raise ValueError(f"{what} links to an absolute path")
            # A symlink's target is read from its own folder, a hard link's from the top of the archive.
            folder = posixpath.normpath(m.name).split("/")[:-1] if m.issym() else []
            walk(m.linkname, folder, f"{what}'s link")


def descendants(pid: int) -> list[int]:
    """Every process under ``pid``."""
    children: dict[int, list[int]] = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            parent = int(stat.read_text().rsplit(")", 1)[1].split()[1])
        except OSError:                 # it ended meanwhile
            continue
        children.setdefault(parent, []).append(int(stat.parent.name))
    found, ahead = [], [pid]
    while ahead:
        under = children.get(ahead.pop(), [])
        found += under
        ahead += under
    return found


class Switch:
    """The moves of one worker's machine: ``data``, its ``name`` and its hub's address."""

    def __init__(self, data: Path, name: str):
        self.data, self.name = Path(data).resolve(), name
        self.versions = self.data / "versions"
        self.url = hub_url(self.data)

    def env(self) -> dict:
        return {**os.environ, "ROOK_HUB_URL": self.url or "", "ROOK_KEY": str(self.data / "worker.key"),
                "ROOK_NAME": self.name, "ROOK_VERSIONS": str(self.versions)}

    def start_of(self, version: str) -> Path:
        return self.versions / version / "start"

    def current(self) -> str | None:
        try:
            v = (self.versions / "current").read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return v if NAME.fullmatch(v) else None

    def set_current(self, version: str) -> None:
        tmp = self.versions / "current.tmp"
        tmp.write_text(version + "\n", encoding="utf-8")
        os.replace(tmp, self.versions / "current")

    def prepare(self, want: dict) -> str:
        """Make the wanted version ready to start, while this one works. Returns its name."""
        version = str(want["version"])
        if not NAME.fullmatch(version):
            raise ValueError(f"{version!r} is not a version name")
        self.versions.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.start_of(version).is_file():
            self.fetch(version, want)
        script = self.versions / version / "prepare"
        if script.is_file():
            subprocess.run([str(script)], cwd=script.parent, env=self.env(), stdin=subprocess.DEVNULL, check=True)
        self.write_start()
        return version

    def fetch(self, version: str, want: dict) -> None:
        if not want.get("url"):
            raise ValueError(f"version {version} is not on this machine and the hub has no file for it")
        tar = self.versions / f"{version}.tar.gz"
        digest = hashlib.sha256()
        with get(urljoin(self.url.rstrip("/") + "/", want["url"])) as r, open(tar, "wb") as f:
            while chunk := r.read(1 << 20):
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != want.get("sha256"):
            raise ValueError(f"version {version}: the file's sha256 is {digest.hexdigest()}, "
                             f"not {want.get('sha256')}")
        new = self.versions / f"{version}.new"
        shutil.rmtree(new, ignore_errors=True)
        unpack(tar, new)
        shutil.rmtree(self.versions / version, ignore_errors=True)
        new.rename(self.versions / version)
        tar.unlink()

    def write_start(self) -> None:
        """``0.5/start``: the command line the unit starts, in the unit's environment."""
        argv = list(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])
        lines = ["#!/bin/sh", f"unset {' '.join(OWN_ENV)}", f"cd {shlex.quote(os.getcwd())} || exit 1"]
        lines += [f"export {k}={shlex.quote(os.environ[k])}" if k in os.environ else f"unset {k}" for k in KEEP_ENV]
        lines.append("exec " + shlex.join([sys.executable, *argv[1:]]))
        start = self.start_of(VERSION)
        start.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        start.write_text("\n".join(lines) + "\n", encoding="utf-8")
        start.chmod(0o700)

    def exec(self, version: str, execve=os.execve) -> None:
        """Become ``version``: what this worker started ends, as when its unit
        restarts. Raises OSError when the version's start can't run."""
        for pid in descendants(os.getpid()):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        sys.stdout.flush()
        sys.stderr.flush()
        start = str(self.start_of(version))
        execve(start, [start], self.env())

    def resume(self) -> None:
        """At start: run the version this machine was on, unless the hub wants
        0.5 back (so a version that can't even start is left by asking for it)."""
        version = self.current()
        if version is None or version == VERSION:
            return
        try:
            wanted = ask(self.url).get("version") if self.url else None
        except Exception as e:
            log.info("hub not asked for its version", extra={"fields": {"error": str(e)}})
            wanted = None
        if wanted == VERSION:
            self.set_current(VERSION)
        else:
            self.exec(version)


class Follower(threading.Thread):
    """Asks the hub and gets the wanted version ready, beside the worker's
    loop; ``move(version)`` is called once it can be started. A daemon thread:
    stopping the worker never waits for a download.

    Once the hub is known to want another version (its announce named one, or
    it answered one) the follower asks and prepares every ``ASK_SECS`` until
    it has moved or the hub answers that it wants nothing else; a failed try
    is logged and tried again, with no second announce needed."""

    def __init__(self, switch: Switch, lost, move):
        super().__init__(name="rook-switch", daemon=True)
        self.switch, self.lost, self.move = switch, lost, move
        self.kick = threading.Event()
        self.wanted = False          # the hub was last known to want another version

    def heard(self, version) -> None:
        """The hub's announce named a version."""
        if isinstance(version, str) and version != VERSION:
            self.wanted = True
            self.kick.set()

    def run(self) -> None:
        while True:
            kicked = self.kick.wait(ASK_SECS)
            self.kick.clear()
            if (kicked or self.wanted or self.lost()) and self.once():
                return

    def once(self) -> bool:
        """One try. True: moved. A failure leaves ``wanted`` as it was, so it is tried again."""
        try:
            want = ask(self.switch.url)
        except Exception as e:
            log.info("hub not asked for its version",
                     extra={"fields": {"error": _why(e), "again_in_s": ASK_SECS if self.wanted else None}})
            return False
        if want.get("version") in (None, "", VERSION):
            if self.wanted:
                log.info("hub wants no other version now")
            self.wanted = False
            return False
        self.wanted = True
        log.info("hub wants another version", extra={"fields": {"version": want["version"]}})
        try:
            version = self.switch.prepare(want)
        except Exception as e:
            log.error("version not ready", extra={"fields": {"version": want["version"], "error": _why(e),
                                                             "again_in_s": ASK_SECS}})
            return False
        self.move(version)
        return True


def _why(e: BaseException) -> str:
    """What failed, readable in one log field: ``TimeoutError: timed out``."""
    return f"{type(e).__name__}: {e}"
