"""The Rook Core worker on Windows (brief W1): the part of a Windows install that is not the worker's
core. The core (core/python, protocol/python) runs unchanged; this module starts it, keeps it running and
moves it to the version its hub wants. deploy/install/install-worker.ps1 puts it in <root>/boot.

    rook_windows.py supervise ROOT       what the scheduled task runs (pythonw): keeps one worker running
    rook_windows.py run HUB_URL ...      one worker, as `python -m rook_worker HUB_URL` is on Linux
    rook_windows.py prepare SRC VENV     a version's packages into its own venv, with the install's uv

`supervise` reads ROOT/install.json (hub, state, name) and runs the worker as a child, hidden (no console
window ever shows) and in a job object, so ending the supervisor ends the worker and everything it
started, as stopping a systemd unit does. It starts the core the install put in ROOT/src; that start asks
the hub first (as core/linux/start's does) and, when the machine moved to another version that is ready,
exits with SWITCH, and the supervisor starts that version instead. Any other end: the supervisor starts
the installed core again after RESTART seconds, as the Linux unit's Restart=always, RestartSec=5. There
is never a second worker: the next starts only once the last has ended. Its own lines and the worker's go
to ROOT/worker.log.

The upgrade rule (PARITY-RULES, brief M2) is rook_switch's, with what Windows cannot do done another way:
no exec (the supervisor starts the next version), no `start` or `prepare` shell scripts (a version is
ready when its venv holds Python and its packages, made by `prepare` here), no process groups (the
prepare is a child that is killed if the worker stops meanwhile). The state folder, its key and identity
are the same for every version, so the worker keeps its key and identity across moves.

Facts Linux reads from /proc and /sys come from the Windows API here (ctypes, nothing to install): the
machine's MAC addresses, the default gateway's MAC (the band, B2), RAM, uptime, CPU and battery (H4). GPU
busy and VRAM are nvidia-smi's, as on Linux. Temperature is left out: Windows shows it only through WMI's
MSAcpi_ThermalZoneTemperature, which needs an administrator and is missing on most machines.
"""

import argparse
import asyncio
import http.client
import json
import logging
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse

WINDOWS = sys.platform == "win32"
log = logging.getLogger("rook_worker")      # the worker's own log: its lines go where the worker's go
SWITCH = 3          # a worker's exit code meaning: the machine moved; start the version `current` names
RESTART = 5.0       # seconds between a worker that ended and the next start (the Linux unit's RestartSec)
NO_WINDOW = 0x08000000          # CREATE_NO_WINDOW: a console program, run with no console window
WORKER_PACKAGES = re.compile(r"^(PyNaCl|websockets)[<>=!~ ]", re.I)
TELESTHETE = re.compile(r"^telesthete @ git\+https://github\.com/([^/]+)/([^@]+)\.git@([0-9a-fA-F]+)")


def venv_python(venv, windowless=False):
    """The Python of a venv: Scripts/python.exe on Windows (pythonw.exe for no console), bin/python elsewhere."""
    venv = pathlib.Path(venv)
    if WINDOWS:
        return venv / "Scripts" / ("pythonw.exe" if windowless else "python.exe")
    return venv / "bin" / "python"


def source_path(src):
    """PYTHONPATH for a worker source tree (an install's src, or a version's)."""
    src = pathlib.Path(src)
    return os.pathsep.join(str(src / part) for part in ("protocol/python", "core/python"))


# ------------------------------------------------------------------------------------- prepare

def worker_requirements(text):
    """The worker's lines of requirements.txt, as install-worker.sh takes them: PyNaCl and websockets as
    written, Telesthete as GitHub's archive of its pinned commit, so no git is needed."""
    lines = []
    for line in text.splitlines():
        if WORKER_PACKAGES.match(line):
            lines.append(line)
        elif match := TELESTHETE.match(line):
            lines.append(f"telesthete @ https://github.com/{match[1]}/{match[2]}/archive/{match[3]}.tar.gz")
    if not any(line.startswith("telesthete @ https://") for line in lines):
        raise ValueError("its requirements.txt has no Telesthete pin this installer reads")
    return "\n".join(lines) + "\n"


