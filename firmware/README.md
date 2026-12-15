# Rook Core firmware

Firmware for devices that are Rook Core workers. Today: the ESP32-S3 button remote, and the mote (a Wi-Fi board
with a screen; first board: Waveshare ESP32-S3-LCD-1.47B). How it works, the hub's firmware
feed and the move from 0.5 are in [docs/firmware.md](../docs/firmware.md).

```
rookcore/    the worker for small devices (C++17): crypto, Telesthete, HTTP/WebSocket, knock/link/heartbeat/calls/events
remoteapp/   the remote's caps, screen, buttons and update, apart from its board
remote/      the ESP32-S3 build (PlatformIO)
bridge/      the onn remote bridge: a XIAO ESP32-C3 hosting a Bluetooth TV remote, with IR and profiles (PlatformIO)
mote/        the mote: its caps, and one board profile per board in src/boards/ (PlatformIO)
host/        the same code for a PC, with a stand-in board: how it is tested (tests/test_firmware.py)
```

## Build

The remote (PlatformIO 6, which fetches the espressif32 platform and arduino-esp32 on first use):

```
cd firmware/remote
ROOK_HUB=https://hub.example.com pio run        # .pio/build/remote/firmware.bin
pio run -t upload                               # flash a device of your own, over USB
```

`ROOK_HUB` is the hub a remote knocks on when none is saved; the serial console (`hub <url>`) saves one.
`-DROOK_TRIAL_S=<seconds>` (in `PLATFORMIO_BUILD_FLAGS`) is a new build's window to reach a Rook Core hub when no hub
set one (300). `-DROOK_CA_PEM=...` makes it check the hub's TLS certificate.

The mote, for its one board so far, and its setup over USB (docs/firmware.md, "The mote"):

```
cd firmware/mote
pio run -e waveshare-s3-lcd-147b -t upload --upload-port /dev/ttyACM0
python scripts/mote_setup.py --wifi <ssid> --wifi-password-file <file> --hub https://hub.example.com
python scripts/mote_setup.py --token-file <file holding a join token> --watch 60 --until "Linked to"
```

The host build (g++ and make): `make -C firmware/host` makes `build/rook-remote-host` and `build/vectors`.

The bridge (it has no room for TLS, so its hub is given as `http://`):

```
cd firmware/bridge
ROOK_HUB=http://hub.example.com pio run       # .pio/build/bridge/firmware.bin
python3 scripts/flash_app.py --port /dev/ttyACM1 --mac AA:BB:CC:DD:EE:FF    # the spare slot, on trial; NVS untouched
```

## A build says what it is

Each build carries `rook-firmware-kind:<kind>` and `rook-firmware-version:<version>`, each ended by a zero byte
(`RC_FIRMWARE_MARK` in `rookcore/src/rc_mark.h`, from the build's `ROOK_KIND` and `ROOK_FW_VERSION`). The hub's
`firmware.add` files a build by them. Raise `ROOK_FW_VERSION` in `remote/platformio.ini` for every build you give the
hub.

## Third-party code

- Monocypher 4.0.2 (`rookcore/third_party/monocypher`), BSD-2-Clause or CC0: from the 4.0.2 release.
- ArduinoJson 7.4.2 (`rookcore/third_party/arduinojson`), MIT: the single-header release.
- Adafruit SSD1306 and GFX, fetched by PlatformIO for the remote and bridge builds; NimBLE-Arduino 1.4 for the bridge; Adafruit ST7735 and ST7789 and GFX for the mote.
