#!/usr/bin/env python3
"""Set up a Rook mote over USB: its Wi-Fi, hub, name and join token, through its serial console.

Secrets come from files, never from the command line, and are never printed:

    python mote_setup.py --port /dev/ttyACM0 --wifi MyNetwork --wifi-password-file ~/wifi.password
    python mote_setup.py --port /dev/ttyACM0 --hub https://hub.example.com --name wiimote
    python mote_setup.py --port /dev/ttyACM0 --token-file ~/join.token --watch 60
    python mote_setup.py --port /dev/ttyACM0 --status

A join token (hub cap worker.join-token) works once and for ten minutes: mint it when the mote
is on Wi-Fi and knows its hub, and send it last. Without one the mote knocks and waits for
someone to approve it. Needs pyserial (PlatformIO's Python has it).
"""
import argparse
import pathlib
import sys
import time

import serial


class Console:
    def __init__(self, port):
        self.port, self.ser = port, None
        self.open()

    def open(self):
        deadline = time.time() + 20
        while True:
            try:
                self.ser = serial.Serial(self.port, 115200, timeout=0.2)
                return
            except (OSError, serial.SerialException):
                if time.time() > deadline:
                    raise
                time.sleep(0.3)

    def lines(self, seconds):
        """The mote's lines for `seconds`, the port opened again if a restart dropped it."""
        end, buf = time.time() + seconds, b""
        while time.time() < end:
            try:
                data = self.ser.read(4096)
            except (OSError, serial.SerialException):
                try:
                    self.ser.close()
                except Exception:
                    pass
                time.sleep(0.5)
                self.open()
                continue
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                yield line.decode("utf-8", "replace").rstrip()

    def send(self, words, until, seconds=20, shown=None):
        """One command, its words parted by tabs; then the mote's lines until one holds `until`."""
        print(">", shown or " ".join(words))
        data = ("\t".join(words) + "\n").encode()
        for i in range(0, len(data), 48):            # in pieces: the mote reads its console as it goes
            self.ser.write(data[i:i + 48])
            self.ser.flush()
            time.sleep(0.03)
        for line in self.lines(seconds):
            print(" ", line)
            if until in line:
                return True
        print(f"  (no '{until}' within {seconds} s)")
        return False


def secret(path):
    return pathlib.Path(path).expanduser().read_text().strip("\r\n")


def main():
    p = argparse.ArgumentParser(description="Set up a Rook mote over USB.")
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--wifi", metavar="SSID")
    p.add_argument("--wifi-password-file", metavar="FILE", help="a file holding the Wi-Fi password and nothing else")
    p.add_argument("--hub", metavar="URL")
    p.add_argument("--name")
    p.add_argument("--token-file", metavar="FILE", help="a file holding a join token and nothing else")
    p.add_argument("--rot", type=int, choices=[0, 1, 2, 3], help="quarter turns of the screen")
    p.add_argument("--theme", help="Rookie's theme: stone, rook, gameboy, amber, cga, ghost, rose, matrix")
    p.add_argument("--tz", help="time zone of the bar's clock, as a POSIX TZ: CST6CDT,M3.2.0,M11.1.0")
    p.add_argument("--forget", action="store_true", help="forget the hub's approval: the mote knocks again")
    p.add_argument("--status", action="store_true")
    p.add_argument("--watch", type=float, default=0, metavar="SECONDS", help="then show the mote's lines this long")
    p.add_argument("--until", default="", help="with --watch: stop at a line holding this")
    a = p.parse_args()

    c = Console(a.port)
    ok = True
    if a.wifi:
        password = secret(a.wifi_password_file) if a.wifi_password_file else ""
        ok &= c.send(["wifi", a.wifi, password], "saved Wi-Fi", shown=f"wifi {a.wifi} ********")
    if a.theme:
        ok &= c.send(["theme", a.theme], "theme saved", seconds=5)
    if a.tz:
        ok &= c.send(["tz", a.tz], "time zone saved", seconds=5)
    # Each of these restarts the mote; its first line after that names the build.
    if a.name:
        ok &= c.send(["name", a.name], "Rook mote ")
    if a.rot is not None:
        ok &= c.send(["rot", str(a.rot)], "Rook mote ")
    if a.hub:
        ok &= c.send(["hub", a.hub], "Rook mote ")
    if a.forget:
        ok &= c.send(["forget"], "Rook mote ")
    if a.token_file:
        ok &= c.send(["token", secret(a.token_file)], "Rook mote ", shown="token ********")
    if a.status:
        ok &= c.send(["status"], "Rook mote ", seconds=5)
    if a.watch:
        for line in c.lines(a.watch):
            print(" ", line)
            if a.until and a.until in line:
                break
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