def uv_env(root):
    """uv as the installer runs it: everything under the install's folder, no user or system config."""
    root = pathlib.Path(root)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    env.update(UV_PYTHON_INSTALL_DIR=str(root / "python"), UV_CACHE_DIR=str(root / "cache"),
               UV_PYTHON_PREFERENCE="only-managed", UV_NO_CONFIG="1", UV_LINK_MODE="copy", UV_NO_PROGRESS="1")
    return env


def prepare_steps(root, src, venv):
    """The commands that make `venv` ready to run the worker source `src`: Python 3.12 (uv's, kept under
    the install), the worker's packages, and a check that the worker imports."""
    root, src, venv = pathlib.Path(root), pathlib.Path(src), pathlib.Path(venv)
    uv = root / "bin" / ("uv.exe" if WINDOWS else "uv")
    python = venv_python(venv)
    requirements = venv.parent / "requirements-worker.txt"
    requirements.write_text(worker_requirements((src / "requirements.txt").read_text(encoding="utf-8")),
                            encoding="utf-8")
    steps = []
    if not _is_312(python):
        steps.append([str(uv), "venv", "-q", "--python", "3.12", str(venv)])
    steps.append([str(uv), "pip", "install", "-q", "--python", str(python), "-r", str(requirements)])
    steps.append([str(python), "-c", "import rook_worker, rook_switch"])
    return steps


def _is_312(python):
    try:
        return subprocess.run([str(python), "-c", "import sys; sys.exit(sys.version_info[:2] != (3, 12))"],
                              capture_output=True, creationflags=NO_WINDOW if WINDOWS else 0).returncode == 0
    except OSError:
        return False


def prepare(root, src, venv):
    """`prepare_steps`, run; raises RuntimeError with what the failing step said."""
    env = dict(uv_env(root), PYTHONPATH=source_path(src))
    if not _is_312(venv_python(venv)):
        shutil.rmtree(venv, ignore_errors=True)      # another Python, or half made: made again
    for step in prepare_steps(root, src, venv):
        done = subprocess.run(step, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              creationflags=NO_WINDOW if WINDOWS else 0)
        if done.returncode:
            said = (done.stdout + done.stderr).decode("utf-8", "replace").strip() or "it said nothing"
            raise RuntimeError(f"{pathlib.Path(step[0]).name} {' '.join(step[1:3])} failed: {said[-400:]}")


# ---------------------------------------------------------------------- the Windows facts (ctypes)

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _iphlpapi = ctypes.WinDLL("iphlpapi")
    # Handles are pointers: told so, ctypes keeps all 64 bits of them.
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.GetTickCount64.restype = ctypes.c_uint64

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64)]

    class _SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

    class _IP_ADDR_STRING(ctypes.Structure):
        pass

    _IP_ADDR_STRING._fields_ = [("Next", ctypes.POINTER(_IP_ADDR_STRING)), ("IpAddress", ctypes.c_char * 16),
                                ("IpMask", ctypes.c_char * 16), ("Context", wintypes.DWORD)]

    class _IP_ADAPTER_INFO(ctypes.Structure):
        pass

    _IP_ADAPTER_INFO._fields_ = [
        ("Next", ctypes.POINTER(_IP_ADAPTER_INFO)), ("ComboIndex", wintypes.DWORD),
        ("AdapterName", ctypes.c_char * 260), ("Description", ctypes.c_char * 132),
        ("AddressLength", wintypes.UINT), ("Address", ctypes.c_ubyte * 8), ("Index", wintypes.DWORD),
        ("Type", wintypes.UINT), ("DhcpEnabled", wintypes.UINT), ("CurrentIpAddress", ctypes.POINTER(_IP_ADDR_STRING)),
        ("IpAddressList", _IP_ADDR_STRING), ("GatewayList", _IP_ADDR_STRING), ("DhcpServer", _IP_ADDR_STRING),
        ("HaveWins", wintypes.BOOL), ("PrimaryWinsServer", _IP_ADDR_STRING), ("SecondaryWinsServer", _IP_ADDR_STRING),
        ("LeaseObtained", ctypes.c_int64), ("LeaseExpires", ctypes.c_int64)]

    class _MIB_IPFORWARDROW(ctypes.Structure):
        _fields_ = [(name, wintypes.DWORD) for name in (
            "dwForwardDest", "dwForwardMask", "dwForwardPolicy", "dwForwardNextHop", "dwForwardIfIndex",
            "dwForwardType", "dwForwardProto", "dwForwardAge", "dwForwardNextHopAS", "dwForwardMetric1",
            "dwForwardMetric2", "dwForwardMetric3", "dwForwardMetric4", "dwForwardMetric5")]

    class _MIB_IPNETROW(ctypes.Structure):
        _fields_ = [("dwIndex", wintypes.DWORD), ("dwPhysAddrLen", wintypes.DWORD), ("bPhysAddr", ctypes.c_ubyte * 8),
                    ("dwAddr", wintypes.DWORD), ("dwType", wintypes.DWORD)]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _mac(raw, length):
    mac = ":".join(f"{b:02x}" for b in bytes(raw[:length]))
    return mac if length == 6 and mac != "00:00:00:00:00:00" else None


