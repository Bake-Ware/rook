// Waveshare ESP32-S3-LCD-1.47B: ESP32-S3R8 (8 MB octal PSRAM: GPIO 35-37 are its), 16 MB flash,
// native USB (USB-Serial/JTAG), a 1.47" ST7789 172x320, a QMI8658 IMU, a microSD slot, a
// battery header with a sense divider and one addressable LED.
//
// Pins from Waveshare's own demo (github.com/waveshareteam/ESP32-S3-LCD-1.47B,
// examples/arduino/examples/LVGL_Arduino: Display_ST7789.h, I2C_Driver.h, Gyro_QMI8658.h,
// SD_Card.h, BAT_Driver.h, RGB_lamp.h) and docs.waveshare.com/ESP32-S3-LCD-1.47B. It differs
// from the 1.47 without the B in its backlight, GPIO46: there GPIO48, which is this board's SDA.
//
// This mote is to live in a Wiimote's shell. The parts that come with that are listed in PARTS
// with served false until the firmware has caps for them; nothing drives them yet.
#pragma once

#define ROOK_KIND "mote-waveshare-s3-lcd-147b"
#define ROOK_BOARD_BATTERY 1
#define ROOK_BOARD_BUTTON 1

namespace board {

constexpr char NAME[] = "waveshare-esp32-s3-lcd-1.47b";
constexpr char ARCH[] = "xtensa-esp32s3";

// The screen: ST7789 on its own SPI pins, write only. The panel is 172 wide in a 240-wide
// controller (34 columns in from each side), which the driver knows for 172x320.
constexpr int LCD_W = 172, LCD_H = 320;
constexpr int LCD_MOSI = 45, LCD_SCLK = 40, LCD_CS = 42, LCD_DC = 41, LCD_RST = 39;
constexpr int LCD_BL = 46;                    // PWM, brighter the higher
constexpr bool LCD_BL_ON = true;
constexpr uint8_t LCD_BRIGHT = 160;           // of 255
constexpr uint32_t LCD_HZ = 40000000;
// Turn 2: upright with the USB plug at the top, the way this board sits (Bake, 18 Dec 2026: "rotate
// the screen 180"). The canvas is drawn in the turned frame, so the layout, the keys and screen.shot
// follow it. A mote whose NVS holds "rot" keeps that instead: the console's "rot <0-3>" saves one.
constexpr int LCD_ROTATION = 2;

// I2C: the IMU on the board, and whatever is wired to the same two pins.
constexpr int I2C_SDA = 48, I2C_SCL = 47;
constexpr Part PARTS[] = {
    {"imu", "QMI8658 accelerometer and gyroscope (on the board)", 0x6B, false},
    {"buttons", "I2C expander for the Wiimote's buttons", 0x20, false},
    {"ir-camera", "PixArt IR camera (the Wiimote's)", 0x58, false},
    {"nunchuk", "Nunchuk or another Wiimote extension", 0x52, false},
};

// The battery: the cell through a divide-by-three into ADC1 (GPIO1). No charger signal reaches a pin.
constexpr int BAT_ADC = 1;
constexpr float BAT_DIVIDER = 3.0f / 0.992857f;   // Waveshare's measured correction

// The BOOT button (low when pressed): the interface's one key until the Wiimote's are wired.
constexpr int BUTTON_BOOT = 0;

// Fitted, and not driven by this firmware yet.
constexpr int LED_RGB = 38;                   // one WS2812-style LED
constexpr int SD_CLK = 14, SD_CMD = 15, SD_D0 = 16, SD_D1 = 18, SD_D2 = 17, SD_D3 = 21;   // SDMMC
// Still to be given pins, for the Wiimote: an I2S microphone and amplifier, an IR LED.

// The microSD slot is never opened: a card in it is left exactly as it is.
inline void begin() {}

}  // namespace board
