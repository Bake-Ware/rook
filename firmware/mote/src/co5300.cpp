#include "board.h"
#ifdef ROOK_BOARD_CO5300
#include "co5300.h"
#include <Arduino.h>
#include <algorithm>
#include <esp_heap_caps.h>

namespace {
constexpr uint8_t OP_CMD = 0x02, OP_PIXELS = 0x32;
constexpr uint8_t CASET = 0x2A, RASET = 0x2B, RAMWR = 0x2C, MADCTL = 0x36, COLMOD = 0x3A, SLPOUT = 0x11,
                  DISPON = 0x29, WRDISBV = 0x51;
}  // namespace

void Co5300::command(uint8_t reg, const uint8_t* data, size_t n) {
    spi_transaction_t t = {};
    t.cmd = OP_CMD;
    t.addr = (uint32_t)reg << 8;
    t.length = n * 8;
    t.tx_buffer = n ? data : nullptr;
    spi_device_polling_transmit(dev_, &t);
}

bool Co5300::begin(const Pins& p, int width, int height, uint32_t hz, uint8_t madctl, int x_offset, int y_offset) {
    x_off_ = x_offset;
    y_off_ = y_offset;
    spi_bus_config_t bus = {};
    bus.data0_io_num = p.d0;
    bus.data1_io_num = p.d1;
    bus.sclk_io_num = p.sclk;
    bus.data2_io_num = p.d2;
    bus.data3_io_num = p.d3;
    bus.data4_io_num = bus.data5_io_num = bus.data6_io_num = bus.data7_io_num = -1;
    bus.max_transfer_sz = CHUNK_PX * 2;
    bus.flags = SPICOMMON_BUSFLAG_MASTER | SPICOMMON_BUSFLAG_QUAD;
    if (spi_bus_initialize(SPI2_HOST, &bus, SPI_DMA_CH_AUTO) != ESP_OK) return false;
    spi_device_interface_config_t dc = {};
    dc.command_bits = 8;
    dc.address_bits = 24;
    dc.mode = 0;
    dc.clock_speed_hz = (int)hz;
    dc.spics_io_num = p.cs;
    dc.queue_size = 2;
    dc.flags = SPI_DEVICE_HALFDUPLEX;
    if (spi_bus_add_device(SPI2_HOST, &dc, &dev_) != ESP_OK) return false;
    buf_ = (uint16_t*)heap_caps_malloc(CHUNK_PX * 2, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    if (!buf_) return false;

    pinMode(p.rst, OUTPUT);
    digitalWrite(p.rst, HIGH);
    delay(5);
    digitalWrite(p.rst, LOW);
    delay(10);
    digitalWrite(p.rst, HIGH);
    delay(150);
    // Waveshare's sequence for this glass (06_LVGL_V8_Test lvgl_port.cpp), with its turn.
    const uint8_t pixel16 = 0x55, zero = 0x00, c4 = 0x80, ctrl = 0x20, hbm = 0xFF;
    command(MADCTL, &madctl, 1);
    command(COLMOD, &pixel16, 1);
    command(0xFE, &zero, 1);                  // the user command page
    command(0xC4, &c4, 1);                    // SPI mode control: QSPI writes
    command(0x35, &zero, 1);                  // tearing effect line on (TE is not used)
    command(0x53, &ctrl, 1);                  // brightness control on
    brightness(0);
    command(0x63, &hbm, 1);                   // the high brightness mode's level
    window(0, 0, width, height);
    command(SLPOUT, nullptr, 0);
    delay(120);
    command(DISPON, nullptr, 0);
    return true;
}

void Co5300::brightness(uint8_t level) { command(WRDISBV, &level, 1); }

void Co5300::window(int x, int y, int w, int h) {
    int x0 = x + x_off_, x1 = x + w - 1 + x_off_, y0 = y + y_off_, y1 = y + h - 1 + y_off_;
    uint8_t c[4] = {(uint8_t)(x0 >> 8), (uint8_t)x0, (uint8_t)(x1 >> 8), (uint8_t)x1};
    uint8_t r[4] = {(uint8_t)(y0 >> 8), (uint8_t)y0, (uint8_t)(y1 >> 8), (uint8_t)y1};
    command(CASET, c, 4);
    command(RASET, r, 4);
}

void Co5300::rect(int x, int y, int w, int h, const std::function<void(int row, uint16_t* out)>& fill) {
    if (!dev_ || w < 1 || h < 1) return;
    window(x, y, w, h);
    int per = CHUNK_PX / w;                   // rows a piece
    spi_device_acquire_bus(dev_, portMAX_DELAY);
    for (int row = 0; row < h;) {
        int n = std::min(per, h - row);
        for (int i = 0; i < n; i++) fill(row + i, buf_ + i * w);
        spi_transaction_ext_t t = {};
        t.base.flags = SPI_TRANS_MODE_QIO;
        if (row + n < h) t.base.flags |= SPI_TRANS_CS_KEEP_ACTIVE;
        if (row == 0) {
            t.base.cmd = OP_PIXELS;
            t.base.addr = (uint32_t)RAMWR << 8;
        } else {                              // the same write, carried on: no opcode, no address
            t.base.flags |= SPI_TRANS_VARIABLE_CMD | SPI_TRANS_VARIABLE_ADDR;
            t.command_bits = 0;
            t.address_bits = 0;
        }
        t.base.length = (size_t)n * w * 16;
        t.base.tx_buffer = buf_;
        spi_device_polling_transmit(dev_, (spi_transaction_t*)&t);
        row += n;
    }
    spi_device_release_bus(dev_);
}

void Co5300::stream_wait() {
    if (!going_) return;
    spi_transaction_t* done;
    spi_device_get_trans_result(dev_, &done, portMAX_DELAY);
    going_ = false;
}

void Co5300::stream_begin(int w, int h) {
    if (!dev_) return;
    window(0, 0, w, h);
    spi_device_acquire_bus(dev_, portMAX_DELAY);
}

void Co5300::stream(const uint16_t* px, size_t n, bool first, bool last) {
    if (!dev_) return;
    stream_wait();
    t_ = {};
    t_.base.flags = SPI_TRANS_MODE_QIO;
    if (!last) t_.base.flags |= SPI_TRANS_CS_KEEP_ACTIVE;
    if (first) {
        t_.base.cmd = OP_PIXELS;
        t_.base.addr = (uint32_t)RAMWR << 8;
    } else {
        t_.base.flags |= SPI_TRANS_VARIABLE_CMD | SPI_TRANS_VARIABLE_ADDR;
        t_.command_bits = 0;
        t_.address_bits = 0;
    }
    t_.base.length = n * 16;
    t_.base.tx_buffer = px;
    going_ = spi_device_queue_trans(dev_, (spi_transaction_t*)&t_, portMAX_DELAY) == ESP_OK;
}

void Co5300::stream_at(const uint16_t* px, int x, int y, int w, int h) {
    if (!dev_) return;
    stream_wait();
    window(x, y, w, h);
    stream(px, (size_t)w * h, true, true);
}

void Co5300::stream_end() {
    if (!dev_) return;
    stream_wait();
    spi_device_release_bus(dev_);
}

#endif  // ROOK_BOARD_CO5300
