#include "audio.h"
#include <driver/gpio.h>
#include <driver/i2s.h>

namespace audio {

static const i2s_port_t PORT = I2S_NUM_0;
static const int BCLK = 19, WS = 33, DOUT = 22, DIN = 23;
static const int SPK_BUFS = 12, SPK_LEN = 512;      // 6144 frames: a quarter of a second at 24 kHz
static SemaphoreHandle_t mu;
static bool mic_on = false, spk_on = false;
static uint32_t spk_rate = 24000;

// Nothing on the amplifier's lines: BCLK still and data low is silence to it.
static void quiet_pins() {
    for (int p : {BCLK, DOUT}) {
        gpio_reset_pin((gpio_num_t)p);
        gpio_set_direction((gpio_num_t)p, GPIO_MODE_OUTPUT);
        gpio_set_level((gpio_num_t)p, 0);
    }
    gpio_reset_pin((gpio_num_t)WS);
    gpio_reset_pin((gpio_num_t)DIN);
}

void begin() {
    mu = xSemaphoreCreateMutex();
    quiet_pins();
}

bool lock(uint32_t ms) { return xSemaphoreTake(mu, pdMS_TO_TICKS(ms)) == pdTRUE; }
void unlock() { xSemaphoreGive(mu); }

bool mic_open() {
    i2s_config_t c = {};
    c.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_PDM);
    c.sample_rate = 16000;
    c.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    c.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;      // both slots: which one the microphone is in is found by ear
    c.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    c.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
    c.dma_buf_count = 8;
    c.dma_buf_len = 256;
    if (i2s_driver_install(PORT, &c, 0, nullptr) != ESP_OK) return false;
    i2s_pin_config_t p = {};
    p.mck_io_num = I2S_PIN_NO_CHANGE;
    p.bck_io_num = I2S_PIN_NO_CHANGE;
    p.ws_io_num = WS;
    p.data_out_num = I2S_PIN_NO_CHANGE;
    p.data_in_num = DIN;
    if (i2s_set_pin(PORT, &p) != ESP_OK) {
        i2s_driver_uninstall(PORT);
        quiet_pins();
        return false;
    }
    mic_on = true;
    return true;
}

size_t mic_read(int16_t* lr, size_t frames, uint32_t ms) {
    size_t got = 0;
    if (i2s_read(PORT, lr, frames * 4, &got, pdMS_TO_TICKS(ms)) != ESP_OK) return 0;
    return got / 4;
}

void mic_close() {
    if (!mic_on) return;
    i2s_driver_uninstall(PORT);
    quiet_pins();
    mic_on = false;
}

bool spk_open(uint32_t rate) {
    i2s_config_t c = {};
    c.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
    c.sample_rate = rate;
    c.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
    c.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;      // each sample in both slots (16-bit mono swaps pairs on this chip)
    c.communication_format = I2S_COMM_FORMAT_STAND_I2S;
    c.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
    c.dma_buf_count = SPK_BUFS;
    c.dma_buf_len = SPK_LEN;
    c.tx_desc_auto_clear = true;                        // late data is silence, not the last buffer again
    if (i2s_driver_install(PORT, &c, 0, nullptr) != ESP_OK) return false;
    i2s_pin_config_t p = {};
    p.mck_io_num = I2S_PIN_NO_CHANGE;
    p.bck_io_num = BCLK;
    p.ws_io_num = WS;
    p.data_out_num = DOUT;
    p.data_in_num = I2S_PIN_NO_CHANGE;
    if (i2s_set_pin(PORT, &p) != ESP_OK) {
        i2s_driver_uninstall(PORT);
        quiet_pins();
        return false;
    }
    i2s_zero_dma_buffer(PORT);
    spk_rate = rate;
    spk_on = true;
    return true;
}

size_t spk_write(const int16_t* mono, size_t n, int volume) {
    int16_t lr[128];
    size_t done = 0;
    while (done < n) {
        size_t k = n - done < 64 ? n - done : 64;
        for (size_t i = 0; i < k; i++) lr[2 * i] = lr[2 * i + 1] = (int16_t)((int32_t)mono[done + i] * volume / 100);
        size_t put = 0;
        if (i2s_write(PORT, lr, k * 4, &put, pdMS_TO_TICKS(1000)) != ESP_OK || put < k * 4) return done + put / 4;
        done += k;
    }
    return done;
}

void spk_close(bool drain) {
    if (!spk_on) return;
    if (drain) vTaskDelay(pdMS_TO_TICKS(SPK_BUFS * SPK_LEN * 1000UL / spk_rate + 30));
    i2s_zero_dma_buffer(PORT);
    i2s_driver_uninstall(PORT);
    quiet_pins();
    spk_on = false;
}

}  // namespace audio
