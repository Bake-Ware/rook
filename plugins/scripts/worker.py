"""scripts (brief S1): the script shelf, the helper scripts of this machine in one place.

The shelf is `~/.rook-scripts`, one per machine at that fixed path (not in a worker's data folder: a
machine may run two workers): a plain local git repository, no remote, never pushed. One file a script,
at the top of the shelf (a subfolder is data a script reads, not a script). Each starts, after an
optional #! line, with a comment header that a person reads and this code parses:

    # what: Print the printer's state, layer, temperatures and time left.
    # when: Before and during a print, to see where it is.
    # usage: bambu-status.py [--ams] [--line] [--save FILE]
    # touches: reads only

`INDEX.md` has one line a script, made from the headers by the shelf's pre-commit hook and never by
hand. The hook (HOOK, below) is the one check: a local `git commit` runs it as script.save does. It
refuses a commit, saying what to fix, when a script it adds or changes has no header or a missing part,
a literal path into a folder under a home folder (what belongs to one job is an argument; a path under a
dot folder, as ~/.config/..., may stay), or what looks like a secret; then it writes INDEX.md.

Scripts are never caps. There are two caps, and shell.exec runs the scripts in place:

- `script.list {query}`: each script's name, what, when, usage, touches and its path. Its description
  names the scripts on the shelf as it is when the worker heartbeats, so an agent that only lists caps
  sees them, and it follows the shelf as it changes (a save, or a local commit).
- `script.save {name, content, what, when, usage, touches}`: writes the header and the file, and commits
  it through the hook, as a new commit when it replaces a script of that name. Refused, the shelf is left
  as it was and the reply says what to fix. Its first use on a machine makes the shelf.

On a phone (the Rook Android app) or a machine without git the part loads with no caps: it offers nothing
and fails nothing. Nothing else: no search service, no grading, no hook into other caps, nothing watches
what agents run.
"""

import asyncio
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None

from rook_worker import Cap

try:
    import java  # noqa: F401  (Chaquopy's: only in the Rook Android app)
    ANDROID = True
except ImportError:
    ANDROID = False

