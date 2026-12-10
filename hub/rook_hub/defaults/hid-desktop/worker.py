"""hid-desktop: keyboard and mouse on the desktop a Linux or Windows worker runs on (brief P5), shipped
as a plugin installed by default. hid.type, hid.key, hid.move, hid.click, hid.drag and hid.status are
0.5's (origin/live rook/plugins/hid-desktop): the same names, arguments and replies. Key names and
buttons differ per tool, and click and drag are sequences, all worked out here, as 0.5 did.

Linux, as 0.5: xdotool (X11), then wtype (Wayland, keyboard only), then ydotool (Wayland, needs its
daemon). hid.type and hid.move try each in turn, so xdotool failing on a Wayland session hands over to
wtype; hid.key, hid.click and hid.drag use the first one installed. The tools reach the display the
worker's environment names (WAYLAND_DISPLAY, DISPLAY).

Windows, as 0.5: Windows PowerShell. Typing uses SendKeys and moves use Cursor; keys, clicks and drags
use user32's keybd_event, mouse_event and SetCursorPos. They reach the desktop of the account the
worker runs as. A step that lifts a key or a button runs even when an earlier one failed.

Typed text goes to the tool on stdin, never in its command line, where a process list shows it.

Where it is announced: as screen-desktop says, 0.5's installer test made at load (on Linux a display in
the worker's environment, Windows always, the Android app and other systems never), so it never meets
hid-android's caps.

Nothing here bounds a call (Bake, 17 November): 0.5's per-tool timeouts (4 s to 25 s), its manifest
timeouts, the key name's 24-character limit and drag's 10 s maximum are gone. `duration` is how long a
drag takes (0.5's 300ms when not given), not a limit."""

import asyncio
import os
import re
import shutil
import subprocess
import sys

from rook_worker import Cap

try:
    import java  # noqa: F401  (Chaquopy's: only in the Rook Android app)
    ANDROID = True
except ImportError:
    ANDROID = False

WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000      # CREATE_NO_WINDOW: no console flashes up on Windows
KEYBOARD = ("xdotool", "wtype", "ydotool")
POINTER = ("xdotool", "ydotool")
MODS = ("ctrl", "shift", "alt", "meta")
BUTTONS = ("left", "right", "middle")
KEY_NAME = re.compile(r"[A-Za-z0-9_]+")
UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}

# Key names -> X keysyms (xdotool, wtype). Unknown names pass through as keysyms (KEY_NAME keeps them
# to letters, digits and _).
KEYSYM = {"enter": "Return", "return": "Return", "escape": "Escape", "esc": "Escape",
          "tab": "Tab", "backspace": "BackSpace", "space": "space", "delete": "Delete",
          "insert": "Insert", "home": "Home", "end": "End", "pageup": "Page_Up",
          "pagedown": "Page_Down", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
          **{f"f{i}": f"F{i}" for i in range(1, 13)}}
XDO_MOD = {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "meta": "super"}
WTYPE_MOD = {"ctrl": "ctrl", "shift": "shift", "alt": "alt", "meta": "logo"}

# Linux input event codes (ydotool 1.x takes code:1 / code:0).
EVDEV = {"escape": 1, "esc": 1, "backspace": 14, "tab": 15, "enter": 28, "return": 28,
         "space": 57, "home": 102, "up": 103, "pageup": 104, "left": 105, "right": 106,
         "end": 107, "down": 108, "pagedown": 109, "insert": 110, "delete": 111,
         "ctrl": 29, "shift": 42, "alt": 56, "meta": 125,
         **{str(d): 2 + (d - 1) % 10 for d in range(10)},
         **{f"f{i}": 58 + i for i in range(1, 11)}, "f11": 87, "f12": 88}
for _row, _start in (("qwertyuiop", 16), ("asdfghjkl", 30), ("zxcvbnm", 44)):
    EVDEV.update({c: _start + i for i, c in enumerate(_row)})

XDO_BUTTON = {"left": "1", "middle": "2", "right": "3"}
YDO_BUTTON = {"left": 0x00, "right": 0x01, "middle": 0x02}   # | 0x40 down, | 0x80 up

# Windows virtual-key codes, and mouse_event's (down, up) flags.
VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "meta": 0x5B, "enter": 0x0D, "return": 0x0D,
      "escape": 0x1B, "esc": 0x1B, "tab": 0x09, "backspace": 0x08, "space": 0x20,
      "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D, "delete": 0x2E,
      **{f"f{i}": 0x6F + i for i in range(1, 13)},
      **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}}
WIN_BUTTON = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}