def own_macs():
    """This machine's adapters' MAC addresses, lowercase with colons, as rook_worker.own_macs gives on Linux:
    every adapter GetAdaptersInfo lists (those with an IPv4 stack; never loopback)."""
    if not WINDOWS:
        return []
    size = wintypes.ULONG(0)
    _iphlpapi.GetAdaptersInfo(None, ctypes.byref(size))
    buffer = ctypes.create_string_buffer(max(size.value, 1))
    if _iphlpapi.GetAdaptersInfo(buffer, ctypes.byref(size)) != 0:
        return []
    macs, adapter = [], ctypes.cast(buffer, ctypes.POINTER(_IP_ADAPTER_INFO))
    while adapter:
        adapter = adapter.contents
        mac = _mac(adapter.Address, adapter.AddressLength)
        if mac and mac not in macs:
            macs.append(mac)
        adapter = adapter.Next
    return sorted(macs)


def gateway_mac():
    """The MAC of the gateway the default route goes through, from the routing and ARP tables, or None (B2).
    Nothing is sent: a gateway not in the ARP table yet gives None until it is."""
    if not WINDOWS:
        return None
    route = _MIB_IPFORWARDROW()
    if _iphlpapi.GetBestRoute(int.from_bytes(socket.inet_aton("8.8.8.8"), "little"), 0, ctypes.byref(route)) != 0:
        return None
    hop = route.dwForwardNextHop
    if hop in (0, int.from_bytes(socket.inet_aton("8.8.8.8"), "little")):
        return None
    size = wintypes.ULONG(0)
    _iphlpapi.GetIpNetTable(None, ctypes.byref(size), False)
    buffer = ctypes.create_string_buffer(size.value + 4 * ctypes.sizeof(_MIB_IPNETROW))
    size = wintypes.ULONG(len(buffer))
    if _iphlpapi.GetIpNetTable(buffer, ctypes.byref(size), False) != 0:
        return None
    count = wintypes.DWORD.from_buffer(buffer).value
    rows = (_MIB_IPNETROW * count).from_buffer(buffer, ctypes.sizeof(wintypes.DWORD))
    for row in rows:
        if row.dwAddr == hop and row.dwIndex == route.dwForwardIfIndex and row.dwType != 2:    # 2: invalid
            return _mac(row.bPhysAddr, row.dwPhysAddrLen)
    return None


def _filetime(ft):
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def battery():
    """Percent charged of the machine's battery, or None with no battery (GetSystemPowerStatus)."""
    status = _SYSTEM_POWER_STATUS()
    if not _kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    if status.BatteryFlag & 128 or status.BatteryFlag == 255 or status.BatteryLifePercent > 100:
        return None
    return float(status.BatteryLifePercent)


# ---------------------------------------------------------------------------------- the worker

