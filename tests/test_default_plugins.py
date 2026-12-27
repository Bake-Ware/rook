"""Core's own caps as plugins installed by default (PL7): `net` (the network primitives, D3)
and `shell` (docs/inventory.md CAP-01, CAP-03, WRK4-070). A real hub, served, and a real
rook_worker over its real carrier (Telesthete over loopback WebSocket)."""

import asyncio
import hashlib
import io
import json
import os
import pathlib
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import time

import pytest

import rook_hub.plugins
from rook_hub import Hub, records
from rook_hub.plugins import DEFAULTS, older
from rook_worker import Worker

SHELL_CAPS = ["shell.env", "shell.exec", "shell.open", "shell.which"]
NET_CAPS = ["net.http", "net.tcp", "net.udp"]
NEW_CAPS = ["agents-claude-code.run", "agents-claude-code.turn", "battery.status", "file.list", "file.read", "file.search", "file.stat", "file.write",
            "shell.env", "worker.ping"]


async def until(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


def default_module(name):
    """A default plugin's worker part, run as a worker runs it, for its CAPS."""
    namespace = {}
    exec(compile((DEFAULTS / name / "worker.py").read_text(), name, "exec"), namespace)
    return namespace["CAPS"]


class Rig:
    """A served hub on a new data directory and one real worker, approved, over the real carrier."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    async def __aenter__(self):
        self.hub = Hub(self.tmp_path / "hub")
        host, port = await self.hub.serve("127.0.0.1", 0)
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        self.worker = Worker(self.tmp_path / "box", f"http://{host}:{port}", name="box", macs=[], knock_every=0.02)
        self.task = asyncio.create_task(self.worker.run())
        await until(lambda: any(p["key"] == self.worker.key for p in self.hub.list_pending()))
        self.guid = self.hub.approve(self.worker.key, user=self.alice)["guid"]
        await until(lambda: set(SHELL_CAPS + NET_CAPS) <= set(self.announced()))
        return self

    def announced(self):
        return [c["name"] for c in self.hub.get_worker(self.guid)["caps"] or []]

    async def call(self, cap, **args):
        return await self.hub.call(self.guid, cap, args, "a test of the default plugins", user=self.alice)

    async def ok(self, cap, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)      # a result over about a megabyte comes in pieces (brief 54)

    async def refused(self, cap, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "error" and reply["message"] and reply["next"], reply
        return reply

    async def output(self, stream, until_text, timeout=10.0):
        """Everything the stream has said, read until `until_text` is in it."""
        text, position, deadline = "", 0, time.monotonic() + timeout
        while until_text not in text:
            assert time.monotonic() < deadline, f"timed out waiting for {until_text!r}; got {text!r}"
            read = await self.hub.streams.read(stream, position, wait=1)
            position = read["next"]
            text += "".join(e.get("out", "") for e in read["entries"])
        return text

    async def __aexit__(self, *exc):
        self.worker.stop()
        await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), 5)
        await self.hub.stop_serving()
        self.hub.close()


# ------------------------------------------------------------------ installed by default

def test_a_new_hub_has_the_default_plugins_and_a_restart_keeps_them(tmp_path):
    hub = Hub(tmp_path / "hub")
    listed = hub.plugins.list()
    assert [p["name"] for p in listed] == ["access-android", "agent-runs", "agents-claude-code", "app-android", "appliance", "battery", "browser", "calendar", "call", "clipboard-android", "clock", "contact", "discord", "file", "firmware", "hid-android", "hid-desktop", "huddle", "knowledge", "location", "media-android", "net", "notification-android", "notification-desktop", "notify", "phone", "screen-android", "screen-desktop", "shell", "signin", "sms", "sound-android", "tasks", "telegram", "tv", "tv-roku", "ui-android", "voice-android", "whiteboard", "worker"]
    runs = listed[1]
    tvs = {p["name"]: p for p in listed if p["name"] in ("appliance", "tv", "tv-roku")}
    firmware = next(p for p in listed if p["name"] == "firmware")
    tasks = next(p for p in listed if p["name"] == "tasks")
    knowledge = next(p for p in listed if p["name"] == "knowledge")
    workbench = [p for p in listed if p["name"] in ("huddle", "whiteboard")]
    bridges = {p["name"]: p for p in listed if p["name"] in ("notify", "telegram", "discord")}
    signin = next(p for p in listed if p["name"] == "signin")
    browser = next(p for p in listed if p["name"] == "browser")
    files = next(p for p in listed if p["name"] == "file")
    voice = next(p for p in listed if p["name"] == "voice-android")
    assert all(p["worker"] and p["caps"] == [] and not p["site"] for p in listed
               if p not in (runs, firmware, tasks, knowledge, signin, browser, files, voice, *tvs.values(), *workbench, *bridges.values()))    # worker parts only
    assert not runs["worker"] and not runs["site"] and runs["caps"] == ["agent.follow", "agent.report", "agent.runs",
                                                                         "agent.send", "agent.skill", "agent.start",
                                                                         "agent.stop"]   # F1, F2; agent.skill from the house agent's plugin
    assert not any(p["name"] in ("agents", "attention", "speech", "remote-voice") for p in listed)   # Rookie's (the Rookie repo)
    assert browser["worker"] and browser["caps"] == ["browser.watch.keep"] and not browser["site"]   # a standing watch (cutover B3)
    assert files["worker"] and files["caps"] == ["file.send"] and not files["site"]    # from one worker to another (25 Dec)
    assert voice["worker"] and voice["caps"] == ["voice.ask", "voice.speak"] and not voice["site"]    # voice.tts's audio to a phone
    assert not signin["worker"] and signin["caps"] == [] and not signin["site"]        # signin: HTTP paths alone (O1)
    assert hub.plugins.paths["/token"][0] == "signin" and "/.well-known/oauth-protected-resource" in hub.plugins.paths
    assert not any(p["worker"] or p["site"] for p in bridges.values())                  # but the bridges: the hub's (P4)
    assert "notify.send" in bridges["notify"]["caps"] and bridges["telegram"]["record_types"] == ["telegram-link"]
    assert "discord.send" in bridges["discord"]["caps"] and bridges["discord"]["record_types"] == ["discord-link"]
    assert all(not p["worker"] and not p["site"] for p in workbench)                    # huddle, whiteboard: the hub's (P3)
    assert "huddle.post" in workbench[0]["caps"] and "whiteboard.write" in workbench[1]["caps"]
    assert not tasks["worker"] and "task.claim" in tasks["caps"] and tasks["site"]   # but tasks: the hub's and the site's (P1)
    assert not knowledge["worker"] and "knowledge.get" in knowledge["caps"] and knowledge["site"]   # and the wiki (cutover P2)
    assert tvs["appliance"]["worker"] and "appliance.add" in tvs["appliance"]["caps"]   # but appliance: the registry (T1)
    assert tvs["tv"]["worker"] and tvs["tv"]["drivers"] == ["tv"]                       # tv: a driver and tv.drive (T1)
    assert not tvs["tv-roku"]["worker"] and tvs["tv-roku"]["drivers"] == ["tv-roku"]    # tv-roku: a driver alone (T1)
    assert not any(p["site"] for p in tvs.values())                                     # no page: 0.5 had none (T1)
    assert not firmware["worker"] and "firmware.want" in firmware["caps"] and not firmware["site"]   # but firmware: the hub's (E1)
    assert not any(json.loads((DEFAULTS / p["name"] / "plugin.json").read_text()).get("site", {}).get("shell")
                   for p in listed)                                                 # no shell part: core has no dock (P5)
    first = {p["name"]: p["guid"] for p in listed}
    hub.close()

    again = Hub(tmp_path / "hub")                       # present: loaded as installed, nothing reinstalled
    assert {p["name"]: p["guid"] for p in again.plugins.list()} == first
    assert len(list((tmp_path / "hub" / "plugins").iterdir())) == 40
    again.close()


def test_a_plugin_a_person_installed_in_a_defaults_place_is_kept(tmp_path):
    replacement = tmp_path / "my-shell"
    replacement.mkdir()
    (replacement / "plugin.json").write_text(json.dumps({"name": "shell", "version": "9.0.0"}))
    hub = Hub(tmp_path / "hub")
    hub.plugins.install(replacement, {"user": hub.auth.create_user("Alice", "a password")["guid"], "token": None})
    hub.close()
    again = Hub(tmp_path / "hub")
    assert {p["name"]: p["version"] for p in again.plugins.list()} == {"access-android": "0.1.0", "agent-runs": "0.2.0", "agents-claude-code": "0.6.0",
                                                                     "app-android": "0.2.2", "appliance": "0.1.2", "battery": "0.3.1", "browser": "0.4.1",
                                                                     "calendar": "0.1.2", "call": "0.1.2",
                                                                     "clipboard-android": "0.1.0", "clock": "0.1.1",
                                                                     "contact": "0.1.2", "discord": "0.2.0", "file": "0.3.1", "firmware": "0.1.0",
                                                                     "hid-android": "0.2.0", "hid-desktop": "0.1.0", "huddle": "0.1.1",
                                                                     "knowledge": "0.1.0", "location": "0.1.1",
                                                                     "media-android": "0.1.0", "net": "0.1.0", "notification-android": "0.3.0",
                                                                     "notification-desktop": "0.1.0", "notify": "0.1.0",
                                                                     "phone": "0.2.1", "screen-android": "0.2.0", "screen-desktop": "0.1.0", "shell": "9.0.0", "signin": "0.1.0", "sms": "0.1.3",
                                                                     "sound-android": "0.1.0", "tasks": "0.1.1", "telegram": "0.2.0", "tv": "0.1.1", "tv-roku": "0.1.0",
                                                                     "ui-android": "0.1.0", "voice-android": "0.2.0", "whiteboard": "0.1.0", "worker": "0.1.0"}
    again.close()


def test_a_data_directory_made_before_the_default_plugins_gets_them_on_its_next_start(tmp_path):
    # A data directory made before there were default plugins: it has a database and no plugins.
    (tmp_path / "hub").mkdir()
    sqlite3.connect(tmp_path / "hub" / "hub.db").close()
    hub = Hub(tmp_path / "hub")
    assert [p["name"] for p in hub.plugins.list()] == ["access-android", "agent-runs", "agents-claude-code", "app-android", "appliance", "battery", "browser", "calendar", "call", "clipboard-android", "clock", "contact", "discord", "file", "firmware", "hid-android", "hid-desktop", "huddle", "knowledge", "location", "media-android", "net", "notification-android", "notification-desktop", "notify", "phone", "screen-android", "screen-desktop", "shell", "signin", "sms", "sound-android", "tasks", "telegram", "tv", "tv-roku", "ui-android", "voice-android", "whiteboard", "worker"]
    hub.close()


def test_a_person_plugin_at_an_older_version_is_replaced_and_one_not_in_dotted_numbers_is_left(tmp_path):
    hub = Hub(tmp_path / "hub")
    alice = {"user": hub.auth.create_user("Alice", "a password")["guid"], "token": None}
    for name, version in (("worker", "0.0.9"), ("battery", "beta")):
        folder = tmp_path / f"my-{name}"
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps({"name": name, "version": version}))
        hub.plugins.install(folder, alice)
    hub.close()
    again = Hub(tmp_path / "hub")
    versions = {p["name"]: p["version"] for p in again.plugins.list()}
    assert versions["worker"] == "0.1.0" and versions["battery"] == "beta"
    again.close()


def test_a_default_that_cannot_be_installed_is_logged_and_the_hub_starts(tmp_path, monkeypatch, caplog):
    shipped = tmp_path / "defaults"
    shutil.copytree(DEFAULTS / "worker", shipped / "worker")
    (shipped / "broken").mkdir()
    (shipped / "broken" / "plugin.json").write_text(json.dumps({"name": "broken", "version": "1.0.0",
                                                                "hub": {"module": "hub.py"}}))
    (shipped / "broken" / "hub.py").write_text("def setup(plugin):\n    raise RuntimeError('no')\n")
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", shipped)
    hub = Hub(tmp_path / "hub")
    assert [p["name"] for p in hub.plugins.list()] == ["worker"]
    assert "Plugin broken 1.0.0 was not installed" in caplog.text
    hub.close()


def test_older_compares_dotted_numbers_and_nothing_else():
    assert older("0.1.0", "0.2.0") and older("0.9", "0.10") and older("1", "1.0.1")
    assert not older("0.2.0", "0.2.0") and not older("0.1", "0.1.0") and not older("1.0.0", "0.9.9")
    assert not older("beta", "0.2.0") and not older("0.1.0-rc1", "0.2.0") and not older("0.1.0", "")


def test_each_default_cap_has_a_one_line_description_and_a_schema():
    for name, caps in (("net", NET_CAPS), ("shell", SHELL_CAPS)):
        declared = default_module(name)
        assert sorted(declared) == caps
        for cap in declared.values():
            assert cap.description and "\n" not in cap.description and len(cap.description.splitlines()) == 1
            assert cap.schema["type"] == "object" and cap.schema.get("additionalProperties") is False


# ------------------------------------------------------------- a real worker, its caps

def test_a_real_worker_gets_the_default_plugins_and_serves_them(tmp_path):
    asyncio.run(serves(tmp_path))


async def serves(tmp_path):
    async with Rig(tmp_path) as rig:
        # Announced with the schema and description the plugin declares (W3, W5).
        record = {c["name"]: c for c in rig.hub.get_worker(rig.guid)["caps"]}
        for name in ("net", "shell"):
            for cap_name, cap in default_module(name).items():
                assert record[cap_name]["description"] == cap.description
                assert record[cap_name]["schema"] == cap.schema
                assert record[cap_name]["returns"] == ("stream" if cap.opens_stream else "result")
        assert {p["name"] for p in rig.hub.get_worker(rig.guid)["plugins"]} == {"access-android", "agents-claude-code", "app-android", "appliance", "battery", "browser", "calendar", "call", "clipboard-android", "clock", "contact", "file", "hid-android", "hid-desktop", "location", "media-android", "net", "notification-android", "notification-desktop", "phone", "screen-android", "screen-desktop", "shell", "sms", "sound-android", "tv", "ui-android", "voice-android", "worker"}

        # shell.exec: argv with no shell; cmd in sh, with a pipe; the code; stdin; env; cwd.
        assert await rig.ok("shell.exec", argv=["echo", "a b", "$HOME"]) == \
            {"ok": True, "code": 0, "stdout": "a b $HOME\n", "stderr": ""}
        assert await rig.ok("shell.exec", cmd="printf 'one\\ntwo\\n' | wc -l; echo oops >&2; exit 3") == \
            {"ok": False, "code": 3, "stdout": "2\n", "stderr": "oops\n"}
        assert (await rig.ok("shell.exec", argv=["cat"], stdin="fed in"))["stdout"] == "fed in"
        assert (await rig.ok("shell.exec", cmd="echo $ROOK_TEST", env={"ROOK_TEST": "set"}))["stdout"] == "set\n"
        assert (await rig.ok("shell.exec", argv=["pwd"], cwd=str(tmp_path)))["stdout"] == f"{tmp_path}\n"
        bash = await rig.ok("shell.exec", cmd="echo ${BASH_VERSION:+bash}", shell="bash")
        assert bash == {"ok": True, "code": 0, "stdout": "bash\n", "stderr": "", "shell": "bash"}

        # A file written, read, listed and found, through commands.
        target = tmp_path / "notes" / "a.txt"
        await rig.ok("shell.exec", argv=["mkdir", "-p", str(target.parent)])
        await rig.ok("shell.exec", cmd=f"cat > '{target}'", stdin="hello from shell.exec\n")
        assert (await rig.ok("shell.exec", argv=["cat", str(target)]))["stdout"] == "hello from shell.exec\n"
        assert (await rig.ok("shell.exec", argv=["ls", str(target.parent)]))["stdout"] == "a.txt\n"
        found = await rig.ok("shell.exec", argv=["grep", "-rl", "from shell", str(tmp_path / "notes")])
        assert found["stdout"] == f"{target}\n"

        # shell.which.
        assert await rig.ok("shell.which", name="sh") == shutil.which("sh")
        assert await rig.ok("shell.which", name="no-such-program-here") is None

        # Calls that cannot be served fail with a reason and a next step (C3, W5).
        for args, said in [
                ({"argv": ["echo"], "cmd": "echo"}, "give argv or cmd, not both"),
                ({}, "give argv"),
                ({"argv": ["echo"], "shell": "bash"}, "shell applies to cmd"),
                ({"cmd": "dir", "shell": "cmd"}, "cmd.exe only exists on Windows workers; use shell sh"),
                ({"cmd": "ls", "shell": "fish"}, "shell must be one of"),
                ({"argv": ["no-such-program-here"]}, "find it with shell.which"),
                ({"argv": ["ls"], "cwd": str(tmp_path / "missing")}, "does not exist on this worker"),
                ({"argv": ["true"], "timeout": 0}, "timeout must be a number of seconds, more than 0"),
                ({"argv": ["true"], "timeout": "soon"}, "timeout must be a number of seconds"),
                ({"argv": ["true"], "timeout": True}, "timeout must be a number of seconds"),
                ({"argv": ["sh"], "stdin": 5}, "stdin must be a string")]:
            reply = await rig.refused("shell.exec", **args)
            assert reply["code"] == "cap_failed" and said in reply["message"], (args, reply)
        assert "give name" in (await rig.refused("shell.which"))["message"]
        unknown = await rig.refused("shell.nothing")
        assert unknown["code"] == "unknown_cap"

        # net: the primitives as before (D3), through the default plugin.
        assert "net.http" in rig.announced()


def test_powershell_needs_pwsh_and_runs_cmd_in_it(tmp_path, monkeypatch):
    """No PowerShell here, so: refused without pwsh; with a stand-in pwsh on PATH, the cmd
    reaches it with -Command, ending in the exit-code line, and the reply names the shell."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "pwsh").write_text('#!/bin/sh\nfor a in "$@"; do printf "[%s]" "$a"; done\n')
    (fake / "pwsh").chmod(stat.S_IRWXU)

    async def go():
        async with Rig(tmp_path) as rig:
            monkeypatch.setenv("PATH", "/usr/bin:/bin")
            if shutil.which("pwsh") is None:
                refused = await rig.refused("shell.exec", cmd="Get-Date", shell="powershell")
                assert "PowerShell (pwsh) is not installed" in refused["message"]
            monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
            ran = await rig.ok("shell.exec", cmd="Get-Date", shell="pwsh")
            assert ran["shell"] == "powershell" and ran["code"] == 0
            assert ran["stdout"].startswith("[-NoLogo][-NoProfile][-NonInteractive][-Command][")
            assert "Get-Date" in ran["stdout"] and "exit $LASTEXITCODE" in ran["stdout"]
    asyncio.run(go())


# ------------------------------------------------------------------- the terminal

def test_a_terminal_opened_typed_into_resized_and_closed(tmp_path):
    asyncio.run(terminal(tmp_path))


async def terminal(tmp_path):
    async with Rig(tmp_path) as rig:
        opened = await rig.call("shell.open", argv=["/bin/sh"], cols=100, rows=30, title="my terminal")
        assert opened["type"] == "stream_open", opened
        stream = opened["stream"]
        listed = await rig.hub.streams.read(stream, 0)
        assert listed["open"]

        # Typed into (the marker is worked out by the shell, so its echo of the typing does not match); the size it was opened at; resized; the new size reaches the program.
        await rig.hub.streams.write(stream, "stty size; echo mark-$((40+1))\n", user=rig.alice)
        assert "30 100" in await rig.output(stream, "mark-41")
        await rig.hub.streams.resize(stream, 80, 24, user=rig.alice)
        await asyncio.sleep(0.2)
        await rig.hub.streams.write(stream, "stty size; echo mark-$((40+2))\n", user=rig.alice)
        assert "24 80" in await rig.output(stream, "mark-42")

        # The command ends: the stream closes.
        await rig.hub.streams.write(stream, "exit\n", user=rig.alice)
        await until(lambda: closed(rig, stream))

        # A terminal closed by a client ends its command, and everything it started.
        pid_file = tmp_path / "pid"
        opened = await rig.call("shell.open", cmd=f"echo $$ > '{pid_file}'; sleep 1000; echo never")
        stream = opened["stream"]
        await until(lambda: pid_file.exists() and pid_file.read_text().strip())
        pid = int(pid_file.read_text())
        await rig.hub.streams.close(stream, "done with it", user=rig.alice)
        await until(lambda: gone(pid))

        # On pipes (pty false): input to its standard input, output and errors together.
        opened = await rig.call("shell.open", cmd="cat; echo to-stderr >&2", pty=False)
        stream = opened["stream"]
        await rig.hub.streams.write(stream, "through the pipe\n", user=rig.alice)
        assert "through the pipe" in await rig.output(stream, "through the pipe")
        await rig.hub.streams.close(stream, "done", user=rig.alice)

        # A login shell unless a command is given; its title is the command.
        opened = await rig.call("shell.open")
        assert opened["type"] == "stream_open" and opened["title"].endswith(" -l")
        await rig.hub.streams.close(opened["stream"], "done", user=rig.alice)

        # Refused with a reason and a next step.
        assert "cols must be a whole number" in (await rig.refused("shell.open", cols=0))["message"]
        assert "pty must be true or false" in (await rig.refused("shell.open", pty="yes"))["message"]


# ------------------------------------------- live's timeout and stdin (cutover C1, Bake 11 Dec)

def test_shell_exec_takes_timeout_and_shell_open_takes_stdin(tmp_path):
    """Live's shell.exec timeout and shell.open stdin, as live's plugin took them: the caller's own
    choice for that one call, applied only when given."""
    asyncio.run(timeout_and_stdin(tmp_path))


async def timeout_and_stdin(tmp_path):
    async with Rig(tmp_path) as rig:
        # A command that ends within its timeout answers as it would without one, int or float.
        assert await rig.ok("shell.exec", argv=["echo", "in time"], timeout=30) == \
            {"ok": True, "code": 0, "stdout": "in time\n", "stderr": ""}
        assert (await rig.ok("shell.exec", cmd="cat; exit 4", stdin="fed", timeout=2.5))["stdout"] == "fed"
        # One still running then: it, and what it started, are ended, and the call fails in live's words.
        pids = tmp_path / "pids"
        began = time.monotonic()
        reply = await rig.refused("shell.exec", cmd=f"sleep 1000 & echo $$ $! > '{pids}'; echo started; wait",
                                  timeout=0.5)
        assert time.monotonic() - began < 10
        assert reply["code"] == "cap_failed" and reply["message"] == (
            "shell.exec failed: timed out after 0.5s and was killed; anything it already did still happened. "
            "Use shell.open for long jobs."), reply
        for pid in map(int, pids.read_text().split()):
            await until(lambda: gone(pid))
        # Without one, nothing ends it: a command longer than the one above runs to its end.
        assert (await rig.ok("shell.exec", cmd="sleep 1; echo done"))["stdout"] == "done\n"

        # shell.open's stdin on pipes: fed first, then its input ends, so cat ends and the stream closes.
        opened = await rig.call("shell.open", argv=["cat"], pty=False, stdin="fed first\n")
        assert opened["type"] == "stream_open", opened
        assert "fed first" in await rig.output(opened["stream"], "fed first")
        await until(lambda: closed(rig, opened["stream"]))
        with rig.hub._lock:
            assert rig.hub.streams._row(opened["stream"])["closed_by"] == "worker"
        # On a terminal: typed first, and the terminal stays open for more.
        opened = await rig.call("shell.open", argv=["/bin/sh"], stdin="echo mark-$((40+3))\n")
        assert "mark-43" in await rig.output(opened["stream"], "mark-43")
        await rig.hub.streams.write(opened["stream"], "echo mark-$((40+4))\n", user=rig.alice)
        assert "mark-44" in await rig.output(opened["stream"], "mark-44")
        await rig.hub.streams.close(opened["stream"], "done", user=rig.alice)
        assert "stdin must be a string" in (await rig.refused("shell.open", stdin=["no"]))["message"]


def closed(rig, stream):
    with rig.hub._lock:
        row = rig.hub.streams._row(stream)
    return row["closed_at"] is not None


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:                                       # a zombie no one has reaped yet counts as gone
        return pathlib.Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].startswith("Z")
    except OSError:
        return True


