"""What the camera tests share: a hub with one worker, a model at home and other small doors, and made-up clips."""

import asyncio
import base64
import contextlib
import http.server
import json
import subprocess
import threading

from helpers import eventually
from memory_link import connector
from rook_hub import Hub
from rook_worker import Worker

WHY = "a test of the cameras"


class Rig:
    """A hub that listens, a worker `box` with the default plugins, and Alice."""

    @classmethod
    @contextlib.asynccontextmanager
    async def up(cls, tmp_path):
        self = cls()
        self.hub = Hub(tmp_path / "hub", vault_key=bytes(32))
        host, port = await self.hub.serve("127.0.0.1", 0)
        self.url = f"http://{host}:{port}"
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        box = Worker(tmp_path / "box", self.url, connector(self.hub), name="box", macs=[], knock_every=0.02)
        running = asyncio.create_task(box.run())
        try:
            await eventually(lambda: any(k["key"] == box.key for k in self.hub.list_pending()))
            self.hub.approve(box.key, user=self.alice)
            await eventually(lambda: box.identity and self.hub.get_worker(box.identity["guid"])["online"])
            self.box = box.identity["moniker"]
            await self.serves("net.http", "shell.exec")
            yield self
        finally:
            box.stop()
            await running
            await self.hub.stop_serving()

    async def serves(self, *caps):
        await eventually(lambda: set(caps) <= {c["name"] for c in self.hub.get_worker(self.box)["caps"]})

    async def call(self, target, cap, **args):
        reply = await self.hub.call(target, cap, args, WHY, user=self.alice)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def refused(self, target, cap, code, **args):
        reply = await self.hub.call(target, cap, args, WHY, user=self.alice)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply["message"]

    async def install(self, path):
        return (await self.call("hub", "plugin.install", path=str(path)))["installed"]

    async def plugin(self, folder, name, code):
        """A small plugin made here, installed."""
        folder.mkdir()
        (folder / "plugin.json").write_text(json.dumps({"name": name, "version": "1", "hub": {"module": "hub.py"}}))
        (folder / "hub.py").write_text(code)
        return await self.install(folder)

    def kept(self, tmp_path):
        """Everything the hub has on disk."""
        self.hub._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return b"".join(f.read_bytes() for f in (tmp_path / "hub").rglob("*") if f.is_file())


def serve(answer):
    """An HTTP server on 127.0.0.1: answer(method, path, headers, body) -> (status, content type, bytes). Its port."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def handle_any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, kind, data = answer(self.command, self.path, self.headers, body)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = handle_any

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class Model:
    """A model at home that answers what it is told to, and keeps what it was asked."""

    def __init__(self):
        self.asked, self.says = [], {"answer": "A person set down a box.", "rests_on": [2, 1, 99], "not_seen": "Who it was."}
        self.url = f"http://127.0.0.1:{serve(self._answer)}/v1"

    def _answer(self, method, path, headers, body):
        self.asked.append((path, asked := json.loads(body)))
        if callable(self.says):
            return 200, "application/json", json.dumps({"choices": [{"message": {"content": json.dumps(self.says(asked))}}]}).encode()
        content = self.says if isinstance(self.says, str) else json.dumps(self.says)
        return 200, "application/json", json.dumps({"choices": [{"message": {"content": content}}]}).encode()


class Rooms:
    """What a Model says to camera.find: how many people are in which picture. `people`: JPEG bytes -> how many."""

    def __init__(self, folder, *names):
        self.people, self.pictures = {}, {}
        for n, name in enumerate(names):                # a picture of its own for each room
            path = folder / f"{name}.jpg"
            ffmpeg("-f", "lavfi", "-i", f"color=0x{(n + 1) * 40:02x}6040:s=320x180", "-frames:v", "1", path)
            self.pictures[name] = path.read_bytes()

    def put(self, **people):
        self.people = {self.pictures[name]: count for name, count in people.items()}

    def __call__(self, asked):
        content = asked["messages"][1]["content"]
        picture = next(base64.b64decode(p["image_url"]["url"].split(",")[1]) for p in content if p["type"] == "image_url")
        count = self.people.get(picture, 0)
        return {"people": count, "doing": "Somebody sits there." if count else "", "sure": True}


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True, stdin=subprocess.DEVNULL)


def doorstep(path, sign=None):
    """A made-up clip of 14 seconds with sound: somebody in blue walks up with a brown box, sets it down at the door
    and goes. `sign`: a text file, held up on a white board the whole time."""
    walk = "if(lt(t,6),{0}+t*80,if(lt(t,7),{1},{1}-(t-7)*120))"
    scene = ("[0]drawbox=y=300:w=640:h=60:color=0x6f7a6a:t=fill,drawbox=x=420:y=90:w=110:h=210:color=0x6b3f22:t=fill[wall];"
             f"[wall][3]overlay=x='if(lt(t,6),-140+t*80,340)':y='if(lt(t,6),215,252)'[box];"
             f"[box][1]overlay=x='{walk.format(-200, 280)}':y=180:enable='lt(t,12)'[body];"
             f"[body][2]overlay=x='{walk.format(-188, 292)}':y=140:enable='lt(t,12)'")
    if sign:
        scene += (",drawbox=x=20:y=15:w=600:h=110:color=white:t=fill,"
                  f"drawtext=textfile={sign}:x=35:y=30:fontsize=26:fontcolor=black:line_spacing=8")
    ffmpeg("-f", "lavfi", "-i", "color=0x9aa5ad:s=640x360:r=15:d=14", "-f", "lavfi", "-i", "color=0x2b4f9e:s=60x120:r=15:d=14",
           "-f", "lavfi", "-i", "color=0xe0b090:s=36x40:r=15:d=14", "-f", "lavfi", "-i", "color=0xa8713a:s=70x50:r=15:d=14",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=14", "-filter_complex", scene + "[v]", "-map", "[v]", "-map", "4:a",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-bf", "0", "-c:a", "aac", "-shortest", path)