def windows_worker_class():
    """rook_worker.Worker with the Windows facts: imported here, so this module loads without the core."""
    import rook_worker

    class WindowsWorker(rook_worker.Worker):
        """The core worker, with RAM, uptime, CPU, battery and the band read from the Windows API (H4, B2)."""

        def heartbeat(self):
            beat = super().heartbeat()
            beat["band"] = {"gateway_mac": gateway_mac()}
            return beat

        def health(self):
            disk = shutil.disk_usage(self.state_dir)
            health = {"disk": {"total": disk.total, "free": disk.free}}
            if WINDOWS:
                memory = _MEMORYSTATUSEX()
                memory.dwLength = ctypes.sizeof(memory)
                if _kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                    health["ram"] = {"total": memory.ullTotalPhys, "free": memory.ullAvailPhys}
                health["uptime"] = _kernel32.GetTickCount64() / 1000
                idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
                if _kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                    idle, total = _filetime(idle), _filetime(kernel) + _filetime(user)    # kernel time holds idle
                    if self._cpu and total > self._cpu[1]:
                        health["cpu"] = round(100 * (1 - (idle - self._cpu[0]) / (total - self._cpu[1])), 1)
                    self._cpu = (idle, total)
            health.update(self._devices())
            return health

        def _read_devices(self):
            found = {"battery": battery() if WINDOWS else None}
            found["gpu"], found["vram"] = rook_worker.gpus()        # nvidia-smi, as on Linux
            self._read = {name: value for name, value in found.items() if value is not None}

    return WindowsWorker


def windows_switch_class():
    """rook_switch.Switch as Windows can do it (see the module's docstring)."""
    import rook_build
    import rook_switch

    class WindowsSwitch(rook_switch.Switch):
        """A version is ready when <versions>/<version>/src holds the worker and its venv has Python 3.12 and
        the packages (`ready` written once its prepare worked). `root` is the install's folder: its uv and Python
        make the venv. The build the install put in <root>/src is always ready: the way back needs nothing new,
        as the `start` rook_switch writes for the unit's own build on Linux."""

        def __init__(self, hub_url, versions, own, state, name, root):
            super().__init__(hub_url, versions, own, state, name)
            self.root = pathlib.Path(root).absolute()
            self._installed = None

        @property
        def installed(self):
            """The version of the build in <root>/src, which the supervisor starts."""
            if self._installed is None:
                src = self.root / "src"
                self._installed = rook_build.version(src) if (src / "core" / "python").exists() else ""
            return self._installed

        def ready(self, version):
            folder = self.versions / version
            return version == self.installed or (
                (folder / "src" / "core" / "python" / "rook_worker.py").exists() and
                (folder / "ready").exists() and venv_python(folder / "venv").exists())

        def elsewhere(self):
            """At start: True when the machine moved to another version that is ready (the supervisor then
            starts that one). The hub is asked first, so setting its wanted version back is the way back."""
            current = self.current()
            if current in (None, self.own, self.installed) or not rook_switch.NAME.fullmatch(current) \
                    or not self.ready(current):
                return False
            wanted = self.wanted()
            if wanted is not None and wanted["version"] == self.own:
                self._write_current(self.own)
                return False
            self.next = current
            return True

        async def _look(self, worker):
            wanted = await asyncio.to_thread(self.wanted)
            if wanted is None or wanted["version"] == self.own:
                return False
            version = wanted["version"]
            folder = self.versions / version
            try:
                if not self.ready(version):
                    if not (folder / "src" / "core" / "python" / "rook_worker.py").exists():
                        if not wanted.get("url"):
                            return self._cannot(version, "it is not on this machine and the hub gives no download of it")
                        log.info("The hub wants worker version %s (this is %s): getting it.", version, self.own)
                        await asyncio.to_thread(self._fetch, wanted)
                    (folder / "ready").unlink(missing_ok=True)
                    said = await self._prepare(folder)
                    if said is not None:
                        return self._cannot(version, "its prepare failed: " + said)
                    (folder / "ready").write_text(self.own + "\n")
                self._write_current(version)
            except (OSError, ValueError, EOFError, tarfile.TarError, http.client.HTTPException) as e:
                return self._cannot(version, str(e) or type(e).__name__)
            log.info("Moving to worker version %s.", version)
            self.next = version
            worker.stop()
            return True

        async def _prepare(self, folder):
            """`rook_windows.py prepare` for the version, as a child that ends if the worker stops meanwhile;
            None once it worked, else what it said."""
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-X", "utf8", str(pathlib.Path(__file__).absolute()), "prepare",
                str(folder / "src"), str(folder / "venv"), "--root", str(self.root),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                creationflags=NO_WINDOW if WINDOWS else 0)
            try:
                out, _ = await process.communicate()
            except asyncio.CancelledError:
                if process.returncode is None:
                    process.kill()
                raise
            return None if process.returncode == 0 else (out.decode("utf-8", "replace").strip() or "it said nothing")[-400:]

    return WindowsSwitch


