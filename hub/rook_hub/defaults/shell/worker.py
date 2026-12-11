"""shell: run commands, read the environment and open terminals on this worker, shipped as a
plugin installed by default (PL7). What the caps take and give comes from docs/inventory.md: CAP-01
(shell.exec, shell.which), CAP-02 (shell.env, 0.5's: origin/castling rook/plugins/shell/plugin.yaml
and scripts/shell.py, by Bake's answer of 17 November), CAP-03 (shell.open, a terminal as a stream:
S1, S2) and WRK4-070 (the shell model).

The shell model: `cmd` is a string run by a shell, `/bin/sh -c` unless `shell` names
another: sh, bash or powershell (PowerShell 7, `pwsh`). `argv` is a list run with no
shell at all.

On Windows (brief W1) `cmd` runs in PowerShell (PowerShell 7, pwsh, where it is installed, else
Windows PowerShell, which every Windows has), as 0.5's Windows worker did, unless `shell` names
another: cmd (cmd.exe), or sh and bash where Git for Windows brings them (not WSL's bash.exe in
System32, which runs in another system, as 0.5 refused it too). PowerShell is given the command as one argument (-Command), with
-ExecutionPolicy Bypass, so a script it runs is not refused by the machine's policy
(-EncodedCommand would make its errors CLIXML). cmd.exe reads its code page once, when it
starts, so a cmd.exe that has set it to UTF-8 starts the one that runs the command, which it
takes from the variable ROOK_CMD as written: no cmd.exe parses it but that one. `argv[0]` is looked up on PATH as Windows looks up a typed name (PATHEXT: .exe, .cmd,
.bat ...). Every command runs with no console window and in a job object of its own, which is
how Windows ends a command and everything it started. shell.open's terminal is a Windows pseudo
console (ConPTY, Windows 10 1809 and later). Windows has no signals: KILL ends the job; INT on a
terminal is Ctrl-C typed there; INT on pipes is a Ctrl-C event, and TERM, HUP and QUIT a
Ctrl-Break event, sent to the command's console, which a program may handle as it handles those
keys. A command it ends has exit code 1.

Nothing here bounds a command: no timeout, no size cap, no list of what may run.
The plan defers all of that (Build rules). A caller may give shell.exec a `timeout` for that one
call, as live 0.5's shell.exec took one (cutover C1, Bake 11 Dec): applied only when given, with no
default and no ceiling; a command still running then is ended, with everything it started, and the
call fails as live's did. shell.open takes live's `stdin` too: text fed to the command first, after
which, on pipes, its input ends. shell.exec's output is sent as the command
writes it, so a command that says a lot is never held whole (brief 54): a result over
about a megabyte goes in pieces (docs/protocol.md, "A big result"), and one under it is
the same reply as ever.

Stopping (brief 59): a shell.exec call that is stopped ends its command and everything the
command started (each runs in a session of its own). A signal sent to a shell.open stream goes
to its command: on pipes, to the command and everything it started; on a terminal, to the
program in the foreground, as a key typed there would. The stream closes with the command's
exit code.

Every command starts with the signals a stream can send at their defaults (brief 65), however
the worker itself was started: one started with `nohup ... &` ignores INT, QUIT and HUP, and its
commands would inherit that."""

import asyncio
import codecs
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

from rook_protocol import MAX_STREAM_DATA
from rook_worker import PIECE, Cap, Text

WINDOWS = sys.platform == "win32"
SHELLS = ("sh", "bash", "powershell", "cmd")
SAME_SHELL = {"pwsh": "powershell", "pwsh.exe": "powershell", "powershell.exe": "powershell",
              "cmd.exe": "cmd", "/bin/sh": "sh", "sh.exe": "sh", "bash.exe": "bash"}
