"""The scripts plugin (brief S1): the script shelf, ~/.rook-scripts, a local git repository of this machine's
helper scripts, its pre-commit hook, and the two caps, script.list and script.save.

Every test runs with HOME a throwaway folder, so no real shelf is read or written."""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import types

import pytest

from rook_hub import Hub
from rook_worker import Worker
from test_default_plugins import until

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "scripts"
SOURCE = (PLUGIN / "worker.py").read_text()
HEADER = {"what": "Say hello.", "when": "When a test needs a script.", "usage": "hello.sh NAME", "touches": "reads only"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """A throwaway HOME, with no git identity of its own (the cap supplies one)."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return folder


def part(java=None):
    """The worker part, run as a worker runs it; `java` stands for Chaquopy's module on a phone."""
    saved = sys.modules.pop("java", None)
    if java is not None:
        sys.modules["java"] = java
    try:
        namespace = {"WORKER": types.SimpleNamespace(config={}, data="/nowhere", name="box", hub_url="http://hub")}
        exec(compile(SOURCE, "scripts", "exec"), namespace)
        return namespace
    finally:
        sys.modules.pop("java", None)
        if saved is not None:
            sys.modules["java"] = saved


def run(caps, cap, **args):
    return asyncio.run(caps[cap].handler(args))


def refused(caps, cap, **args):
    with pytest.raises(ValueError) as e:
        run(caps, cap, **args)
    return str(e.value)


def git(shelf, *args):
    return subprocess.run(["git", "-C", str(shelf), *args], capture_output=True, text=True)


# ------------------------------------------------------------------ what it announces

def test_two_caps_with_one_line_descriptions_and_none_on_a_phone_or_without_git(monkeypatch, tmp_path):
    caps = part()["CAPS"]
    assert sorted(caps) == ["script.list", "script.save"]
    for cap in caps.values():
        assert cap.description and "\n" not in cap.description and cap.schema["type"] == "object"
    assert part(java=types.ModuleType("java"))["CAPS"] == {}           # the Android app: nothing offered
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))                 # no git on PATH
    assert part()["CAPS"] == {}


def test_list_before_any_shelf_says_so_and_the_description_says_none_yet(home):
    caps = part()["CAPS"]
    assert "none yet" in caps["script.list"].description
    listed = run(caps, "script.list")
    assert listed["scripts"] == [] and "script.save makes it" in listed["note"]
    assert not (home / ".rook-scripts").exists()                        # listing makes nothing


# ------------------------------------------------------------------ script.save

def test_save_makes_the_shelf_writes_the_header_commits_and_the_description_follows(home):
    caps = part()["CAPS"]
    saved = run(caps, "script.save", name="hello.sh", content='#!/bin/sh\necho "hello $1"\n', **HEADER)
    shelf = home / ".rook-scripts"
    assert saved["path"] == str(shelf / "hello.sh") and saved["replaced"] is False
    text = (shelf / "hello.sh").read_text()
    assert text.splitlines() == ["#!/bin/sh", "# what: Say hello.", "# when: When a test needs a script.",
                                 "# usage: hello.sh NAME", "# touches: reads only", 'echo "hello $1"']
    assert os.access(shelf / "hello.sh", os.X_OK)
    assert subprocess.run([str(shelf / "hello.sh"), "you"], capture_output=True, text=True).stdout == "hello you\n"
    assert git(shelf, "status", "--porcelain").stdout == ""             # all committed, INDEX.md too
    assert git(shelf, "remote").stdout == ""                            # no remote
    assert git(shelf, "rev-parse", "HEAD").stdout.strip() == saved["commit"]
    assert "- `hello.sh`: Say hello. When: When a test needs a script. Usage: `hello.sh NAME` Touches: reads only" \
        in (shelf / "INDEX.md").read_text().splitlines()
    assert caps["script.list"].description.endswith("run in place with shell.exec: hello.sh.")

    # Saved again with a header of its own: the header is the cap's, the rest stays; a new commit.
    again = run(caps, "script.save", name="hello.sh", content="#!/bin/sh\n# what: an old line\necho hi\n",
                **dict(HEADER, what="Say hi."))
    assert again["replaced"] is True and again["commit"] != saved["commit"]
    assert (shelf / "hello.sh").read_text().splitlines()[1:3] == ["# what: Say hi.", "# when: When a test needs a script."]
    assert "an old line" not in (shelf / "hello.sh").read_text()
    assert len(git(shelf, "log", "--oneline").stdout.splitlines()) == 2
    assert run(caps, "script.save", name="hello.sh", content="#!/bin/sh\necho hi\n",
               **dict(HEADER, what="Say hi."))["unchanged"] is True

    run(caps, "script.save", name="other.py", content="print('x')\n", **dict(HEADER, what="Print x.", usage="other.py"))
    listed = run(caps, "script.list")
    assert [s["name"] for s in listed["scripts"]] == ["hello.sh", "other.py"]
    assert listed["scripts"][1] == {"name": "other.py", "what": "Print x.", "when": "When a test needs a script.",
                                    "usage": "other.py", "touches": "reads only", "path": str(shelf / "other.py")}
    assert [s["name"] for s in run(caps, "script.list", query="SAY hi")["scripts"]] == ["hello.sh"]
    assert run(caps, "script.list", query="nothing like it")["scripts"] == []
    assert caps["script.list"].description.endswith(": hello.sh, other.py.")


