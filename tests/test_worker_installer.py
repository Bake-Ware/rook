"""The worker-only installer, deploy/install/install-worker.sh (brief U1), run for real without root and
without the network: its arguments and refusals, an install into a temp folder that joins a real hub with
a join code, a second run that keeps the identity, a background start where there is no user manager, and
an uninstall that removes exactly what it made.

Stand-ins on PATH take the place of what a test cannot use: `systemctl` runs a unit's ExecStart (with its
Environment and WorkingDirectory) as a background process and stops it again; `loginctl` says linger is
on; `uv` reports the version the script pins, makes a "venv" whose python is this test's own (the worker's
packages are already there) and installs nothing; `curl` and `wget` refuse anything off this machine.
HOME and XDG_CONFIG_HOME point into the test's folder, so nothing outside it is touched. The real
containers and machines are in the pull request's proof, not here."""

import asyncio
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

from test_door import mcp_client, tool

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "install" / "install-worker.sh"
MARK = "# Made by Rook's worker installer (deploy/install/install-worker.sh) for {}; --uninstall removes it."
UV_VERSION = re.search(r"UV_VERSION=(\S+)", SCRIPT.read_text()).group(1)
PATHS = {"PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("protocol/python", "hub"))}

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="as root the script writes system units in /etc")

SYSTEMCTL = r'''#!/usr/bin/env bash
# A stand-in for systemctl --user: units run as background processes; what was asked is logged.
units=${XDG_CONFIG_HOME}/systemd/user state=$STANDIN_STATE
echo "systemctl $*" >> "$state/calls"
[ "$1" = --user ] && shift
cmd=$1; shift
now=0; [ "${1:-}" = --now ] && { now=1; shift; }
start() {
  f=$units/$1.service
  wd=$(sed -n 's/^WorkingDirectory=//p' "$f")
  exe=$(sed -n 's/^ExecStart=//p' "$f")
  envs=(); while IFS= read -r line; do envs+=("$line"); done < <(sed -n 's/^Environment=//p' "$f")
  (cd "$wd" && exec env "${envs[@]}" $exe) >> "$state/$1.out" 2>&1 &
  echo $! > "$state/$1.pid"
}
stop() {
  [ -f "$state/$1.pid" ] && kill "$(cat "$state/$1.pid")" 2>/dev/null
  while [ -f "$state/$1.pid" ] && kill -0 "$(cat "$state/$1.pid")" 2>/dev/null; do sleep 0.1; done
  rm -f "$state/$1.pid"
}
case $cmd in
  show-environment) [ "${STANDIN_USER_MANAGER:-yes}" = yes ] ;;
  daemon-reload) exit 0 ;;
  enable) [ $now = 1 ] && for u in "$@"; do start "$u"; done; exit 0 ;;
  start) for u in "$@"; do start "$u"; done ;;
  stop|disable) for u in "$@"; do stop "$u"; done; exit 0 ;;
  *) exit 0 ;;
esac
'''

LOGINCTL = '#!/bin/sh\necho "loginctl $*" >> "$STANDIN_STATE/calls"\n[ "$1" = show-user ] && echo yes\nexit 0\n'

UV = r'''#!/usr/bin/env bash
# A stand-in for uv: the pinned version; "uv venv ... DIR" makes DIR/bin/python this test's python; "uv pip" does nothing.
echo "uv $*" >> "$STANDIN_STATE/calls"
case $1 in
  --version) echo "uv $STANDIN_UV_VERSION" ;;
  venv) dir=${!#}; mkdir -p "$dir/bin"
        printf '#!/bin/sh\nexec %s "$@"\n' "$STANDIN_PYTHON" > "$dir/bin/python"; chmod +x "$dir/bin/python" ;;
esac
'''