# PowerShell answers like `sh -c` where a caller reading the reply cares: no progress
# records, UTF-8 output, and the exit code of the last command.
PS_BEFORE = "$ProgressPreference = 'SilentlyContinue'\n[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
PS_AFTER = "\nif ($?) { exit 0 } elseif ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 }"
# The cmd.exe that sets the code page to UTF-8 (as PowerShell is told to above), then starts the one that runs
# ROOK_CMD: !ROOK_CMD! is put in after this line is parsed (/v:on), so only that one reads the command.
CMD_UTF8 = 'cmd /d /v:on /s /c "chcp 65001>nul & cmd /d /s /c "!ROOK_CMD!""'
NO_WINDOW = 0x08000000               # CREATE_NO_WINDOW: a console program with no console window
_running = set()   # each open terminal's task, and each stdin being fed, kept until it ends


# ------------------------------------------------------------------- arguments

def _check(args, cap, allowed):
    """Refuse an argument the cap does not take, so it is never silently ignored (C3)."""
    _only(args, cap, allowed)


def _only(args, cap, allowed):
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed)}")


def _text(args, name):
    value = args.get(name)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _command(args):
    """(argv to start, the shell that runs cmd or None) from argv, or cmd and shell."""
    argv, cmd, shell = args.get("argv"), _text(args, "cmd"), _text(args, "shell")
    if argv is not None and cmd is not None:
        raise ValueError("give argv or cmd, not both")
    if argv is not None:
        if shell is not None:
            raise ValueError("shell applies to cmd; argv runs with no shell")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise ValueError("argv must be a list of strings: the program and its arguments, such as [\"git\", \"status\"]")
        return (_found(argv, args) if WINDOWS else argv), None
    if cmd is None:
        raise ValueError("give argv (a list: the program and its arguments) or cmd (a string for a shell)")
    given = (shell or ("powershell" if WINDOWS else "sh")).strip().lower()
    name = SAME_SHELL.get(given, given)
    if name not in SHELLS:
        raise ValueError(f"shell must be one of {', '.join(SHELLS)}")
    if WINDOWS:
        return _windows_command(name, cmd), name
    if name == "cmd":
        raise ValueError("cmd.exe only exists on Windows workers; use shell sh, bash or powershell")
    if name == "powershell":
        pwsh = shutil.which("pwsh")
        if pwsh is None:
            raise ValueError("PowerShell (pwsh) is not installed on this worker; use shell sh or bash")
        return [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", PS_BEFORE + cmd + PS_AFTER], name
    if name == "bash":
        bash = shutil.which("bash")
        if bash is None:
            raise ValueError("bash is not installed on this worker; use shell sh")
        return [bash, "-c", cmd], name
    return ["/bin/sh", "-c", cmd], name


def _environment(args):
    """The worker's environment with `env` laid over it, or None for the worker's own. On Windows a
    name replaces the variable whatever its case, as Windows names are (Path is PATH)."""
    env = args.get("env")
    if env is None:
        return None
    if not isinstance(env, dict):
        raise ValueError("env must be an object of variable names to values")
    given = {str(k): str(v) for k, v in env.items()}
    if WINDOWS:
        upper = {k.upper() for k in given}
        return {**{k: v for k, v in os.environ.items() if k.upper() not in upper}, **given}
    return {**os.environ, **given}


# ------------------------------------------------------------------- Windows

class CmdLine(str):
    """What cmd.exe runs, given to it as written, never quoted again: Windows passes a program one
    command line, and Python's quoting of a list is not cmd.exe's."""


def _windows_command(name, cmd):
    """What runs `cmd` in shell `name` on Windows: an argv list, or a CmdLine for cmd.exe."""
    if name == "cmd":
        return CmdLine(cmd)
    if name == "powershell":
        return [_powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-Command", PS_BEFORE + cmd + PS_AFTER]
    found = shutil.which(name)
    if found is None or re.search(r"[\\/](System32|WindowsApps)[\\/]", found, re.IGNORECASE):
        raise ValueError(f"{name} is not installed on this worker (Git for Windows brings it; WSL's is not used); "
                         "use shell powershell or cmd")
    return [found, "-c", cmd]


def _powershell():
    return shutil.which("pwsh") or shutil.which("powershell") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                      "WindowsPowerShell", "v1.0", "powershell.exe")


def _found(argv, args):
    """argv with its program found on PATH as Windows finds a typed name (git.exe, npm.cmd), so a
    name that is not an .exe runs too; a name not found is left for Windows to refuse."""
    if os.path.dirname(argv[0]):
        return argv
    env = _environment(args) or os.environ
    path = next((v for k, v in env.items() if k.upper() == "PATH"), None)
    found = shutil.which(argv[0], path=path)
    return [found, *argv[1:]] if found else argv


def _line(argv):
    """The one command line Windows gives the program: for a CmdLine, cmd.exe's that runs ROOK_CMD
    (see _cmd_environment), else Python's quoting of the list."""
    if isinstance(argv, CmdLine):
        comspec = os.environ.get("ComSpec") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
        return f'"{comspec}" /d /s /c "{CMD_UTF8}"'
    return subprocess.list2cmdline(argv)


def _cmd_environment(argv, env):
    """The environment a CmdLine runs with: the command in ROOK_CMD, where CMD_UTF8 takes it from."""
    if not isinstance(argv, CmdLine):
        return env
    return {**{k: v for k, v in (env if env is not None else os.environ).items() if k.upper() != "ROOK_CMD"},
            "ROOK_CMD": str(argv)}


def _shown(argv):
    return f"cmd /c {argv}" if isinstance(argv, CmdLine) else " ".join(argv)


if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                    ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    for _name, _args, _result in (
            ("CreatePipe", [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
                            wintypes.DWORD], wintypes.BOOL),
            ("CreatePseudoConsole", [_COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
                                     ctypes.POINTER(wintypes.HANDLE)], ctypes.c_long),
            ("ResizePseudoConsole", [wintypes.HANDLE, _COORD], ctypes.c_long),
            ("ClosePseudoConsole", [wintypes.HANDLE], None),
            ("InitializeProcThreadAttributeList", [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                   ctypes.POINTER(ctypes.c_size_t)], wintypes.BOOL),
            ("UpdateProcThreadAttribute", [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                           ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
            ("DeleteProcThreadAttributeList", [ctypes.c_void_p], None),
            ("CreateProcessW", [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                                wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                ctypes.POINTER(_STARTUPINFOEXW), ctypes.POINTER(_PROCESS_INFORMATION)], wintypes.BOOL),
            ("ResumeThread", [wintypes.HANDLE], wintypes.DWORD),
            ("ReadFile", [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                          ctypes.c_void_p], wintypes.BOOL),
            ("WriteFile", [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                           ctypes.c_void_p], wintypes.BOOL),
            ("WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            ("GetExitCodeProcess", [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
            ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE)):
        getattr(_k32, _name).argtypes, getattr(_k32, _name).restype = _args, _result


class _Job:
    """A Windows job object holding one command and everything it starts: `end` ends them all, as
    killpg ends a command's session on Linux. Closing it alone ends nothing."""

    def __init__(self):
        self.handle = _k32.CreateJobObjectW(None, None)

    def add(self, pid):
        """Put the process `pid` in it."""
        handle = _k32.OpenProcess(0x0100 | 0x0001, False, pid)     # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if handle:
            self.add_handle(handle)
            _k32.CloseHandle(handle)

    def add_handle(self, handle):
        _k32.AssignProcessToJobObject(self.handle, handle)

    def end(self):
        if self.handle:
            _k32.TerminateJobObject(self.handle, 1)

    def close(self):
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = None


# What the stream's signals are on Windows, for a command on pipes: a console control event sent to
# its console by a child that attaches to it (a process can only send them to its own console).
CTRL_EVENT = {"INT": 0, "TERM": 1, "HUP": 1, "QUIT": 1}      # CTRL_C_EVENT, CTRL_BREAK_EVENT
SEND_EVENT = """import ctypes, sys
k = ctypes.windll.kernel32
k.FreeConsole()
if k.AttachConsole(int(sys.argv[1])):
    k.SetConsoleCtrlHandler(None, True)
    k.GenerateConsoleCtrlEvent(int(sys.argv[2]), 0)
"""


async def _windows_signal(proc, master, name):
    """A signal a client sent to the stream (brief 59), as Windows can give it."""
    if name == "KILL" or name not in CTRL_EVENT:
        proc.job.end()
    elif name == "INT" and master is not None:
        await master.write(b"\x03")               # Ctrl-C typed on the terminal
    else:
        child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", SEND_EVENT, str(proc.pid),
                                                     str(CTRL_EVENT[name]), stdin=subprocess.DEVNULL,
                                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                     creationflags=NO_WINDOW)
        await child.wait()


class _ConPty:
    """A command on a Windows pseudo console (ConPTY): shell.open's terminal on Windows. It reads and
    waits on threads of its own, so an open terminal never holds a thread the worker's other calls use."""

    def __init__(self, line, cwd, env, cols, rows):
        self.returncode, self.pid, self.job = None, None, None
        pipes = [wintypes.HANDLE() for _ in range(4)]          # input read, input write, output read, output write
        if not _k32.CreatePipe(ctypes.byref(pipes[0]), ctypes.byref(pipes[1]), None, 0) or \
                not _k32.CreatePipe(ctypes.byref(pipes[2]), ctypes.byref(pipes[3]), None, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        self.console = wintypes.HANDLE()
        made = _k32.CreatePseudoConsole(_COORD(cols, rows), pipes[0], pipes[3], 0, ctypes.byref(self.console))
        _k32.CloseHandle(pipes[0])
        _k32.CloseHandle(pipes[3])
        self.input, self.output = pipes[1], pipes[2]
        if made != 0:
            self._close_pipes()
            raise ValueError(f"this Windows has no pseudo console (CreatePseudoConsole said {made & 0xFFFFFFFF:#x}); "
                             "it needs Windows 10 1809 or later. Open the stream with pty false")
        size = ctypes.c_size_t()
        _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _k32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size))
        # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE: the process's console is this pseudo console.
        _k32.UpdateProcThreadAttribute(attributes, 0, 0x00020016, self.console, ctypes.sizeof(wintypes.HANDLE),
                                       None, None)
        info = _STARTUPINFOEXW()
        info.StartupInfo.cb = ctypes.sizeof(info)
        # STARTF_USESTDHANDLES with none: its input and output are the pseudo console's, not the worker's own
        # (a log file, nothing), which a console program would otherwise inherit, reading end-of-file at once.
        info.StartupInfo.dwFlags = 0x100
        info.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
        block = (ctypes.c_wchar * len(text))(*text)      # element by element: the NULs between variables stay
        process = _PROCESS_INFORMATION()
        # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED: in its job before it runs.
        ok = _k32.CreateProcessW(None, ctypes.create_unicode_buffer(line), None, None, False, 0x00080000 | 0x400 | 0x4,
                                 block, cwd, ctypes.byref(info), ctypes.byref(process))
        failed = ctypes.get_last_error()
        _k32.DeleteProcThreadAttributeList(attributes)
        if not ok:
            _k32.ClosePseudoConsole(self.console)
            self._close_pipes()
            raise ctypes.WinError(failed)
        self.job = _Job()
        self.job.add_handle(process.hProcess)
        _k32.ResumeThread(process.hThread)
        _k32.CloseHandle(process.hThread)
        self.process, self.pid = process.hProcess, process.dwProcessId
        loop = asyncio.get_running_loop()
        self._output, self._ended = asyncio.Queue(), loop.create_future()
        threading.Thread(target=self._reading, args=(loop,), daemon=True).start()
        threading.Thread(target=self._waiting, args=(loop,), daemon=True).start()

    def _close_pipes(self):
        for handle in (self.input, self.output):
            _k32.CloseHandle(handle)

    def _reading(self, loop):
        buffer, got = ctypes.create_string_buffer(MAX_STREAM_DATA), wintypes.DWORD()
        while _k32.ReadFile(self.output, buffer, MAX_STREAM_DATA, ctypes.byref(got), None) and got.value:
            loop.call_soon_threadsafe(self._output.put_nowait, buffer.raw[:got.value])
        loop.call_soon_threadsafe(self._output.put_nowait, b"")

    def _waiting(self, loop):
        _k32.WaitForSingleObject(self.process, 0xFFFFFFFF)
        code = wintypes.DWORD()
        _k32.GetExitCodeProcess(self.process, ctypes.byref(code))
        _k32.ClosePseudoConsole(self.console)     # its output ends once what is left has been read
        loop.call_soon_threadsafe(self._exited, code.value)

    def _exited(self, code):
        self.returncode = code
        self._ended.set_result(code)

    async def read(self):
        """The next output, or b"" once the terminal has closed."""
        return await self._output.get()

    async def write(self, data):
        def put():
            done = wintypes.DWORD()
            _k32.WriteFile(self.input, data, len(data), ctypes.byref(done), None)
        await asyncio.to_thread(put)

    def resize(self, cols, rows):
        _k32.ResizePseudoConsole(self.console, _COORD(cols, rows))

    async def wait(self):
        return await self._ended

    def close(self):
        self._close_pipes()
        _k32.CloseHandle(self.process)
        self.job.close()


# The signals a stream can send that a process can handle (KILL cannot be ignored). Each command
# starts with them at their defaults, whatever this worker ignores (brief 65): a worker started
# with `nohup ... &` from a script ignores INT, QUIT and HUP, a child inherits that, and `sh`
# cannot trap a signal that was ignored when it started.
STREAM_SIGNALS = () if WINDOWS else (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)   # Windows has none


def _default_signals():
    """In the child, before the command runs: the stream's signals at their defaults."""
    for number in STREAM_SIGNALS:
        signal.signal(number, signal.SIG_DFL)


async def _start(argv, args, preexec_fn=_default_signals, **pipes):
    cwd = _text(args, "cwd")
    try:
        if WINDOWS:
            return await _start_windows(argv, cwd, _environment(args), pipes)
        return await asyncio.create_subprocess_exec(*argv, cwd=cwd, env=_environment(args), preexec_fn=preexec_fn,
                                                    **pipes)
    except FileNotFoundError:
        if cwd is not None and not os.path.isdir(cwd):
            raise ValueError(f"the folder {cwd} does not exist on this worker; give cwd as an existing folder") from None
        raise ValueError(f"{argv[0]} was not found on this worker; find it with shell.which, or give its full path") from None
    except NotADirectoryError:
        if not os.path.exists(cwd):     # Windows calls a folder that is not there "not a folder"
            raise ValueError(f"the folder {cwd} does not exist on this worker; give cwd as an existing folder") from None
        raise ValueError(f"{cwd} is not a folder; give cwd as a folder") from None
    except PermissionError as e:
        raise ValueError(f"this worker's user may not run that: {e}") from None


async def _start_windows(argv, cwd, env, pipes):
    """A command on Windows: no console window, in a job of its own (`proc.job`)."""
    pipes.pop("start_new_session", None)
    options = dict(cwd=cwd, env=_cmd_environment(argv, env), creationflags=NO_WINDOW, **pipes)
    if isinstance(argv, CmdLine):
        proc = await asyncio.create_subprocess_shell(CMD_UTF8, **options)    # ComSpec /c "CMD_UTF8", as written
    else:
        proc = await asyncio.create_subprocess_exec(*argv, **options)
    proc.job = _Job()
    proc.job.add(proc.pid)
    return proc


# ------------------------------------------------------------------- shell.exec

async def run(args):
    """stdout is sent as the command writes it (brief 54). stderr goes to a file as it comes, and is
    sent once the command has ended, then its code: a command that writes much to both is never
    stopped on a full pipe, and neither is held whole. Text as UTF-8, a bad byte as U+FFFD."""
    _check(args, "shell.exec", ("argv", "cmd", "shell", "stdin", "cwd", "env", "timeout"))
    argv, ran = _command(args)
    stdin = _text(args, "stdin")
    timeout = args.get("timeout")
    if timeout is not None and (not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0):
        raise ValueError("timeout must be a number of seconds, more than 0")
    errors = tempfile.TemporaryFile()
    try:
        proc = await _start(argv, args, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=errors, start_new_session=True)
    except BaseException:
        errors.close()
        raise
    # The call's task ends when the reply is sent, or when the call is stopped (brief 59): the
    # command, and everything it started, ends with it if it has not ended by itself.
    asyncio.current_task().add_done_callback(lambda _: _end(proc))
    if stdin is not None:
        _running.add(feeding := asyncio.ensure_future(_feed(proc, stdin.encode("utf-8"))))
        feeding.add_done_callback(_running.discard)
    exited = asyncio.ensure_future(_exited(proc, timeout))
    ok = asyncio.ensure_future(_ok(exited))
    ok.add_done_callback(lambda done: done.cancelled() or done.exception())   # a timeout fails the call at stderr
    reply = {"stdout": Text(_output(proc.stdout)), "stderr": Text(_errors(errors, exited)),
             "code": exited, "ok": ok}
    if ran is not None and ran != "sh":
        reply["shell"] = ran            # a reply names the shell that ran cmd, unless it was sh
    return reply


async def _exited(proc, timeout):
    """The command's exit code. With a timeout (the caller's, for this call only), a command still
    running then is ended, with everything it started, and the call fails saying so, in live's words."""
    if timeout is None:
        return await proc.wait()
    try:
        return await asyncio.wait_for(proc.wait(), timeout)
    except asyncio.TimeoutError:          # TimeoutError itself from Python 3.11
        _end(proc)
        await proc.wait()
        raise RuntimeError(f"timed out after {timeout:g}s and was killed; anything it already did still "
                           "happened. Use shell.open for long jobs.") from None


async def _feed(proc, data):
    """Give the command its stdin, then close it, as communicate() does."""
    try:
        proc.stdin.write(data)
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass                            # it ended, or closed its stdin, without reading it all
    finally:
        proc.stdin.close()


async def _output(reader):
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while chunk := await reader.read(PIECE):
        yield decoder.decode(chunk)
    yield decoder.decode(b"", final=True)


async def _errors(errors, exited):
    try:
        await exited
        errors.seek(0)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while chunk := await asyncio.to_thread(errors.read, PIECE):
            yield decoder.decode(chunk)
        yield decoder.decode(b"", final=True)
    finally:
        errors.close()


async def _ok(exited):
    return await exited == 0


# ------------------------------------------------------------------ shell.which

async def which(args):
    _check(args, "shell.which", ("name",))
    name = _text(args, "name")
    if not name:
        raise ValueError("give name, a program's name, such as git")
    return shutil.which(name)


# ------------------------------------------------------------------- shell.env

async def env(args):
    """One variable (name), or every variable whose name starts with prefix, as 0.5's shell.env.
    Values are given as they are: 0.5's masking of names that look like credentials is not built
    (a Needs Bake item of brief 41)."""
    _only(args, "shell.env", ("name", "prefix", "default"))
    name, prefix, default = _text(args, "name"), _text(args, "prefix"), _text(args, "default")
    if (name is None) == (prefix is None):
        raise ValueError("give name (one variable) or prefix (every variable starting with it), not both")
    if name is not None:
        return os.environ.get(name, default)
    return {k: v for k, v in sorted(os.environ.items()) if k.startswith(prefix)}


# ------------------------------------------------------------------- shell.open

def _size(args, name, default):
    value = args.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} must be a whole number, 1 or more")
    return value