# ------------------------------------------------------------------- the opt-out

def test_opting_a_worker_out_of_plugins_withdraws_the_default_caps(tmp_path):
    asyncio.run(opt_out(tmp_path))


async def opt_out(tmp_path):
    async with Rig(tmp_path) as rig:
        answer = await rig.hub.call("hub", "worker.plugins", {"worker": rig.guid, "receive": False},
                                    "test the opt-out", user=rig.alice)
        assert answer["type"] == "result", answer
        await until(lambda: not set(SHELL_CAPS + NET_CAPS) & set(rig.announced()))
        assert (await rig.refused("shell.exec", argv=["true"]))["code"] == "unknown_cap"
        assert (await rig.refused("net.http", url="http://127.0.0.1:9/"))["code"] == "unknown_cap"
        await rig.hub.call("hub", "worker.plugins", {"worker": rig.guid, "receive": True},
                           "test the opt-out", user=rig.alice)
        await until(lambda: set(SHELL_CAPS + NET_CAPS) <= set(rig.announced()))
        assert (await rig.ok("shell.exec", argv=["true"]))["ok"] is True


# ------------------------------------------------------- a hub made by an older core (PL7)

def kept(data):
    """What a start must leave as it was: users, tokens, workers and their keys, records, secrets."""
    db = sqlite3.connect(data / "hub.db")
    try:
        return {table: db.execute(f"SELECT {columns} FROM {table} ORDER BY 1, 2").fetchall()
                for table, columns in (("users", "*"), ("tokens", "*"), ("keys", "*"), ("records", "*"),
                                       ("secrets", "*"), ("plugin_optouts", "worker, 1"),
                                       ("workers", "guid, moniker, name, owner, approved_at, interval"))}
    finally:
        db.close()


