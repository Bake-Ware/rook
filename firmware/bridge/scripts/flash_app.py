#!/usr/bin/env python3
"""Put a build of the bridge on a XIAO ESP32-C3 over USB, touching nothing but an app slot.

    python3 scripts/flash_app.py --port /dev/ttyACM1 --mac AA:BB:CC:DD:EE:FF
    python3 scripts/flash_app.py --port /dev/ttyACM1 --mac ... --slot same
    python3 scripts/flash_app.py --port /dev/ttyACM1 --mac ... --restore backup.bin

The bridge keeps its key, Wi-Fi, profiles and Bluetooth bond in NVS, so this never erases the
flash and never writes the bootloader, the partition table or NVS. It checks the chip's MAC
(--mac, so the wrong board is never written) and that the partition table on the chip is the
layout this build is for (min_spiffs.csv: NVS at 0x9000, two 1.9 MB app slots), then:

  --slot spare (default)  writes the build into the slot that is NOT running and tells the
                          bootloader to boot it next, on trial: if the build does not reach a
                          Rook Core hub (it then marks itself kept), the next restart is back
                          in the build that ran before. The old build is not overwritten.
  --slot same             writes the build over the running slot. No trial, no way back but
                          another flash; the other slot is left as it is.
  --restore FILE          writes a whole 4 MB image read earlier with esptool read_flash
                          (everything: NVS too), leaving the board as it was then.

It runs PlatformIO's esptool (~/.platformio/packages/tool-esptoolpy) with this interpreter.
"""
import argparse
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ESPTOOL = os.path.expanduser("~/.platformio/packages/tool-esptoolpy/esptool.py")
SLOTS = {0: 0x10000, 1: 0x1F0000}
SLOT_SIZE = 0x1E0000
OTADATA = 0xE000
# The partition table's entries (type, subtype, offset, size, label) this build is for.
LAYOUT = [(1, 0x02, 0x9000, 0x5000, "nvs"), (1, 0x00, 0xE000, 0x2000, "otadata"),
          (0, 0x10, 0x10000, 0x1E0000, "app0"), (0, 0x11, 0x1F0000, 0x1E0000, "app1")]


def esptool(port, *args, quiet=True):
    cmd = [sys.executable, ESPTOOL, "--chip", "esp32c3", "-p", port, "-b", "921600", *args]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("esptool failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])
    return r.stdout


def read(port, offset, size):
    with tempfile.NamedTemporaryFile(delete=False) as f:
        path = f.name
    try:
        esptool(port, "--after", "no_reset", "read_flash", hex(offset), hex(size), path)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def crc(seq):
    return zlib.crc32(struct.pack("<I", seq), 0xFFFFFFFF)


def entries(otadata):
    """The two otadata records: (seq, state) or None when blank or broken."""
    out = []
    for i in (0, 1):
        seq, _, state, c = struct.unpack("<I20sII", otadata[i * 0x1000:i * 0x1000 + 32])
        out.append((seq, state) if seq != 0xFFFFFFFF and c == crc(seq) else None)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True)
    ap.add_argument("--mac", required=True, help="the board's MAC, as esptool prints it; anything else is refused")
    ap.add_argument("--image", default=os.path.join(HERE, ".pio", "build", "bridge", "firmware.bin"))
    ap.add_argument("--slot", choices=["spare", "same"], default="spare")
    ap.add_argument("--restore", metavar="FILE", help="write a whole 4 MB image back instead")
    a = ap.parse_args()

    out = esptool(a.port, "--after", "no_reset", "read_mac")
    mac = next((line.split("MAC:")[1].strip() for line in out.splitlines() if line.startswith("MAC:")), "")
    if mac.lower() != a.mac.lower():
        sys.exit(f"this board's MAC is {mac}, not {a.mac}: nothing written")

    if a.restore:
        if os.path.getsize(a.restore) != 0x400000:
            sys.exit(f"{a.restore} is not a 4 MB image: nothing written")
        esptool(a.port, "write_flash", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                "0x0", a.restore)
        print(f"restored {a.restore}: the board is as it was when that image was read")
        return

    table = read(a.port, 0x8000, 0xC00)
    have = []
    for i in range(0, len(table), 32):
        magic, typ, sub, off, size, label = struct.unpack("<HBBII16s", table[i:i + 28])
        if magic != 0x50AA:
            break
        have.append((typ, sub, off, size, label.rstrip(b"\0").decode()))
    if have[:4] != LAYOUT:
        sys.exit("the partition table on this board is not the bridge's (min_spiffs.csv): nothing written.\n"
                 f"found: {have}")

    size = os.path.getsize(a.image)
    if size > SLOT_SIZE:
        sys.exit(f"the build ({size} bytes) is bigger than a slot ({SLOT_SIZE})")
    ota = entries(read(a.port, OTADATA, 0x2000))
    valid = [(e[0], i) for i, e in enumerate(ota) if e]
    if valid:
        seq, sector = max(valid)
        running = (seq - 1) % 2
    else:
        seq, sector, running = 0, 1, 0                # blank otadata: the bootloader boots app0
    if a.slot == "same":
        esptool(a.port, "write_flash", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                hex(SLOTS[running]), a.image)
        print(f"wrote {size} bytes over the running slot app{running}; restarted")
        return
    spare = 1 - running
    record = struct.pack("<I20sII", seq + 1, b"\xff" * 20, 0, crc(seq + 1))      # state 0: new, so on trial
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(record + b"\xff" * (0x1000 - len(record)))
        rec_path = f.name
    try:
        esptool(a.port, "write_flash", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep",
                hex(SLOTS[spare]), a.image, hex(OTADATA + (1 - sector) * 0x1000), rec_path)
    finally:
        os.unlink(rec_path)
    print(f"wrote {size} bytes into the spare slot app{spare} and booted it on trial; app{running} is untouched "
          "and boots again if this build does not reach its hub")


if __name__ == "__main__":
    main()
