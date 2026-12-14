// The board this build is for: its pins, its parts and what the firmware feed calls it. One
// profile per board, in boards/, picked by the env's -DROOK_BOARD_... (platformio.ini).
//
// A profile gives, in namespace board: NAME, ARCH and the macro ROOK_KIND; the screen's pins and
// size (LCD_*); the I2C bus (I2C_SDA, I2C_SCL); PARTS, the parts known on that bus, each with
// its address and whether this firmware serves it yet (device.info says which answer); begin(),
// for pins of parts this firmware leaves alone; with ROOK_BOARD_BATTERY, the battery sense
// (BAT_ADC, BAT_DIVIDER); and, with ROOK_BOARD_BUTTON, a button for the interface (BUTTON_BOOT).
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
#else
#error "No board profile: build an env of platformio.ini, which sets -DROOK_BOARD_..."
#endif