def plugin_rows(data):
    db = sqlite3.connect(data / "hub.db")
    try:
        return db.execute("SELECT guid, name, version, folder, installed_at FROM plugins ORDER BY name").fetchall()
    finally:
        db.close()


def test_a_hub_made_by_an_older_core_gets_the_new_defaults_on_its_next_start(tmp_path, monkeypatch):
    asyncio.run(older_core(tmp_path, monkeypatch))


async def older_core(tmp_path, monkeypatch):
    # The defaults an older core shipped: net, and shell 0.1.0 without shell.env.
    old = tmp_path / "old-defaults"
    for name in ("net", "shell"):
        shutil.copytree(DEFAULTS / name, old / name)
    (old / "shell" / "plugin.json").write_text(json.dumps({"name": "shell", "version": "0.1.0",
                                                           "worker": {"python": {"module": "worker.py"}}}))
    with open(old / "shell" / "worker.py", "a") as f:
        f.write('\nCAPS.pop("shell.env")\n')
    data, key = tmp_path / "hub", tmp_path / "keys" / "vault.key"

    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", old)
    hub = Hub(data, vault_key_file=key)
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    hub.auth.mint("agent", user=alice)
    hub.vault.create({"scope": "hub", "name": "deploy-key", "value": "s3cret"}, {"user": alice, "token": None})
    records.store_blob(hub, b"kept bytes", "text/plain", "Kept", user=alice)
    assert {p["name"]: p["version"] for p in hub.plugins.list()} == {"net": "0.1.0", "shell": "0.1.0"}
    worker = Worker(tmp_path / "box", f"http://{host}:{port}", name="box", macs=[], knock_every=0.02)
    task = asyncio.create_task(worker.run())
    try:
        await until(lambda: any(p["key"] == worker.key for p in hub.list_pending()))
        guid = hub.approve(worker.key, user=alice)["guid"]

        def announced():
            return {c["name"] for c in hub.get_worker(guid)["caps"] or []}

        await until(lambda: set(NET_CAPS) | {"shell.exec"} <= announced())
        assert not set(NEW_CAPS) & announced()
        await hub.stop_serving()
        hub.close()
        before = kept(data)

        # The next start, by this core: file, battery and worker go in, shell goes to its version now.
        monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", DEFAULTS)
        hub = Hub(data, vault_key_file=key)
        assert {p["name"]: p["version"] for p in hub.plugins.list()} == {
            name: version for name, (version, _) in SHIPPED.items()}
        await hub.serve(host, port)                  # the same address: the worker's hub URL
        # The worker, never restarted, links again and is sent the new worker parts, as on any install.
        await until(lambda: set(NEW_CAPS + NET_CAPS + SHELL_CAPS) <= announced(), timeout=60)
        reply = await hub.call(guid, "worker.ping", {}, "the new default answers", user=alice)
        assert reply["type"] == "result" and reply["result"]["pong"] is True, reply
        reply = await hub.call(guid, "shell.env", {"name": "HOME"}, "the updated default answers", user=alice)
        assert reply["type"] == "result", reply
        await hub.stop_serving()
        hub.close()
        after = kept(data)
        assert after == before                                           # core makes no record of its own at that start
        rows = plugin_rows(data)
        assert len(list((data / "plugins").iterdir())) == 40   # one copy per plugin: shell 0.1.0's is gone

        # A second start with nothing new changes nothing.
        hub = Hub(data, vault_key_file=key)
        hub.close()
        assert plugin_rows(data) == rows and kept(data) == after
        assert len(list((data / "plugins").iterdir())) == 40
    finally:
        worker.stop()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
        if hub._runner is not None:
            await hub.stop_serving()