# The shelf's pre-commit hook, written into each shelf as .git/hooks/pre-commit. The plugin runs the same
# functions (`header`, `problems`, `is_script`) for script.list and for the header it writes.
HOOK = r'''#!/usr/bin/env python3
"""The script shelf's pre-commit hook, written by Rook's plugin `scripts` (brief S1). A local `git commit`
runs it, as the cap script.save does. It refuses the commit, saying what to fix, when a script it adds or
changes has no header or a missing part, a literal path into a folder under a home folder, or what looks
like a secret; then it writes INDEX.md from every script's header and adds it to the commit."""

import re
import subprocess
import sys

FIELDS = ("what", "when", "usage", "touches")
INDEX = "INDEX.md"
FIELD = re.compile(r"#\s*(what|when|usage|touches)\s*:(.*)$", re.IGNORECASE)
# A path under a home folder: ~/x, $HOME/x, ${HOME}/x, /home/<name>/x, /root/x, macOS's /Users/<name>/x,
# Windows' C:\Users\<name>\x, %USERPROFILE%\x and $env:USERPROFILE\x. Its first folder decides: one starting with
# a dot (the shelf, ~/.config, ~/.var ...) or Windows' AppData belongs to the machine; any other is a job's.
HOME_PATH = re.compile(r"""(?<![\w~.$/\\-])(?:~|\$HOME|\$\{HOME\}|/home/[\w.-]+|/Users/[\w.-]+|/root|[A-Z]:[\\/]Users[\\/][\w.-]+(?: [\w.-]+)*|%USERPROFILE%|\$env:USERPROFILE)[\\/](?P<first>[^\\/\s'"`$;:|&<>(){}\[\],*]+)[^\s'"`;|&<>(){},]*""", re.IGNORECASE)
MACHINE = (".", "appdata")      # a first folder starting with one of these is the machine's
SECRET_NAME = r"[\w-]*(?:passw(?:or)?d|passwd|pwd|secret|token|api[_-]?key|access[_-]?code|auth[_-]?key)[\w-]*"
SECRETS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,})"), "a GitHub token"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "an API key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "an AWS key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "a Slack token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), "a Google key"),
    (re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}"), "a bot token"),
    (re.compile(rf"""(?i){SECRET_NAME}["']?\s*[:=]\s*["'](?![$%{{])[^"'\s]+["']"""),
     "a password, token or code written into it"),
    (re.compile(r"""://[^\s/:@'"]+:(?![$%{])[^\s/@'"]+@"""), "a password in an address"),
    (re.compile(r"""\becho\s+(?!["']?\$)\S+\s*\|\s*sudo\s+-S"""), "a sudo password"),
)
# In a shell script a value needs no quotes (NAME=value, export NAME=value). One that starts with $, `, ( or a
# quote is read when the script runs (or is the quoted case above), and a dotted name (args.password) is not a value.
SHELL_SECRET = re.compile(rf"""(?i)(?:^|[\s;&|(]){SECRET_NAME}=(?![$`("'\s;&|)]|[A-Za-z_]\w*\.[A-Za-z_]|$)[^\s;&|)]+""")


def is_script(name):
    """A script is a file at the top of the shelf, other than INDEX.md and dot files."""
    return "/" not in name and "\n" not in name and not name.startswith(".") and name != INDEX


def header(text):
    """The header's fields, from the comment lines a script starts with (after an optional #! line)."""
    found = {}
    for number, line in enumerate(text.splitlines()):
        line = line.strip()
        if number == 0 and line.startswith("#!") or not line:
            continue
        if not line.startswith("#"):
            break
        field = FIELD.match(line)
        if field and field.group(1).lower() not in found:
            found[field.group(1).lower()] = field.group(2).strip()
    return found


def is_python(name, text):
    return name.endswith(".py") or text.startswith("#!") and "python" in text.split("\n", 1)[0]


def problems(name, text):
    """What keeps `name` off the shelf, each saying what to fix; [] when nothing does."""
    found = []
    secrets = SECRETS if is_python(name, text) else SECRETS + ((SHELL_SECRET, "a password, token or code written into it"),)
    missing = [f for f in FIELDS if not header(text).get(f)]
    if missing:
        found.append(f"{name}: its header has no {', '.join(missing)}. Start the script (after a #! line) with "
                     "the comment lines '# what: ...', '# when: ...', '# usage: ...' and '# touches: ...'.")
    for number, line in enumerate(text.splitlines(), 1):
        for path in HOME_PATH.finditer(line):
            if not path.group("first").lower().startswith(MACHINE):
                found.append(f"{name} line {number}: {path.group(0)} is a path into a folder under a home folder. "
                             "Take it as an argument; only paths under a dot folder (~/.config/...) or AppData may "
                             "be written in.")
        for pattern, what in secrets:
            if pattern.search(line):
                found.append(f"{name} line {number}: this looks like {what}. Read it when the script runs, from where "
                             "this machine keeps it (a file under a dot folder, the environment); never write it in.")
    return found


def index(scripts):
    """INDEX.md for {name: text}."""
    lines = ["# Scripts on this machine", "",
             "Run them in place with shell.exec, never copy them. Made from each script's header by the "
             "pre-commit hook; never edit this file by hand.", ""]
    for name in sorted(scripts):
        h = header(scripts[name])
        lines.append(f"- `{name}`: {h.get('what', '')} When: {h.get('when', '')} Usage: `{h.get('usage', '')}` "
                     f"Touches: {h.get('touches', '')}")
    return "\n".join(lines) + "\n"


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def staged(name):
    return git("show", f":{name}").decode("utf-8", "replace")


def main():
    changed = [n for n in git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").decode().split("\0")
               if n and is_script(n)]
    found = [p for name in changed for p in problems(name, staged(name))]
    if found:
        print("The shelf refuses this commit. Fix:", *("- " + p for p in found), sep="\n", file=sys.stderr)
        return 1
    names = [n for n in git("ls-files", "-z").decode().split("\0") if n and is_script(n)]
    with open(INDEX, "w", encoding="utf-8", newline="\n") as out:
        out.write(index({n: staged(n) for n in names}))
    git("add", INDEX)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_hook = {"__name__": "shelf_hook"}
exec(compile(HOOK, "<shelf pre-commit hook>", "exec"), _hook)
FIELDS = _hook["FIELDS"]


def _shelf():
    return Path(os.path.expanduser("~")) / ".rook-scripts"


def _scripts(shelf):
    """The scripts on the shelf now: (name, path), by name."""
    try:
        return sorted((p.name, p) for p in shelf.iterdir() if _hook["is_script"](p.name) and p.is_file())
    except OSError:
        return []


def _describe():
    shelf = _shelf()
    names = [name for name, _ in _scripts(shelf)]
    if not names:
        return (f"List the helper scripts on this machine's shelf ({shelf}); there are none yet: script.save "
                "puts the first there.")
    return f"List the helper scripts on this machine's shelf ({shelf}), run in place with shell.exec: {', '.join(names)}."


class _Listing(Cap):
    """script.list, whose description is the shelf as it is now: the worker reads a cap's description at
    every heartbeat, so the scripts it names follow the shelf."""

    @property
    def description(self):
        return _describe()

    @description.setter
    def description(self, value):
        pass


def _arguments(args, cap, allowed, required=()):
    extra = sorted(set(args) - set(allowed))
    if extra:
        raise ValueError(f"{cap} takes no argument {', '.join(extra)}; it takes {', '.join(allowed)}")
    for name in allowed:
        if name in required and name not in args:
            raise ValueError(f"{name} is needed")
        if name in args and not isinstance(args[name], str):
            raise ValueError(f"{name} must be text")


def _list(query):
    words = (query or "").lower().split()
    found = []
    for name, path in _scripts(_shelf()):
        h = _hook["header"](path.read_text(encoding="utf-8", errors="replace"))
        item = {"name": name, **{f: h.get(f, "") for f in FIELDS}, "path": str(path)}
        if all(word in " ".join(item.values()).lower() for word in words):
            found.append(item)
    return found


async def script_list(args):
    _arguments(args, "script.list", ("query",))
    shelf = _shelf()
    answer = {"shelf": str(shelf), "index": str(shelf / "INDEX.md"),
              "scripts": await asyncio.to_thread(_list, args.get("query"))}
    if not (shelf / ".git").exists():
        answer["note"] = "There is no shelf on this machine yet: script.save makes it."
    return answer


def _git(shelf, *args, check=True):
    done = subprocess.run(["git", "-C", str(shelf), *args], capture_output=True, text=True)
    if check and done.returncode != 0:
        raise ValueError(f"git {args[0]} in {shelf} failed: {(done.stderr or done.stdout).strip()}")
    return done


def _make_shelf(shelf):
    """The shelf, made on first use, with the hook as this plugin has it (written again when it differs)."""
    shelf.mkdir(parents=True, exist_ok=True)
    if not (shelf / ".git").exists():
        _git(shelf, "init", "-q")
    hook = shelf / ".git" / "hooks" / "pre-commit"
    if not hook.exists() or hook.read_text(encoding="utf-8", errors="replace") != HOOK:
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(HOOK, encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    # Here, not in a global setting, so the hook runs for this shelf whatever core.hooksPath says elsewhere.
    _git(shelf, "config", "core.hooksPath", ".git/hooks")


def _with_header(content, fields):
    """`content` with the header written after its #! line, in place of any header it had."""
    lines = content.splitlines(keepends=True)
    top = [lines.pop(0)] if lines and lines[0].startswith("#!") else []
    rest, leading = [], True
    for line in lines:
        if leading and _hook["FIELD"].match(line.strip()):
            continue
        if line.strip() and not line.lstrip().startswith("#"):
            leading = False
        rest.append(line)
    if top and not top[0].endswith("\n"):
        top[0] += "\n"
    return "".join(top + [f"# {f}: {fields[f]}\n" for f in FIELDS] + rest)


_queue = asyncio.Lock()        # this worker's saves, in the order they came
_saving = threading.Lock()     # where there is no fcntl: one save at a time in this process


@contextmanager
def _one_at_a_time(shelf):
    """One save at a time on this shelf: a lock on the shelf's folder, taken by every save of every worker on
    the machine (kaiju runs two), so concurrent saves wait their turn instead of meeting in git's own locks.
    Waiting is not bounded: the lock is held only while a save runs, and the system drops it if that dies."""
    shelf.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        with _saving:
            yield
        return
    folder = os.open(shelf, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)


def _save(name, content, fields):
    shelf = _shelf()
    with _one_at_a_time(shelf):
        return _save_now(shelf, name, content, fields)


def _save_now(shelf, name, content, fields):
    _make_shelf(shelf)
    path = shelf / name
    before = path.read_bytes() if path.exists() else None
    path.write_text(_with_header(content, fields), encoding="utf-8", newline="\n")
    path.chmod(0o755)
    try:
        _git(shelf, "add", "--", name)
        if _git(shelf, "diff", "--cached", "--quiet", "--", name, check=False).returncode == 0:
            return {"name": name, "path": str(path), "unchanged": True}
        who = [] if _git(shelf, "config", "user.email", check=False).stdout.strip() else \
            ["-c", "user.name=Rook", "-c", "user.email=rook@localhost"]
        done = subprocess.run(["git", "-C", str(shelf), *who, "commit", "-q", "-m",
                               f"{'Replace' if before is not None else 'Add'} {name}"], capture_output=True, text=True)
        if done.returncode != 0:
            raise ValueError((done.stderr or done.stdout).strip() or "git commit failed")
    except ValueError:
        _put_back(shelf, name, path, before)        # refused: the shelf is as it was
        raise
    return {"name": name, "path": str(path), "replaced": before is not None,
            "commit": _git(shelf, "rev-parse", "HEAD").stdout.strip(), "index": str(shelf / "INDEX.md")}


def _put_back(shelf, name, path, before):
    if before is None:
        path.unlink()
    else:
        path.write_bytes(before)
    if _git(shelf, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode == 0:
        _git(shelf, "reset", "-q", "--", name, check=False)
    else:
        _git(shelf, "rm", "-q", "--cached", "--ignore-unmatch", "--", name, check=False)


async def script_save(args):
    allowed = ("name", "content", *FIELDS)
    _arguments(args, "script.save", allowed, required=allowed)
    name = args["name"]
    if not _hook["is_script"](name) or not name.strip() or "\\" in name:
        raise ValueError("name must be a plain file name (bambu-status.py), not INDEX.md, not starting with a dot")
    lines = [f for f in FIELDS if "\n" in args[f]]
    if lines:
        raise ValueError(f"{', '.join(lines)} must be one line each: each is one line of the script's header")
    async with _queue:       # this worker's saves wait here, not each in a thread of their own
        return await asyncio.to_thread(_save, name, args["content"], {f: args[f].strip() for f in FIELDS})


CAPS = {} if ANDROID or shutil.which("git") is None else {
    "script.list": _Listing(
        "", {"type": "object", "properties": {
            "query": {"type": "string", "description": "words, each in the name, what, when, usage or touches"}}},
        script_list),
    "script.save": Cap(
        "Save a helper script to this machine's shelf (~/.rook-scripts), header and file, as a git commit; "
        "one of the same name is replaced.",
        {"type": "object", "required": ["name", "content", *FIELDS], "properties": {
            "name": {"type": "string", "description": "its file name, as bambu-status.py"},
            "content": {"type": "string", "description": "the script; a header it has is replaced"},
            "what": {"type": "string", "description": "what it does, one line"},
            "when": {"type": "string", "description": "when to reach for it, one line"},
            "usage": {"type": "string", "description": "how to run it, with its arguments, one line"},
            "touches": {"type": "string", "description": "reads only; or what it changes: clicks the desktop, "
                                                         "moves the printer, sends IR, writes files"}}},
        script_save),
}
