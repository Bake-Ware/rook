"""The desktop's screen, keyboard and mouse, and notifications as built-in plugins (brief P5):
screen-desktop, hid-desktop and notification-desktop, 0.5's (origin/live rook/plugins/*-desktop)
ported to Python worker parts. Here, with stand-in tools on PATH that write down how they were run:
where they are announced (a Linux worker with a display, Windows, never the Android app); 0.5's cap
names, each with a one-line description and a schema; each tool chain in 0.5's order, a missing or
failing tool handing over to the next; typed text on stdin, never in a command line; a drag's button
let go when a step fails; notification text as data after "--"; the Windows scripts as 0.5 wrote them;
what they refuse; none of 0.5's bounds kept; and a real worker serving them. On a real desktop and a
headless Wayland session: the pull request (brief P5's proof)."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import sys
import types

import pytest

from test_default_plugins import DEFAULTS, Rig

DESKTOP = {
    "screen-desktop": ["screen.capture"],
    "hid-desktop": ["hid.click", "hid.drag", "hid.key", "hid.move", "hid.status", "hid.type"],
    "notification-desktop": ["notification.post"],
}
TOOLS = ("grim", "scrot", "spectacle", "gnome-screenshot", "import", "xdotool", "wtype", "ydotool", "notify-send")
PICTURE = b"\xff\xd8\xff\xe0 a stand-in JPEG \xff\xd9"

FAKE = f"""#!{sys.executable}
import json, os, sys
name = os.path.basename(sys.argv[0])
stdin = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({{"tool": name, "argv": sys.argv[1:], "stdin": stdin,
                        "env": {{k: v for k, v in os.environ.items() if k.startswith("ROOK_")}}}}) + "\\n")
how = os.environ.get("FAKE_" + name.upper().replace("-", "_"), "ok")
if how == "fail":
    sys.stderr.write(name + " cannot reach the display\\n")
    sys.exit(3)
if how == "fail-on-stdout":           # as ydotool does when its daemon is not there
    sys.stdout.write("failed to connect socket\\n")
    sys.exit(2)
if how == "ok" and name in ("grim", "scrot", "spectacle", "gnome-screenshot", "import"):
    with open(sys.argv[-1], "wb") as f:
        f.write({PICTURE!r})
