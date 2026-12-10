"""screen-desktop: the screen of the desktop a Linux or Windows worker runs on (brief P5), shipped as a
plugin installed by default. screen.capture is 0.5's (origin/live rook/plugins/screen-desktop): the
same name and arguments, and its reply is 0.5's file reply, {name, mime, bytes, data} with data in
base64, as screen-android's is.

On Linux it runs the capture tools 0.5 runs, in 0.5's order, on the worker itself: grim (Wayland,
wlroots), scrot (X11), spectacle (KDE), gnome-screenshot, ImageMagick's import. A tool that is missing
or fails hands over to the next, so grim failing on KDE's Wayland falls through to spectacle. The
tool writes a file in the worker's temp folder (TMPDIR, else /tmp), which is read back and removed.
`x`, `y`, `w` and `h` together capture that region with grim or scrot; spectacle, gnome-screenshot,
import and Windows ignore it, and Windows ignores quality too, as in 0.5.

On Windows, as 0.5 does: Windows PowerShell's System.Drawing copies the whole virtual screen and
prints the JPEG as base64. It reaches the desktop of the account the worker runs as.

Where it is announced: 0.5's installer added this plugin only on a machine with a desktop session
(WAYLAND_DISPLAY or DISPLAY set). Here the same test is made when the part loads: on Linux the cap is
announced when the worker's environment names a display, on Windows always, and on the Rook Android
app (where Chaquopy's `java` module imports) and other systems never, so it never meets
screen-android's screen.capture.

Nothing here bounds a call (Bake, 17 November): 0.5's 25 s per tool, its 60 s manifest timeout and
quality's 1 to 100 are gone. A quality a tool does not take is refused as the tool says."""

import asyncio
import base64
import os
import secrets
import shutil
import subprocess
import sys

from rook_worker import Cap

try:
    import java  # noqa: F401  (Chaquopy's: only in the Rook Android app)
    ANDROID = True
except ImportError:
    ANDROID = False

QUALITY = 85        # 0.5's JPEG quality when none is given
REGION = ("x", "y", "w", "h")
WINDOWS = sys.platform == "win32"
NO_WINDOW = 0x08000000      # CREATE_NO_WINDOW: no console flashes up on Windows

WINDOWS_CAPTURE = (
    "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
    "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
    "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
    "$g = [System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size); "
    "$m = New-Object System.IO.MemoryStream; $bmp.Save($m, [System.Drawing.Imaging.ImageFormat]::Jpeg); "
    "[Convert]::ToBase64String($m.ToArray())")


class Missing(Exception):
    """The tool is not installed on this worker."""


def _check(args, cap, allowed):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed) or 'none'}")


def _whole(args, name):
    value = args.get(name)
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise ValueError(f"{name} must be a whole number")
    return value


def _powershell():
    """Windows PowerShell (5.1), which always has System.Windows.Forms, as 0.5 ran."""
    return shutil.which("powershell") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                      "WindowsPowerShell", "v1.0", "powershell.exe")


async def _run(argv):
    """Run `argv` on this worker: its stdout as bytes. A missing program raises Missing; a failing one,
    ValueError with its own words. A stopped call kills it."""
    options = {"creationflags": NO_WINDOW} if WINDOWS else {}
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, **options)
    except FileNotFoundError:
        raise Missing(argv[0]) from None
    try:
        out, err = await proc.communicate()
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        said = (err.strip() or out.strip()).decode("utf-8", errors="replace")   # some tools say why on stdout
        raise ValueError(f"{os.path.basename(argv[0])} exited {proc.returncode}" + (f": {said}" if said else ""))
    return out


def _tools(path, quality, region):
    """The Linux capture tools, in 0.5's order."""
    q = str(quality)
    x, y, w, h = region or (None,) * 4
    return [
        ["grim", "-t", "jpeg", "-q", q, *(["-g", f"{x},{y} {w}x{h}"] if region else []), path],
        ["scrot", "-q", q, "-o", *(["-a", f"{x},{y},{w},{h}"] if region else []), path],
        ["spectacle", "-b", "-n", "-o", path],
        ["gnome-screenshot", "-f", path],
        ["import", "-window", "root", "-quality", q, path],
    ]


async def _linux(quality, region):
    folder = os.environ.get("TMPDIR") or "/tmp"
    path = os.path.join(folder, f"rook-shot-{secrets.token_hex(8)}.jpg")
    missing, failed = [], None
    try:
        for argv in _tools(path, quality, region):
            try:
                await _run(argv)
            except Missing:
                missing.append(argv[0])
                continue
            except ValueError as e:
                failed = e
                continue
            try:
                with open(path, "rb") as f:
                    return f.read()
            except OSError:
                failed = ValueError(f"{argv[0]} exited 0 but wrote no picture to {path}")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if failed is not None:
        raise failed
    raise ValueError(f"no screen capture tool is installed on this worker: install one of {', '.join(missing)}")


async def capture(args):
    _check(args, "screen.capture", ("quality", *REGION))
    quality = _whole(args, "quality")
    quality = QUALITY if quality is None else quality
    given = [_whole(args, name) for name in REGION]
    if any(v is not None for v in given) and None in given:
        raise ValueError("give x, y, w and h together for a region, or none of them for the whole screen")
    region = None if None in given else tuple(given)
    if WINDOWS:
        data = base64.b64decode(await _run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", WINDOWS_CAPTURE]))
    else:
        data = await _linux(quality, region)
    return {"name": "screen.jpg", "mime": "image/jpeg", "bytes": len(data), "data": base64.b64encode(data).decode("ascii")}


def _desktop():
    """Whether this worker has a desktop to capture: 0.5's installer's test, made at load."""
    if ANDROID:
        return False
    if WINDOWS:
        return True
    return sys.platform.startswith("linux") and bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


CAPS = {} if not _desktop() else {
    "screen.capture": Cap(
        "The screen, or the region x, y, w, h, as a JPEG {name, mime, bytes, data (base64)}: grim, scrot, spectacle, "
        "gnome-screenshot or import on Linux, the first that works; PowerShell on Windows.",
        {"type": "object", "additionalProperties": False, "properties": {
            "quality": {"type": "integer", "default": QUALITY, "description": "JPEG quality (0 to 100; not on Windows)."},
            "x": {"type": "integer", "description": "Region left edge (give x, y, w and h together; grim and scrot only)."},
            "y": {"type": "integer", "description": "Region top edge."},
            "w": {"type": "integer", "description": "Region width."},
            "h": {"type": "integer", "description": "Region height."}}},
        capture),
}