WIN_TYPE = ("Add-Type -AssemblyName System.Windows.Forms; [Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false; "
            "$t = [Console]::In.ReadToEnd() -replace '[+^%~(){}\\[\\]]', '{$0}'; $t = $t -replace \"`r?`n\", '{ENTER}'; "
            "[System.Windows.Forms.SendKeys]::SendWait($t)")
WIN_MOVE = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "[System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point([int]$env:ROOK_X, [int]$env:ROOK_Y)")
# ROOK_SEQ: space-separated steps k:<vk>:<1 down|0 up>, m:<mouse_event flags>, p:<x>:<y>, s:<ms>.
# The last step, which lifts a key or a button, runs even when an earlier one fails.
WIN_SEQ = (
    "$u = Add-Type -Namespace RookHid -Name U -PassThru -MemberDefinition '"
    "[DllImport(\"user32.dll\")] public static extern void keybd_event(byte v, byte s, uint f, UIntPtr e); "
    "[DllImport(\"user32.dll\")] public static extern void mouse_event(uint f, int x, int y, uint d, UIntPtr e); "
    "[DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x, int y);'; "
    "$steps = $env:ROOK_SEQ.Split(' '); try { foreach ($s in $steps[0..($steps.Length - 2)]) { $a = $s.Split(':'); switch ($a[0]) { "
    "'k' { $u::keybd_event([byte]$a[1], 0, $(if ($a[2] -eq '1') { 0 } else { 2 }), [UIntPtr]::Zero) } "
    "'m' { $u::mouse_event([uint32]$a[1], 0, 0, 0, [UIntPtr]::Zero) } "
    "'p' { [void]$u::SetCursorPos([int]$a[1], [int]$a[2]) } "
    "'s' { Start-Sleep -Milliseconds ([int]$a[1]) } } } } finally { $a = $steps[-1].Split(':'); "
    "if ($a[0] -eq 'k') { $u::keybd_event([byte]$a[1], 0, 2, [UIntPtr]::Zero) } "
    "elseif ($a[0] -eq 'm') { $u::mouse_event([uint32]$a[1], 0, 0, 0, [UIntPtr]::Zero) } }")


class Missing(Exception):
    """The tool is not installed on this worker."""


# ------------------------------------------------------------------ arguments

def _check(args, cap, allowed, required=()):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed) or 'none'}")
    for name in required:
        if args.get(name) is None:
            raise ValueError(f"{cap} needs {name}")


def _pixel(args, name):
    value = args.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a whole number of pixels, 0 or more")
    return value


def _choice(args, name, choices, default):
    value = args.get(name, default)
    if value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}")
    return value


def seconds(value):
    """A duration: a number of seconds, or text such as 300ms, 1.5s, 1m or 1m30s (0.5's forms)."""
    if isinstance(value, bool):
        raise ValueError(f"duration: not a duration: {value!r}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("duration must be 0 or more")
        return float(value)
    text = str(value).strip()
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text)
    if not text or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"duration: not a duration: {value!r} (say 300ms, 1.5s or a number of seconds)")
    return sum(float(n) * UNITS[u] for n, u in parts)


# ------------------------------------------------------------------ running the tools

def _powershell():
    """Windows PowerShell (5.1), which always has System.Windows.Forms, as 0.5 ran."""
    return shutil.which("powershell") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                      "WindowsPowerShell", "v1.0", "powershell.exe")


def _ps(script):
    return [_powershell(), "-NoProfile", "-NonInteractive", "-Command", script]


async def _run(argv, stdin=None, env=None):
    """Run `argv` on this worker: its output, as text. A missing program raises Missing; a failing one,
    ValueError with its own words. A stopped call kills it."""
    options = {"creationflags": NO_WINDOW} if WINDOWS else {}
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env={**os.environ, **env} if env else None, **options)
    except FileNotFoundError:
        raise Missing(argv[0]) from None
    try:
        out, err = await proc.communicate(stdin.encode("utf-8") if stdin is not None else None)
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        said = (err.strip() or out.strip()).decode("utf-8", errors="replace")   # ydotool says why on stdout
        raise ValueError(f"{os.path.basename(argv[0])} exited {proc.returncode}" + (f": {said}" if said else ""))
    return out.decode("utf-8", errors="replace").rstrip("\r\n")


async def _try(tries, **kw):
    """The first of `tries` that runs; a missing or failing one hands over to the next."""
    missing, failed = [], None
    for argv in tries:
        try:
            return await _run(argv, **kw)
        except Missing:
            missing.append(argv[0])
        except ValueError as e:
            failed = e
    if failed is not None:
        raise failed
    raise ValueError(f"not installed on this worker: {', '.join(missing)}; install one with the distribution's "
                     "package manager")


