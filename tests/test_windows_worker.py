"""The Rook Core worker on Windows (brief W1), as far as it can be tried off Windows. The real thing, on a
real Windows 10, is the pull request's proof.

Here, on Linux, with real processes on localhost: deploy/install/windows/rook_windows.py's supervisor keeps a
worker of an install folder laid out as install-worker.ps1 lays one out (src, venv, boot, bin/uv, install.json,
worker), joined with a join code; the hub wants another version and the worker gets it, prepares it with the
install's uv, and ends, and the supervisor starts that version: same key, same identity, the version the hub
wanted; the hub wants the installed build again and it is back, with nothing downloaded. uv is a stand-in that
makes a venv of this test's Python and installs nothing, so no network is needed.

And what Windows decides in code that runs anywhere: the worker's lines of requirements.txt (the same as
install-worker.sh takes), the shell plugin's commands for PowerShell and cmd.exe, and an installer that is
plain ASCII (Windows PowerShell 5.1 reads a saved script with no BOM as Windows-1252)."""

import asyncio
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys

import rook_build
from test_default_plugins import DEFAULTS
from test_first_run import ROOT, Started
from test_switch import cap
from test_worker_start import ask, set_up, worker_row

WINDOWS_MODULE = ROOT / "deploy" / "install" / "windows" / "rook_windows.py"
INSTALLER = ROOT / "deploy" / "install" / "install-worker.ps1"
OWN = rook_build.version(ROOT)

FAKE_UV = f"""#!{sys.executable}
# uv, as far as rook_windows.py prepare uses it: `venv ... DIR` makes a venv of the test's Python; `pip` installs nothing.
import os, pathlib, sys
if sys.argv[1] == "venv":
    python = pathlib.Path(sys.argv[-1]) / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\\nexec {sys.executable} \\"$@\\"\\n")
    python.chmod(0o755)
with open(pathlib.Path(__file__).with_name("uv.calls"), "a") as f:
    f.write(" ".join(sys.argv[1:3]) + "\\n")
"""


