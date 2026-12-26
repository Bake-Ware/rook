// A CO5300 AMOLED controller on QSPI (the Waveshare 1.32"'s), write only, through ESP-IDF's SPI
// master. A command goes out on one line: opcode 0x02, the register in the middle of a 24-bit
// address, its bytes. Pixels go out on four: opcode 0x32, register 0x2C, RGB565 high byte first,
// in pieces with CS held low between them so they are one write.
//
// The window a picture goes to starts on an even column and row and is an even number of pixels
// wide and tall (the controller's rule).
#pragma once
#include <cstddef>
#include <cstdint>
#include <functional>
#include <driver/spi_master.h>

class Co5300 {
public:
    struct Pins {
        int cs, sclk, d0, d1, d2, d3, rst;
    };
    // Resets the controller and wakes it: the glass shows what its memory holds (send a whole
    // picture next). False when the SPI bus would not start.
    bool begin(const Pins& pins, int width, int height, uint32_t hz, uint8_t madctl, int x_offset, int y_offset);
    void brightness(uint8_t level);           // 0 to 255, the controller's 0x51
    // A rectangle of the glass, filled a row at a time: fill(row, out) writes w pixels of row
    // (0 is the rectangle's top), RGB565 high byte first.
    void rect(int x, int y, int w, int h, const std::function<void(int row, uint16_t* out)>& fill);

    // A whole width x height picture handed over in pieces, top to bottom: stream() starts a piece
    // on its way and comes back at once, so the piece's pixels (high byte first, in memory DMA can
    // read) must be left alone until the next call returns.
    void stream_begin(int width, int height);
    void stream(const uint16_t* px, size_t n, bool first, bool last);
    // The same, but the piece is a rectangle of its own (even x, y, w and h), wherever it goes.
    void stream_at(const uint16_t* px, int x, int y, int w, int h);
    void stream_end();

private:
    void stream_wait();
    void command(uint8_t reg, const uint8_t* data, size_t n);
    void window(int x, int y, int w, int h);

    static const int CHUNK_PX = 466 * 16;    // pixels a piece: 16 rows of the glass, 15 KB
    spi_device_handle_t dev_ = nullptr;
    uint16_t* buf_ = nullptr;                 // DMA-capable, internal RAM
    int x_off_ = 0, y_off_ = 0;
    spi_transaction_ext_t t_ = {};            // the piece on its way
    bool going_ = false;
};