"""


def part(name, java=None, display=True):
    """A plugin's worker part, run as a worker runs it: with a display in the environment or not, and
    with `java` as Chaquopy's module (None: absent)."""
    saved_java = sys.modules.pop("java", None)
    saved_env = {k: os.environ.pop(k, None) for k in ("WAYLAND_DISPLAY", "DISPLAY")}
    if java is not None:
        sys.modules["java"] = java
    if display:
        os.environ["WAYLAND_DISPLAY"] = "wayland-test"
    try:
        namespace = {}
        exec(compile((DEFAULTS / name / "worker.py").read_text(), name, "exec"), namespace)
        return namespace
    finally:
        sys.modules.pop("java", None)
        if saved_java is not None:
            sys.modules["java"] = saved_java
        os.environ.pop("WAYLAND_DISPLAY", None)
        for k, v in saved_env.items():
            if v is not None:
                os.environ[k] = v


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Stand-in tools: `install(*names)` puts them on a PATH that holds nothing else; `ran()` is how
    each was run, in order."""
    folder, log = tmp_path / "bin", tmp_path / "ran.jsonl"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()

    def install(*names, **how):
        for name in names:
            (folder / name).write_text(FAKE)
            (folder / name).chmod(0o755)
        for name, value in how.items():
            monkeypatch.setenv("FAKE_" + name.upper(), value)

    def ran():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return types.SimpleNamespace(install=install, ran=ran, tmp=tmp_path / "tmp")


def call(namespace, cap, args):
    return asyncio.run(namespace["CAPS"][cap].handler(args))


def refusal(namespace, cap, args):
    with pytest.raises(ValueError) as refused:
        call(namespace, cap, args)
    return str(refused.value)


# ------------------------------------------------------------------ where they are announced

def test_announced_on_a_linux_desktop_with_0_5s_names_each_with_a_one_line_description_and_a_schema():
    for name, caps in DESKTOP.items():
        declared = part(name)["CAPS"]
        assert sorted(declared) == caps, name
        for cap in declared.values():
            assert cap.description and "\n" not in cap.description
            assert cap.schema["type"] == "object" and cap.schema.get("additionalProperties") is False


def test_not_announced_without_a_display_or_on_the_android_app():
    java = types.ModuleType("java")
    for name in DESKTOP:
        assert part(name, display=False)["CAPS"] == {}, name
        assert part(name, java=java)["CAPS"] == {}, name     # never meets screen-android's and the rest


def test_a_real_worker_on_a_desktop_serves_them(tmp_path, tools, monkeypatch):
    tools.install("grim", "wtype", "notify-send")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")

    async def go():
        async with Rig(tmp_path) as rig:
            loaded = {p["name"]: p for p in rig.hub.get_worker(rig.guid)["plugins"]}
            assert all(name in loaded and "error" not in loaded[name] for name in DESKTOP), loaded
            assert {cap for caps in DESKTOP.values() for cap in caps} <= set(rig.announced())
            shot = await rig.ok("screen.capture", quality=40)
            assert base64.b64decode(shot["data"]) == PICTURE and shot["mime"] == "image/jpeg"
            assert await rig.ok("hid.type", text="hello") == ""
            assert await rig.ok("notification.post", text="the build is done") == ""
            assert (await rig.ok("hid.status")) == {"backend": "wtype", "pointer": None, "platform": "linux"}
            assert "takes no argument" in (await rig.refused("screen.capture", scale=2))["message"]
    asyncio.run(go())
    assert [r["tool"] for r in tools.ran()] == ["grim", "wtype", "notify-send"]


def test_a_real_worker_without_a_display_announces_none_of_them(tmp_path, monkeypatch):
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)

    async def go():
        async with Rig(tmp_path) as rig:
            loaded = {p["name"]: p for p in rig.hub.get_worker(rig.guid)["plugins"]}
            assert all(name in loaded and "error" not in loaded[name] for name in DESKTOP), loaded
            assert not set(rig.announced()) & {cap for caps in DESKTOP.values() for cap in caps}
    asyncio.run(go())


# ------------------------------------------------------------------ screen.capture

def test_capture_tries_0_5s_tools_in_order_and_removes_its_file(tools):
    screen = part("screen-desktop")
    tools.install("grim", "spectacle", "import", grim="fail")     # grim fails (KDE's Wayland), no scrot
    shot = call(screen, "screen.capture", {})
    assert shot == {"name": "screen.jpg", "mime": "image/jpeg", "bytes": len(PICTURE),
                    "data": base64.b64encode(PICTURE).decode()}
    ran = tools.ran()
    assert [r["tool"] for r in ran] == ["grim", "spectacle"]
    assert ran[0]["argv"][:4] == ["-t", "jpeg", "-q", "85"]                       # 0.5's quality when none given
    assert ran[1]["argv"][:3] == ["-b", "-n", "-o"] and ran[1]["argv"][3].startswith(str(tools.tmp))
    assert list(tools.tmp.iterdir()) == []                                          # read back and removed


def test_capture_a_region_and_a_quality(tools):
    screen = part("screen-desktop")
    tools.install("grim", "scrot", grim="fail")
    call(screen, "screen.capture", {"quality": 30, "x": 10, "y": 20, "w": 300, "h": 200})
    grim, scrot = tools.ran()
    assert grim["argv"][:6] == ["-t", "jpeg", "-q", "30", "-g", "10,20 300x200"]
    assert scrot["argv"][:5] == ["-q", "30", "-o", "-a", "10,20,300,200"]


def test_capture_says_what_failed_or_what_to_install(tools):
    screen = part("screen-desktop")
    assert "install one of grim, scrot, spectacle, gnome-screenshot, import" in refusal(screen, "screen.capture", {})
    tools.install("grim", "import", grim="fail", **{"import": "fail"})
    assert refusal(screen, "screen.capture", {}) == "import exited 3: import cannot reach the display"
    tools.install("spectacle", spectacle="silent", **{"import": "ok"})           # spectacle says 0 and writes nothing
    assert call(screen, "screen.capture", {})["bytes"] == len(PICTURE)            # so import is next
    assert [r["tool"] for r in tools.ran()][-3:] == ["grim", "spectacle", "import"]


def test_capture_refuses():
    screen = part("screen-desktop")
    assert "x, y, w and h together" in refusal(screen, "screen.capture", {"x": 1, "y": 2})
    assert "quality must be a whole number" in refusal(screen, "screen.capture", {"quality": "high"})
    assert "takes no argument preview" in refusal(screen, "screen.capture", {"preview": True})


def test_capture_on_windows_is_0_5s_powershell(tools):
    screen = part("screen-desktop")
    screen["WINDOWS"] = True
    seen = []

    async def run(argv):
        seen.append(argv)
        return base64.b64encode(PICTURE) + b"\r\n"
    screen["_run"] = run
    assert base64.b64decode(call(screen, "screen.capture", {"quality": 10})["data"]) == PICTURE
    assert seen[0][-2:] == ["-Command", screen["WINDOWS_CAPTURE"]] and "VirtualScreen" in seen[0][-1]


# ------------------------------------------------------------------ hid

def test_type_puts_the_text_on_stdin_and_a_failing_tool_hands_over(tools):
    hid = part("hid-desktop")
    tools.install("xdotool", "wtype", xdotool="fail")       # xdotool failing on a Wayland session
    call(hid, "hid.type", {"text": "s3cret pass", "enter": True})
    xdo, wtype = tools.ran()
    assert xdo["argv"] == ["type", "--clearmodifiers", "--file", "-"] and wtype["argv"] == ["-"]
    assert wtype["stdin"] == "s3cret pass\n" and not any("s3cret" in a for r in tools.ran() for a in r["argv"])


def test_key_with_each_tool(tools):
    hid = part("hid-desktop")
    tools.install("wtype")
    assert call(hid, "hid.key", {"key": "Enter", "mods": ["ctrl", "meta", "ctrl"]}) == \
        {"key": "Enter", "mods": ["ctrl", "meta"], "backend": "wtype"}
    assert tools.ran()[-1]["argv"] == ["-M", "ctrl", "-M", "logo", "-k", "Return", "-m", "logo", "-m", "ctrl"]
    tools.install("xdotool")
    call(hid, "hid.key", {"key": "XF86AudioPlay", "mods": ["shift"]})
    assert tools.ran()[-1] == {"tool": "xdotool", "argv": ["key", "--clearmodifiers", "shift+XF86AudioPlay"],
                               "stdin": "", "env": {}}


def test_key_with_ydotool_uses_event_codes(tools):
    hid = part("hid-desktop")
    tools.install("ydotool")
    call(hid, "hid.key", {"key": "a", "mods": ["ctrl"]})
    assert tools.ran()[-1]["argv"] == ["key", "29:1", "30:1", "30:0", "29:0"]
    assert "ydotool: unknown key Print" in refusal(hid, "hid.key", {"key": "Print"})


def test_move_click_and_drag(tools):
    hid = part("hid-desktop")
    tools.install("xdotool")
    call(hid, "hid.move", {"x": 5, "y": 6})
    assert call(hid, "hid.click", {"x": 1, "y": 2, "button": "right"}) == {"button": "right", "x": 1, "y": 2, "backend": "xdotool"}
    call(hid, "hid.drag", {"x1": 0, "y1": 0, "x2": 40, "y2": 50, "duration": "1m"})   # 0.5 refused over 10 s
    assert [r["argv"] for r in tools.ran()] == [
        ["mousemove", "5", "6"], ["mousemove", "1", "2", "click", "3"],
        ["mousemove", "0", "0", "mousedown", "1", "sleep", "60", "mousemove", "40", "50", "mouseup", "1"]]


def test_a_ydotool_drag_lets_go_of_the_button_when_a_step_fails(tools):
    hid = part("hid-desktop")
    tools.install("ydotool")
    original = hid["_run"]

    async def run(argv, **kw):
        if argv[1:3] == ["mousemove", "--absolute"] and argv[-1] == "9":
            raise ValueError("ydotool exited 1: the daemon went away")
        return await original(argv, **kw)
    hid["_run"] = run
    assert "the daemon went away" in refusal(hid, "hid.drag", {"x1": 1, "y1": 1, "x2": 9, "y2": 9, "duration": 0})
    assert [r["argv"] for r in tools.ran()] == [["mousemove", "--absolute", "-x", "1", "-y", "1"], ["click", "0x40"], ["click", "0x80"]]


def test_a_tool_that_says_why_on_stdout_is_heard(tools):
    hid = part("hid-desktop")
    tools.install("ydotool", ydotool="fail-on-stdout")
    assert refusal(hid, "hid.type", {"text": "x"}) == "ydotool exited 2: failed to connect socket"


def test_status_and_what_is_missing(tools):
    hid = part("hid-desktop")
    assert call(hid, "hid.status", {}) == {"backend": None, "pointer": None, "platform": "linux"}
    assert "install xdotool or ydotool" in refusal(hid, "hid.click", {})
    assert "not installed on this worker: xdotool, wtype, ydotool" in refusal(hid, "hid.type", {"text": "x"})


def test_hid_refuses():
    hid = part("hid-desktop")
    assert "give x and y together" in refusal(hid, "hid.click", {"x": 3})
    assert "button must be one of" in refusal(hid, "hid.click", {"button": "back"})
    assert "0 or more" in refusal(hid, "hid.move", {"x": -1, "y": 4})
    assert "letters, digits and _" in refusal(hid, "hid.key", {"key": "ctrl+alt+Delete"})
    assert "mods must be a list" in refusal(hid, "hid.key", {"key": "a", "mods": ["hyper"]})
    assert "not a duration" in refusal(hid, "hid.drag", {"x1": 0, "y1": 0, "x2": 1, "y2": 1, "duration": "soon"})
    assert "hid.type needs text" in refusal(hid, "hid.type", {})


def test_a_long_key_name_is_not_cut_off(tools):
    hid = part("hid-desktop")
    tools.install("xdotool")
    call(hid, "hid.key", {"key": "XF86MonBrightnessDown_LongerThan24"})     # 0.5 allowed 24 characters
    assert tools.ran()[-1]["argv"][-1] == "XF86MonBrightnessDown_LongerThan24"


def test_hid_on_windows_is_0_5s_powershell():
    hid = part("hid-desktop")
    hid["WINDOWS"] = True
    seen = []

    async def run(argv, stdin=None, env=None):
        seen.append((argv[-1], stdin, env))
        return ""
    hid["_run"] = run
    call(hid, "hid.type", {"text": "hi (there)", "enter": True})
    call(hid, "hid.move", {"x": 7, "y": 8})
    assert call(hid, "hid.key", {"key": "f5", "mods": ["ctrl"]}) == {"key": "f5", "mods": ["ctrl"]}
    call(hid, "hid.click", {"x": 1, "y": 2})
    call(hid, "hid.drag", {"x1": 1, "y1": 2, "x2": 3, "y2": 4, "duration": 0.5, "button": "right"})
    assert seen[0] == (hid["WIN_TYPE"], "hi (there)\n", None)
    assert seen[1] == (hid["WIN_MOVE"], None, {"ROOK_X": "7", "ROOK_Y": "8"})
    assert [s[2]["ROOK_SEQ"] for s in seen[2:]] == ["k:17:1 k:116:1 k:116:0 k:17:0", "p:1:2 m:2 m:4",
                                                     "p:1:2 m:8 s:500 p:3:4 m:16"]
    assert call(hid, "hid.status", {}) == {"backend": "sendinput", "pointer": "sendinput", "platform": "win32"}


# ------------------------------------------------------------------ notification.post

def test_notification_text_is_data_after_dashes(tools):
    notify = part("notification-desktop")
    tools.install("notify-send")
    assert call(notify, "notification.post", {"text": "--urgency=critical $(rm -rf ~)"}) == ""
    ran = tools.ran()[-1]
    assert ran["argv"] == ["-a", "rook", "--", "Rook", "--urgency=critical $(rm -rf ~)"]
    call(notify, "notification.post", {"text": "done", "title": "Build"})
    assert tools.ran()[-1]["argv"][-2:] == ["Build", "done"]


def test_notification_says_what_is_missing_or_failed(tools):
    notify = part("notification-desktop")
    assert "install libnotify" in refusal(notify, "notification.post", {"text": "x"})
    tools.install("notify-send", notify_send="fail")
    assert refusal(notify, "notification.post", {"text": "x"}) == "notify-send exited 3: notify-send cannot reach the display"
    assert "notification.post needs text" in refusal(notify, "notification.post", {})
    assert "takes no argument sender" in refusal(notify, "notification.post", {"text": "x", "sender": "me"})


def test_notification_on_windows_is_0_5s_balloon():
    notify = part("notification-desktop")
    notify["WINDOWS"] = True
    seen = []

    async def run(argv, env):
        seen.append((argv, env))
        return ""
    notify["_run"] = run
    call(notify, "notification.post", {"text": "'; Remove-Item C:\\ -Recurse; '", "title": "T"})
    argv, env = seen[0]
    assert argv[-1] == notify["BALLOON"] and "Remove-Item" not in argv[-1] and "-WindowStyle" in argv
    assert env == {"ROOK_TITLE": "T", "ROOK_TEXT": "'; Remove-Item C:\\ -Recurse; '"}


# ------------------------------------------------------------------ the Windows scripts parse

@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed here")
def test_the_windows_scripts_parse_in_powershell():
    scripts = [part("screen-desktop")["WINDOWS_CAPTURE"], part("notification-desktop")["BALLOON"],
               *(part("hid-desktop")[n] for n in ("WIN_TYPE", "WIN_MOVE", "WIN_SEQ"))]
    for script in scripts:
        done = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-Command",
                               "$e = $null; [void][Management.Automation.Language.Parser]::ParseInput($env:ROOK_SCRIPT, "
                               "[ref]$null, [ref]$e); $e.Count"], capture_output=True, text=True,
                              env={**os.environ, "ROOK_SCRIPT": script})
        assert done.stdout.strip() == "0", script + done.stdout + done.stderr