def load_windows():
    spec = importlib.util.spec_from_file_location("rook_windows_test", WINDOWS_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def copy_build(to, extra=""):
    """A worker source tree, as an install's src holds one; `extra` added to the worker makes another version."""
    for name, path in rook_build.files(ROOT):
        target = to / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    if extra:
        with open(to / "core" / "python" / "rook_worker.py", "a") as f:
            f.write(extra)
    return rook_build.version(to)


def an_install(root, hub):
    """An install folder as install-worker.ps1 makes one."""
    copy_build(root / "src")
    shutil.copytree(ROOT / "deploy" / "install" / "windows", root / "src" / "deploy" / "install" / "windows")
    (root / "boot").mkdir()
    shutil.copyfile(WINDOWS_MODULE, root / "boot" / "rook_windows.py")
    (root / "bin").mkdir()
    (root / "bin" / "uv").write_text(FAKE_UV)
    (root / "bin" / "uv").chmod(0o755)
    subprocess.run([str(root / "bin" / "uv"), "venv", "-q", str(root / "venv")], check=True)
    (root / "install.json").write_text(json.dumps({"by": "deploy/install/install-worker.ps1", "hub": hub,
                                                   "folder": str(root), "state": str(root / "worker")}))


async def lines_until(process, text, said):
    while line := await process.stdout.readline():
        said.append(line.decode().rstrip("\n"))
        if said[-1].startswith(text):
            return said[-1]
    raise AssertionError(f"never said {text!r}: {said} {(await process.stderr.read()).decode()}")


async def online(client, base, moniker, version):
    async with asyncio.timeout(60):
        while True:
            row = await worker_row(client, base, moniker)
            if row["online"] and row["facts"]["version"] == version:
                return row
            await asyncio.sleep(0.2)


def test_the_supervisor_keeps_a_worker_that_moves_to_the_version_its_hub_wants_and_back(tmp_path):
    asyncio.run(supervised(tmp_path))


async def supervised(tmp_path):
    root = tmp_path / "rook-core"
    supervisor = None
    async with Started(tmp_path / "data", tmp_path / "vault.key") as hub:
        client = await set_up(hub)
        try:
            an_install(root, hub.base)
            python = root / "venv" / "bin" / "python"
            path = os.pathsep.join(str(root / "src" / p) for p in ("protocol/python", "core/python"))

            # The installer's join: the worker in the foreground with the code, until it is linked.
            code = (await cap(client, hub.base, "token.create", {"purpose": "join"}))["result"]["token"]
            join = await asyncio.create_subprocess_exec(
                str(python), "-X", "utf8", str(root / "boot" / "rook_windows.py"), "run", hub.base, "--state",
                str(root / "worker"), "--root", str(root), "--code", code, env=dict(os.environ, PYTHONPATH=path),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            said = []
            linked = await lines_until(join, "Linked to ", said)
            assert said[0].startswith(f"Rook worker {os.uname().nodename}, version {OWN}, state in {root / 'worker'}")
            join.terminate()
            await join.wait()
            moniker = linked.removeprefix(f"Linked to {hub.base} as ").rstrip(".")
            key = (root / "worker" / "key").read_text()

            # The scheduled task's command: the supervisor, which starts the installed build.
            supervisor = await asyncio.create_subprocess_exec(
                str(python), "-X", "utf8", str(root / "boot" / "rook_windows.py"), "supervise", str(root),
                start_new_session=True)
            row = await online(client, hub.base, moniker, OWN)
            await cap(client, hub.base, "worker.interval", {"worker": moniker, "seconds": 1})

            # The hub wants another build: the worker gets it, prepares it with the install's uv, and ends; the
            # supervisor starts it. Same key, same identity, no knock.
            other = copy_build(tmp_path / "other", extra="\n# another build (test_windows_worker)\n")
            kept = tmp_path / "data" / "worker"
            kept.mkdir(exist_ok=True)
            rook_build.pack(tmp_path / "other", kept / f"{other}.tar.gz")
            assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": other}))["result"]["value"]["version"] == other
            row = await online(client, hub.base, moniker, other)
            versions = root / "worker" / "versions"
            assert (versions / "current").read_text() == other + "\n" and (versions / other / "ready").exists()
            assert (root / "bin" / "uv.calls").read_text().splitlines()[-2:] == ["venv -q", "pip install"]
            assert (root / "worker" / "key").read_text() == key
            log = (root / "worker.log").read_text()
            assert "supervisor: starting version " + other in log and "Moving to worker version " + other in log

            # Back to the installed build: nothing to get, the supervisor starts it again.
            calls = (root / "bin" / "uv.calls").read_text()
            assert (await cap(client, hub.base, "setting.set", {"key": "worker", "value": "this"}))["result"]["value"]["version"] == OWN
            row = await online(client, hub.base, moniker, OWN)
            assert (root / "bin" / "uv.calls").read_text() == calls
            status, view = await ask(client, "GET", hub.base + "/api/workers")
            assert view["pending"] == [] and [w["moniker"] for g in view["groups"] for w in g["workers"]] == [moniker]
            assert row["online"]
        finally:
            await client.close()
            if supervisor is not None:
                os.killpg(supervisor.pid, signal.SIGKILL)       # on Linux no job object ends the worker with it
                await supervisor.wait()


def test_a_start_after_a_move_starts_the_version_the_machine_is_on(tmp_path):
    windows = load_windows()
    (tmp_path / "rook-core" / "src").mkdir(parents=True)
    copy_build(tmp_path / "rook-core" / "src")
    sys.path.insert(0, str(ROOT / "core" / "python"))
    switch = windows.windows_switch_class()("http://127.0.0.1:9", tmp_path / "versions", OWN, tmp_path / "state",
                                            "box", tmp_path / "rook-core")
    switch.wanted = lambda: None
    assert switch.installed == OWN and switch.ready(OWN) and not switch.ready("other")
    folder = tmp_path / "versions" / "other"
    (folder / "src" / "core" / "python").mkdir(parents=True)
    (folder / "src" / "core" / "python" / "rook_worker.py").touch()
    (tmp_path / "versions" / "current").write_text("other\n")
    assert not switch.elsewhere()                       # not ready: its prepare has not worked
    (folder / "ready").touch()
    (folder / "venv" / "bin").mkdir(parents=True)
    (folder / "venv" / "bin" / "python").touch()
    assert switch.elsewhere() and switch.next == "other"
    switch.next = None
    switch.wanted = lambda: {"version": OWN}
    assert not switch.elsewhere() and switch.current() == OWN     # the hub wants this one again: back


def test_the_worker_requirements_are_the_linux_installers():
    windows = load_windows()
    text = (ROOT / "requirements.txt").read_text()
    script = (ROOT / "deploy" / "install" / "install-worker.sh").read_text()
    sed = script[script.index("sed -n -E -e '/^(PyNaCl"):].split('"$SRC.new/requirements.txt"')[0]
    linux = subprocess.run(["sh", "-c", sed + " /dev/stdin"], input=text, capture_output=True, text=True, check=True).stdout
    assert windows.worker_requirements(text) == linux
    assert "telesthete @ https://github.com/" in linux


def shell_on_windows():
    namespace = {}
    exec(compile((DEFAULTS / "shell" / "worker.py").read_text(), "shell", "exec"), namespace)
    namespace["WINDOWS"] = True
    return namespace


def test_the_shell_commands_on_windows():
    shell = shell_on_windows()
    argv, ran = shell["_command"]({"cmd": "Get-Date; echo \"a b\""})
    assert ran == "powershell" and argv[-2] == "-Command" and "Bypass" in argv
    assert argv[-1] == shell["PS_BEFORE"] + "Get-Date; echo \"a b\"" + shell["PS_AFTER"]
    line, ran = shell["_command"]({"cmd": 'echo "x" & ver', "shell": "cmd.exe"})
    assert ran == "cmd" and isinstance(line, shell["CmdLine"]) and line == 'echo "x" & ver'
    # The command is never in a command line: the inner cmd.exe takes it from ROOK_CMD, after the outer has
    # set the code page.
    assert shell["_line"](line).endswith(' /d /s /c "cmd /d /v:on /s /c "chcp 65001>nul & cmd /d /s /c "!ROOK_CMD!"""')
    env = shell["_cmd_environment"](line, {"Path": "x", "rook_cmd": "old"})
    assert env == {"Path": "x", "ROOK_CMD": 'echo "x" & ver'}
    assert shell["_cmd_environment"](["a.exe"], None) is None
    assert shell["_line"](["C:\\Program Files\\x.exe", 'say "hi"']) == '"C:\\Program Files\\x.exe" "say \\"hi\\""'
    assert shell["_command"]({"argv": ["C:\\tools\\a.exe", "b"]}) == (["C:\\tools\\a.exe", "b"], None)
    os.environ["ROOK_TEST_CASE"] = "old"
    try:
        env = shell["_environment"]({"env": {"rook_test_case": "new"}})
        assert env["rook_test_case"] == "new" and "ROOK_TEST_CASE" not in env   # Windows names have no case
    finally:
        del os.environ["ROOK_TEST_CASE"]
    for name in ("sh", "bash"):
        try:
            argv, ran = shell["_command"]({"cmd": "true", "shell": name})
            assert ran == name and argv[1:] == ["-c", "true"]
        except ValueError as e:
            assert "use shell powershell or cmd" in str(e)


def test_powershell_7_first_and_not_wsls_bash_as_0_5_did():
    shell = shell_on_windows()
    found = {}
    shell["shutil"] = type("shutil", (), {"which": staticmethod(lambda name, path=None: found.get(name))})
    found.update(powershell="C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe")
    assert shell["_command"]({"cmd": "1"})[0][0] == found["powershell"]
    found.update(pwsh="C:\\Program Files\\PowerShell\\7\\pwsh.exe")
    assert shell["_command"]({"cmd": "1"})[0][0] == found["pwsh"]
    found.update(bash="C:\\Windows\\System32\\bash.exe")
    try:
        shell["_command"]({"cmd": "true", "shell": "bash"})
        raise AssertionError("WSL's bash was taken")
    except ValueError as e:
        assert "WSL's is not used" in str(e)
    found.update(bash="C:\\Program Files\\Git\\bin\\bash.exe")
    assert shell["_command"]({"cmd": "true", "shell": "bash"}) == ([found["bash"], "-c", "true"], "bash")


def test_the_installer_is_plain_ascii_and_parses():
    text = INSTALLER.read_bytes()
    assert all(b < 127 for b in text), "Windows PowerShell 5.1 reads a saved script with no BOM as Windows-1252"
    pwsh = shutil.which("pwsh")
    if pwsh:
        done = subprocess.run([pwsh, "-NoProfile", "-Command", "$e = $null; [void][Management.Automation.Language.Parser]::"
                               f"ParseFile('{INSTALLER}', [ref]$null, [ref]$e); $e.Count"], capture_output=True, text=True)
        assert done.stdout.strip() == "0", done.stdout + done.stderr