def _which(tools):
    return next((name for name in tools if shutil.which(name)), None)


def _tool(tools, what):
    name = _which(tools)
    if name is None:
        raise ValueError(f"no {what} tool on this worker: install {' or '.join(tools)}")
    return name


async def _seq(steps):
    await _run(_ps(WIN_SEQ), env={"ROOK_SEQ": " ".join(steps)})


# ------------------------------------------------------------------ the caps

async def type_text(args):
    _check(args, "hid.type", ("text", "enter"), ("text",))
    text, enter = args["text"], args.get("enter", False)
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if not isinstance(enter, bool):
        raise ValueError("enter must be true or false")
    stdin = text + ("\n" if enter else "")
    if WINDOWS:
        return await _try([_ps(WIN_TYPE)], stdin=stdin)
    return await _try([["xdotool", "type", "--clearmodifiers", "--file", "-"], ["wtype", "-"],
                       ["ydotool", "type", "--file", "-"]], stdin=stdin)


async def move(args):
    _check(args, "hid.move", ("x", "y"), ("x", "y"))
    x, y = _pixel(args, "x"), _pixel(args, "y")
    if WINDOWS:
        return await _try([_ps(WIN_MOVE)], env={"ROOK_X": str(x), "ROOK_Y": str(y)})
    return await _try([["xdotool", "mousemove", str(x), str(y)],
                       ["ydotool", "mousemove", "--absolute", "-x", str(x), "-y", str(y)]])


async def key(args):
    _check(args, "hid.key", ("key", "mods"), ("key",))
    key = args["key"]
    if not isinstance(key, str) or not KEY_NAME.fullmatch(key):
        raise ValueError("key must be a key name: letters, digits and _ (enter, escape, f5, a, Print)")
    mods = args.get("mods") or []
    if not isinstance(mods, list) or any(m not in MODS for m in mods):
        raise ValueError(f"mods must be a list of {', '.join(MODS)}")
    mods = list(dict.fromkeys(mods))
    name = key.lower() if len(key) > 1 else key
    if WINDOWS:
        if name.lower() not in VK:
            raise ValueError(f"unknown key: {key}")
        vks, vk = [VK[m] for m in mods], VK[name.lower()]
        await _seq([*(f"k:{v}:1" for v in vks), f"k:{vk}:1", f"k:{vk}:0", *(f"k:{v}:0" for v in reversed(vks))])
        return {"key": key, "mods": mods}
    tool = _tool(KEYBOARD, "keyboard")
    sym = KEYSYM.get(name, key)
    if tool == "xdotool":
        await _run(["xdotool", "key", "--clearmodifiers", "+".join([*(XDO_MOD[m] for m in mods), sym])])
    elif tool == "wtype":
        argv = ["wtype"]
        for m in mods:
            argv += ["-M", WTYPE_MOD[m]]
        argv += ["-k", sym]
        for m in reversed(mods):
            argv += ["-m", WTYPE_MOD[m]]
        await _run(argv)
    else:
        code = EVDEV.get(name.lower())
        if code is None:
            raise ValueError(f"ydotool: unknown key {key} (use a key name: enter, escape, f5, a letter or digit)")
        codes = [EVDEV[m] for m in mods]
        await _run(["ydotool", "key", *(f"{c}:1" for c in codes), f"{code}:1", f"{code}:0",
                    *(f"{c}:0" for c in reversed(codes))])
    return {"key": key, "mods": mods, "backend": tool}


async def click(args):
    _check(args, "hid.click", ("x", "y", "button"))
    button = _choice(args, "button", BUTTONS, "left")
    if (args.get("x") is None) != (args.get("y") is None):
        raise ValueError("give x and y together, or neither")
    x, y = (None, None) if args.get("x") is None else (_pixel(args, "x"), _pixel(args, "y"))
    if WINDOWS:
        down, up = WIN_BUTTON[button]
        await _seq([*([f"p:{x}:{y}"] if x is not None else []), f"m:{down}", f"m:{up}"])
        return {"button": button, "x": x, "y": y}
    tool = _tool(POINTER, "pointer")
    if tool == "xdotool":
        move_to = ["mousemove", str(x), str(y)] if x is not None else []
        await _run(["xdotool", *move_to, "click", XDO_BUTTON[button]])
    else:
        if x is not None:
            await _run(["ydotool", "mousemove", "--absolute", "-x", str(x), "-y", str(y)])
        await _run(["ydotool", "click", f"0x{YDO_BUTTON[button] | 0xC0:02X}"])
    return {"button": button, "x": x, "y": y, "backend": tool}


