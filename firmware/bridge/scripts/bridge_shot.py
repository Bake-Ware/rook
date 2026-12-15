#!/usr/bin/env python3
"""The bridge's screen and keys, through its hub: presses keys as if on the paired remote
(remote.press), calls a cap, and writes the OLED's picture (remote.screen) as a PNG.

    python bridge_shot.py --mcp ~/.config/rook/mcp.json --worker NAME --out screen.png
    python bridge_shot.py --mcp FILE --worker NAME --press guide --press right --out menu.png
    python bridge_shot.py --mcp FILE --worker NAME --call remote.ir '{"action": "profiles"}'

--mcp is a Claude-style MCP config naming the hub's MCP door: {"mcpServers": {"rook": {"url":
..., "headers": {"Authorization": ...}}}}. The token is read from it and never printed. The
picture is what the firmware drew for the panel, not a photograph of the glass. Python 3, no
packages.
"""
import argparse
import base64
import json
import pathlib
import struct
import sys
import time
import urllib.request
import zlib


class Hub:
    def __init__(self, config):
        server = json.loads(pathlib.Path(config).expanduser().read_text())["mcpServers"]["rook"]
        self.url, self.headers, self.n = server["url"], dict(server.get("headers", {})), 0
        self.headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                             "User-Agent": "bridge-shot/1"})    # some front doors refuse urllib's own
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "bridge_shot", "version": "1"}})
        self.rpc("notifications/initialized", None, notify=True)

    def rpc(self, method, params, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self.n += 1
            body["id"] = self.n
        req = urllib.request.Request(self.url, json.dumps(body).encode(), self.headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            session = r.headers.get("Mcp-Session-Id")
            if session:
                self.headers["Mcp-Session-Id"] = session
            text = r.read().decode()
        if notify or not text.strip():
            return None
        if text.lstrip().startswith("{"):
            reply = json.loads(text)
        else:                                    # server-sent events: the last data line is the reply
            reply = json.loads([l[5:] for l in text.splitlines() if l.startswith("data:")][-1])
        if "error" in reply:
            raise SystemExit(f"{method}: {reply['error']}")
        return reply["result"]

    def call(self, worker, cap, args, why):
        r = self.rpc("tools/call", {"name": "call", "arguments": {"worker": worker, "cap": cap, "args": args, "why": why}})
        text = "".join(c.get("text", "") for c in r.get("content", []))
        if r.get("isError"):
            raise SystemExit(f"{cap}: {text}")
        return json.loads(text)


def png(path, width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))
    pathlib.Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
                                   chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def picture(reply):
    """remote.screen's reply as (width, height, RGB bytes), turned the way the screen is held."""
    w, h, raw = reply["width"], reply["height"], base64.b64decode(reply["data"])
    on = [[bool(raw[x + (y // 8) * w] >> (y & 7) & 1) for x in range(w)] for y in range(h)]
    for _ in range(reply.get("rotation", 0) % 4):             # quarter turns clockwise
        on = [[on[len(on) - 1 - y][x] for y in range(len(on))] for x in range(len(on[0]))]
    h, w = len(on), len(on[0])
    lit = (0, 0, 0) if reply.get("dark") else (255, 255, 255)
    return w, h, b"".join(bytes(lit if on[y][x] else (0, 0, 0)) for y in range(h) for x in range(w))


def main():
    p = argparse.ArgumentParser(description="The bridge's screen and keys, through its hub.")
    p.add_argument("--mcp", required=True, metavar="FILE", help="MCP config naming the hub's door and its token")
    p.add_argument("--worker", required=True)
    p.add_argument("--out", metavar="PNG")
    p.add_argument("--scale", type=int, default=4, help="each pixel this many times as wide and tall")
    p.add_argument("--press", action="append", default=[], help="press this key first (remote.press); may repeat")
    p.add_argument("--pause", type=float, default=0.5, help="seconds after each key")
    p.add_argument("--call", nargs=2, metavar=("CAP", "JSON"), help="call this cap first and print its reply")
    p.add_argument("--why", default="Looking at the bridge's screen.")
    a = p.parse_args()
    hub = Hub(a.mcp)
    if a.call:
        print(json.dumps(hub.call(a.worker, a.call[0], json.loads(a.call[1]), a.why)))
    for k in a.press:
        hub.call(a.worker, "remote.press", {"button": k}, a.why)
        time.sleep(a.pause)
    if a.out or a.press:
        r = hub.call(a.worker, "remote.screen", {}, a.why)
        print("says:", json.dumps(r["says"]), "(dark)" if r.get("dark") else "")
        if a.out:
            w, h, rgb = picture(r)
            s = max(1, a.scale)
            big = b"".join(b"".join(rgb[(y * w + x) * 3:(y * w + x) * 3 + 3] * s for x in range(w)) * s for y in range(h))
            png(a.out, w * s, h * s, big)
            print(f"{a.out}: {w} x {h}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