def test_refused_saves_say_what_to_fix_and_leave_the_shelf_as_it_was(home):
    caps = part()["CAPS"]
    run(caps, "script.save", name="hello.sh", content="#!/bin/sh\necho hello\n", **HEADER)
    shelf = home / ".rook-scripts"
    before = (shelf / "hello.sh").read_text()

    why = refused(caps, "script.save", name="cam.sh", content="#!/bin/sh\ncd ~/prints/stag-mask && ls\n", **HEADER)
    assert "~/prints/stag-mask is a path into a folder under a home folder" in why and "argument" in why
    assert "/home/someone/prints/x is a path" in refused(caps, "script.save", name="cam.sh",
                                                         content="ls /home/someone/prints/x\n", **HEADER)
    assert "$HOME/work is a path" in refused(caps, "script.save", name="cam.sh", content='ls "$HOME/work"\n', **HEADER)
    secret = "made-up-code-1234"
    for content in (f'ACCESS_CODE = "{secret}"\n', f"curl rtsps://bblp:{secret}@printer/\n",
                    f"echo {secret} | sudo -S true\n", "-----BEGIN OPENSSH PRIVATE KEY-----\n"):
        why = refused(caps, "script.save", name="cam.sh", content=content, **HEADER)
        assert "looks like" in why and secret not in why                 # never repeated back
    why = refused(caps, "script.save", name="hello.sh", content="#!/bin/sh\nls ~/prints\n", **dict(HEADER, touches=" "))
    assert "its header has no touches" in why

    assert not (shelf / "cam.sh").exists() and (shelf / "hello.sh").read_text() == before
    assert git(shelf, "status", "--porcelain").stdout == "" and len(git(shelf, "log", "--oneline").stdout.splitlines()) == 1

    # What belongs to this machine may stay: a dot folder under home, a value read at run time.
    run(caps, "script.save", name="status.sh", **HEADER, content=(
        "#!/bin/sh\nconf=~/.var/app/studio/config.json\nCODE=$(jq -r .access_code \"$conf\")\n"
        "curl \"rtsps://bblp:${CODE}@printer/\" -o \"$1\"\nls /home/someone/.config/x ~/.rook-scripts\n"))


def test_bad_arguments_are_refused_before_anything_is_written(home):
    caps = part()["CAPS"]
    assert "is needed" in refused(caps, "script.save", name="x.sh", content="echo\n", what="a", when="b", usage="c")
    assert "takes no argument colour" in refused(caps, "script.save", colour="red", name="x.sh", content="", **HEADER)
    for name in ("INDEX.md", ".hidden", "sub/x.sh", "", "a\\b"):
        assert "plain file name" in refused(caps, "script.save", name=name, content="echo\n", **HEADER)
    assert "one line each" in refused(caps, "script.save", name="x.sh", content="echo\n", **dict(HEADER, usage="a\nb"))
    assert "must be text" in refused(caps, "script.list", query=3)
    assert not (home / ".rook-scripts").exists()


