#include "audio.h"
#include <driver/gpio.h>
#include <driver/i2s.h>
#include <esp_rom_gpio.h>
#include "fade.h"

namespace audio {

static const i2s_port_t PORT = I2S_NUM_0;
static const int BCLK = 19, WS = 33, DOUT = 22, DIN = 23;
static const int SPK_BUFS = 8, SPK_LEN = 512;       // 4096 frames: 170 ms at 24 kHz (what a press waits for, too)
static SemaphoreHandle_t mu;
static bool mic_on = false, spk_on = false;
static uint32_t spk_rate = 24000, mic_opens_ = 0, spk_opens_ = 0;
static Fade fade;

// The amplifier's three lines, all driven low, WS too: left as an input it
// is a wire that picks up the radio and the light, and the amplifier takes
// every edge on it for a clock. Each goes over in one step, already low (no
// gpio_reset_pin: that lets go of the line and pulls it up in between), and
// is not touched again until the next open.
static void quiet_pins() {
    for (int p : {DOUT, BCLK, WS}) {
        gpio_set_level((gpio_num_t)p, 0);
        gpio_set_direction((gpio_num_t)p, GPIO_MODE_OUTPUT);      // out of the I2S matrix, onto the level just set
        gpio_set_pull_mode((gpio_num_t)p, GPIO_FLOATING);
    }
}

void begin() {
    if (mu) return;
    static StaticSemaphore_t room;            // no heap: it cannot fail
    mu = xSemaphoreCreateMutexStatic(&room);
    for (int p : {DOUT, BCLK, WS, DIN}) esp_rom_gpio_pad_select_gpio(p);
    quiet_pins();
    gpio_set_direction((gpio_num_t)DIN, GPIO_MODE_INPUT);
}

uint32_t mic_opens() { return mic_opens_; }
uint32_t spk_opens() { return spk_opens_; }

bool lock(uint32_t ms) { return mu && xSemaphoreTake(mu, pdMS_TO_TICKS(ms)) == pdTRUE; }
void unlock() {
    if (mu) xSemaphoreGive(mu);
}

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
    mic_opens_++;
    return true;
}

size_t mic_read(int16_t* lr, size_t frames, uint32_t ms) {
    size_t got = 0;
    if (i2s_read(PORT, lr, frames * 4, &got, pdMS_TO_TICKS(ms)) != ESP_OK) return 0;
    return got / 4;
}

void mic_close() {
    if (!mic_on) return;
    quiet_pins();                             // the lines first: the driver's end leaves them as they happen to be
    i2s_driver_uninstall(PORT);
    mic_on = false;
}

static bool put(const int16_t* lr, size_t frames) {
    size_t done = 0;
    return i2s_write(PORT, lr, frames * 4, &done, pdMS_TO_TICKS(1000)) == ESP_OK && done == frames * 4;
}

static bool zeros(size_t frames) {
    static const int16_t none[128] = {};
    for (; frames; frames -= frames < 64 ? frames : 64)
        if (!put(none, frames < 64 ? frames : 64)) return false;
    return true;
}

// 20 ms of clocked silence: the amplifier is up before there is anything to hear.
static bool settle() {
    if (zeros(spk_rate / 50)) return true;
    spk_close();
    return false;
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
    i2s_zero_dma_buffer(PORT);                // silence is in it before the amplifier hears a clock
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
    spk_rate = rate;
    fade = Fade(rate);
    spk_on = true;
    spk_opens_++;
    return settle();
}

size_t spk_write(const int16_t* mono, size_t n, int volume) {
    int16_t lr[128];
    size_t done = 0;
    while (done < n) {
        size_t k = n - done < 64 ? n - done : 64;
        for (size_t i = 0; i < k; i++)
            lr[2 * i] = lr[2 * i + 1] = fade.in((int16_t)((int32_t)mono[done + i] * volume / 100));
        if (!put(lr, k)) return done;
        done += k;
    }
    return done;
}

void spk_close() {
    if (!spk_on) return;
    // Down to nothing from wherever it was, then as much silence as the DMA
    // holds: the last of it only goes in once everything before has been played.
    int16_t lr[128];
    bool ok = true;
    for (size_t i = 0; ok && i < fade.length();) {
        size_t k = 0;
        for (; k < 64 && i < fade.length(); k++, i++) lr[2 * k] = lr[2 * k + 1] = fade.out(i);
        ok = put(lr, k);
    }
    if (ok) zeros(SPK_BUFS * SPK_LEN + spk_rate / 50);
    quiet_pins();
    i2s_driver_uninstall(PORT);
    spk_on = false;
}

}  // namespace audio
