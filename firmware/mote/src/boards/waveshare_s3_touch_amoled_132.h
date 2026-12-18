// Waveshare ESP32-S3-Touch-AMOLED-1.32: ESP32-S3-PICO-1-N8R8 (8 MB flash and 8 MB octal PSRAM
// in the package: GPIO 33-37 are its), native USB (USB-Serial/JTAG), a round 1.32" 466x466
// AMOLED (CO5300 on QSPI), a CST820 touch panel, an ES8311 codec with a microphone and a speaker
// amplifier (NS4150B, its plug J6), a LiPo plug with a charger (ETA6098) and a sense divider, the
// BOOT and PWR keys, and one 12-pin plug (J1). No IMU, no SD slot.
//
// Pins from Waveshare's own demo (github.com/waveshareteam/ESP32-S3-Touch-AMOLED-1.32,
// Example/Arduino: 06_LVGL_V8_Test user_config.h and lvgl_port.cpp, lcd_touch.cpp;
// 04_BATT_PWR_Test vbat_bsp.cpp and button_bsp.c; 05_Audio_Test codec_board/board_cfg.h), its
// schematic (ESP32-S3-Touch-AMOLED-1.32-Schematic.pdf) and docs.waveshare.com/ESP32-S3-Touch-AMOLED-1.32.
#pragma once
#include <Arduino.h>

#define ROOK_KIND "mote-waveshare-s3-amoled-132"
#define ROOK_BOARD_CO5300 1                   // the screen's driver (main.cpp)
#define ROOK_BOARD_ROUND 1                    // the interface keeps inside the circle (ui.cpp)
#define ROOK_BOARD_TOUCH 1                    // CST820: taps and swipes are the interface's keys
#define ROOK_BOARD_BATTERY 1
#define ROOK_BOARD_BUTTON 1
#define ROOK_BOARD_PWR_KEY 1                  // the PWR key, and the latch that keeps the board on
#define ROOK_BOARD_AUDIO "ES8311"             // fitted; named in device.info, not driven yet

namespace board {

constexpr char NAME[] = "waveshare-esp32-s3-touch-amoled-1.32";
constexpr char ARCH[] = "xtensa-esp32s3";

// The screen: a CO5300 on QSPI (one line for commands, four for pixels), write only. The glass
// is 466 round, 6 columns in from the controller's left edge; a window starts on an even pixel
// and is an even number wide and tall. No backlight: brightness is the controller's 0x51.
// The interface is drawn at half size, 233x233, each of its pixels a 2x2 block on the glass, so
// its text and pictures are as large as the 1.47B's (this glass has 1.4 times its pixels a mm).
constexpr int LCD_W = 466, LCD_H = 466;
constexpr int LCD_SCALE = 2;
constexpr int LCD_X_OFFSET = 6, LCD_Y_OFFSET = 0;
constexpr int LCD_CS = 10, LCD_SCLK = 11, LCD_D0 = 12, LCD_D1 = 13, LCD_D2 = 14, LCD_D3 = 15;
constexpr int LCD_RST = 8, LCD_TE = 9;        // TE is not used
constexpr uint8_t LCD_MADCTL = 0xC0;          // as the demo: upright with the USB plug at the bottom
constexpr uint8_t LCD_BRIGHT = 200;           // of 255
constexpr uint32_t LCD_HZ = 40000000;
constexpr int LCD_ROTATION = 0;               // "rot <0-3>" saves another

// I2C: the touch panel and the codec on the board; J1 brings the same two pins out.
constexpr int I2C_SDA = 47, I2C_SCL = 48;
constexpr Part PARTS[] = {
    {"touch", "CST820 touch panel (on the board)", 0x15, true},
    {"audio", "ES8311 codec, microphone and speaker plug (on the board)", 0x18, false},
};

// Touch: CST820 at 0x15. Its coordinates are mirrored from the glass's in both axes (the demo's
// 466 - x, 466 - y, which goes with LCD_MADCTL 0xC0).
constexpr uint8_t TOUCH_ADDR = 0x15;
constexpr int TOUCH_INT = 6, TOUCH_RST = 7;
constexpr bool TOUCH_MIRROR = true;

// Audio, not driven by this firmware yet: ES8311 on I2S, the speaker amplifier's enable.
constexpr int I2S_MCLK = 38, I2S_BCLK = 39, I2S_WS = 41, I2S_DIN = 40, I2S_DOUT = 42;
constexpr int PA_EN = 46;                     // high: the speaker amplifier on
constexpr int CODEC_EN = 16;                  // the codec's 3.3 V regulator; pulled up on the board

// The battery: the cell through a divide-by-two (200k/200k) into ADC1 (GPIO4). The charger's
// STAT drives only its LED: no charger signal reaches a pin.
constexpr int BAT_ADC = 4;
constexpr float BAT_DIVIDER = 2.0f;

// BOOT (GPIO0, low when pressed): the interface's key, as on the 1.47B.
constexpr int BUTTON_BOOT = 0;
// PWR (GPIO17, low when pressed). On battery, PWR switches the board on and BAT_EN high keeps it
// on once PWR is let go; BAT_EN low switches it off. On USB the board stays on regardless.
constexpr int BUTTON_PWR = 17;
constexpr int BAT_EN = 18;

// J1, the 12-pin plug: GND, VSYS, 3V3, GPIO0, GPIO1, GPIO2, SCL (48), SDA (47), USB D-, USB D+,
// U0TXD (43), U0RXD (44). GPIO1 and GPIO2 are free for a part of one's own.

inline void begin() {
    pinMode(BAT_EN, OUTPUT);                  // first: on battery the board is on only while it is high
    digitalWrite(BAT_EN, HIGH);
    pinMode(PA_EN, OUTPUT);                   // the speaker amplifier off: nothing plays yet
    digitalWrite(PA_EN, LOW);
}

}  // namespace board