async def drag(args):
    _check(args, "hid.drag", ("x1", "y1", "x2", "y2", "duration", "button"), ("x1", "y1", "x2", "y2"))
    x1, y1, x2, y2 = (_pixel(args, name) for name in ("x1", "y1", "x2", "y2"))
    secs = seconds(args.get("duration", "300ms"))
    button = _choice(args, "button", BUTTONS, "left")
    if WINDOWS:
        down, up = WIN_BUTTON[button]
        await _seq([f"p:{x1}:{y1}", f"m:{down}", f"s:{int(secs * 1000)}", f"p:{x2}:{y2}", f"m:{up}"])
        return {"from": [x1, y1], "to": [x2, y2], "button": button}
    tool = _tool(POINTER, "pointer")
    if tool == "xdotool":
        b = XDO_BUTTON[button]
        await _run(["xdotool", "mousemove", str(x1), str(y1), "mousedown", b, "sleep", f"{secs:g}",
                    "mousemove", str(x2), str(y2), "mouseup", b])
    else:
        b = YDO_BUTTON[button]
        await _run(["ydotool", "mousemove", "--absolute", "-x", str(x1), "-y", str(y1)])
        await _run(["ydotool", "click", f"0x{b | 0x40:02X}"])
        try:
            await asyncio.sleep(secs)
            await _run(["ydotool", "mousemove", "--absolute", "-x", str(x2), "-y", str(y2)])
        finally:   # never leave the button held
            await _run(["ydotool", "click", f"0x{b | 0x80:02X}"])
    return {"from": [x1, y1], "to": [x2, y2], "button": button, "backend": tool}


async def status(args):
    _check(args, "hid.status", ())
    if WINDOWS:
        return {"backend": "sendinput", "pointer": "sendinput", "platform": "win32"}
    return {"backend": _which(KEYBOARD), "pointer": _which(POINTER), "platform": "linux"}


def _desktop():
    """Whether this worker has a desktop to type into: 0.5's installer's test, made at load."""
    if ANDROID:
        return False
    if WINDOWS:
        return True
    return sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


_XY = {"type": "integer", "minimum": 0}
_BUTTON = {"type": "string", "enum": list(BUTTONS), "default": "left"}

CAPS = {} if not _desktop() else {
    "hid.type": Cap(
        "Type text into whatever has focus, as a keyboard would (a newline presses Enter); enter=true presses Enter after it.",
        {"type": "object", "additionalProperties": False, "required": ["text"], "properties": {
            "text": {"type": "string"},
            "enter": {"type": "boolean", "default": False, "description": "Press Enter after the text."}}},
        type_text),
    "hid.move": Cap(
        "Move the pointer to pixel (x, y) of the desktop (top-left origin).",
        {"type": "object", "additionalProperties": False, "required": ["x", "y"], "properties": {"x": _XY, "y": _XY}},
        move),
    "hid.key": Cap(
        "Press and release a key with modifiers held (released in reverse).",
        {"type": "object", "additionalProperties": False, "required": ["key"], "properties": {
            "key": {"type": "string", "pattern": "^[A-Za-z0-9_]+$",
                    "description": "enter, escape, tab, backspace, space, delete, insert, home, end, pageup, pagedown, up, "
                                   "down, left, right, f1..f12, a letter or digit; on Linux also an X keysym name (Print, XF86AudioPlay)."},
            "mods": {"type": "array", "items": {"type": "string", "enum": list(MODS)}, "default": []}}},
        key),
    "hid.click": Cap(
        "Click a mouse button. With x and y, first move the pointer to that pixel (top-left origin).",
        {"type": "object", "additionalProperties": False, "properties": {"x": _XY, "y": _XY, "button": _BUTTON}},
        click),
    "hid.drag": Cap(
        "Press a button at (x1, y1), move to (x2, y2) over duration (300ms when not given; a number of seconds, or 250ms, 1.5s), release.",
        {"type": "object", "additionalProperties": False, "required": ["x1", "y1", "x2", "y2"], "properties": {
            "x1": _XY, "y1": _XY, "x2": _XY, "y2": _XY,
            "duration": {"type": ["string", "number"], "default": "300ms"}, "button": _BUTTON}},
        drag),
    "hid.status": Cap(
        "The input tools this worker uses: {backend (keyboard), pointer, platform}; null when none is installed.",
        {"type": "object", "additionalProperties": False, "properties": {}},
        status),
}
