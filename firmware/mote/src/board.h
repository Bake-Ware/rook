// The board this build is for: its pins, its parts and what the firmware feed calls it. One
// profile per board, in boards/, picked by the env's -DROOK_BOARD_... (platformio.ini).
//
// A profile gives, in namespace board: NAME, ARCH and the macro ROOK_KIND; the screen's pins and
// size (LCD_*); the I2C bus (I2C_SDA, I2C_SCL); PARTS, the parts known on that bus, each with
// its address and whether this firmware serves it yet (device.info says which answer); begin(),
// for pins of parts this firmware leaves alone; with ROOK_BOARD_BATTERY, the battery sense
// (BAT_ADC, BAT_DIVIDER); and, with ROOK_BOARD_BUTTON, a button for the interface (BUTTON_BOOT).
//
// The screen is an ST7789 on SPI unless the profile says ROOK_BOARD_CO5300 (an AMOLED on QSPI,
// drawn at 1/LCD_SCALE and sent enlarged). ROOK_BOARD_ROUND: the glass is a circle, and the
// interface keeps inside it. ROOK_BOARD_TOUCH: a touch panel (TOUCH_*) whose taps and swipes
// are the interface's keys. ROOK_BOARD_PWR_KEY: a second key (BUTTON_PWR) and the latch that
// keeps the board on on battery (BAT_EN).
#pragma once
#include <cstdint>

namespace board {
struct Part {
    const char* name;     // what a cap would call it: "imu", "ir-camera"
    const char* what;     // the chip
    uint8_t address;      // on the I2C bus
    bool served;          // this firmware has caps for it
};
}  // namespace board

#if defined(ROOK_BOARD_WAVESHARE_S3_LCD_147B)
#include "boards/waveshare_s3_lcd_147b.h"
#elif defined(ROOK_BOARD_WAVESHARE_S3_TOUCH_AMOLED_132)
#include "boards/waveshare_s3_touch_amoled_132.h"
#else
#error "No board profile: build an env of platformio.ini, which sets -DROOK_BOARD_..."
#endif
