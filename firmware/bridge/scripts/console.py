#!/usr/bin/env python3
"""Talk to the bridge's serial console (115200) without resetting it.

    python3 scripts/console.py --port /dev/ttyACM1 status
    python3 scripts/console.py --port /dev/ttyACM1 --watch 30            just listen
    python3 scripts/console.py --port /dev/ttyACM1 --token-file FILE     a join token, never printed
    python3 scripts/console.py --port /dev/ttyACM1 --wifi NAME --wifi-password-file FILE

It sends one line (a console command, or a JSON line), prints what comes back for --watch
seconds, and stops early at --until TEXT. The log lines start with "# ", replies with "@ ".
"""
import argparse
import sys
import time

import serial


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--watch", type=float, default=4)
    ap.add_argument("--until", default="")
    ap.add_argument("--token-file")
    ap.add_argument("--wifi")
    ap.add_argument("--wifi-password-file")
    ap.add_argument("--grep", default="", help="print only lines containing this")
    ap.add_argument("line", nargs="*")
    a = ap.parse_args()
    # DTR and RTS are left as the port opens them (both up): the chip's USB port resets it when
    # one moves without the other.
    s = serial.Serial(a.port, 115200, timeout=0.2)
    line = " ".join(a.line)
    if a.token_file:
        line = "token " + open(a.token_file).read().strip()
    elif a.wifi:
        line = "wifi " + a.wifi + " " + open(a.wifi_password_file).read().strip()
    if line:
        s.write((line + "\n").encode())
    end, buf = time.time() + a.watch, b""
    while time.time() < end:
        buf += s.read(4096)
        while b"\n" in buf:
            one, buf = buf.split(b"\n", 1)
            text = one.decode(errors="replace").rstrip()
            if a.grep in text:
                print(text, flush=True)
            if a.until and a.until in text:
                return


if __name__ == "__main__":
    main()