def test_unquoted_shell_secrets_are_refused_and_values_read_at_run_time_pass(home):
    hook = part()["_hook"]
    top = "#!/bin/sh\n# what: a\n# when: b\n# usage: c\n# touches: d\n"
    for line in ("ACCESS_CODE=12345678", "export API_TOKEN=abcdef0123456789abcdef", "local secret=made-up-9",
                 "curl --password=made-up-9 http://x/"):
        found = hook["problems"]("s.sh", top + line + "\n")
        assert found and "looks like a password, token or code" in found[0] and "made-up-9" not in found[0], line
    for line in ('CODE=$(python3 -c "print(1)")', "TOKEN=$1", "TOKEN=${X}", 'export TOKEN="$X"', "PASSWORD=",
                 'token = os.environ["X"]', "password=args.password", "code = json.load(open(conf))"):
        assert hook["problems"]("s.sh", top + line + "\n") == [], line
    for line in ('token = os.environ["X"]', "password=args.password", "code = json.load(open(conf))",
                 "client.connect(password=pw)"):
        assert hook["problems"]("s.py", top.replace("/bin/sh", "/usr/bin/env python3") + line + "\n") == [], line
    assert hook["problems"]("s.py", top + 'ACCESS_CODE = "12345678"\n')        # quoted, in any language


def test_home_folders_on_macos_and_windows_and_appdata_as_the_machines(home):
    hook = part()["_hook"]
    top = "# what: a\n# when: b\n# usage: c\n# touches: d\n"
    for path in ("/Users/bake/work", "C:\\Users\\bake\\work", "c:/users/John Smith/Documents/x",
                 "%USERPROFILE%\\Desktop", "$env:USERPROFILE\\work"):
        found = hook["problems"]("w.ps1", top + f"cd {path}\n")
        assert found and "is a path into a folder under a home folder" in found[0], path
    for path in ("/Users/bake/.config/x", "C:\\Users\\bake\\AppData\\Local\\Studio", "%USERPROFILE%\\.ssh\\config"):
        assert hook["problems"]("w.ps1", top + f"cd {path}\n") == [], path


# ------------------------------------------------------------------ one save at a time

def shelf_is_whole(shelf, names):
    tracked = set(git(shelf, "ls-files").stdout.split())
    assert set(names) <= tracked and all((shelf / n).is_file() for n in names)
    index = (shelf / "INDEX.md").read_text()
    assert all(f"- `{n}`:" in index for n in names)
    assert git(shelf, "status", "--porcelain").stdout == ""
    assert len(git(shelf, "log", "--oneline").stdout.splitlines()) == len(names)


def test_saves_at_once_in_one_worker_all_land(home):
    caps = part()["CAPS"]

    async def all_at_once():
        return await asyncio.gather(*(caps["script.save"].handler(dict(HEADER, name=f"c{i}.sh", content=f"echo {i}\n"))
                                      for i in range(12)))
    saved = asyncio.run(all_at_once())
    assert all(s["replaced"] is False and s["commit"] for s in saved)
    shelf_is_whole(home / ".rook-scripts", [f"c{i}.sh" for i in range(12)])


SAVER = """
import asyncio, sys, types
namespace = {"WORKER": types.SimpleNamespace(config={}, data="/nowhere", name="box", hub_url="http://hub")}
exec(compile(open(sys.argv[1]).read(), "scripts", "exec"), namespace)
save = namespace["CAPS"]["script.save"].handler
header = dict(what="x", when="y", usage="z", touches="reads only")
async def main():
    await asyncio.gather(*(save(dict(header, name=f"{sys.argv[2]}{i}.sh", content=f"echo {i}\\n")) for i in range(6)))
asyncio.run(main())
"""


def test_saves_at_once_from_two_workers_on_one_machine_all_land(home, tmp_path):
    """Two processes, as two workers on one machine (kaiju runs two), with the shelf not made yet."""
    (tmp_path / "saver.py").write_text(SAVER)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(ROOT / p) for p in ("core/python", "protocol/python")))
    savers = [subprocess.Popen([sys.executable, str(tmp_path / "saver.py"), str(PLUGIN / "worker.py"), who], env=env)
              for who in ("a", "b")]
    assert [s.wait() for s in savers] == [0, 0]
    shelf_is_whole(home / ".rook-scripts", [f"{who}{i}.sh" for who in "ab" for i in range(6)])


# ------------------------------------------------------------------ the hook, for a person's own commit