async def _serve(worker):
    try:
        await worker.run()
    finally:
        worker.switch.stop()


def run(argv=None):
    """One worker, as rook_start.main is on Linux; the same lines and the same ends. Exits with SWITCH when
    the machine moved to another version, which the supervisor then starts."""
    parser = argparse.ArgumentParser(prog="rook_windows.py run", description="Start a Rook worker on this machine.")
    parser.add_argument("hub_url", metavar="HUB_URL", help="the hub's address, as the hub prints it when it starts")
    parser.add_argument("--code", metavar="TOKEN", help="a join token from the hub: approved at once")
    parser.add_argument("--state", metavar="DIR", required=True, help="where this worker keeps its keys and identity")
    parser.add_argument("--name", help="the worker's name (default: this machine's name)")
    parser.add_argument("--versions", metavar="DIR", help="this machine's worker versions (default: versions in the state)")
    parser.add_argument("--root", metavar="DIR", required=True, help="the install's folder: its uv makes versions ready")
    args = parser.parse_args(argv)
    parts = urllib.parse.urlsplit(args.hub_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"rook worker: {args.hub_url} is not a hub address. Give the address the hub prints, such as http://127.0.0.1:8700/."

    import rook_switch
    import rook_worker
    from nacl.exceptions import BadSignatureError
    from rook_protocol import ProtocolError

    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(out)
    log.setLevel(logging.INFO)
    log.propagate = False
    logging.getLogger("telesthete").setLevel(logging.ERROR)

    state = pathlib.Path(args.state).absolute()
    name = args.name or socket.gethostname()
    version = rook_switch.own_version()
    switch = windows_switch_class()(args.hub_url, args.versions or state / "versions", version, state, name, args.root)
    if switch.elsewhere():
        print(f"This machine's worker is version {switch.next}: starting it.", flush=True)
        return SWITCH
    if WINDOWS:
        # Ctrl-C handled, not ignored, whatever this process was started with: the commands the worker runs
        # inherit it, so a stream's INT reaches them (shell plugin; brief 65 on Linux).
        _kernel32.SetConsoleCtrlHandler(None, False)
    worker = windows_worker_class()(state, args.hub_url, name=name, token=args.code, version=version,
                                    switch=switch, macs=own_macs())
    print(f"Rook worker {worker.name}, version {version}, state in {state}", flush=True)
    if worker.identity is None:
        print(f"  Knocking at {worker.hub_url} with the key in {state / 'key'}"
              f"{' and a join token' if args.code else ''}.", flush=True)
    else:
        print(f"  Approved before as {worker.identity['moniker']}: linking to {worker.hub_url}.", flush=True)
    try:
        asyncio.run(_serve(worker))
    except rook_worker.Refused as e:
        if e.message["code"].startswith("token_"):
            return (f"rook worker: the hub refused the join token. {e.message['message']} "
                    "Mint a new join token on the hub (token.create purpose join), then install again with it.")
        return (f"rook worker: the hub refused this worker's key. {e.message['message']} {e.message['next']} "
                f"This worker's keys and identity are in {state}.")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return (f"rook worker: cannot reach the hub at {worker.hub_url} ({rook_worker.unreachable(e)}). "
                "Check the address and that the hub is running, then start again.")
    except (ProtocolError, http.client.HTTPException):
        return (f"rook worker: {worker.hub_url} did not answer as a Rook hub. "
                "Check the address: it is the one the hub prints when it starts.")
    except BadSignatureError:
        return (f"rook worker: the approval from {worker.hub_url} does not verify under the hub's own key, so it "
                "was not kept. Check that the address is your hub, then start again.")
    if switch.next is not None:
        print(f"Moving to version {switch.next}.", flush=True)
        return SWITCH
    print("Stopped.", flush=True)
    return 0


# ------------------------------------------------------------------------------------ supervise

class Job:
    """A Windows job object that ends everything in it when its last handle closes, as a systemd unit's
    cgroup does: the supervisor holds it, so a supervisor that ends (the task stopped, the machine shutting
    down, an uninstall) ends its worker and every process the worker started. Nothing elsewhere."""

    def __init__(self):
        self.handle = None
        if not WINDOWS:
            return
        self.handle = _kernel32.CreateJobObjectW(None, None)
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _kernel32.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info))

    def add(self, process):
        if self.handle:
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            handle = _kernel32.OpenProcess(0x0100 | 0x0001, False, process.pid)
            if handle:
                _kernel32.AssignProcessToJobObject(self.handle, handle)
                _kernel32.CloseHandle(handle)