async def open_terminal(args, stream):
    _check(args, "shell.open", ("argv", "cmd", "shell", "cwd", "env", "pty", "cols", "rows", "title", "stdin"))
    stdin = _text(args, "stdin")
    if args.get("argv") is None and args.get("cmd") is None:
        # An interactive login shell; on Windows, PowerShell.
        args = dict(args, argv=[_powershell(), "-NoLogo"] if WINDOWS else [os.environ.get("SHELL") or "/bin/sh", "-l"])
    argv, ran = _command(args)
    pty = args.get("pty", True)
    if not isinstance(pty, bool):
        raise ValueError("pty must be true or false")
    cols, rows = _size(args, "cols", 120), _size(args, "rows", 32)
    shown = f"{ran}: {args['cmd']}" if WINDOWS and ran is not None else _shown(argv)
    title = _text(args, "title") or shown
    where = args.get("cwd") or os.getcwd()
    if pty:
        if WINDOWS:
            proc = master = await _on_conpty(argv, args, cols, rows)
        else:
            proc, master = await _on_terminal(argv, args, cols, rows)
        description = f"A terminal running {shown} in {where}."
    else:
        proc = await _start(argv, args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
        master = None
        description = f"{shown} in {where}, on pipes, its output and errors together."
    task = asyncio.create_task(_serve(stream, proc, master, stdin))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return {"title": title, "description": description}


async def _on_terminal(argv, args, cols, rows):
    """Start argv on a new pseudo-terminal, as its session's controlling terminal, so job
    control and a typed Ctrl-C work as in any terminal. Returns (process, the master end)."""
    import pty
    master, slave = pty.openpty()
    try:
        _resize(master, cols, rows)
        proc = await _start(argv, args, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                            preexec_fn=_take_terminal)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    os.set_blocking(master, False)
    return proc, master


async def _on_conpty(argv, args, cols, rows):
    """Start argv on a Windows pseudo console; the _ConPty is both the process and the terminal."""
    cwd = _text(args, "cwd")
    try:
        return _ConPty(_line(argv), cwd, _cmd_environment(argv, _environment(args) or dict(os.environ)), cols, rows)
    except FileNotFoundError:
        raise ValueError(f"{argv[0] if isinstance(argv, list) else 'cmd.exe'} was not found on this worker; "
                         "find it with shell.which, or give its full path") from None
    except NotADirectoryError:
        raise ValueError(f"the folder {cwd} does not exist on this worker; give cwd as an existing folder") from None
    except PermissionError as e:
        raise ValueError(f"this worker's user may not run that: {e}") from None


def _take_terminal():
    """In the child: the stream's signals at their defaults, and the terminal as its own."""
    import fcntl
    import termios
    _default_signals()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _resize(fd, cols, rows):
    import fcntl
    import struct
    import termios
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


async def _serve(stream, proc, master, stdin=None):
    """Output to the stream and input from it, until the process's output ends; then the
    stream closes. A stream closed by a client (or by the plugin going) ends the process."""
    jobs = [asyncio.create_task(_typed(stream, proc, master, stdin)), asyncio.create_task(_signalled(stream, proc, master))]
    if master is not None:
        jobs.append(asyncio.create_task(_sizes(stream, master)))
    try:
        if master is not None:
            await _terminal_output(stream, master)
        else:
            while data := await proc.stdout.read(MAX_STREAM_DATA):
                await stream.send(data)
        await proc.wait()
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        _end(proc)
        if WINDOWS and master is not None:
            master.close()
        elif master is not None:
            os.close(master)
        await stream.close(proc.returncode)     # how it ended, when it ended by itself (brief 59)


async def _terminal_output(stream, master):
    if WINDOWS:
        while data := await master.read():
            await stream.send(data)
        return
    loop = asyncio.get_running_loop()
    got = asyncio.Queue()

    def readable():
        try:
            data = os.read(master, MAX_STREAM_DATA)
        except BlockingIOError:
            return
        except OSError:              # the terminal's other end is closed: the process is gone
            data = b""
        if not data:
            loop.remove_reader(master)
        got.put_nowait(data)

    loop.add_reader(master, readable)
    try:
        while data := await got.get():
            await stream.send(data)
    finally:
        loop.remove_reader(master)


async def _typed(stream, proc, master, stdin=None):
    """What clients type goes to the process; `stdin`, when given, goes first, and on pipes the
    process's input then ends (live's shell.open). When the stream closes, the process ends."""
    if stdin is not None:
        await _put(proc, master, stdin.encode("utf-8"))
        if master is None:
            proc.stdin.close()
    while (data := await stream.read()) is not None:
        if master is not None or not proc.stdin.is_closing():   # on pipes after stdin, its input has ended
            await _put(proc, master, data)
    _end(proc)


async def _put(proc, master, data):
    try:
        if WINDOWS and master is not None:
            await master.write(data)
        elif master is not None:
            await _write(master, data)
        else:
            proc.stdin.write(data)
            await proc.stdin.drain()
    except (OSError, ConnectionError):
        pass                            # the process no longer reads its input; its output still comes


async def _write(fd, data):
    """All of `data` to a non-blocking descriptor, waiting while the process is not reading."""
    loop = asyncio.get_running_loop()
    while data:
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            ready = loop.create_future()
            loop.add_writer(fd, ready.set_result, None)
            try:
                await ready
            finally:
                loop.remove_writer(fd)


async def _signalled(stream, proc, master):
    """A signal a client sends to the stream (brief 59) goes to the command's process group: on a
    terminal, the group in the foreground, as a key typed there would; on pipes, the command's own."""
    while (name := await stream.signalled()) is not None:
        if WINDOWS:
            await _windows_signal(proc, master, name)
            continue
        group = proc.pid
        if master is not None:
            try:
                group = os.tcgetpgrp(master)
            except OSError:
                pass
        try:
            os.killpg(group, getattr(signal, "SIG" + name))
        except (ProcessLookupError, PermissionError):
            pass                        # it has already ended


async def _sizes(stream, master):
    """The size a client shows the terminal at (stream_resize, Bake 13 Nov) reaches the process."""
    while (size := await stream.resized()) is not None:
        try:
            if WINDOWS:
                master.resize(*size)
                continue
            _resize(master, *size)
        except OSError:
            return


def _end(proc):
    """End the process and everything it started in its session (on Windows, in its job)."""
    if proc.returncode is None:
        if WINDOWS:
            proc.job.end()
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


# ------------------------------------------------------------------------- caps

_SHELL = {"type": "string", "enum": ["sh", "bash", "powershell", "cmd"],
          "description": "The shell that runs cmd: sh unless given (powershell on Windows); cmd is Windows' cmd.exe."}
_ARGV = {"type": "array", "items": {"type": "string"}, "minItems": 1,
         "description": "The program and its arguments, run with no shell, such as [\"git\", \"status\"]."}
_CMD = {"type": "string", "description": "A command line for a shell: pipes, redirection, globbing."}
_CWD = {"type": "string", "description": "The folder it runs in; the worker's own unless given."}
_ENV = {"type": "object", "additionalProperties": {"type": "string"},
        "description": "Variables added to the worker's environment."}

CAPS = {
    "shell.exec": Cap(
        "Run a command and wait for it to end: argv (a list, no shell) or cmd (a string for a shell); gives ok, code, stdout, stderr.",
        {"type": "object", "additionalProperties": False, "properties": {
            "argv": _ARGV, "cmd": _CMD, "shell": _SHELL, "cwd": _CWD, "env": _ENV,
            "stdin": {"type": "string", "description": "Text fed to the command's standard input."},
            "timeout": {"type": "number", "exclusiveMinimum": 0,
                        "description": "Seconds, for this call only: a command still running then is ended, with "
                                       "everything it started, and the call fails. No timeout unless given."}}},
        run),
    "shell.which": Cap(
        "The full path of a program on this worker's PATH, or null if it is not there.",
        {"type": "object", "required": ["name"], "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "A program's name, such as git."}}},
        which),
    "shell.env": Cap(
        "One environment variable of this worker (name), or all whose names start with prefix, as an object.",
        {"type": "object", "additionalProperties": False, "properties": {
            "name": {"type": "string", "description": "A variable's name; gives its value, or default if it is not set."},
            "prefix": {"type": "string", "description": "Gives every variable whose name starts with it; \"\" for all."},
            "default": {"type": "string", "description": "What a name that is not set gives; null unless given."}}},
        env),
    "shell.open": Cap(
        "Start a command (a login shell unless given) as a live stream: a terminal unless pty is false; it closes when the command ends.",
        {"type": "object", "additionalProperties": False, "properties": {
            "argv": _ARGV, "cmd": _CMD, "shell": _SHELL, "cwd": _CWD, "env": _ENV,
            "pty": {"type": "boolean", "description": "Run it on a terminal (true unless given); false runs it on pipes, output and errors together."},
            "cols": {"type": "integer", "minimum": 1, "description": "The terminal's columns at the start; 120 unless given."},
            "rows": {"type": "integer", "minimum": 1, "description": "The terminal's rows at the start; 32 unless given."},
            "title": {"type": "string", "description": "The stream's title; the command unless given."},
            "stdin": {"type": "string", "description": "Text fed to the command's input first; on pipes (pty false) "
                                                       "its input then ends."}}},
        open_terminal, opens_stream=True),
}