def test_a_local_git_commit_goes_through_the_same_hook_and_index_is_never_by_hand(home):
    caps = part()["CAPS"]
    run(caps, "script.save", name="hello.sh", content="#!/bin/sh\necho hello\n", **HEADER)
    shelf = home / ".rook-scripts"
    ident = ["-c", "user.name=Someone", "-c", "user.email=someone@example.invalid"]

    (shelf / "loose.sh").write_text("#!/bin/sh\n# what: no more than this\necho ~/prints/job\n")
    git(shelf, "add", "loose.sh")
    done = git(shelf, *ident, "commit", "-m", "by hand")
    assert done.returncode != 0
    assert "its header has no when, usage, touches" in done.stderr and "~/prints/job is a path" in done.stderr

    (shelf / "loose.sh").write_text("#!/bin/sh\n# what: Loose.\n# when: Now.\n# usage: loose.sh DIR\n"
                                    "# touches: writes files\necho \"$1\"\n")
    git(shelf, "add", "loose.sh")
    assert git(shelf, *ident, "commit", "-q", "-m", "by hand").returncode == 0
    assert "- `loose.sh`: Loose. When: Now. Usage: `loose.sh DIR` Touches: writes files" in (shelf / "INDEX.md").read_text()
    assert git(shelf, "status", "--porcelain").stdout == ""
    assert "loose.sh" in caps["script.list"].description

    (shelf / "INDEX.md").write_text("edited by hand\n")
    git(shelf, "add", "INDEX.md")
    git(shelf, *ident, "commit", "-q", "-m", "an edit")
    assert (shelf / "INDEX.md").read_text().startswith("# Scripts on this machine")
    assert "edited by hand" not in git(shelf, "show", "HEAD:INDEX.md").stdout

    git(shelf, "rm", "-q", "loose.sh")
    assert git(shelf, *ident, "commit", "-q", "-m", "gone").returncode == 0
    assert "loose.sh" not in (shelf / "INDEX.md").read_text() and "loose.sh" not in caps["script.list"].description

    # A global core.hooksPath elsewhere does not skip the shelf's hook.
    assert git(shelf, "config", "core.hooksPath").stdout.strip() == ".git/hooks"


# ------------------------------------------------------------------ through a real hub and worker

class Rig:
    """A served hub on a new data directory, one real worker, and the scripts plugin installed."""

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
        installed = await self.hub.call("hub", "plugin.install", {"path": str(PLUGIN)}, "install scripts", user=self.alice)
        assert installed["type"] == "result", installed
        await until(lambda: "script.list" in self.announced(), timeout=20)
        return self

    async def __aexit__(self, *exc):
        self.worker.stop()
        await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), 5)
        await self.hub.stop_serving()
        self.hub.close()

    def announced(self):
        return {c["name"]: c["description"] for c in self.hub.get_worker(self.guid)["caps"] or []}

    async def ok(self, cap, **args):
        reply = await self.hub.call(self.guid, cap, args, "a test of the script shelf", user=self.alice)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)


def test_the_hub_has_the_new_description_after_the_workers_next_heartbeat(tmp_path, home):
    asyncio.run(asyncio.wait_for(through_a_hub(tmp_path, home), 60))


async def through_a_hub(tmp_path, home):
    async with Rig(tmp_path) as rig:
        assert "none yet" in rig.announced()["script.list"]
        rig.hub.set_interval(rig.guid, 1)
        saved = await rig.ok("script.save", name="hello.sh", content="#!/bin/sh\necho hello\n", **HEADER)
        assert saved["commit"]
        # No heartbeat is asked for: the next one, a second on, carries the new description.
        await until(lambda: rig.announced()["script.list"].endswith("shell.exec: hello.sh."), timeout=5)
        listed = await rig.ok("script.list", query="hello")
        assert [s["name"] for s in listed["scripts"]] == ["hello.sh"]
        ran = await rig.ok("shell.exec", argv=[listed["scripts"][0]["path"]])
        assert ran["stdout"] == "hello\n"

        # A person's own commit on the shelf shows the same way.
        shelf = home / ".rook-scripts"
        (shelf / "bye.sh").write_text("#!/bin/sh\n# what: Bye.\n# when: Last.\n# usage: bye.sh\n# touches: reads only\n")
        git(shelf, "add", "bye.sh")
        assert git(shelf, "-c", "user.name=S", "-c", "user.email=s@example.invalid", "commit", "-q", "-m", "x").returncode == 0
        await until(lambda: rig.announced()["script.list"].endswith(": bye.sh, hello.sh."), timeout=5)
        plugin = next(p for p in rig.hub.plugins.list() if p["name"] == "scripts")
        assert [g["guidance"] for g in plugin["guidance"]] == ["preface", "debrief"]
        assert json.loads((PLUGIN / "plugin.json").read_text())["guidance"]["preface"].startswith(
            "If this machine has ~/.rook-scripts")
