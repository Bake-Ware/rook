#include "settings.h"
#include <Preferences.h>
#include <nvs.h>
#include <esp_random.h>
#include <strings.h>
#include <algorithm>

static Preferences prefs;
static SemaphoreHandle_t mu;
static std::vector<std::string> tgts;
static int tgt = 0;

static std::string get(const char* k) {
    String s = prefs.getString(k, "");
    return std::string(s.c_str());
}

static void put(const char* k, const std::string& v) { prefs.putString(k, v.c_str()); }

static void load_targets() {
    tgts.clear();
    std::string s = get("targets");
    if (s.empty()) s = "office-tv,living-room-tv,bedroom-tv";
    size_t pos = 0;
    while (pos <= s.size()) {
        size_t c = s.find(',', pos);
        std::string item = s.substr(pos, c == std::string::npos ? std::string::npos : c - pos);
        if (!item.empty()) tgts.push_back(item);
        if (c == std::string::npos) break;
        pos = c + 1;
    }
    tgt = prefs.getInt("target", 0);
    if (tgt < 0 || tgt >= (int)tgts.size()) tgt = 0;
}

namespace settings {

void begin() {
    mu = xSemaphoreCreateMutex();
    prefs.begin("rook-remote", false);
    load_targets();
}

std::string name() {
    std::string n = get("name");
    return n.empty() ? "remote" : n;
}

void set_name(const std::string& n) { put("name", n); }

std::vector<std::pair<std::string, std::string>> wifi() {
    std::vector<std::pair<std::string, std::string>> out;
    JsonDocument d;
    if (deserializeJson(d, get("wifi"))) return out;
    for (JsonObjectConst n : d.as<JsonArrayConst>()) out.push_back({n["ssid"] | "", n["pass"] | ""});
    return out;
}

namespace {
bool same_ssid(const std::string& a, const std::string& b) {
    return a.size() == b.size() && strcasecmp(a.c_str(), b.c_str()) == 0;
}

void put_wifi(const std::vector<std::pair<std::string, std::string>>& nets) {
    JsonDocument d;
    JsonArray a = d.to<JsonArray>();
    for (auto& n : nets) {
        JsonObject o = a.add<JsonObject>();
        o["ssid"] = n.first;
        o["pass"] = n.second;
    }
    std::string j;
    serializeJson(d, j);
    put("wifi", j);
}
}  // namespace

bool wifi_same(const std::string& a, const std::string& b) { return same_ssid(a, b); }

// A new network goes to the top (it is joined first), replacing any saved one by that name.
void wifi_add(const std::string& ssid, const std::string& pass) {
    std::vector<std::pair<std::string, std::string>> out{{ssid, pass}};
    for (auto& n : wifi())
        if (!same_ssid(n.first, ssid)) out.push_back(n);
    put_wifi(out);
}

void wifi_clear() { prefs.remove("wifi"); }

void wifi_remove(const std::string& ssid) {
    std::vector<std::pair<std::string, std::string>> out;
    for (auto& n : wifi())
        if (!same_ssid(n.first, ssid)) out.push_back(n);
    put_wifi(out);
}

bool wifi_prefer(const std::string& ssid) {
    auto nets = wifi();
    for (size_t i = 0; i < nets.size(); i++) {
        if (!same_ssid(nets[i].first, ssid)) continue;
        if (i == 0) return true;
        auto n = nets[i];
        nets.erase(nets.begin() + i);
        nets.insert(nets.begin(), n);
        put_wifi(nets);
        return true;
    }
    return false;
}

int wifi_move(const std::string& ssid, int delta) {
    auto nets = wifi();
    for (size_t i = 0; i < nets.size(); i++) {
        if (!same_ssid(nets[i].first, ssid)) continue;
        int to = std::max(0, std::min((int)nets.size() - 1, (int)i + delta));
        if (to != (int)i) {
            auto n = nets[i];
            nets.erase(nets.begin() + i);
            nets.insert(nets.begin() + to, n);
            put_wifi(nets);
        }
        return to;
    }
    return -1;
}

void wifi_dedupe() {
    auto nets = wifi();
    std::vector<std::pair<std::string, std::string>> out;
    for (auto& n : nets) {
        bool dup = false;
        for (auto& o : out) dup = dup || same_ssid(o.first, n.first);
        if (!dup) out.push_back(n);
    }
    if (out.size() != nets.size()) put_wifi(out);
    if (prefs.isKey("wifi_last")) prefs.remove("wifi_last");     // the old try-first rule is gone
}

void seed(uint8_t out[32]) {
    if (prefs.getBytesLength("seed") == 32) {
        prefs.getBytes("seed", out, 32);
        return;
    }
    esp_fill_random(out, 32);
    prefs.putBytes("seed", out, 32);
}

void factory_reset() { prefs.clear(); }

std::vector<std::string> targets() {
    xSemaphoreTake(mu, portMAX_DELAY);
    auto out = tgts;
    xSemaphoreGive(mu);
    return out;
}

void set_targets(const std::vector<std::string>& t) {
    std::string joined;
    for (auto& n : t) {
        if (n.empty() || n.find(',') != std::string::npos) continue;
        joined += (joined.empty() ? "" : ",") + n;
    }
    xSemaphoreTake(mu, portMAX_DELAY);
    std::string was = tgt < (int)tgts.size() ? tgts[tgt] : "";
    put("targets", joined);
    load_targets();
    tgt = 0;
    for (int k = 0; k < (int)tgts.size(); k++) if (tgts[k] == was) tgt = k;     // the chosen one stays chosen
    prefs.putInt("target", tgt);
    xSemaphoreGive(mu);
}

int target() { return tgt; }

void set_target(int i) {
    xSemaphoreTake(mu, portMAX_DELAY);
    if (i >= 0 && i < (int)tgts.size()) {
        tgt = i;
        prefs.putInt("target", i);
    }
    xSemaphoreGive(mu);
}

std::string target_name() {
    xSemaphoreTake(mu, portMAX_DELAY);
    std::string n = tgt < (int)tgts.size() ? tgts[tgt] : "";
    xSemaphoreGive(mu);
    return n;
}

int rotation() { return prefs.getInt("rot", 2) & 3; }      // landscape, connector side down

void set_rotation(int r) { prefs.putInt("rot", r & 3); }

std::string kv(const char* key) { return get(key); }

void set_kv(const char* key, const std::string& value) {
    if (get(key) != value) put(key, value);
}

bool blob(const char* key, std::string& out) {
    out.clear();
    size_t n = prefs.isKey(key) ? prefs.getBytesLength(key) : 0;
    if (!n) return false;
    out.resize(n);
    if (prefs.getBytes(key, &out[0], n) != n) { out.clear(); return false; }
    return true;
}

bool set_blob(const char* key, const std::string& value) {
    return prefs.putBytes(key, value.data(), value.size()) == value.size();
}

void remove(const char* key) {
    if (prefs.isKey(key)) prefs.remove(key);
}

int nvs_free_entries() {
    nvs_stats_t st;
    return nvs_get_stats(nullptr, &st) == ESP_OK ? (int)st.free_entries : -1;
}

std::string bt_names() { return get("bt_names"); }

void set_bt_names(const std::string& json) { put("bt_names", json); }

}  // namespace settings