class Supervisor:
    """Keeps one worker running for the install in `root` (see the module's docstring)."""

    def __init__(self, root, restart=RESTART):
        self.root = pathlib.Path(root).absolute()
        self.restart = restart
        self.facts = json.loads((self.root / "install.json").read_text(encoding="utf-8-sig"))
        self.state = pathlib.Path(self.facts["state"])
        self.versions = self.state / "versions"
        self.job = Job()
        self.log = open(self.root / "worker.log", "ab", buffering=0)

    def say(self, text):
        self.log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} supervisor: {text}\n".encode("utf-8"))

    def command(self, version=None):
        """(argv, env) of the installed core, or of `version` in the versions folder."""
        if version is None:
            src, python = self.root / "src", venv_python(self.root / "venv")
        else:
            src, python = self.versions / version / "src", venv_python(self.versions / version / "venv")
        argv = [str(python), "-X", "utf8", str(pathlib.Path(__file__).absolute()), "run", self.facts["hub"],
                "--state", str(self.state), "--versions", str(self.versions), "--root", str(self.root)]
        if self.facts.get("name"):
            argv += ["--name", self.facts["name"]]
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "VIRTUAL_ENV", "PYTHONUTF8")}
        env["PYTHONPATH"] = source_path(src)
        return argv, env

    def once(self, version=None):
        """Run the worker until it ends; its exit code."""
        argv, env = self.command(version)
        self.say(f"starting {'the installed worker' if version is None else 'version ' + version}")
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(self.root)
        process = subprocess.Popen(argv, env=env, cwd=home, stdin=subprocess.DEVNULL, stdout=self.log,
                                   stderr=subprocess.STDOUT, creationflags=NO_WINDOW if WINDOWS else 0)
        self.job.add(process)
        code = process.wait()
        self.say(f"the worker ended with code {code}")
        return code

    def current(self):
        try:
            return (self.versions / "current").read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def forever(self, rounds=None):
        """Start the installed core; on SWITCH, the version `current` names; on any other end, wait RESTART
        and start the installed core again, which asks the hub first. `rounds` ends it, for a test."""
        while rounds is None or rounds > 0:
            code = self.once()
            while code == SWITCH and (version := self.current()) and (self.versions / version / "ready").exists():
                code = self.once(version)
            if rounds is not None:
                rounds -= 1
            if code != SWITCH:
                time.sleep(self.restart)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("supervise", "run", "prepare"):
        return "rook_windows.py: supervise ROOT | run HUB_URL --state DIR --root DIR [...] | prepare SRC VENV --root DIR"
    if argv[0] == "run":
        return run(argv[1:])
    if argv[0] == "prepare":
        parser = argparse.ArgumentParser(prog="rook_windows.py prepare")
        parser.add_argument("src")
        parser.add_argument("venv")
        parser.add_argument("--root", required=True)
        args = parser.parse_args(argv[1:])
        try:
            prepare(args.root, args.src, args.venv)
        except (RuntimeError, OSError, ValueError) as e:
            return f"rook worker: {args.venv} is not ready: {e}"
        return 0
    if len(argv) != 2:
        return "rook_windows.py supervise ROOT"
    Supervisor(argv[1]).forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
