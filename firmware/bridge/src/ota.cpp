#include "ota.h"
#include <HTTPClient.h>
#include <Update.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_ota_ops.h>
#include <mbedtls/sha256.h>
#include <memory>
#include "corelink.h"

// The Arduino core would confirm a new build the moment it boots; this one
// confirms itself only once a Rook Core hub has answered it (ota::tick).
extern "C" bool verifyRollbackLater() { return true; }

namespace ota {

static const uint32_t TRIAL_S = 300;           // the window, unless the hub that sent the build named one
static const uint32_t FEED_STALL_MS = 90000;   // no piece from the feed for this long: the update is given up
static uint32_t trial_ms_ = TRIAL_S * 1000;
static const uint32_t STALL_MS = 20000;        // no byte for this long: the connection is given up and tried again
static const int TRIES = 5;                    // a download, in all
static std::function<void(const char*)> log_;
static std::function<void(const std::string&)> show_;
static std::function<void(bool)> quiet_;
static SemaphoreHandle_t mu;
static std::string state_ = "idle", error_, url_, sha_;   // under mu
static volatile int percent_ = 0;
static volatile bool busy_ = false, trial_ = false, receiving_ = false;
static volatile uint32_t restart_at_ = 0, feed_last_ = 0;
static size_t feed_size_ = 0, feed_got_ = 0;      // under mu
static uint8_t feed_sha_[32];
static mbedtls_sha256_context feed_hash_;
static std::function<void(bool, const char*)> trial_end_;
static const char* kept_why_ = "by hand";
// How the last download went, for fill(): tries made, the least free heap seen
// while it ran, and free heap and largest block when it failed (0: it did not).
static volatile int tries_ = 0;
static volatile uint32_t heap_min_ = 0, fail_heap_ = 0, fail_block_ = 0;

static void say(const char* fmt, ...) {
    char b[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    if (log_) log_(b);
}

static void set_state(const std::string& s, const std::string& err = "") {
    xSemaphoreTake(mu, portMAX_DELAY);
    state_ = s;
    error_ = err;
    xSemaphoreGive(mu);
}

void begin(std::function<void(const char*)> log, std::function<void(const std::string&)> show,
           std::function<void(bool)> quiet) {
    log_ = log;
    show_ = show;
    quiet_ = quiet;
    mu = xSemaphoreCreateMutex();
    esp_ota_img_states_t st;
    const esp_partition_t* run = esp_ota_get_running_partition();
    if (run && esp_ota_get_state_partition(run, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY) {
        trial_ = true;
        int s = atoi(core::get("trial_s").c_str());
        if (s >= 30 && s <= 86400) trial_ms_ = (uint32_t)s * 1000;
        say("update: this build is on trial; it is kept once a Rook Core hub answers (within %u s)", (unsigned)(trial_ms_ / 1000));
    }
}

void confirm() {
    if (!trial_) return;
    trial_ = false;
    esp_ota_mark_app_valid_cancel_rollback();
    core::erase("trial_s");
    say("update: build kept");
    if (trial_end_) trial_end_(true, kept_why_);
}

bool on_trial() { return trial_; }
void on_trial_end(std::function<void(bool, const char*)> f) { trial_end_ = f; }

static void feed_abort(const std::string& why);

void tick(bool hub_reached) {
    if (restart_at_ && (int32_t)(millis() - restart_at_) >= 0) {
        say("update: written and checked; restarting into it");
        delay(200);
        ESP.restart();
    }
    if (receiving_ && millis() - feed_last_ > FEED_STALL_MS) feed_abort("the feed stopped sending");
    if (!trial_) return;
    if (hub_reached) {
        say("update: a Rook Core hub answered");
        kept_why_ = "reached the hub";
        confirm();
    } else if (millis() > trial_ms_) {
        say("update: no Rook Core hub answered in %u s, going back to the build before", (unsigned)(trial_ms_ / 1000));
        if (trial_end_) trial_end_(false, "no hub answered in the trial window");
        if (show_) show_("Update\nfailed:\ngoing\nback");
        delay(1500);
        core::erase("trial_s");
        esp_ota_mark_app_invalid_rollback_and_reboot();
    }
}

bool busy() { return busy_; }

static std::string hex(const uint8_t* b, size_t n) {
    static const char* d = "0123456789abcdef";
    std::string s;
    for (size_t i = 0; i < n; i++) {
        s += d[b[i] >> 4];
        s += d[b[i] & 15];
    }
    return s;
}

static void note_heap() {
    uint32_t h = ESP.getFreeHeap();
    if (!heap_min_ || h < heap_min_) heap_min_ = h;
}

// One GET of url, from byte got on. The client objects live only as long as the
// request: a TLS one (several KB of heap) only for https.
struct Get {
    WiFiClient plain;
    std::unique_ptr<WiFiClientSecure> secure;
    HTTPClient http;
    int code = 0;
    bool begin(const std::string& url, int from) {
        bool tls = url.rfind("https://", 0) == 0;
        if (tls) {
            secure.reset(new WiFiClientSecure);
            secure->setInsecure();     // the hash is what vouches for the build
        }
        http.setConnectTimeout(8000);
        http.setTimeout(8000);
        http.setReuse(false);
        http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
        bool begun = tls ? http.begin(*secure, url.c_str()) : http.begin(plain, url.c_str());
        if (!begun) return false;
        static const char* keys[] = {"Content-Range"};
        http.collectHeaders(keys, 1);
        if (from > 0) http.addHeader("Range", ("bytes=" + std::to_string(from) + "-").c_str());
        code = http.GET();
        return true;
    }
};

// Where a download is: the bytes had (written and hashed), the build's whole size.
struct Pull {
    std::string url;
    int got = 0, size = -1;
    bool begun = false;
    mbedtls_sha256_context sha;
};

// One try at the rest of p. Blank: it is all here. retry: worth another try.
static std::string pull_once(Pull& p, bool& retry) {
    static uint8_t buf[2048];
    retry = false;
    Get g;
    if (!g.begin(p.url, p.got)) return "bad url";
    int code = g.code;
    if (code < 0) {
        retry = true;
        return std::string("download failed: ") + g.http.errorToString(code).c_str();
    }
    int skip = 0;                       // bytes to read past (a server that answered the whole file again)
    if (p.got > 0 && code == 206) {
        String cr = g.http.header("Content-Range");    // bytes <from>-<to>/<size>
        long from = -1;
        if (cr.startsWith("bytes ")) from = atol(cr.c_str() + 6);
        if (from != p.got) {
            say("update: the server resumed at %ld, not %d: from the start", from, p.got);
            return "the server resumed at the wrong place";
        }
    } else if (code == 200 && p.got > 0) {
        skip = p.got;                   // no Range support: the start comes again
        if (g.http.getSize() > 0 && g.http.getSize() != p.size) return "the file changed while it was downloading";
    } else if (code != 200) {
        retry = code >= 500;
        return "download failed: http " + std::to_string(code);
    }
    if (!p.begun) {
        int size = g.http.getSize();
        if (size <= 0) return "the server gave no length for the file";
        const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
        if (!next) return "no spare app slot on this flash layout";
        if ((size_t)size > next->size)
            return "the build (" + std::to_string(size) + " bytes) is bigger than the spare slot (" +
                   std::to_string((unsigned)next->size) + ")";
        if (!Update.begin(size)) return std::string("can't start: ") + Update.errorString();
        p.size = size;
        p.begun = true;
    }
    WiFiClient* in = g.http.getStreamPtr();
    int shown = percent_ / 5;
    uint32_t quiet = millis();
    note_heap();
    while (p.got < p.size) {
        int n = in->available();
        if (n <= 0) {
            if (!g.http.connected() && in->available() <= 0) { retry = true; return "the download broke off"; }
            if (millis() - quiet > STALL_MS) { retry = true; return "the download stalled"; }
            vTaskDelay(pdMS_TO_TICKS(5));
            continue;
        }
        int want = skip ? skip : p.size - p.got;
        n = in->read(buf, std::min((int)sizeof buf, std::min(n, want)));
        if (n <= 0) continue;
        quiet = millis();
        if (skip) {
            skip -= n;
            continue;
        }
        mbedtls_sha256_update_ret(&p.sha, buf, n);
        if (Update.write(buf, n) != (size_t)n) return std::string("flash write failed: ") + Update.errorString();
        p.got += n;
        percent_ = (int)((int64_t)p.got * 100 / p.size);
        if (percent_ / 5 != shown) {
            shown = percent_ / 5;
            note_heap();
            if (show_) show_("Update\n" + std::to_string((int)percent_) + "%");
        }
        vTaskDelay(1);
    }
    return "";
}

// Download into the spare slot, trying again (from where it got to) when the
// connection stalls or breaks. Blank on success, else what went wrong.
static std::string pull(const std::string& url, const std::string& want) {
    Pull p;
    p.url = url;
    mbedtls_sha256_init(&p.sha);
    mbedtls_sha256_starts_ret(&p.sha, 0);
    tries_ = 0;
    heap_min_ = fail_heap_ = fail_block_ = 0;
    std::string err;
    for (int t = 0; t < TRIES; t++) {
        if (t) {
            say("update: %s at %d of %d bytes (heap %u, largest block %u); trying again", err.c_str(), p.got, p.size,
                (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMaxAllocHeap());
            if (show_) show_("Update\nretrying");
            vTaskDelay(pdMS_TO_TICKS(1500 * t));
            for (int w = 0; w < 30 && WiFi.status() != WL_CONNECTED; w++) vTaskDelay(pdMS_TO_TICKS(500));
        }
        tries_ = t + 1;
        bool retry = false;
        err = pull_once(p, retry);
        if (err.empty() || !retry) break;
    }
    if (!err.empty()) {
        fail_heap_ = ESP.getFreeHeap();
        fail_block_ = ESP.getMaxAllocHeap();
    }
    uint8_t digest[32];
    mbedtls_sha256_finish_ret(&p.sha, digest);
    mbedtls_sha256_free(&p.sha);
    if (err.empty() && hex(digest, 32) != want) err = "the file's SHA-256 is " + hex(digest, 32) + ", not the one given";
    if (!err.empty()) {
        if (p.begun) Update.abort();
        return err;
    }
    if (!Update.end(true)) return std::string("can't finish: ") + Update.errorString();
    return "";
}

static void done_failed(const std::string& err) {
    say("update: %s", err.c_str());
    set_state("failed", err);
    if (show_) show_("Update\nfailed");
    vTaskDelay(pdMS_TO_TICKS(5000));
    if (show_) show_("");                // back to the status screen
}

static void task(void*) {
    std::string url, sha;
    xSemaphoreTake(mu, portMAX_DELAY);
    url = url_;
    sha = sha_;
    xSemaphoreGive(mu);
    say("update: pulling %s (heap %u, largest block %u)", url.c_str(), (unsigned)ESP.getFreeHeap(),
        (unsigned)ESP.getMaxAllocHeap());
    if (show_) show_("Update\n0%");
    if (quiet_) quiet_(true);
    std::string err = pull(url, sha);
    if (quiet_) quiet_(false);
    if (!err.empty()) {
        done_failed(err);
        busy_ = false;
        vTaskDelete(nullptr);
        return;
    }
    set_state("restarting");
    core::erase("trial_s");              // the default window
    say("update: written and checked; restarting into it");
    if (show_) show_("Update\ndone:\nrestart");
    vTaskDelay(pdMS_TO_TICKS(2500));   // let the reply and the log line out
    ESP.restart();
}

static bool can_run(std::string& err) {
    if (WiFi.status() != WL_CONNECTED) { err = "no Wi-Fi"; return false; }
    if (busy_) { err = "an update is already running"; return false; }
    if (trial_) { err = "this build is still on trial; try again once it has settled or reached the hub"; return false; }
    return true;
}

// The task's stack comes out of the heap, and the C3 bridge has little of it
// in one piece: 8 KB is what the download needs, and the rest is left to the
// Wi-Fi and TCP buffers the transfer itself lives on.
static bool spawn(std::string& err) {
    if (xTaskCreate(task, "ota", 8192, nullptr, 1, nullptr) != pdPASS) {
        busy_ = false;
        set_state("failed", "out of memory");
        err = "out of memory";
        return false;
    }
    return true;
}

bool start(const std::string& url, const std::string& sha256, std::string& err) {
    std::string sha;
    for (char c : sha256) sha += (char)tolower((unsigned char)c);
    bool hexok = sha.size() == 64;
    for (char c : sha) hexok = hexok && isxdigit((unsigned char)c);
    if (!hexok) { err = "bad args: sha256 is the build's SHA-256, 64 hex characters"; return false; }
    if (url.rfind("http://", 0) != 0 && url.rfind("https://", 0) != 0) { err = "bad args: url must be http or https"; return false; }
    if (!can_run(err)) return false;
    busy_ = true;
    percent_ = 0;
    xSemaphoreTake(mu, portMAX_DELAY);
    url_ = url;
    sha_ = sha;
    state_ = "downloading";
    error_.clear();
    xSemaphoreGive(mu);
    return spawn(err);
}

// ---- the firmware feed: the build comes in pieces over the link -------------------------------

static void feed_abort(const std::string& why) {
    xSemaphoreTake(mu, portMAX_DELAY);
    bool was = receiving_;
    receiving_ = false;
    if (was) {
        Update.abort();
        mbedtls_sha256_free(&feed_hash_);
        state_ = "failed";
        error_ = why;
    }
    xSemaphoreGive(mu);
    if (!was) return;
    busy_ = false;
    if (quiet_) quiet_(false);
    say("update: %s", why.c_str());
    if (show_) show_("Update\nfailed");
}

bool receiving() { return receiving_; }

bool feed_begin(size_t size, const std::string& sha256, uint32_t trial_s, std::string& err) {
    uint8_t want[32];
    if (sha256.size() != 64) { err = "sha256 is the build's SHA-256, 64 hex characters"; return false; }
    for (int i = 0; i < 32; i++) {
        char b[3] = {sha256[i * 2], sha256[i * 2 + 1], 0};
        if (!isxdigit((unsigned char)b[0]) || !isxdigit((unsigned char)b[1])) { err = "sha256 is the build's SHA-256, 64 hex characters"; return false; }
        want[i] = (uint8_t)strtol(b, nullptr, 16);
    }
    if (receiving_) feed_abort("a new build replaces the one being taken");
    if (busy_) { err = "an update is already running"; return false; }
    if (trial_) { err = "this build is still on trial; send it once it has reached the hub"; return false; }
    const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
    if (!next) { err = "this device has no spare firmware slot"; return false; }
    if (size == 0 || size > next->size) {
        err = "the build (" + std::to_string(size) + " bytes) is bigger than the spare slot (" + std::to_string((unsigned)next->size) + ")";
        return false;
    }
    busy_ = true;
    if (quiet_) quiet_(true);
    if (!Update.begin(size)) {
        err = std::string("the spare slot could not be opened: ") + Update.errorString();
        busy_ = false;
        if (quiet_) quiet_(false);
        set_state("failed", err);
        return false;
    }
    xSemaphoreTake(mu, portMAX_DELAY);
    memcpy(feed_sha_, want, 32);
    mbedtls_sha256_init(&feed_hash_);
    mbedtls_sha256_starts_ret(&feed_hash_, 0);
    feed_size_ = size;
    feed_got_ = 0;
    feed_last_ = millis();
    percent_ = 0;
    tries_ = 0;
    state_ = "receiving";
    error_.clear();
    receiving_ = true;
    xSemaphoreGive(mu);
    core::put("trial_s", std::to_string(trial_s ? trial_s : TRIAL_S));
    say("update: the feed sends a build of %u bytes (heap %u, largest block %u)", (unsigned)size, (unsigned)ESP.getFreeHeap(),
        (unsigned)ESP.getMaxAllocHeap());
    if (show_) show_("Update\n0%");
    return true;
}

bool feed_write(size_t offset, const uint8_t* data, size_t n, size_t& next, std::string& err) {
    xSemaphoreTake(mu, portMAX_DELAY);
    next = feed_got_;
    if (!receiving_) {
        xSemaphoreGive(mu);
        err = "no update is being taken";
        return false;
    }
    if (offset != feed_got_) {
        xSemaphoreGive(mu);
        err = "this piece starts at " + std::to_string(offset) + "; the next byte is " + std::to_string(next);
        return false;
    }
    if (feed_got_ + n > feed_size_) {
        xSemaphoreGive(mu);
        feed_abort("more bytes than firmware.begin said");
        err = "more bytes than firmware.begin said";
        return false;
    }
    bool ok = Update.write((uint8_t*)data, n) == n;
    if (ok) {
        mbedtls_sha256_update_ret(&feed_hash_, data, n);
        feed_got_ += n;
        feed_last_ = millis();
    }
    next = feed_got_;
    int pc = (int)((int64_t)feed_got_ * 100 / feed_size_);
    bool show = pc / 5 != percent_ / 5;
    percent_ = pc;
    xSemaphoreGive(mu);
    if (!ok) {
        err = std::string("the flash write failed: ") + Update.errorString();
        feed_abort(err);
        return false;
    }
    if (show && show_) show_("Update\n" + std::to_string(pc) + "%");
    return true;
}

bool feed_finish(std::string& err) {
    xSemaphoreTake(mu, portMAX_DELAY);
    bool on = receiving_;
    size_t got = feed_got_, size = feed_size_;
    xSemaphoreGive(mu);
    if (!on) { err = "no update is being taken"; return false; }
    if (got != size) {
        err = "only " + std::to_string(got) + " of " + std::to_string(size) + " bytes arrived";
        feed_abort(err);
        return false;
    }
    uint8_t digest[32];
    mbedtls_sha256_finish_ret(&feed_hash_, digest);
    if (memcmp(digest, feed_sha_, 32) != 0) {
        err = "the build's SHA-256 is " + hex(digest, 32) + ", not the one given";
        feed_abort(err);
        return false;
    }
    xSemaphoreTake(mu, portMAX_DELAY);
    receiving_ = false;
    mbedtls_sha256_free(&feed_hash_);
    bool ended = Update.end(true);       // checks the image is one for this chip, and boots it next
    if (!ended) {
        state_ = "failed";
        error_ = err = std::string("not a build for this board: ") + Update.errorString();
    } else {
        state_ = "restarting";
    }
    xSemaphoreGive(mu);
    if (!ended) {
        busy_ = false;
        if (quiet_) quiet_(false);
        say("update: %s", err.c_str());
        if (show_) show_("Update\nfailed");
        return false;
    }
    if (show_) show_("Update\ndone:\nrestart");
    restart_at_ = (millis() + 2500) | 1;   // the reply goes out first
    return true;
}

void fill(JsonObject o) {
    xSemaphoreTake(mu, portMAX_DELAY);
    o["state"] = state_;
    if (!error_.empty()) o["error"] = error_;
    xSemaphoreGive(mu);
    if (busy_) o["percent"] = (int)percent_;
    if (receiving_) o["offset"] = (unsigned)feed_got_;
    o["trial"] = (bool)trial_;
    if (tries_) {
        o["tries"] = (int)tries_;
        if (heap_min_) o["heap_min"] = (unsigned)heap_min_;
    }
    if (fail_heap_) {
        o["failed_heap"] = (unsigned)fail_heap_;
        o["failed_block"] = (unsigned)fail_block_;
    }
    const esp_partition_t* run = esp_ota_get_running_partition();
    const esp_partition_t* next = esp_ota_get_next_update_partition(nullptr);
    if (run) o["slot"] = run->label;
    if (next) o["room"] = (unsigned)next->size;
}

}  // namespace ota