OFFLINE = '#!/bin/sh\necho "$(basename "$0") $*" >> "$STANDIN_STATE/calls"\necho "no network in tests" >&2\nexit 7\n'


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Box:
    """A throwaway HOME with the stand-ins on PATH."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.home, self.bin, self.state = tmp / "home", tmp / "bin", tmp / "state"
        for d in (self.home, self.bin, self.state):
            d.mkdir()
        for name, text in (("systemctl", SYSTEMCTL), ("loginctl", LOGINCTL), ("uv", UV), ("curl", OFFLINE),
                           ("wget", OFFLINE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.units = self.home / ".config" / "systemd" / "user"
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"),
                        PATH=f"{self.bin}:{os.environ['PATH']}", STANDIN_STATE=str(self.state),
                        STANDIN_PYTHON=sys.executable, STANDIN_UV_VERSION=UV_VERSION)
        self.env.pop("PYTHONPATH", None)

    def run(self, *args, **env):
        # Pipes, as shell.exec gives a command: the run ends only when nothing it started still holds them,
        # so a worker left holding the script's output hangs here (found in the background start).
        return subprocess.run(["bash", str(SCRIPT), *args], env=dict(self.env, **env), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)

    def calls(self):
        path = self.state / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def workers_of(self, folder):
        """The pids of rook_worker processes running from `folder`'s state."""
        found = []
        for proc in pathlib.Path("/proc").iterdir():
            try:
                line = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode()
            except (OSError, ValueError):
                continue
            if " -m rook_worker " in line and f" --state {folder}/worker " in line + " ":
                found.append(int(proc.name))
        return found

    def stop_all(self):
        for pid in self.state.glob("*.pid"):
            try:
                os.kill(int(pid.read_text()), signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
        for folder in self.home.iterdir():
            for pid in self.workers_of(folder):
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


class ScratchHub:
    """A real hub in a subprocess, with a join code and an agent token for its owner minted before it starts."""

    def __init__(self, tmp):
        from rook_hub import Hub
        data, key = tmp / "hub", tmp / "vault.key"
        hub = Hub(data, vault_key_file=key)
        owner = hub.auth.create_user("Owner", "a password")
        self.agent = hub.auth.mint("agent", user=owner["guid"])
        self.codes = [hub.auth.mint("join", user=owner["guid"]) for _ in range(3)]
        hub.close()
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.log = open(tmp / "hub.log", "w")
        self.proc = subprocess.Popen([sys.executable, "-m", "rook_hub", "--data", str(data), "--vault-key", str(key),
                                      "--host", "127.0.0.1", "--port", str(self.port)],
                                     env=dict(os.environ, **PATHS), stdout=self.log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                break
            except OSError:
                assert self.proc.poll() is None and time.monotonic() < deadline, (tmp / "hub.log").read_text()
                time.sleep(0.1)

    def door(self, check):
        """Run `check(call)` against the door, where call(name, **args) is one tool call."""
        async def go():
            async with mcp_client(f"{self.url}/mcp", self.agent) as session:
                async def call(name, **arguments):
                    failed, reply = await tool(session, name, **arguments)
                    assert not failed, reply
                    return reply
                return await check(call)
        return asyncio.run(go())

    def online(self, name):
        """Wait until a worker called `name` is online; its moniker."""
        async def check(call):
            for _ in range(200):
                found = [w["moniker"] for w in (await call("workers"))["workers"] if w["name"] == name and w["online"]]
                if found:
                    return found
                await asyncio.sleep(0.05)
            raise AssertionError(f"{name} never came online")
        return self.door(check)

    def stop(self):
        self.proc.send_signal(signal.SIGINT)
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


@pytest.fixture
def box(tmp_path):
    made = Box(tmp_path)
    yield made
    made.stop_all()


@pytest.fixture
def hub(tmp_path):
    made = ScratchHub(tmp_path)
    yield made
    made.stop()


def test_shellcheck_clean():
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck is not installed here")
    checked = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout


def test_arguments(box):
    shown = box.run("--help")
    assert shown.returncode == 0 and "--uninstall" in shown.stdout and "--code CODE" in shown.stdout
    for args, words in ((["--frobnicate"], "unknown option --frobnicate"),
                        (["http://a:1", "http://b:2"], "one hub address only (got http://a:1 and http://b:2)"),
                        (["192.168.1.185:8740"], "192.168.1.185:8740 is not a hub address"),
                        (["http://a:1", "--dir", "relative/place"], "--dir is a full path"),
                        (["http://a:1", "--name", "Bad_Name"], "--name is lowercase letters, digits and -")):
        refused = box.run(*args)
        assert refused.returncode == 2 and words in refused.stderr, (args, refused.stderr)
    nohub = box.run("--dir", str(box.home / "rc"), "--code", "x")
    assert nohub.returncode == 1 and "give the hub's address" in nohub.stderr
    assert not (box.home / "rc").exists()                                 # it stopped before making anything
    assert not any(c.startswith(("curl", "wget", "uv")) for c in box.calls())     # or fetching anything


def test_refuses_what_it_did_not_make(box):
    theirs = box.home / "theirs"
    theirs.mkdir()
    (theirs / "precious").write_text("keep me")
    refused = box.run("http://127.0.0.1:1", "--code", "x", "--dir", str(theirs))
    assert refused.returncode == 1 and f"{theirs} is there already and this installer did not make it" in refused.stderr
    refused = box.run("--uninstall", "--dir", str(theirs))
    assert refused.returncode == 1 and "was not made by this installer" in refused.stderr
    assert (theirs / "precious").read_text() == "keep me"
    box.units.mkdir(parents=True)
    unit = box.units / "rc-taken.service"
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    refused = box.run("http://127.0.0.1:1", "--code", "x", "--dir", str(box.home / "rc"), "--name", "rc-taken")
    assert refused.returncode == 1 and "a unit called rc-taken is there already" in refused.stderr
    assert unit.read_text() == "[Service]\nExecStart=/bin/true\n"


def test_refuses_another_machine(box, tmp_path):
    fake = tmp_path / "fake"
    fake.mkdir()
    for arch, words in (("armv7l", "this installer covers x86_64 and aarch64; this machine is armv7l."),):
        (fake / "uname").write_text(f'#!/bin/sh\n[ "$1" = -m ] && {{ echo {arch}; exit 0; }}\nexec {shutil.which("uname")} "$@"\n')
        (fake / "uname").chmod(0o755)
        refused = box.run("http://127.0.0.1:1", "--dir", str(box.home / "rc"), PATH=f"{fake}:{box.env['PATH']}")
        assert refused.returncode == 1 and words in refused.stderr, refused.stderr


def test_install_again_and_uninstall(box, hub):
    if not os.path.isdir("/run/systemd/system"):
        pytest.skip("the user-unit path is taken only where systemd runs")
    folder, machine = box.home / "rc", os.uname().nodename
    done = box.run(hub.url, "--code", hub.codes[0], "--dir", str(folder), "--name", "rc-test")
    assert done.returncode == 0, (done.stdout, done.stderr)
    [moniker] = hub.online(machine)
    assert f"Done: {machine} is a worker of {hub.url} as {moniker}" in done.stdout
    assert "Joining" in done.stdout and "Approved as " in done.stdout and "Linked to " in done.stdout
    assert f"uv {UV_VERSION}: a copy of this machine's" in done.stdout
    assert "Started: the user unit rc-test" in done.stdout

    unit = box.units / "rc-test.service"
    text = unit.read_text()
    assert text.splitlines()[0] == MARK.format(folder)
    assert f"ExecStart={folder}/venv/bin/python -m rook_worker {hub.url} --state {folder}/worker\n" in text
    assert f"WorkingDirectory={box.home}\n" in text and f"Environment=HOME={box.home}\n" in text and "Restart=always" in text and "WantedBy=default.target" in text
    assert hub.codes[0] not in text and "--code" not in text                   # the code is in no file
    facts = json.loads((folder / "install.json").read_text())
    assert facts["hub"] == hub.url and facts["mode"] == "user" and facts["unit"] == "rc-test" and facts["machine"] == machine
    assert {p.name for p in folder.iterdir()} >= {"bin", "src", "venv", "worker", "install.json", "install.log"}
    assert sorted(p.name for p in (folder / "src").iterdir()) == [".rook-version", "core", "protocol", "requirements.txt"]
    wanted = (folder / "requirements-worker.txt").read_text().splitlines()
    assert [w.split()[0].split(">")[0] for w in wanted] == ["PyNaCl", "telesthete", "websockets"]
    assert re.fullmatch(r"telesthete @ https://github\.com/Bake-Ware/telesthete/archive/[0-9a-f]{40}\.tar\.gz", wanted[1])
    calls = box.calls()
    assert "systemctl --user enable --now rc-test" in calls
    assert not any(c.startswith(("curl", "wget")) for c in calls)            # nothing left this machine

    async def shell(call):
        for _ in range(200):          # the hub pushes its default plugins to a new worker; shell.exec comes with them
            try:
                return await call("call", worker=moniker, cap="shell.exec", args={"cmd": "pwd"}, why="test")
            except AssertionError:
                await asyncio.sleep(0.05)
        raise AssertionError("shell.exec never answered")
    ran = hub.door(shell)
    assert ran["ok"] and ran["stdout"].strip() == str(box.home)

    # Run again with no address: an update in place, the same identity, no second join.
    identity = (folder / "worker" / "identity.json").read_text()
    again = box.run("--dir", str(folder), "--name", "rc-test")
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert "Installed here before" in again.stdout and "same identity" in again.stdout and "approved before" in again.stdout
    assert (folder / "worker" / "identity.json").read_text() == identity
    assert hub.online(machine) == [moniker]
    assert len(box.workers_of(folder)) == 1                                    # the old process was stopped first

    # Another hub, with the identity kept: refused, and the install is as it was.
    other = box.run("http://127.0.0.1:1", "--dir", str(folder), "--name", "rc-test")
    assert other.returncode == 1 and f"this worker belongs to the hub at {hub.url}" in other.stderr
    assert unit.read_text() == text

    gone = box.run("--uninstall", "--dir", str(folder), "--name", "rc-test")
    assert gone.returncode == 0 and f"its unit and {folder} are gone" in gone.stdout and moniker in gone.stdout
    assert not folder.exists() and not unit.exists() and box.workers_of(folder) == []
    assert "systemctl --user disable --now rc-test" in box.calls()


def test_no_user_manager_runs_it_in_the_background(box, hub):
    folder, machine = box.home / "bg", os.uname().nodename
    done = box.run(hub.url, "--code", hub.codes[1], "--dir", str(folder), STANDIN_USER_MANAGER="no")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "so no unit: the worker runs in the background" in done.stdout
    assert f"start it with {folder}/start.sh" in done.stdout
    [moniker] = hub.online(machine)
    assert not box.units.exists() or not list(box.units.iterdir())
    assert json.loads((folder / "install.json").read_text())["mode"] == "none"
    [pid] = box.workers_of(folder)
    assert (folder / "worker.pid").read_text().strip() == str(pid)

    again = box.run("--dir", str(folder), STANDIN_USER_MANAGER="no")
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert hub.online(machine) == [moniker] and len(box.workers_of(folder)) == 1 and box.workers_of(folder) != [pid]

    gone = box.run("--uninstall", "--dir", str(folder), STANDIN_USER_MANAGER="no")
    assert gone.returncode == 0 and not folder.exists()
    assert box.workers_of(folder) == []


def test_refused_code_leaves_a_folder_it_can_run_again(box, hub):
    folder = box.home / "bad"
    refused = box.run(hub.url, "--code", "not-a-token", "--dir", str(folder), STANDIN_USER_MANAGER="no")
    assert refused.returncode == 1
    assert "this machine didn't link to the hub: rook worker: the hub refused the join token." in refused.stderr
    assert box.workers_of(folder) == []
    done = box.run(hub.url, "--code", hub.codes[2], "--dir", str(folder), STANDIN_USER_MANAGER="no")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "Done: " in done.stdout
    assert box.run("--uninstall", "--dir", str(folder)).returncode == 0 and not folder.exists()