# ---------------------------------------------- a changed built-in carries a new version (brief 55)

# Each built-in plugin's version and a SHA-256 of its files, as shipped. A hub that already exists
# updates a built-in only when the shipped version is newer (brief 45), so a built-in whose files
# change at the same version never reaches it. When a test below says so, raise the version in the
# plugin's plugin.json and set its line here to what the test prints.
# Every version of every built-in plugin that has been merged, with a SHA-256 of its files (files_hash),
# oldest first (brief 55; made stricter after the dock's merge, when agents 0.1.0 was merged with new
# files and a hub that had the old 0.1.0 kept it). A line here is never changed once merged: a
# built-in whose files change gets a newer version and a new line, which the guard prints. The
# versions before house-agent's tip were read from its history, each with the files it last had.
RECORDED = {
    "access-android": {"0.1.0": "7017dbe7a519eb32e50a1a184462cfd528bef63c1a0f557e866e33d6f8a06ebd"},   # what Rook may do on the phone (AP9)
    "agent-runs": {"0.1.0": "b4b7ec860ab88e3bf16bb24451bdc0831fdbedbf59d06e95acb01b2f4a406f6e",   # agent runs (F1 part B)
                   "0.2.0": "ae86a99f687a9d6786ac03f38849d2ed87d599b3bd4b32ad959c97ca4c8b2cac"},   # agent.skill, from the house agent's plugin when it left core (the Rookie repo)
    "agents-claude-code": {"0.1.0": "79653aecb79c275eb65a7f1d5d88081c22f33e3f31767d3ef963aa47c26b8eeb",
                           "0.2.0": "8ba8ef43fb7160bc68a51939eb74dd0d074349f965c6e1f52ce15caa88e784e9",   # fork, schema, precompact
                           "0.2.1": "7d348fd4df50731a87406c363072e095badb72d58b24266f9f7fa3a7e2ef0b3a",   # the hook names itself (User-Agent)
                           "0.2.2": "b1fe650c04a51b06eb8a6a1f4026f7735ece517aa122d4d1c92a870d5c0b4453",   # announces nothing on a phone (AP6)
                           "0.3.0": "f6ac8c265daa280048d8328e05722ba3c76c53ed9fb0ba5040b99e521e4d26f8",   # endpoint, endpoint_key; the line before the JSON (S1)
                           "0.3.1": "34d52c06d1ebfd1030234e03c31a949828618be1b0e2743c9d629b5463fb1d4b",   # declares its settings: worker_config (AP9 part 3)
                           "0.4.0": "dcf8ad786957a70ffc04d0e0ceb20c7eee7a862f8b396e30a027fa40c516d1c6",   # tools; stream-json, words before bare markup (S2)
                           "0.5.0": "02dcdb60e09ec5ab759756585c33f0d60e75803a052e57211ba74f1234850291",   # progress: the turn as it happens (S3)
                           "0.6.0": "d33522285b5c47a728fbdfb70e78dac5e82ca00a51dd4b7b44b8f98990844822"},  # run: the agent-run harness (F1 part B)
    "app-android": {"0.1.0": "186e318f162c98e13f358d4f3bd568c0de8923038b93a987967d3e47e16be06c",   # the phone's apps (AP2)
                    "0.2.0": "0a908a78c34f3fcf29e22e7af0b664e1482dd88ca3b53dbe6d22fdc4d1e2b0c0",   # screen: true reads the screen (AP5)
                    "0.2.1": "07e43ed16a9d61ec5370afa8ed7487b7536219f5bfb18fc43f35ab7e66823cfc",   # every app, and why one cannot open, before the first unlock (AP8)
                    "0.2.2": "6e5e679a0a95f759f399c92d92f1fa195602c285e42405849d330218d5750e80"},   # a TV's apps
    "appliance": {"0.1.0": "5efebf1cd08211d5009998a46d2437a607e5ec96c31303dcabfa344500811fe1",   # the appliance registry: add, list, remove, discover (T1)
                  "0.1.1": "d021515c656a54da765b85b4c7756df44e274f1095f1f4f8fd104e2daa4f2fbd",  # import05.py: the live hub's TVs at cutover (G4)
                  "0.1.2": "d31b7d55b85928dd43e37e7b7dfa097cf470dd862f223b34ddd55aca34a77873"},  # import05.py finds a TV's owner whatever the case of the name (fix/import-person-case)
    "battery": {"0.1.0": "eb0cab1ebe8c526ac06b274905516c07cff649a18cf65c61f7708e31641cdd5a",
                "0.2.0": "51134f64c5cc2d0ec08126c0ca81b967deb2010763506f930c791f8c5e0f8a53",   # the phone's battery (AP2)
                "0.3.0": "19fb662978c74d9119a3394b9ba6e505f9ead0ab0fee0edfc06f71abb001f5c6",  # Windows' battery (W1)
                "0.3.1": "7d4f894451ca9c61bda3ab0e90d92e86c0ea44a8b380367b34988bccf503cdad"},   # not announced on a TV
    "browser": {"0.1.0": "7d9f8557481c8cb151484d82d676351a0d94b9b6d25a7f111f3c740a84049196",   # a real Chrome on a worker, over CDP (cutover B1)
                "0.2.0": "d404795b7d83bb056e32fbc04119639cafb2c35db077952e835558fa7a087cad",   # passwords from the vault; Chrome saves none (cutover B2)
                "0.3.0": "a6b850997a5305f4561a893acdc4ee33fc9ddc69893e4017168316a18b65fcd2",   # page events: browser.watch, and browser.watch.keep for a standing watch (cutover B3)
                "0.4.0": "75141f60ca3657f922e2a06eabd4f515160acdfa6e18d04e5f84d491253aa75b",   # a standing watch opens its browser, on its page (cutover B5)
                "0.4.1": "00cfd77e84fa86ae78702a95c2cb558b6b1ca8788ce258158cc8aa31bd3ad76e"},   # its skill and hub part no longer name the house agent (the Rookie repo)
    "calendar": {"0.1.0": "8ed79a12329783b54e293365758b4e20bd4f652b6a5fd964d0d69b4ea27aebe5",   # AP3
                 "0.1.1": "92bf977ba8a86ca9f21d83be5d97d20e92b2b346536d1829d6efc7d3cf6154c7",   # says so before the first unlock (AP8)
                 "0.1.2": "0476715ed66e37b4adb1b1c1e7692d6c86353db8b451912f85775fe4b854969a"},   # not announced on a TV
    "call": {"0.1.0": "1d9208c5d348f7d89cbcf9531912a800ee1dd5405a1094faf18cdae87e6b3e5c",   # AP3
             "0.1.1": "995712e1f542eb9c8cbaddc1e391516f4deaa702375427dc59fd5bac04d96045",   # says so before the first unlock (AP8)
             "0.1.2": "032b39cdffa08b1d46ef74a48cdaa657e7560ea6dd725ba46cedd431be6313d8"},   # not announced on a TV
    "clipboard-android": {"0.1.0": "a0f37225aa25fdca13be975ae5f9921f2cf0c4f3514a4d2fd3433922d0c2629c"},   # AP2
    "clock": {"0.1.0": "2074128434b7fde72d85dc84cceee02da921826601ba55a4058e04037f85595e",   # AP3
              "0.1.1": "027541bd6547df1b8ee4b04bad1a88d5816745c9b9185a39158fef7c3fbfe1e7"},   # not announced on a TV
    "contact": {"0.1.0": "75ab1e54ef8f92495ac01efdc3f1a4a4c5776e108802810480bc50ac91d83e75",   # AP3
                "0.1.1": "9cdd4237d5d481388465bfa9fd7df17cce1755917e8d4d91f80b2a1fdcfe11e1",   # says so before the first unlock (AP8)
                "0.1.2": "1e9e57fcb450108c079228275d5cdc0b1fdf877b86d279c1f4f3211458fb6b98"},   # not announced on a TV
    "file": {"0.1.0": "fabb70ed8cd611a826a9eae004f255cf3c282f7e20fb6853990780182655d216",
             "0.2.0": "be10d9d7242587b70941b096d90b21b8ea498ca0befa0c1f873dd5ec8b770bca",
             "0.2.1": "66be639ea10e4c21cdf6bd5d47f0e478ac8f9600e1046e429c63f0c6d9590b5b",   # /sdcard before the phone's first unlock (AP8)
             "0.3.0": "cf451c2613f803dbbd4739a893b3cac8eb52d07979d03d55e2812ca4e23aba88",   # pieces, hash, copy, move, mkdir, and file.send at the hub
             "0.3.1": "8e64cd5eabe8acc501569e225c77ea15696f1809e21a1951607d8f1a95854cf9"},   # unkept: contents are not kept at the hub; file.read's sha256
    "discord": {"0.1.0": "5b67dfad59d07c53e596a19e2c98fe86aa373a13b62527771adf944d5ed8c290",   # the band's Discord bot, a notify channel (cutover P4)
                "0.2.0": "ecf317cf9b6687f2e8a2b359a0e72eeb401aeaddf7d06c31f20916a905e0a8fa"},   # chat_agent blank by default: no house agent in core (the Rookie repo)
    "firmware": {"0.1.0": "91faad3eac30395d2275757396129f1d6cddde36a5b1b9e28cf23584a103ae3a"},   # the firmware feed (parity E1)
    "hid-android": {"0.1.0": "21dd8213339d8d7493122101e5cac124ede790b66950a347e5d889aa53de3630",   # taps, swipes, typing, keys (AP5)
                    "0.2.0": "2b314002f83b5feaa851b508b0f958bf03d14e283e9c1e1ddcdcf4dc8559eaf0"},   # a remote's keys
    "hid-desktop": {"0.1.0": "dae8047289f21b82f342485b9001ecfc8eaa558fca198b11fe9b13824e6c4188"},   # keyboard and mouse on a desktop (P5)
    "huddle": {"0.1.0": "9f8a1cceffcd401ba7a2abdf2b8134bdeccb95fdbc6647a05a939ee8d8c7432d",   # live's huddles on Core streams, and their import (cutover P3)
               "0.1.1": "979501d5b4454e691e858a23022492eeecc76d5dc25059a41ca45bac2180de4f"},   # a role mention with no agent.chat.send says so in not_told (the Rookie repo)
    "knowledge": {"0.1.0": "2eb8fccd0180d05d909e8246e5549ab7ece7303a16de038e3d868a7a0e4897be"},   # the wiki, from the live band (cutover P2)
    "location": {"0.1.0": "fc10ba4718f1d631a8a2168299c3e228549c8d87b3ff89b4d676356c2bd7f8d6",   # AP3
                 "0.1.1": "3cd2f4a3d9e44564a386f80e129d82eb640716353ed96b06fc255f8acb114e13"},   # not announced on a TV
    "media-android": {"0.1.0": "da73d33004317ee8de21ee0aa3a99cdbd287ea5655376560e299b0c1c33a71b8"},   # the phone's media (AP4)
    "net": {"0.1.0": "34e3b171d08b20d38388157725989321aa6ddd2131356eba1ef9421c4eada8f7"},
    "notification-android": {"0.1.0": "575ded1fb642196c6bcb3798002df77fa3f16d99f679d26f8bf4bfec31dc9c5f",   # AP4
                             "0.2.0": "640d6d737433e7eb4dd82848ab14580ad0f7cae2ad90c9dbc4c165a4cf97c817",   # expires_at kept, notification-android.received (AP7)
                             "0.3.0": "cd104ec0556d9ed6fcbaf3f9e8927b06d4392d93f9a176b660b368b8e7cf7297"},   # a TV's banner
    "notification-desktop": {"0.1.0": "2718364aa7eedcbb3d3135ca23f6d1409274e133272ffb62f1513617ace976fe"},   # a desktop notification (P5)
    "notify": {"0.1.0": "ee7f409b93bbd072320d1f5fffc58b844f89e02e4e35392f2313d873964955ec"},   # notify.send and notify.channels: phone, then the bots (cutover P4)
    "phone": {"0.1.0": "08a6199454b9e2daa784b6233e183bff6bfebda3ece190491b5198c54a009806",   # find, vibrate, torch (AP2)
              "0.1.1": "624242a8be87a87b6d471331659841c06ed072b38f30c2ce4435bb371976dbb7",  # vibrate without ms: 300 ms (PR 465)
              "0.2.0": "8cf00ba1582b4c29630240ac022f9171d6349b086290087e6a3df74646ee059b",   # phone.unlock (AP5)
              "0.2.1": "1874e75e9d03bfbeebfeae325acf88ca6a974d5822724692e4c4de02e934a8db"},   # not announced on a TV
    "screen-android": {"0.1.0": "ca0ed3254b118c77d3eb3b4ab28450ca4c285f629455d21f36c63264ea45b555",   # capture, on, keep-on (AP5)
                       "0.2.0": "caba54d60845f457f664044b7a1efbf994675435b0feb506463588ceb68497c6"},   # power.off and power.on on a TV
    "screen-desktop": {"0.1.0": "b9e4d997aea94bad5a8bb4b6c38afd21c3025f216782172ffff8101ef7d26cb9"},   # a desktop screenshot (P5)
    "shell": {"0.1.0": "df540c027d5e5da20fa01465b0426033570f62fe8b59a6cc2edcc10f574817b7",
              "0.2.0": "95a8ed17f73d6d3e5baa8107031c8ff1b5ed7ed3230accb1493c37372259f633",
              "0.3.0": "31b456adeaa73e0063c4a8e18b19268d8a21bdba41cd5acdfd8d3770f14b09db",
              "0.4.0": "d40819a1ad1615bd82667077ebeb5ee6cc14be84684a2832b5d6ed09b157b37f",
              "0.5.0": "f57565e2f29bb6eb1ba20b4d33ab3efa329f9699bd9280d3e27b54dac8f73733",
              "0.6.0": "53bc9736646d3d53c55e96e2671286e848f77be4da0ce49134750a1ddc1cf1f5",   # Windows: PowerShell, cmd, ConPTY (W1)
              "0.7.0": "0c6358cfd4d71f98d94d0f910033f7ba650a5f5034f8d443e0c3772eba957af5"},   # live's shell.exec timeout and shell.open stdin (cutover C1)
    "signin": {"0.1.0": "4d88796630a35bd582b770a7ce967db706c5fd31fb2f50a5bf726c0ed16ba773"},   # sign-in for claude.ai connectors: OAuth for the door (cutover O1)
    "sms": {"0.1.0": "4100a8e434df14f9f46ddd4667b37e82acc30e66e5a9b0343ab487cc62c75372",   # AP3
            "0.1.1": "1fc3002fcc08228936cf2862a9fcdcdc0de43118ad3daabb5e014c5d8684c027",   # names sms.received (AP7)
            "0.1.2": "f0c5c56e3497bd15f9f8aac68c9eb7eecf5c377c838453a05c832df4f772c92f",   # says so before the first unlock (AP8)
            "0.1.3": "b044b8ae65b777f7cfc9daf13366791e993891b33f77ee5305fbb1650eca3c0c"},   # not announced on a TV
    "sound-android": {"0.1.0": "bd87cf134638d18ae8e91520805709e32ad19fbdd4aa43cd15439d6c962d88e3"},   # AP2
    "tasks": {"0.1.0": "f06470a87c507333a42b52987e82fbd3cb63ec01cdc3c3c891cc2a8046116230",   # tasks, projects and concepts: live's task, project and concept plugins (cutover P1)
              "0.1.1": "4dcf0eb9cb13cb4f0fe10d6d641af64ff5c592a7fa61d6236a4deebc5cf8e6ef"},   # ticket-sweep reports with notify.send, not the house agent (the Rookie repo)
    "telegram": {"0.1.0": "c244008791cf6e5a949081f25e734fc759d6f89bbd6945b1efa08811d03bb168",   # the band's Telegram bot, a notify channel (cutover P4)
                 "0.2.0": "865b5a9a6129961f47e4c602cacc5178b26a3212320e76a001b17413bd9646d7"},   # chat_agent blank by default: no house agent in core (the Rookie repo)
    "tv": {"0.1.0": "4a9ccc249e1f2bcd95bbf158a0c221b0e6d0fccaef438f6cd00cde71b02b6ef8",   # LG webOS TVs as appliances: 0.5's tv driver and its worker part tv.drive (T1)
           "0.1.1": "db5fc30a9c6acbbe676ec38e3d3fbd70555a3f8fda0ca0f022877a33696b33e4"},  # import05.py: the live TVs' learned MACs at cutover (G4)
    "tv-roku": {"0.1.0": "8e1e7a802f81dd1318602da0ee76e84fd92832c4710e51b87f12cc1f0a20b711"},   # Roku players and TVs as appliances, over ECP by net.http (T1)
    "ui-android": {"0.1.0": "08679bb6e1d711a96d0899a8879f850f9b8d4518067eadfaf080c91342152d9e"},   # the screen by its labels (AP5)
    "voice-android": {"0.1.0": "feab902a4a191faa9960bf82cdf2955db4aed311f125a09f1d2cdfdfe6beb0f5",   # speaking aloud on the phone, and listening for the answer (0.5's voice-android)
                      "0.2.0": "b428ffd02a5c10ed1a387d6a4822c8384a5a3676107a45596b383aa46622b0c8"},   # voice.speak on a TV or a speaker too, volume for a speaker
    "whiteboard": {"0.1.0": "dbb52476317225b056b5b96cd24249a48868a075a782bbb6446abf227734c38b"},   # live's whiteboards, and their import (cutover P3)
    "worker": {"0.1.0": "451d156a0e1d8df3db76493f3626f89bba69e4cff287ccab8ad84abac1444dc0"},
}
SHIPPED = {name: next(reversed(versions.items())) for name, versions in RECORDED.items()}   # each one's newest
MERGED = "origin/house-agent"   # the branch whose merged built-ins the record must keep


