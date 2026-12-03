"""The new version's core/linux/prepare, and the installer's fetch, against a download that goes silent (M6).

Pianobar, 2 Dec: one GET whose connection went silent held the live worker's switch for ever. With M5 a
`prepare` that fails is tried again; one that hangs is not. So a download silent for HTTP_TIMEOUT seconds
fails, and a slow one that keeps coming is never cut. Run for real, offline: a loopback server stands in
for GitHub (a stand-in `curl` or `python3` on PATH turns GitHub's address into the server's, then runs the
real one), and the uv it serves is a stand-in that makes a "venv" whose python is this test's own."""

import io
import os
import pathlib
import re
import shutil
import socketserver
import subprocess
import sys
import tarfile
import threading
import time

import pytest

import rook_worker

ROOT = pathlib.Path(__file__).resolve().parent.parent
PREPARE = ROOT / "core" / "linux" / "prepare"
INSTALLER = ROOT / "deploy" / "install" / "install-worker.sh"
STALL = rook_worker.HTTP_TIMEOUT
UV_VERSION = re.search(r"UV_VERSION=(\S+)", PREPARE.read_text()).group(1)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Linux worker's script")

UV = f"""#!/bin/sh
case $1 in
    --version) echo "uv {UV_VERSION}" ;;
    venv) for last; do :; done; mkdir -p "$last/bin"
          printf '#!/bin/sh\\nexec "%s" "$@"\\n' "$STANDIN_PYTHON" > "$last/bin/python"; chmod +x "$last/bin/python" ;;
    pip) ;;
    *) exit 2 ;;
esac
"""

# Runs the real tool with GitHub's address turned into the loopback server's.
REDIRECT = """#!/bin/bash
args=()
for a in "$@"; do args+=("${a/https:\\/\\/github.com/$STANDIN_BASE}"); done
exec "$STANDIN_REAL" "${args[@]}"
"""


def uv_tarball():
    out = io.BytesIO()
    triple = {"x86_64": "x86_64", "aarch64": "aarch64"}[os.uname().machine] + "-unknown-linux-gnu"
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        info = tarfile.TarInfo(f"uv-{triple}/uv")
        info.size, info.mode = len(UV.encode()), 0o755
        t.addfile(info, io.BytesIO(UV.encode()))
    return out.getvalue()


