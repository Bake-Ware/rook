"""How a worker moves itself to the version its hub wants, forward or back (brief M2).

The hub says which worker version it wants: `GET /worker/version` answers {"version", "url", "sha256"},
or {} when it wants nothing, and a heartbeat_reply carries `worker_version`. The version is opaque:
equal to this worker's own or not is the only test, so forward and back are one act.

A machine's versions are in one folder, `<versions>/<version>/`, each with an executable `start`.
`<versions>/current` names the one to run; absent, it is the core the unit starts. The worker, hearing
another version: makes sure that version is on disk (from `url`, a tar.gz, checked against `sha256`,
with its `prepare` run while this worker keeps working), writes a `start` for itself if there is none
(the way back), writes `current`, stops, and execs the other `start` in its own process: same pid, same
unit, never two workers. Live 0.5 does the same from its side; its version is "0.5".

What is not possible is said and changes nothing: the worker goes on as it was, and tries again the
next time it hears the version. rook_start.py is the only caller, on Linux; the worker in the phone
app has no Switch.
"""

import asyncio
import hashlib
import http.client
import json
import logging
import os
import pathlib
import re
import shlex
import shutil
import signal
import sys
import tarfile
import urllib.parse
import urllib.request

import rook_build
from rook_worker import HTTP_TIMEOUT, USER_AGENT

log = logging.getLogger("rook_worker")
NAME = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*")     # a version, used as a folder's name


def own_version():
    """This worker's build, from the source it runs from."""
    return rook_build.version(pathlib.Path(__file__).resolve().parents[2])