def files_hash(folder):
    """SHA-256 over every file in a plugin's folder (its path and its bytes), __pycache__ left out."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        for part in (path.relative_to(folder).as_posix().encode("utf-8"), path.read_bytes()):
            digest.update(len(part).to_bytes(8, "big") + part)
    return digest.hexdigest()


def built_ins(defaults):
    """{name: (version, files hash)} of the built-in plugins in a defaults folder."""
    return {f.name: (json.loads((f / "plugin.json").read_text())["version"], files_hash(f))
            for f in defaults.iterdir() if (f / "plugin.json").is_file()}


def unversioned_changes(defaults, recorded):
    """Each way the built-ins in `defaults` differ from the record, saying what to do."""
    found = built_ins(defaults)
    problems = []
    for name in sorted(set(found) | set(recorded)):
        if name not in found:
            problems.append(f"{name} is in RECORDED but not under {defaults}: take it out of RECORDED.")
            continue
        version, digest = found[name]
        versions = recorded.get(name, {})
        if not versions:
            problems.append(f"{name} {version} is a new built-in: add it to RECORDED in tests/test_default_plugins.py:\n"
                            f"    {name!r}: {{{version!r}: {digest!r}}},")
        elif version in versions:
            if versions[version] != digest:
                problems.append(f"The files of the built-in plugin {name} differ from those recorded for its version "
                                f"{version}, so a hub that already has {version} keeps its old files (briefs 45, 55). "
                                f"Raise the version in hub/rook_hub/defaults/{name}/plugin.json and add the line this "
                                f"test then prints; never change a recorded line.")
        elif any(not older(was, version) for was in versions):
            newest = next(reversed(versions))
            problems.append(f"The built-in plugin {name} is {version}, which is not newer than {newest}, recorded "
                            f"before, so a hub that has {newest} keeps it. Give it a version newer than {newest}.")
        else:
            problems.append(f"The built-in plugin {name} is now {version}: add this to its versions in RECORDED in "
                            f"tests/test_default_plugins.py, after the others:\n    {version!r}: {digest!r},")
    return problems


def not_kept(merged, recorded, where):
    """Each built-in `merged` (from built_ins) whose version the record does not keep with those files."""
    return [f"{where} has the built-in plugin {name} {version} with files hashing {digest}, but RECORDED "
            f"{'says ' + recorded[name][version] if version in recorded.get(name, {}) else 'has no ' + version} for it. "
            f"Once merged, a version's files and its line never change: put the line back and give your changes a "
            f"newer version."
            for name, (version, digest) in sorted(merged.items()) if recorded.get(name, {}).get(version) != digest]


def test_a_built_in_plugin_whose_files_changed_has_a_new_version():
    problems = unversioned_changes(DEFAULTS, RECORDED)
    assert not problems, "\n\n".join(problems)
    for name, versions in RECORDED.items():      # oldest first, each newer than the one before
        listed = list(versions)
        assert all(older(a, b) for a, b in zip(listed, listed[1:])), (name, listed)


def test_the_record_keeps_what_was_merged(tmp_path):
    """The built-ins on house-agent, as merged, are in the record with their files unchanged, so a
    pull request cannot change a merged version's files by changing its line. Needs a git checkout
    that has origin/house-agent; a git archive export has none, and skips it."""
    root = DEFAULTS.parents[2]
    git = ["git", "-C", str(root)]
    if subprocess.run([*git, "rev-parse", "--verify", "--quiet", MERGED + "^{commit}"], capture_output=True).returncode:
        pytest.skip(f"no git checkout with {MERGED} here (a git archive export, say): nothing merged to compare with")
    archive = subprocess.run([*git, "archive", MERGED, "hub/rook_hub/defaults"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(tmp_path, filter="data")
    # A built-in that has left core since (Rookie's plugins, now in the Rookie repo) is
    # recorded where it went (the Rookie repo's tests/test_assistant_plugins.py), not here.
    merged = {name: v for name, v in built_ins(tmp_path / "hub" / "rook_hub" / "defaults").items()
              if (DEFAULTS / name / "plugin.json").is_file()}
    problems = not_kept(merged, RECORDED, MERGED)
    assert not problems, "\n\n".join(problems)


def test_the_version_guard_catches_what_it_should(tmp_path):
    shipped = tmp_path / "defaults"
    shutil.copytree(DEFAULTS, shipped, ignore=shutil.ignore_patterns("__pycache__"))
    assert unversioned_changes(shipped, RECORDED) == []

    # Core cec3ea0e's state: brief 54's files, at the versions from before them.
    for name, version in (("shell", "0.2.0"), ("file", "0.1.0")):
        manifest = json.loads((shipped / name / "plugin.json").read_text())
        (shipped / name / "plugin.json").write_text(json.dumps(dict(manifest, version=version)))
    problems = unversioned_changes(shipped, RECORDED)
    assert len(problems) == 2 and all("differ from those recorded for its version" in p for p in problems), problems
    shutil.rmtree(shipped)
    shutil.copytree(DEFAULTS, shipped, ignore=shutil.ignore_patterns("__pycache__"))

    # A file changed at the same version: raise the version.
    with open(shipped / "net" / "worker.py", "a") as f:
        f.write("# changed\n")
    [problem] = unversioned_changes(shipped, RECORDED)
    assert "files of the built-in plugin net differ from those recorded for its version 0.1.0" in problem
    assert "Raise the version in hub/rook_hub/defaults/net/plugin.json" in problem

    # Raised: the line to add is given; going back to an older version is refused.
    (shipped / "net" / "plugin.json").write_text((shipped / "net" / "plugin.json").read_text().replace("0.1.0", "0.1.1"))
    [problem] = unversioned_changes(shipped, RECORDED)
    assert f"'0.1.1': '{files_hash(shipped / 'net')}'," in problem
    (shipped / "shell" / "plugin.json").write_text((shipped / "shell" / "plugin.json").read_text().replace("0.7.0", "0.4.5"))
    assert any("shell is 0.4.5, which is not newer than 0.7.0" in p for p in unversioned_changes(shipped, RECORDED))

    # A new built-in, and one gone.
    shutil.copytree(shipped / "worker", shipped / "extra")
    shutil.rmtree(shipped / "battery")
    problems = unversioned_changes(shipped, RECORDED)
    assert any(p.startswith("battery is in RECORDED but not under") for p in problems)
    assert any(p.startswith("extra 0.1.0 is a new built-in") for p in problems)

    # The fault this was made stricter for: house-agent merged agents 0.1.0 (HA2), then a merge
    # changed its files and wrote the new hash over 0.1.0's line, and a hub with the first 0.1.0
    # kept it. The record no longer keeps what was merged, so the check of the merged branch fails.
    # (agents has left core; agent-runs stands in for it here.)
    merged = built_ins(DEFAULTS)
    version = merged["agent-runs"][0]                         # agent-runs' version now stands in for that 0.1.0
    changed = {name: dict(versions) for name, versions in RECORDED.items()}
    changed["agent-runs"][version] = "0" * 64                 # the line written over
    [problem] = not_kept(merged, changed, MERGED)
    assert problem.startswith(f"{MERGED} has the built-in plugin agent-runs {version} with files hashing {merged['agent-runs'][1]}")
    assert "never change" in problem
    assert not_kept(merged, RECORDED, MERGED) == []


def test_a_hub_with_shell_0_2_0_and_file_0_1_0_gets_the_versions_shipped(tmp_path, monkeypatch):
    asyncio.run(before_brief_54(tmp_path, monkeypatch))


async def before_brief_54(tmp_path, monkeypatch):
    # What a hub made before this change holds: shell 0.2.0 and file 0.1.0. Their copies here are
    # marked by one cap each, shell.was and file.was, so the test can see the old code go.
    old = tmp_path / "old-defaults"
    shutil.copytree(DEFAULTS, old, ignore=shutil.ignore_patterns("__pycache__"))
    for name, version, keep in (("shell", "0.2.0", "shell.which"), ("file", "0.1.0", "file.stat")):
        manifest = json.loads((old / name / "plugin.json").read_text())
        (old / name / "plugin.json").write_text(json.dumps(dict(manifest, version=version)))
        with open(old / name / "worker.py", "a") as f:
            f.write(f'\nCAPS["{name}.was"] = Cap("The copy of {name} {version} this test starts from.", '
                    f'{{"type": "object"}}, CAPS["{keep}"].handler)\n')
    data = tmp_path / "hub"
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", old)
    hub = Hub(data)
    host, port = await hub.serve("127.0.0.1", 0)
    alice = hub.auth.create_user("Alice", "a password")["guid"]
    assert {p["name"]: p["version"] for p in hub.plugins.list()} == {
        "access-android": "0.1.0", "agent-runs": "0.2.0", "agents-claude-code": "0.6.0", "app-android": "0.2.2", "appliance": "0.1.2",
        "battery": "0.3.1", "browser": "0.4.1", "calendar": "0.1.2", "call": "0.1.2", "clipboard-android": "0.1.0", "clock": "0.1.1", "contact": "0.1.2", "discord": "0.2.0",
        "file": "0.1.0", "firmware": "0.1.0", "hid-android": "0.2.0", "hid-desktop": "0.1.0", "huddle": "0.1.1", "knowledge": "0.1.0", "location": "0.1.1", "media-android": "0.1.0",
        "net": "0.1.0",
        "notification-android": "0.3.0", "notification-desktop": "0.1.0", "notify": "0.1.0", "phone": "0.2.1", "screen-android": "0.2.0", "screen-desktop": "0.1.0", "shell": "0.2.0", "signin": "0.1.0", "sms": "0.1.3",
        "sound-android": "0.1.0", "tasks": "0.1.1", "telegram": "0.2.0", "tv": "0.1.1", "tv-roku": "0.1.0", "ui-android": "0.1.0", "voice-android": "0.2.0",
        "whiteboard": "0.1.0", "worker": "0.1.0"}
    worker = Worker(tmp_path / "box", f"http://{host}:{port}", name="box", macs=[], knock_every=0.02)
    task = asyncio.create_task(worker.run())
    try:
        await until(lambda: any(p["key"] == worker.key for p in hub.list_pending()))
        guid = hub.approve(worker.key, user=alice)["guid"]

        def announced():
            return {c["name"] for c in hub.get_worker(guid)["caps"] or []}

        await until(lambda: {"shell.was", "file.was", "shell.exec", "file.read"} <= announced())
        await hub.stop_serving()
        hub.close()

        # The next start, by this core: shell and file at the versions shipped now (SHIPPED), and the
        # worker, never restarted, is sent them when it links again.
        monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", DEFAULTS)
        hub = Hub(data)
        assert {p["name"]: p["version"] for p in hub.plugins.list()} == {
            name: version for name, (version, _) in SHIPPED.items()}
        await hub.serve(host, port)
        await until(lambda: {"shell.exec", "file.read"} <= announced() and not {"shell.was", "file.was"} & announced(),
                    timeout=60)
        reply = await hub.call(guid, "shell.exec", {"argv": ["echo", "new"]}, "the new shell answers", user=alice)
        assert reply["type"] == "result" and reply["result"]["stdout"] == "new\n", reply
        reply = await hub.call(guid, "file.stat", {"path": str(tmp_path)}, "the new file answers", user=alice)
        assert reply["type"] == "result" and reply["result"]["type"] == "dir", reply
        assert [(p["name"], p["version"]) for p in hub.get_worker(guid)["plugins"]
                if p["name"] in ("shell", "file")] == [("file", SHIPPED["file"][0]), ("shell", SHIPPED["shell"][0])]
    finally:
        worker.stop()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
        if hub._runner is not None:
            await hub.stop_serving()
        hub.close()
