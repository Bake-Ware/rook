#!/usr/bin/env python3
"""A picture of a mote's screen, through its hub: calls the mote's screen.shot in bands and
writes a PNG.

    python mote_shot.py --mcp ~/.config/rook/mcp.json --worker merry-noble-heron --out screen.png
    python mote_shot.py --mcp FILE --worker NAME --out a.png --key next      # press a key first
    python mote_shot.py --mcp FILE --worker NAME --call screen.rookie '{"state": "talking"}'

--mcp is a Claude-style MCP config naming the hub's MCP door: {"mcpServers": {"rook": {"url":
..., "headers": {"Authorization": ...}}}}. The token is read from it and never printed. The
picture is what the mote last sent its panel, not a photograph of the glass. Python 3, no
packages.
"""
import argparse
import base64
import json
import pathlib
import struct
import sys
import urllib.request
import zlib


class Hub:
    def __init__(self, config):
        server = json.loads(pathlib.Path(config).expanduser().read_text())["mcpServers"]["rook"]
        self.url, self.headers, self.n = server["url"], dict(server.get("headers", {})), 0
        self.headers.update({"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                             "User-Agent": "mote-shot/1"})    # some front doors refuse urllib's own
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "mote_shot", "version": "1"}})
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


def shot(hub, worker, why):
    """The whole screen as RGB bytes, with its size and the frame count of each band."""
    first = hub.call(worker, "screen.shot", {"x": 0, "y": 0, "width": 1, "height": 1}, why)
    width, height = first["screen_width"], first["screen_height"]
    band, rgb, frames = 8192 // width, bytearray(), []
    for y in range(0, height, band):
        r = hub.call(worker, "screen.shot", {"x": 0, "y": y, "width": width, "height": min(band, height - y)}, why)
        frames.append(r["frames"])
        raw = base64.b64decode(r["data"])
        for i in range(0, len(raw), 2):
            v = raw[i] << 8 | raw[i + 1]
            r5, g6, b5 = v >> 11, (v >> 5) & 63, v & 31
            rgb += bytes((r5 << 3 | r5 >> 2, g6 << 2 | g6 >> 4, b5 << 3 | b5 >> 2))
    return width, height, bytes(rgb), frames


def main():
    p = argparse.ArgumentParser(description="A picture of a mote's screen, through its hub.")
    p.add_argument("--mcp", required=True, metavar="FILE", help="MCP config naming the hub's door and its token")
    p.add_argument("--worker", required=True)
    p.add_argument("--out", metavar="PNG")
    p.add_argument("--scale", type=int, default=1, help="each pixel this many times as wide and tall")
    p.add_argument("--key", action="append", default=[], help="press this key first (screen.key); may repeat")
    p.add_argument("--call", nargs=2, metavar=("CAP", "JSON"), help="call this cap first and print its reply")
    p.add_argument("--why", default="Looking at the mote's screen.")
    a = p.parse_args()
    hub = Hub(a.mcp)
    if a.call:
        print(json.dumps(hub.call(a.worker, a.call[0], json.loads(a.call[1]), a.why)))
    for k in a.key:
        print(k, "->", hub.call(a.worker, "screen.key", {"key": k}, a.why)["tab"])
    if a.out:
        width, height, rgb, frames = shot(hub, a.worker, a.why)
        if a.scale > 1:
            s, big = a.scale, bytearray()
            for y in range(height):
                row = b"".join(rgb[(y * width + x) * 3:(y * width + x) * 3 + 3] * s for x in range(width))
                big += row * s
            width, height, rgb = width * s, height * s, bytes(big)
        png(a.out, width, height, rgb)
        print(f"{a.out}: {width} x {height}; the mote's picture count across the bands: {frames[0]} to {frames[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
