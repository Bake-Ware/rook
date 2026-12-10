"""notification-desktop: a notification on the desktop a Linux or Windows worker runs on (brief P5),
shipped as a plugin installed by default. notification.post is 0.5's (origin/live
rook/plugins/notification-desktop): the same name and arguments (text, and title, Rook when not
given) and the same reply (the tool's output, usually "").

On Linux it runs notify-send (libnotify) on the worker, shown by the desktop's notification daemon
over the session bus the worker's environment names. On Windows, as 0.5 does, a tray balloon through
Windows PowerShell (System.Windows.Forms.NotifyIcon), on the desktop of the account the worker runs
as. The text and title reach the tool as data: an argument after "--" on Linux, environment variables
the Windows script reads, never spliced into its text, so any text is safe to send.

Where it is announced: as screen-desktop says, 0.5's installer test made at load (on Linux a display
in the worker's environment, Windows always, the Android app and other systems never), so it never
meets notification-android's notification.post.

Nothing here bounds a call: 0.5 set none either. The balloon is shown for 5 s and the script waits 4 s
for it, as 0.5's did: how a balloon is shown, not a limit on the call."""

import asyncio
import os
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
BALLOON = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $n = New-Object System.Windows.Forms.NotifyIcon; "
           "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; $n.BalloonTipTitle = $env:ROOK_TITLE; "
           "$n.BalloonTipText = $env:ROOK_TEXT; $n.ShowBalloonTip(5000); Start-Sleep -Seconds 4; $n.Dispose()")


def _check(args, cap, allowed, required=()):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed) or 'none'}")
    for name in required:
        if args.get(name) is None:
            raise ValueError(f"{cap} needs {name}")


def _powershell():
    """Windows PowerShell (5.1), which always has System.Windows.Forms, as 0.5 ran."""
    return shutil.which("powershell") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                      "WindowsPowerShell", "v1.0", "powershell.exe")


def _argv(text, title):
    if WINDOWS:
        return [_powershell(), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", BALLOON]
    return ["notify-send", "-a", "rook", "--", title, text]


async def _run(argv, env):
    """Run `argv` on this worker with `env` added: its output, as text. A stopped call kills it."""
    options = {"creationflags": NO_WINDOW} if WINDOWS else {}
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, env={**os.environ, **env}, **options)
    except FileNotFoundError:
        raise ValueError(f"{argv[0]} is not installed on this worker: install libnotify (notify-send) "
                         "with the distribution's package manager") from None
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        said = (err.strip() or out.strip()).decode("utf-8", errors="replace")   # some tools say why on stdout
        raise ValueError(f"{os.path.basename(argv[0])} exited {proc.returncode}" + (f": {said}" if said else ""))
    return out.decode("utf-8", errors="replace").rstrip("\r\n")


async def post(args):
    _check(args, "notification.post", ("text", "title"), ("text",))
    text, title = args["text"], args.get("title", "Rook")
    if not isinstance(text, str) or not isinstance(title, str):
        raise ValueError("text and title must be strings")
    return await _run(_argv(text, title), {"ROOK_TITLE": title, "ROOK_TEXT": text})


def _desktop():
    """Whether this worker has a desktop to show it on: 0.5's installer's test, made at load."""
    if ANDROID:
        return False
    if WINDOWS:
        return True
    return sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


CAPS = {} if not _desktop() else {
    "notification.post": Cap(
        "Show a notification on this worker's desktop: text, and title (Rook when not given); notify-send on Linux, "
        "a tray balloon on Windows.",
        {"type": "object", "additionalProperties": False, "required": ["text"], "properties": {
            "text": {"type": "string"},
            "title": {"type": "string", "default": "Rook"}}},
        post),
}
