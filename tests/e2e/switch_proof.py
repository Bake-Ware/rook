"""The switchover with the real new code (docs/castling-switch-version.md): three
0.5 workers, a 0.5 hub and a new hub, real processes on localhost, and one switch
standing in for DNS. Not a pytest test: it needs a checkout of house-agent.
INSTALLED=<an older castling checkout> starts the workers on that one, as the live
band's are, and rolls this one out to them first.

    <venv with both sides' requirements>/bin/python tests/e2e/switch_proof.py NEW_TREE NEW_PYTHON FOLDER

``Names`` is the two names: a TCP port (the HTTPS name) and a UDP port (the
relay name). Pointing them elsewhere is one act. A connection already open
stays where it is, as with DNS.

Trip 1: the names move, nothing else. Back: the names move back and the new hub stops.
Trip 2: both hubs stay up, the HTTPS name moves, the 0.5 hub's update.want moves its linked workers.
Back: the name moves back, the new hub's wanted version is 0.5.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness import REPO, Band, until

INSTALLED = os.environ.get("INSTALLED")      # an older checkout as the workers' installed core; they get this one by update.rollout
NAMES = ("alfa", "bravo", "charlie")
T0 = time.monotonic()


def say(*words):
    print(f"[{time.monotonic() - T0:7.1f}s]", *words, flush=True)


class Names:
    """Two names on loopback, and where they point: ``live`` or ``new``."""

    def __init__(self):
        self.to, self.http, self.relay, self.peers = "live", {}, None, {}
        self.tcp = socket.create_server(("127.0.0.1", 0))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.tcp.getsockname()[1]}"
        self.relay_name = f"127.0.0.1:{self.udp.getsockname()[1]}"
        for run in (self._tcp, self._udp):
            threading.Thread(target=run, daemon=True).start()

    def _tcp(self):
        while True:
            a, _ = self.tcp.accept()
            try:
                b = socket.create_connection(("127.0.0.1", self.http[self.to]))
            except OSError:
                a.close()
                continue
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=self._pump, args=(x, y), daemon=True).start()

    @staticmethod
    def _pump(x, y):
        try:
            while data := x.recv(65536):
                y.sendall(data)
        except OSError:
            pass
        for s in (x, y):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _udp(self):
        while True:
            data, who = self.udp.recvfrom(65536)
            if self.to != "live" and not self.udp_stays:
                continue                         # the new hub has no relay: nobody answers
            if who not in self.peers:
                up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                up.connect(self.relay)
                self.peers[who] = up
                threading.Thread(target=self._back, args=(up, who), daemon=True).start()
            try:
                self.peers[who].send(data)
            except OSError:
                pass

    udp_stays = False        # trip 2: only the HTTPS name moves

    def _back(self, up, who):
        while True:
            try:
                data = up.recv(65536)
            except OSError:
                continue
            if self.to == "live" or self.udp_stays:
                self.udp.sendto(data, who)


class Web:
    def __init__(self, base):
        self.base, self.token = base, None
        self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())).open

    def ask(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
        with self.open(req) as r:
            return json.load(r)

    def call(self, worker, cap, args=None):
        return self.ask("POST", "/api/call", {"worker": worker, "cap": cap, "args": args or {}, "why": "the proof"})

    def rows(self):
        return {w["name"]: w for g in self.ask("GET", "/api/workers")["groups"] for w in g["workers"]}

    def ping(self, name):
        row = self.rows().get(name)
        if not (row and row["online"]):
            return False
        try:
            return "pong" in json.dumps(self.call(row["moniker"], "worker.ping"))
        except urllib.error.HTTPError as e:
            self.said = e.read().decode()       # for a debugger
            return False


class Watch(threading.Thread):
    """Every worker process of the proof, all the time: never two of one worker."""

    def __init__(self, pids):
        super().__init__(daemon=True)
        self.pids, self.most, self.kinds = pids, {n: 0 for n in pids}, {}
        self.go = True

    def look(self):
        found = {n: [] for n in self.pids}
        for p in Path("/proc").glob("[0-9]*"):
            try:
                line = (p / "cmdline").read_bytes().split(b"\0")
                cwd = os.readlink(p / "cwd")
            except OSError:
                continue
            text = b" ".join(line)
            kind = "live" if b"rook.core2.worker" in text else "new" if b"rook_worker" in text else None
            for n in found:
                if kind and cwd.endswith(f"/{n}"):
                    found[n].append((int(p.name), kind))
        return found

    def run(self):
        while self.go:
            for n, got in self.look().items():
                self.most[n] = max(self.most[n], len(got))
            time.sleep(0.05)


def main(tree: Path, new_python: str, root: Path) -> None:
    names, band = Names(), Band(root)
    procs: list = []
    new_proc = None
    try:
        band.write()
        host, port = band.relay_addr.split(":")
        names.relay = (host, int(port))
        cfg = json.loads((band.hub_dir / "hub.yaml").read_text())
        cfg["enroll"] = {"url": names.url, "relay": names.relay_name}
        (band.hub_dir / "hub.yaml").write_text(json.dumps(cfg))
        band.start_hub()
        names.http["live"] = int(band.url.rsplit(":", 1)[1])

        workers = {}

        def spawn(n):
            keep, band.env = band.env, {**band.env}
            if INSTALLED:
                band.env["PYTHONPATH"] = band.env["PYTHONPATH"].replace(str(REPO), INSTALLED)
            try:
                return band._spawn(n, [sys.executable, "-m", "rook.core2.worker", "--config", "worker.yaml"], root / n)
            finally:
                band.env = keep

        for n in NAMES:
            d = root / n
            d.mkdir()
            (d / "worker.yaml").write_text(json.dumps({
                "data": "./data", "name": n, "plugins": [str(REPO / "rook" / "plugins" / "shell")],
                "log": {"level": "info", "format": "json"}}))
            r = band.worker_cli("enroll", band.owner.post("/enroll/code", {})["qr"], cwd=d)
            assert r.returncode == 0, r.stderr
            workers[n] = spawn(n)
        pids = {n: p.pid for n, p in workers.items()}

        def live_pings():
            return all(band.owner.call("worker.ping", worker=n).get("ok") for n in NAMES)

        until(live_pings, 60, "three 0.5 workers")
        say("three 0.5 workers linked to the 0.5 hub, pids", pids)
        if INSTALLED:
            say("their installed core is", INSTALLED, "and has no switch; update.rollout gives them this one")
            out = band.owner.call("update.rollout", {}, worker="rook")
            assert out.get("ok"), out
            done = until(lambda: (r := band.owner.call("update.status", worker="rook")["result"]["rollout"])["status"]
                         != "running" and r, 200, "the rollout")
            assert done["status"] == "done", done
            say("rolled out", done["version"])
        for n in NAMES:
            assert band.owner.call("worker.status", worker=n)["result"]["follows"] == names.url
        watch = Watch(pids)
        watch.start()

        new_data = root / "newhub"
        new_env = {**os.environ, "PYTHONPATH": f"{tree}/protocol/python:{tree}/hub"}
        free = socket.create_server(("127.0.0.1", 0))
        new_port = free.getsockname()[1]
        free.close()
        names.http["new"] = new_port

        def new_hub():
            log = open(root / "newhub.log", "a")
            p = subprocess.Popen([new_python, "-m", "rook_hub", "--data", str(new_data), "--vault-key",
                                  str(root / "vault.key"), "--port", str(new_port)], env=new_env, cwd=tree,
                                 stdout=log, stderr=log)
            procs.append(p)

            def up():
                try:
                    return urllib.request.urlopen(f"http://127.0.0.1:{new_port}/worker/version").status == 200
                except OSError:
                    return False
            until(up, 30, "the new hub")
            return p

        new_proc = new_hub()
        web = Web(f"http://127.0.0.1:{new_port}")
        web.ask("POST", "/api/setup", {"name": "Proof", "password": "a scratch password"})
        wanted = web.call("hub", "setting.set", {"section": "hub", "key": "worker", "value": "this"})
        say("new hub wants", json.dumps(wanted)[:200])
        token = web.ask("POST", "/api/tokens", {})
        token = token.get("token") or token["result"]["token"]
        sweep = subprocess.Popen([sys.executable, str(tree / "deploy/move/approve_moved.py"), web.base, "--workers",
                                  str(band.hub_dir / "data" / "workers.json"), "--watch"],
                                 env={**os.environ, "ROOK_TOKEN": token}, stdout=open(root / "sweep.log", "w"),
                                 stderr=subprocess.STDOUT)
        procs.append(sweep)
        keys = {n: (root / n / "data" / "worker.key").read_text().strip() for n in NAMES}

        def on_new(since):
            seen = {}

            def check():
                rows = web.rows()
                for n in NAMES:
                    if n in rows and n not in seen:
                        if web.ping(n):
                            seen[n] = time.monotonic() - since
                            say(n, "answers worker.ping on the new hub,", f"{seen[n]:.1f}s after the flip")
                return len(seen) == len(NAMES)
            until(check, 600, "three workers on the new hub", every=0.5)
            check_procs("new")
            for n in NAMES:
                assert (root / n / "data/versions/.state/key").read_text().strip() == keys[n], "another key"

        def on_live(since):
            seen = {}

            def check():
                for n in NAMES:
                    if n not in seen and band.owner.call("worker.ping", worker=n).get("ok"):
                        seen[n] = time.monotonic() - since
                        say(n, "answers worker.ping on the 0.5 hub,", f"{seen[n]:.1f}s after the flip back")
                return len(seen) == len(NAMES)
            until(check, 600, "three workers back on the 0.5 hub", every=0.5)
            check_procs("live")

        def check_procs(kind):
            got = watch.look()
            say("processes:", got, "most at once:", watch.most)
            assert got == {n: [(pids[n], kind)] for n in NAMES}, "not one process per worker, the same pid"
            assert set(watch.most.values()) == {1}

        say("TRIP 1: both names point at the new hub; the 0.5 hub stays up")
        t = time.monotonic()
        names.to = "new"
        on_new(t)

        say("BACK 1: both names point at the 0.5 hub")
        t = time.monotonic()
        names.to = "live"
        time.sleep(20)
        say("20s later, the new hub still up and its links open:", {n: k[0][1] for n, k in watch.look().items()})
        new_proc.terminate()
        new_proc.wait()
        say("the new hub stopped")
        on_live(t)

        say("TRIP 2: the new hub is up again, the HTTPS name points at it, the relay name stays; update.want on the 0.5 hub")
        new_proc = new_hub()
        names.udp_stays = True
        t = time.monotonic()
        names.to = "new"
        with urllib.request.urlopen(names.url + "/worker/version") as r:
            version = json.load(r)["version"]
        out = band.owner.call("update.want", {"version": version}, worker="rook")
        assert out.get("ok"), out
        on_new(t)

        say("a worker is killed and its unit starts it again: it comes back on the new version")
        n = NAMES[0]
        workers[n].kill()
        workers[n] = spawn(n)
        pids[n] = workers[n].pid
        t2 = time.monotonic()
        until(lambda: web.ping(n),
              120, "the killed worker on the new hub", every=0.5)
        say(n, f"answers on the new hub {time.monotonic() - t2:.1f}s after its restart")

        say("BACK 2: the name points at the 0.5 hub, which wants 0.5 again; the new hub, still up, wants 0.5")
        band.owner.call("update.want", {}, worker="rook")
        t = time.monotonic()
        names.to = "live"
        web.call("hub", "setting.set", {"section": "hub", "key": "worker", "value": {"version": "0.5"}})
        on_live(t)
        say("PASS. Most processes of one worker at any moment:", watch.most)
        watch.go = False
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        band.close()
        for p in procs:
            p.wait()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve())
