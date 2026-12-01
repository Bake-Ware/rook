# The voice mote (M5Stack ATOM Echo)

`src/atom/`, `pio run -e atom`. ESP32-PICO-D4, 4 MB: two 1.9 MB app slots
(over-the-air updates) and a coredump partition (`min_spiffs.csv`).

## Flash (a new board: this blanks its settings)

    esptool.py --chip esp32 --port /dev/ttyUSB0 --baud 115200 write_flash \
        --flash_mode dio --flash_freq 40m --flash_size 4MB 0x0 rook-atom-factory.bin

Keeping its settings (NVS is 0x9000-0xdfff):

    ... write_flash 0x1000 bootloader.bin 0x8000 partitions.bin 0xe000 boot_app0.bin 0x10000 firmware.bin

All of them are in `.pio/build/atom/`. None holds a credential.

## Provision (over the same port; needs pyserial)

    python3 remote-enroll.py --hub https://HUB --port /dev/ttyUSB0 --name atom \
        --ssid SSID --password - --tts-url https://VOICE-SERVER:8900

It asks for the Wi-Fi password, sends it and the speech server, then waits:
let `atom` in on the hub's Workers page. The hub's bundle (the band key) goes
down the cable into the mote's NVS; the script's own copy (0600, under
~/.cache) is removed once the mote has it. `--settings-only` changes just the
Wi-Fi or the speech server (`--tts-voice`, a key from ROOK_TTS_KEY).

NVS is not encrypted: whoever holds the board can read the band key and the
Wi-Fi password out of its flash.

## Use

Hold the button and talk, let go to send; or press, talk, press. A press
while it speaks stops it and listens. Light: purple blink not set up, blue
joining Wi-Fi, cyan finding the hub, dim green ready, red listening, amber
sending or thinking (faster: getting the speech), green speaking, white
updating, three red blinks: it did not work.

What is said goes as the other remotes send it (remote.voice, remote-voice on
the hub). The hub answers in text (remote.chat); the mote has the voice
server speak it (`POST /api/voice`, WAV) and plays that. The server's
certificate is its own and not checked.

Over serial at 115200, a line each: `status`, `tone`, `say`, `talk` (the
button), `{"cmd":"set","volume":60,"gain":4}`, `{"cmd":"led","r":0,"g":0,"b":80}`,
`reboot`, `unenroll`, `factory`.

## A noise from the speaker when it should be silent

At idle nothing uses I2S and the amplifier's three lines (BCLK 19, LRCK 33,
data 22) are driven low. `{"cmd":"probe"}` over serial answers mic_opens,
spk_opens (neither moves while it is idle), uptime_s and reset (a short
uptime: it is restarting, and each restart pops). To find what a noise
follows: `{"cmd":"probe","radio":false}` turns the radio off,
`{"cmd":"probe","light":false}` the light, until a restart.