class GitHub(socketserver.ThreadingTCPServer):
    """mode: "stall" takes the request and never answers; "answer" answers at once; "slow" sends the
    file in pieces, one a second, for longer in all than STALL."""
    daemon_threads = allow_reuse_address = True

    def __init__(self):
        self.mode, self.body, self.done = "answer", uv_tarball(), threading.Event()
        self.requests = []
        server = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                line = self.rfile.readline().decode()
                while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                    pass
                server.requests.append(line.split()[1] if line else "")
                if server.mode == "stall":
                    server.done.wait()
                    return
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                                 % len(server.body))
                if server.mode == "answer":
                    self.wfile.write(server.body)
                    return
                pieces = int(STALL) + 5
                size = -(-len(server.body) // pieces)
                for at in range(0, len(server.body), size):
                    self.wfile.write(server.body[at:at + size])
                    self.wfile.flush()
                    time.sleep(1)
        super().__init__(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def close(self):
        self.done.set()
        self.shutdown()
        self.server_close()


@pytest.fixture
def github():
    server = GitHub()
    yield server
    server.close()


def tools(folder, fetcher):
    """A PATH with what prepare needs and one way to download: `curl` or `python3` (the fallback)."""
    folder.mkdir()
    for tool in ("uname", "ldd", "grep", "mkdir", "cp", "mv", "rm", "tar", "gzip", "sed", "dirname", "cat", "bash", "chmod"):
        found = shutil.which(tool)
        if found is None:
            pytest.skip(f"no {tool} here")
        (folder / tool).symlink_to(found)
    real = shutil.which("curl") if fetcher == "curl" else sys.executable
    if real is None:
        pytest.skip("no curl here")
    (folder / fetcher).write_text(REDIRECT)
    (folder / fetcher).chmod(0o755)
    return str(folder), real


def run_prepare(tmp_path, github, fetcher):
    versions = tmp_path / "versions"
    here = versions / "0.1.0-test"
    (here / "src").mkdir(parents=True, exist_ok=True)
    shutil.copy(PREPARE, here / "prepare")
    for part in ("core", "protocol", "requirements.txt"):
        if not (here / "src" / part).exists():
            (here / "src" / part).symlink_to(ROOT / part)
    path, real = tools(tmp_path / f"bin-{len(github.requests)}-{time.monotonic_ns()}", fetcher)
    env = {"PATH": path, "HOME": str(tmp_path), "ROOK_VERSIONS": str(versions), "STANDIN_BASE": github.base,
           "STANDIN_REAL": real, "STANDIN_PYTHON": sys.executable}
    started = time.monotonic()
    done = subprocess.run([str(here / "prepare")], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True)
    return done, time.monotonic() - started, versions


def test_the_stall_is_the_workers_http_timeout():
    assert re.search(r"^stall=(\S+)", PREPARE.read_text(), re.M).group(1) == f"{STALL:g}"
    assert re.search(r"^STALL=(\S+)", INSTALLER.read_text(), re.M).group(1) == f"{STALL:g}"


@pytest.mark.parametrize("fetcher", ["curl", "python3"])
def test_a_silent_download_fails_prepare_and_the_next_run_gets_it(tmp_path, github, fetcher):
    github.mode = "stall"
    done, took, versions = run_prepare(tmp_path, github, fetcher)
    assert done.returncode != 0, done
    assert STALL - 1 <= took < STALL + 10, took
    assert "went silent" in done.stderr and github.requests, done.stderr
    tools_dir = versions / ".tools"
    assert not (tools_dir / "uv").exists() and not list(tools_dir.glob("uv.tar.gz*")), list(tools_dir.iterdir())
    github.mode = "answer"
    done, took, versions = run_prepare(tmp_path, github, fetcher)
    assert done.returncode == 0, done
    assert (tools_dir / "uv").is_file() and not list(tools_dir.glob("uv.tar.gz*"))
    assert (versions / "0.1.0-test" / "venv" / "bin" / "python").is_file()


@pytest.mark.parametrize("fetcher", ["curl", "python3"])
def test_a_slow_download_that_keeps_coming_is_not_cut(tmp_path, github, fetcher):
    github.mode = "slow"
    done, took, versions = run_prepare(tmp_path, github, fetcher)
    assert done.returncode == 0, done
    assert took > STALL + 2, took                   # longer in all than the stall time, and not cut
    assert (versions / ".tools" / "uv").is_file()


@pytest.mark.parametrize("fetcher", ["curl", "python3"])
def test_the_installers_fetch_fails_a_silent_download_and_leaves_no_file(tmp_path, github, fetcher):
    """install-worker.sh's own fetch(), as written there, with its download tool."""
    text = INSTALLER.read_text()
    body = text[text.index("\nSTALL=") + 1:text.index("\n}\n", text.index("fetch() {")) + 3]
    path, real = tools(tmp_path / "bin", fetcher)
    script = f"set -u\nFETCH={fetcher}\n{body}\nfetch https://github.com/x/y.tar.gz \"$1\"\n"
    env = {"PATH": path, "STANDIN_BASE": github.base, "STANDIN_REAL": real}
    for mode, ok in (("stall", False), ("answer", True)):
        github.mode = mode
        started = time.monotonic()
        done = subprocess.run(["bash", "-c", script, "fetch", str(tmp_path / "y.tar.gz")], env=env,
                              capture_output=True, text=True)
        took = time.monotonic() - started
        assert (done.returncode == 0) is ok, done
        assert (tmp_path / "y.tar.gz").exists() is ok and not (tmp_path / "y.tar.gz.part").exists()
        if not ok:      # curl tries 3 times (--retry 2, as before), each ending after STALL silent seconds
            assert took < (3 if fetcher == "curl" else 1) * (STALL + 5), took