class Switch:
    """This machine's versions, for the worker running as `own`. `next` is the version to exec once
    the worker has stopped, None until there is one."""

    def __init__(self, hub_url, versions, own, state, name):
        self.hub_url, self.versions, self.own = hub_url.rstrip("/"), pathlib.Path(versions).absolute(), own
        self.state, self.name = pathlib.Path(state).absolute(), name
        self.next = None
        self._said = None
        self._looking = None

    def current(self):
        try:
            return (self.versions / "current").read_text().strip() or None
        except OSError:
            return None

    @property
    def moved(self):
        """Whether this worker runs because the machine moved to it, not because the unit starts it."""
        return self.current() == self.own

    def wanted(self):
        """What the hub wants, {"version", "url", "sha256"}, or None: nothing, or no such answer."""
        try:
            answer = json.loads(self._get(self.hub_url + "/worker/version"))
        except (OSError, ValueError, http.client.HTTPException):
            return None
        version = answer.get("version") if isinstance(answer, dict) else None
        return answer if isinstance(version, str) and NAME.fullmatch(version) else None

    def elsewhere(self):
        """At start: True when another version is the one to run (then `go`). The hub is asked once
        first, so a bad version is left by setting the hub's wanted version back."""
        current = self.current()
        if current in (None, self.own) or not NAME.fullmatch(current) or not (self.versions / current / "start").exists():
            return False
        wanted = self.wanted()
        if wanted is not None and wanted["version"] == self.own:
            self._write_current(self.own)
            return False
        self.next = current
        return True

    async def look(self, worker):
        """Ask the hub, and get ready for the version it wants when that is not this one. The worker
        is then stopped, and True returned; False leaves everything as it was. One look at a time."""
        if self.next is not None:
            return True
        if self._looking is None or self._looking.done():
            self._looking = asyncio.ensure_future(self._look(worker))
        return await asyncio.shield(self._looking)

    def stop(self):
        """The worker has ended: a look still running ends with it."""
        if self._looking is not None:
            self._looking.cancel()

    async def _look(self, worker):
        wanted = await asyncio.to_thread(self.wanted)
        if wanted is None or wanted["version"] == self.own:
            return False
        version = wanted["version"]
        try:
            if not (self.versions / version / "start").exists():
                if not wanted.get("url"):
                    return self._cannot(version, "it is not on this machine and the hub gives no download of it")
                log.info("The hub wants worker version %s (this is %s): getting it.", version, self.own)
                await asyncio.to_thread(self._fetch, wanted)
            prepare = self.versions / version / "prepare"
            if prepare.exists():
                process = await asyncio.create_subprocess_exec(
                    str(prepare), env=self._env(), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
                try:
                    out, _ = await process.communicate()
                except asyncio.CancelledError:
                    os.killpg(process.pid, signal.SIGKILL)
                    raise
                if process.returncode:
                    return self._cannot(version, "its prepare failed: " + (out.decode(errors="replace").strip() or "it said nothing")[-400:])
            self._write_back()
            self._write_current(version)
        except (OSError, ValueError, EOFError, tarfile.TarError, http.client.HTTPException) as e:
            return self._cannot(version, str(e) or type(e).__name__)
        log.info("Moving to worker version %s.", version)
        self.next = version
        worker.stop()
        return True

    def _cannot(self, version, why):
        if why != self._said:
            self._said = why
            log.warning("The hub wants worker version %s (this is %s), but %s. Staying on this one.", version, self.own, why)
        return False

    def _get(self, url, to=None):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            if to is None:
                return response.read()
            digest = hashlib.sha256()
            while block := response.read(1 << 20):
                digest.update(block)
                to.write(block)
            return digest.hexdigest()

    def _fetch(self, wanted):
        """The artefact, checked and unpacked into <versions>/<version>/."""
        folder = self.versions / wanted["version"]
        new, tar = folder.with_name(folder.name + ".new"), folder.with_name(folder.name + ".tar.gz")
        self.versions.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(tar, "wb") as f:
            digest = self._get(urllib.parse.urljoin(self.hub_url + "/", wanted["url"]), f)
        if digest != wanted.get("sha256"):
            raise ValueError(f"what {wanted['url']} gave has sha256 {digest}, not {wanted.get('sha256')}")
        shutil.rmtree(new, ignore_errors=True)
        with tarfile.open(tar) as t:
            t.extractall(new, filter="data")
        if not (new / "start").exists():
            raise ValueError(f"what {wanted['url']} gave has no start in it")
        shutil.rmtree(folder, ignore_errors=True)        # a folder with no start in it
        new.rename(folder)
        tar.unlink()

    def _write_back(self):
        """A `start` for this worker, as its unit starts it: what makes the way back work."""
        start = self.versions / self.own / "start"
        if start.exists():
            return
        start.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = os.environ.get("PYTHONPATH")
        start.write_text("#!/bin/sh\n# Start the worker as this machine's unit does (rook_switch.py).\n"
                         "unset ROOK_HUB_URL ROOK_KEY ROOK_NAME ROOK_VERSIONS ROOK_STATE PYTHONHOME VIRTUAL_ENV PYTHONPATH\n"
                         + (f"export PYTHONPATH={shlex.quote(path)}\n" if path else "")
                         + f"cd {shlex.quote(os.getcwd())} || exit 1\n"
                         f"exec {shlex.join([sys.executable, *sys.orig_argv[1:]])}\n")
        start.chmod(0o700)

    def _write_current(self, version):
        new = self.versions / "current.new"
        new.write_text(version + "\n")
        new.replace(self.versions / "current")

    def _env(self):
        return dict(os.environ, ROOK_HUB_URL=self.hub_url, ROOK_KEY=str(self.state / "key"), ROOK_NAME=self.name,
                    ROOK_VERSIONS=str(self.versions), ROOK_STATE=str(self.state))

    def go(self):
        """Become `next`: what this worker started ends, as it does when its unit restarts, and the
        other version's `start` takes this process over."""
        for pid in descendants(os.getpid()):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        start = str(self.versions / self.next / "start")
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            os.execve(start, [start], self._env())
        except OSError as e:
            self._write_current(self.own)
            sys.exit(f"rook worker: {start} cannot be run ({e}); this machine stays on version {self.own}.")


def descendants(pid):
    """Every process under `pid`."""
    children = {}
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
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
