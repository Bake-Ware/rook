// The speaker of a board with an ES8311 codec and an amplifier behind it (boards/...h: I2S_*,
// PA_EN), playing Rookie's sounds (rookie_sound.h). A task of its own keeps the I2S fed; the
// amplifier is on only while there is something to hear. The microphone is left asleep.
#pragma once
#include <Arduino.h>
#include <Wire.h>
#include <atomic>
#include <driver/i2s.h>
#include <esp_heap_caps.h>
#include <string>
#include "board.h"
#include "rookie_sound.h"

class Speaker {
public:
    std::atomic<uint32_t> cues{0}, late{0};                // played; blocks that took longer to make than to hear
    std::atomic<uint32_t> cost{0};                         // microseconds for the last ten milliseconds of sound

    bool begin(SemaphoreHandle_t wire_mu, int volume) {
        wire_ = wire_mu;
        mu_ = xSemaphoreCreateMutex();
        if (!sound_.begin([](size_t n) { return heap_caps_malloc(n, MALLOC_CAP_SPIRAM); })) return false;
        i2s_config_t c = {};
        c.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
#ifdef ROOK_AUDIO_TEST
        c.mode = (i2s_mode_t)(c.mode | I2S_MODE_RX);
#endif
        c.sample_rate = RookieSound::RATE;
        c.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
        c.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
        c.communication_format = I2S_COMM_FORMAT_STAND_I2S;
        c.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
        c.dma_buf_count = 4;
        c.dma_buf_len = BLOCK;
        c.tx_desc_auto_clear = true;
        c.mclk_multiple = I2S_MCLK_MULTIPLE_256;
        i2s_pin_config_t p = {};
        p.mck_io_num = board::I2S_MCLK;
        p.bck_io_num = board::I2S_BCLK;
        p.ws_io_num = board::I2S_WS;
        p.data_out_num = board::I2S_DOUT;
        p.data_in_num = I2S_PIN_NO_CHANGE;
#ifdef ROOK_AUDIO_TEST
        p.data_in_num = board::I2S_DIN;
#endif
        if (i2s_driver_install(PORT, &c, 0, nullptr) != ESP_OK) return false;
        if (i2s_set_pin(PORT, &p) != ESP_OK) return false;
        if (!codec()) return false;
        this->volume(volume);
        ok_ = xTaskCreatePinnedToCore([](void* me) { ((Speaker*)me)->run(); }, "rookie-sound", 3072, this, 6, nullptr, 0) == pdPASS;
        return ok_;
    }
    bool ok() const { return ok_; }

    int volume() const { return volume_; }
    void volume(int v) {                                   // 0 is silence, 100 the codec's full scale
        volume_ = v < 0 ? 0 : v > 100 ? 100 : v;
        put(0x32, volume_ ? (uint8_t)(0xBF - (100 - volume_) * 6 / 10) : 0);
    }
    void look(const std::string& l) {
        if (!ok_) return;
        xSemaphoreTake(mu_, portMAX_DELAY);
        sound_.look(l);
        xSemaphoreGive(mu_);
    }
    void play(uint8_t c, int p = 0) {
        if (!ok_ || !volume_) return;
        xSemaphoreTake(mu_, portMAX_DELAY);
        sound_.play(c, p);
        xSemaphoreGive(mu_);
        cues++;
    }
    void hush() {
        if (!ok_) return;
        xSemaphoreTake(mu_, portMAX_DELAY);
        sound_.hush();
        xSemaphoreGive(mu_);
    }
#ifdef ROOK_AUDIO_TEST
    // How loud the microphone hears the room, for a while: overall, and near one pitch.
    void hear(float seconds, float hz, float& rms, float& tone) {
        put(0x14, 0x1A); put(0x16, 0x24); put(0x17, 0xC8); put(0x15, 0x40); put(0x1B, 0x0A); put(0x1C, 0x6A);
        static int16_t b[BLOCK * 2];
        size_t got;
        for (int i = 0; i < 12; i++) i2s_read(PORT, b, sizeof b, &got, portMAX_DELAY);
        double sum = 0, best = 0;
        int n = 0;
        const float k = 2 * cosf(6.2832f * hz / RookieSound::RATE);
        for (int i = 0; i < seconds * 100; i++) {
            i2s_read(PORT, b, sizeof b, &got, portMAX_DELAY);
            float s1 = 0, s2 = 0, mean = 0;
            for (int j = 0; j < BLOCK; j++) mean += b[j * 2];
            mean /= BLOCK;
            for (int j = 0; j < BLOCK; j++) { float x = b[j * 2] - mean, s = x + k * s1 - s2; s2 = s1; s1 = s; sum += x * x; n++; }
            double e = sqrt(s1 * s1 + s2 * s2 - k * s1 * s2) / (BLOCK / 2);
            if (e > best) best = e;
        }
        rms = sqrt(sum / n);
        tone = best;
    }
#endif

private:
    static const i2s_port_t PORT = I2S_NUM_0;
    static const int BLOCK = 240;                          // frames: ten milliseconds
    static const uint8_t CODEC = 0x18;

    bool put(uint8_t reg, uint8_t value) {
        xSemaphoreTakeRecursive(wire_, portMAX_DELAY);
        Wire.beginTransmission(CODEC);
        Wire.write(reg);
        Wire.write(value);
        bool ok = Wire.endTransmission() == 0;
        xSemaphoreGiveRecursive(wire_);
        return ok;
    }
    // The codec as a slave on I2S, 16 bits, its clock 256 times the sample rate; only its DAC up.
    bool codec() {
        if (!put(0x00, 0x1F)) return false;
        delay(20);
        static const uint8_t SET[][2] = {
            {0x00, 0x00}, {0x00, 0x80}, {0x01, 0x3F}, {0x02, 0x00}, {0x03, 0x10}, {0x04, 0x10}, {0x05, 0x00}, {0x06, 0x03}, {0x07, 0x00}, {0x08, 0xFF},
            {0x09, 0x0C}, {0x0A, 0x0C}, {0x0D, 0x01}, {0x0E, 0x02}, {0x12, 0x00}, {0x13, 0x10}, {0x1C, 0x6A}, {0x37, 0x08}, {0x31, 0x00}};
        bool ok = true;
        for (auto& s : SET) ok = put(s[0], s[1]) && ok;
        return ok;
    }
    void run() {
        static int16_t mono[BLOCK], both[BLOCK * 2];
        bool amp = false;
        while (true) {
            uint32_t t = micros();
            xSemaphoreTake(mu_, portMAX_DELAY);
            sound_.render(mono, BLOCK);
            bool quiet = sound_.quiet();
            xSemaphoreGive(mu_);
            cost = (cost * 7 + (micros() - t)) / 8;
            if (micros() - t > 10000) late++;
            if (amp == quiet) digitalWrite(board::PA_EN, (amp = !quiet) ? HIGH : LOW);
            for (int i = 0; i < BLOCK; i++) both[i * 2] = both[i * 2 + 1] = mono[i];
            size_t sent;
            i2s_write(PORT, both, sizeof both, &sent, portMAX_DELAY);
        }
    }

    RookieSound sound_;
    SemaphoreHandle_t wire_ = nullptr, mu_ = nullptr;
    int volume_ = 0;
    bool ok_ = false;
};
