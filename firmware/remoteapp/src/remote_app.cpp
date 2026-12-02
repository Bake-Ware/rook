#include "remote_app.h"
#include <algorithm>
#include <cstring>

namespace remote {

static const char* NS = "rook-remote";        // the 0.5 firmware's own settings: kept as they are
static const char* NS_BUTTONS = "rook-buttons";
static const char* NS_CORE = "rook-core";     // this firmware's: identity, link key, hub, the update
static const uint32_t FLASH_MS = 1500, MENU_IDLE_MS = 20000;
static const size_t CHUNK = 8192;              // bytes per firmware.write the feed sends (docs/firmware.md)
#ifndef ROOK_TRIAL_S
#define ROOK_TRIAL_S 300                        // a new build's window when no hub set one: the first boot
#endif                                          // after 0.5 pushed it, or remote.update (0.5's five minutes)
static const uint32_t TRIAL = ROOK_TRIAL_S;

static bool is_name(const std::string& n, std::initializer_list<const char*> set) {
    for (auto s : set)
        if (n == s) return true;
    return false;
}

std::string App::name() {
    std::string n = board_.prefs().get(NS, "name");
    return n.empty() ? "remote" : n;
}

// ---- the layout (0.5's rook-buttons/layout: {"pairs": [...], "names": [...]}) ----

void App::load_layout() {
    keys_.clear();
    names_.clear();
    JsonDocument d;
    if (deserializeJson(d, board_.prefs().get(NS_BUTTONS, "layout"))) return;
    for (JsonVariantConst v : d["pairs"].as<JsonArrayConst>()) keys_.push_back(v | "");
    for (JsonVariantConst v : d["names"].as<JsonArrayConst>()) names_.push_back(v | "");
}

void App::save_layout() {
    JsonDocument d;
    JsonArray p = d["pairs"].to<JsonArray>();
    for (auto& s : keys_) p.add(s);
    JsonArray n = d["names"].to<JsonArray>();
    for (auto& s : names_) n.add(s);
    std::string j;
    serializeJson(d, j);
    board_.prefs().put(NS_BUTTONS, "layout", j);
}

void App::load_targets() {
    targets_.clear();
    std::string s = board_.prefs().get(NS, "targets");
    if (s.empty()) s = "office-tv,living-room-tv,bedroom-tv";      // 0.5's first list
    size_t pos = 0;
    while (pos <= s.size()) {
        size_t c = s.find(',', pos);
        std::string item = s.substr(pos, c == std::string::npos ? std::string::npos : c - pos);
        if (!item.empty()) targets_.push_back(item);
        if (c == std::string::npos) break;
        pos = c + 1;
    }
    target_ = board_.prefs().get_int(NS, "target", 0);
    if (target_ < 0 || target_ >= (int)targets_.size()) target_ = 0;
}

int App::index_of(const std::string& key, bool learn) {
    for (size_t i = 0; i < keys_.size(); i++)
        if (keys_[i] == key) return (int)i;
    if (!learn) return -1;
    keys_.push_back(key);
    save_layout();
    return (int)keys_.size() - 1;
}

std::string App::button_name(int i) {
    if (i >= 0 && i < (int)names_.size() && !names_[i].empty()) return names_[i];
    return "b" + std::to_string(i + 1);
}

std::vector<std::pair<std::string, std::string>> App::wifi() {
    std::vector<std::pair<std::string, std::string>> out;
    JsonDocument d;
    if (deserializeJson(d, board_.prefs().get(NS, "wifi"))) return out;
    for (JsonObjectConst n : d.as<JsonArrayConst>()) out.push_back({n["ssid"] | "", n["pass"] | ""});
    return out;
}

void App::wifi_save(const std::vector<std::pair<std::string, std::string>>& nets) {
    JsonDocument d;
    JsonArray a = d.to<JsonArray>();
    for (auto& n : nets) {
        JsonObject o = a.add<JsonObject>();
        o["ssid"] = n.first;
        o["pass"] = n.second;
    }
    std::string j;
    serializeJson(d, j);
    board_.prefs().put(NS, "wifi", j);
    board_.wifi_changed();
}

// ---- the screen -----------------------------------------------------------------

std::vector<std::string> App::wrap(const std::string& text) {
    int w = board_.canvas().columns();
    std::vector<std::string> out;
    size_t pos = 0;
    while (pos <= text.size()) {
        size_t nl = text.find('\n', pos);
        std::string line = text.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
        if (line.empty()) out.push_back("");
        while (!line.empty()) {
            if ((int)line.size() <= w) {
                out.push_back(line);
                break;
            }
            size_t cut = line.rfind(' ', (size_t)w);
            if (cut == std::string::npos || cut == 0) cut = (size_t)w;
            out.push_back(line.substr(0, cut));
            line = line.substr(cut);
            while (!line.empty() && line[0] == ' ') line.erase(0, 1);
        }
        if (nl == std::string::npos) break;
        pos = nl + 1;
    }
    return out;
}

void App::draw() {
    std::lock_guard<std::recursive_mutex> g(mu_);
    std::vector<std::string> lines;
    int hl = -1, rows = board_.canvas().rows();
    if (!flash_.empty()) {
        lines = wrap(flash_);
    } else if (mode_ == ASK) {
        lines = wrap(prompt_);
        lines.push_back("");
        int first = (int)lines.size();
        for (auto& o : options_) lines.push_back(o.substr(0, (size_t)board_.canvas().columns()));
        hl = first + choice_;
        if (hl >= rows) {                                  // keep the chosen option on the screen
            int drop = hl - rows + 1;
            lines.erase(lines.begin(), lines.begin() + drop);
            hl -= drop;
        }
    } else if (mode_ == MENU) {
        lines.push_back("MENU");
        for (auto& t : targets_) lines.push_back(t);
        lines.push_back("Update");
        hl = 1 + choice_;
        if (hl >= rows) {
            int drop = hl - rows + 1;
            lines.erase(lines.begin(), lines.begin() + drop);
            hl -= drop;
        }
    } else if (mode_ == TEXT) {
        for (size_t i = (size_t)scroll_; i < text_.size(); i++) lines.push_back(text_[i]);
    } else {
        lines = wrap(name());
        lines.push_back("");
        if (learning()) {
            lines.push_back("learn");
            lines.push_back(std::to_string(keys_.size()) + "/" + std::to_string(EXPECTED));
        }
        std::string ws = wstate_;
        lines.push_back(ws == "linked" ? "hub" : ws == "waiting for approval" ? "wait" : ws.substr(0, 5));
        lines.push_back(ws == "linked" ? "ok" : "--");
        std::string ssid = board_.wifi_ssid();
        lines.push_back("wifi");
        lines.push_back(ssid.empty() ? "--" : std::to_string(board_.wifi_rssi()));
        if (!targets_.empty()) {
            lines.push_back("");
            for (auto& l : wrap(targets_[(size_t)target_])) lines.push_back(l);
        }
        if (up_state_ != "idle") {
            lines.push_back("");
            lines.push_back(up_state_ == "receiving" || up_state_ == "downloading"
                                ? std::to_string(up_size_ ? (int)(up_got_ * 100 / up_size_) : 0) + "%"
                                : up_state_.substr(0, 5));
        }
    }
    if ((int)lines.size() > rows) lines.resize((size_t)rows);
    board_.canvas().draw(lines, hl);
}

std::string App::screen() {
    std::lock_guard<std::recursive_mutex> g(mu_);
    if (!flash_.empty()) return flash_;
    if (mode_ == ASK) {
        std::string s = prompt_;
        for (size_t i = 0; i < options_.size(); i++) s += std::string("\n") + ((int)i == choice_ ? "> " : "  ") + options_[i];
        return s;
    }
    if (mode_ == MENU) return "menu";
    if (mode_ == TEXT) {
        std::string s;
        for (auto& l : text_) s += (s.empty() ? "" : "\n") + l;
        return s;
    }
    return "status";
}

void App::show_text(const std::string& text, int seconds) {
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        if (text.empty()) {
            mode_ = STATUS;
            text_.clear();
        } else {
            mode_ = TEXT;
            text_ = wrap(text);
            scroll_ = 0;
            text_until_ = seconds > 0 ? board_.ms() + (uint64_t)seconds * 1000 : 0;
        }
    }
    draw();
}

void App::flash(const std::string& text) {
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        flash_ = text;
        flash_until_ = board_.ms() + FLASH_MS;
    }
    draw();
}

void App::open_menu() {
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        mode_ = MENU;
        choice_ = target_;
        menu_until_ = board_.ms() + MENU_IDLE_MS;
    }
    draw();
}

void App::menu_pick() {
    std::string said;
    bool ask = false;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        mode_ = STATUS;
        if (choice_ < (int)targets_.size()) {
            target_ = choice_;
            board_.prefs().put_int(NS, "target", target_);
            said = targets_[(size_t)target_];
        } else {
            ask = true;
            said = "asking\nfor\nupdate";
        }
    }
    flash(said);
    if (ask) {
        // The device asks its hub for the build it should run (docs/firmware.md): the hub's
        // firmware feed answers by sending it, when it wants another.
        JsonDocument p;
        p["kind"] = board_.kind();
        p["version"] = board_.version();
        asked_ = true;
        if (!worker_.emit("firmware.ask", p.as<JsonVariantConst>())) flash("no hub");
    }
}

void App::worker_state(const std::string& s) {
    bool linked;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        linked = s == "linked" && wstate_ != "linked";
        wstate_ = s;
    }
    draw();
    if (linked) {
        // Linked: the device asks its hub which build it should run (docs/firmware.md). The
        // hub's firmware feed answers by sending it, when it wants another.
        JsonDocument p;
        p["kind"] = board_.kind();
        p["version"] = board_.version();
        worker_.emit("firmware.ask", p.as<JsonVariantConst>());
    }
}

// ---- buttons ----------------------------------------------------------------------

void App::held(const std::vector<std::string>& keys) {
    std::lock_guard<std::recursive_mutex> g(mu_);
    held_ = keys;
}

void App::press(const Press& p) {
    Event e;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        int i;
        if (!p.name.empty()) {
            i = -1;
            for (int k = 0; k < (int)keys_.size(); k++)
                if (button_name(k) == p.name) i = k;
            e.name = p.name;
            e.key = i >= 0 ? keys_[(size_t)i] : "";
        } else {
            // Once every button is known, anything else on the lines is noise: never a new button.
            i = index_of(p.key, learning());
            if (i < 0) return;
            e.name = button_name(i);
            e.key = p.key;
        }
        e.seq = ++seq_;
        e.index = i;
        e.action = p.action;
        e.held_ms = p.held_ms;
        e.at = board_.ms();
        recent_.push_back(e);
        while (recent_.size() > 16) recent_.pop_front();
    }
    board_.log("button " + e.name + " " + e.action);
    if (asking_) {
        std::lock_guard<std::recursive_mutex> g(mu_);
        // Named buttons step through the options and pick; otherwise tap = next, hold = pick.
        if (is_name(e.name, {"up", "left", "prev"})) choice_ = (choice_ + (int)options_.size() - 1) % (int)options_.size();
        else if (is_name(e.name, {"down", "right", "next"})) choice_ = (choice_ + 1) % (int)options_.size();
        else if (is_name(e.name, {"ok", "select", "center", "enter"}) || e.action == "long") answer_ = choice_;
        else choice_ = (choice_ + 1) % (int)options_.size();
        draw();
        return;
    }
    Mode mode;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        mode = mode_;
    }
    if (mode == MENU) {
        if (e.action != "press") return;
        std::lock_guard<std::recursive_mutex> g(mu_);
        int n = (int)targets_.size() + 1;
        menu_until_ = board_.ms() + MENU_IDLE_MS;
        if (e.name == "up") choice_ = (choice_ + n - 1) % n;
        else if (e.name == "down") choice_ = (choice_ + 1) % n;
        else if (e.name == "ok") menu_pick();
        else if (is_name(e.name, {"back", "input", "home"})) mode_ = STATUS;
        draw();
        return;
    }
    // A text too long for the screen: up and down read it, back puts it away.
    if (mode == TEXT && e.action == "press" && is_name(e.name, {"up", "down", "back"})) {
        std::lock_guard<std::recursive_mutex> g(mu_);
        int rows = board_.canvas().rows();
        if ((int)text_.size() > rows) {
            if (e.name == "back") mode_ = STATUS;
            else scroll_ = std::max(0, std::min((int)text_.size() - rows, scroll_ + (e.name == "up" ? -4 : 4)));
            draw();
            return;
        }
    }
    if (e.name == "input" && !learning()) {
        if (e.action == "press") open_menu();
        return;
    }
    if (learning()) flash(e.name + "\n=\n" + e.key);
    else flash(e.name + (e.action == "long" ? "\n(hold)" : ""));
    JsonDocument d;
    d["button"] = e.name;
    d["action"] = e.action;
    d["index"] = e.index;
    d["held_ms"] = e.held_ms;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        if (!targets_.empty()) d["target"] = targets_[(size_t)target_];
    }
    worker_.emit("remote.button", d.as<JsonVariantConst>());
}

// ---- the firmware update (U3, U5; docs/firmware.md) --------------------------------

void App::fill_update(JsonObject o) {
    std::lock_guard<std::recursive_mutex> g(mu_);
    o["state"] = up_state_;
    if (!up_error_.empty()) o["error"] = up_error_;
    if (up_state_ == "receiving" || up_state_ == "downloading") {
        o["percent"] = up_size_ ? (int)(up_got_ * 100 / up_size_) : 0;
        o["offset"] = up_got_;
    }
    o["trial"] = trial_;
    o["slot"] = board_.slots().running();
    o["room"] = board_.slots().room();
}

void App::update_failed(const std::string& err) {
    board_.slots().abort();
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        up_state_ = "failed";
        up_error_ = err;
    }
    board_.log("update: " + err);
    flash("update\nfailed");
}

bool App::update_begin(size_t size, const std::string& sha, const std::string& version, uint32_t trial,
                       std::string& err) {
    std::lock_guard<std::recursive_mutex> g(mu_);
    if (!rc::unhex(sha, up_sha_, 32)) { err = "sha256 is the build's SHA-256, 64 hex characters"; return false; }
    if (up_state_ == "receiving" || up_state_ == "downloading") board_.slots().abort();   // a new one replaces it
    if (!board_.slots().begin(size, err)) {
        up_state_ = "failed";
        up_error_ = err;
        return false;
    }
    up_hash_ = rc::Sha256();
    up_size_ = size;
    up_got_ = 0;
    up_version_ = version;
    up_trial_ = trial ? trial : TRIAL;
    up_error_.clear();
    up_state_ = "receiving";
    return true;
}

bool App::update_write(const uint8_t* data, size_t n, std::string& err) {
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        if (up_got_ + n > up_size_) { err = "more bytes than firmware.begin said"; return false; }
        if (!board_.slots().write(data, n, err)) return false;
        up_hash_.update(data, n);
        up_got_ += n;
    }
    draw();
    return true;
}

bool App::update_finish(std::string& err) {
    std::lock_guard<std::recursive_mutex> g(mu_);
    if (up_got_ != up_size_) {
        err = "only " + std::to_string(up_got_) + " of " + std::to_string(up_size_) + " bytes arrived";
        return false;
    }
    uint8_t got[32];
    up_hash_.final(got);
    if (memcmp(got, up_sha_, 32) != 0) {
        err = "the build's SHA-256 is " + rc::hex(got, 32) + ", not the one given";
        return false;
    }
    if (!board_.slots().finish(err)) return false;
    // The window the new build has to reach a Rook Core hub, set by the hub (U3).
    board_.prefs().put_int(NS_CORE, "trial_s", (int)up_trial_);
    board_.prefs().put(NS_CORE, "trial_from", board_.version());
    up_state_ = "restarting";
    restart_at_ = board_.ms() + 2000;                   // the reply and the log line go out first
    return true;
}

void App::pull(std::string url, std::string sha) {
    // remote.update {url, sha256}, as 0.5's: the remote fetches the build itself.
    std::string err;
    long started = -1;
    bool ok = rc::http_get(board_.dialer(), url, [&](const uint8_t* p, size_t n, long total) {
        if (started < 0) {
            if (total <= 0) { err = "the server gave no length for the file"; return false; }
            std::lock_guard<std::recursive_mutex> g(mu_);
            if (!update_begin((size_t)total, sha, "", TRIAL, err)) return false;
            up_state_ = "downloading";
            started = total;
        }
        return update_write(p, n, err);
    }, err);
    if (ok && started < 0) err = "the file was empty";
    if (!ok || started < 0 || !update_finish(err)) update_failed(err.empty() ? "the download failed" : err);
}

void App::reached() {
    std::lock_guard<std::recursive_mutex> g(mu_);
    if (!trial_) return;
    trial_ = false;
    board_.slots().keep();
    board_.prefs().erase(NS_CORE, "trial_s");
    board_.log("update: this build reached the hub; kept");
}

// ---- caps ---------------------------------------------------------------------------

void App::fill_state(JsonObject r) {
    std::lock_guard<std::recursive_mutex> g(mu_);
    r["name"] = name();
    r["version"] = board_.version();
    r["kind"] = board_.kind();
    r["mode"] = mode_ == MENU ? "menu" : "remote";
    r["target"] = targets_.empty() ? "" : targets_[(size_t)target_];
    JsonArray tg = r["targets"].to<JsonArray>();
    for (auto& t : targets_) tg.add(t);
    JsonArray bs = r["buttons"].to<JsonArray>();
    for (int i = 0; i < (int)keys_.size(); i++) {
        JsonObject b = bs.add<JsonObject>();
        b["index"] = i;
        b["name"] = button_name(i);
        b["lines"] = keys_[(size_t)i];
    }
    if (learning())
        r["learning"] = "press the remaining buttons once each, in reading order (" + std::to_string(keys_.size()) +
                        "/" + std::to_string(EXPECTED) + " known)";
    JsonArray h = r["held"].to<JsonArray>();
    for (auto& k : held_) {
        int i = index_of(k, false);
        if (i >= 0) h.add(button_name(i));
    }
    JsonArray last = r["last"].to<JsonArray>();
    uint64_t now = board_.ms();
    for (auto it = recent_.rbegin(); it != recent_.rend() && last.size() < 5; ++it) {
        JsonObject o = last.add<JsonObject>();
        o["button"] = it->name;
        o["action"] = it->action;
        o["held_ms"] = it->held_ms;
        o["age_s"] = (now - it->at) / 1000;
    }
    r["screen"] = screen();
    r["wifi"]["ssid"] = board_.wifi_ssid();
    r["wifi"]["rssi"] = board_.wifi_rssi();
    r["wifi"]["ip"] = board_.ip();
    fill_update(r["update"].to<JsonObject>());
    r["heap"] = board_.heap();
    r["hub_contact"] = worker_.linked();
    r["events_sent"] = worker_.events_sent();
    r["uptime_s"] = board_.ms() / 1000;
}

void App::begin() {
    load_layout();
    load_targets();
    if (board_.slots().trial()) {
        int s = board_.prefs().get_int(NS_CORE, "trial_s", (int)TRIAL);
        trial_ = true;
        trial_until_ = board_.ms() + (uint64_t)(s > 0 ? (uint32_t)s : TRIAL) * 1000;
        board_.log("update: this build is on trial; it is kept once a Rook Core hub answers");
    }
    rc::Worker& w = worker_;

    w.cap("remote.state",
          "The remote's buttons (names, which are held), the last presses, the device its buttons are for "
          "(target, of targets), its mode, what the screen shows, Wi-Fi and hub status, free memory and the "
          "firmware update's state.",
          R"({"type":"object","properties":{}})", [this](rc::Call& c) {
              fill_state(c.result.to<JsonObject>());
              return true;
          });

    w.cap("remote.display",
          "Show text on the remote's screen (held upright, 16 lines of 5 characters; newlines split lines, long "
          "lines wrap). seconds > 0 goes back to the status screen after that long; 0 keeps it until replaced.",
          R"({"type":"object","required":["text"],"properties":{"text":{"type":"string"},"seconds":{"type":"integer","minimum":0}}})",
          [this](rc::Call& c) {
              show_text(c.args["text"] | "", c.args["seconds"] | 0);
              c.result["screen"] = screen();
              return true;
          });

    w.cap("remote.ask",
          "Ask the person holding the remote a question and wait for their answer: they step through the "
          "options with the navigation buttons and pick one with OK. Answers {choice, index, button}, or "
          "{timeout true} when nobody answered in time (timeout seconds, default 60; 0 waits as long as it takes).",
          R"({"type":"object","required":["prompt"],"properties":{"prompt":{"type":"string"},"options":{"type":"array","items":{"type":"string"},"description":"The choices; blank: Yes and No."},"timeout":{"type":"integer","minimum":0}}})",
          [this](rc::Call& c) {
              std::vector<std::string> opts;
              for (JsonVariantConst o : c.args["options"].as<JsonArrayConst>()) opts.push_back(o | "");
              if (opts.empty()) opts = {"Yes", "No"};
              bool expected = false;
              if (!asking_.compare_exchange_strong(expected, true)) {
                  c.message = "The remote is already asking something.";
                  c.next = "Wait for that answer (remote.state shows the screen), then ask again.";
                  return false;
              }
              {
                  std::lock_guard<std::recursive_mutex> g(mu_);
                  prompt_ = c.args["prompt"] | "";
                  options_ = opts;
                  choice_ = 0;
                  answer_ = -1;
                  mode_ = ASK;
              }
              draw();
              int timeout = c.args["timeout"] | 60;
              uint64_t until = board_.ms() + (uint64_t)timeout * 1000;
              while (answer_ < 0 && !c.stopped() && (timeout == 0 || board_.ms() < until)) board_.sleep(20);
              int ans = answer_;
              uint32_t last_seq;
              std::string button;
              {
                  std::lock_guard<std::recursive_mutex> g(mu_);
                  mode_ = STATUS;
                  if (!recent_.empty()) button = recent_.back().name;
                  last_seq = seq_;
              }
              (void)last_seq;
              asking_ = false;
              if (ans < 0) {
                  c.result["timeout"] = true;
                  flash("(no\nanswer)");
                  return true;
              }
              c.result["choice"] = opts[(size_t)ans];
              c.result["index"] = ans;
              if (!button.empty()) c.result["button"] = button;
              flash(opts[(size_t)ans]);
              return true;
          });

    w.cap("remote.wait",
          "Wait for the next button press on the remote. Answers {button, action, held_ms, index}, or {timeout "
          "true} (timeout seconds, default 30; 0 waits as long as it takes). buttons narrows it to those names.",
          R"({"type":"object","properties":{"timeout":{"type":"integer","minimum":0},"buttons":{"type":"array","items":{"type":"string"}}}})",
          [this](rc::Call& c) {
              std::vector<std::string> only;
              for (JsonVariantConst b : c.args["buttons"].as<JsonArrayConst>()) only.push_back(b | "");
              uint32_t start;
              {
                  std::lock_guard<std::recursive_mutex> g(mu_);
                  start = seq_;
              }
              int timeout = c.args["timeout"] | 30;
              uint64_t until = board_.ms() + (uint64_t)timeout * 1000;
              while (!c.stopped() && (timeout == 0 || board_.ms() < until)) {
                  {
                      std::lock_guard<std::recursive_mutex> g(mu_);
                      for (auto& e : recent_) {
                          if (e.seq <= start) continue;
                          if (!only.empty() && std::find(only.begin(), only.end(), e.name) == only.end()) continue;
                          c.result["button"] = e.name;
                          c.result["action"] = e.action;
                          c.result["held_ms"] = e.held_ms;
                          c.result["index"] = e.index;
                          return true;
                      }
                  }
                  board_.sleep(20);
              }
              c.result["timeout"] = true;
              return true;
          });

    w.cap("remote.map",
          "Name the buttons and the devices. names lists one name per button, in the order remote.state lists "
          "them; blank keeps the current names. targets lists the devices the remote's own menu offers (its "
          "input button opens it); the one picked there rides every remote.button event as target.",
          R"({"type":"object","properties":{"names":{"type":"array","items":{"type":"string"}},"targets":{"type":"array","items":{"type":"string"}}}})",
          [this](rc::Call& c) {
              std::lock_guard<std::recursive_mutex> g(mu_);
              JsonArrayConst n = c.args["names"].as<JsonArrayConst>();
              if (!n.isNull() && n.size()) {
                  std::vector<std::string> names;
                  for (size_t i = 0; i < n.size(); i++) {
                      std::string s = n[i] | "";
                      names.push_back(s.empty() ? button_name((int)i) : s);
                  }
                  names_ = names;
                  save_layout();
              }
              JsonArrayConst tg = c.args["targets"].as<JsonArrayConst>();
              if (!tg.isNull() && tg.size()) {
                  std::string was = targets_.empty() ? "" : targets_[(size_t)target_], joined;
                  for (JsonVariantConst v : tg) {
                      std::string t = v | "";
                      if (t.empty() || t.find(',') != std::string::npos) continue;
                      joined += (joined.empty() ? "" : ",") + t;
                  }
                  board_.prefs().put(NS, "targets", joined);
                  load_targets();
                  target_ = 0;
                  for (int k = 0; k < (int)targets_.size(); k++)
                      if (targets_[(size_t)k] == was) target_ = k;     // the chosen one stays chosen
                  board_.prefs().put_int(NS, "target", target_);
              }
              JsonArray bs = c.result["buttons"].to<JsonArray>();
              for (int i = 0; i < (int)keys_.size(); i++) bs.add(button_name(i));
              JsonArray to = c.result["targets"].to<JsonArray>();
              for (auto& t : targets_) to.add(t);
              c.result["target"] = targets_.empty() ? "" : targets_[(size_t)target_];
              draw();
              return true;
          });

    w.cap("remote.wifi",
          "The Wi-Fi networks the remote knows. Blank lists their names and the one in use. action add saves "
          "ssid with password, kept on the device and used when the network in use is out of reach; forget drops ssid.",
          R"({"type":"object","properties":{"action":{"type":"string","enum":["list","add","forget"]},"ssid":{"type":"string"},"password":{"type":"string"}}})",
          [this](rc::Call& c) {
              std::string action = c.args["action"] | "list", ssid = c.args["ssid"] | "";
              if (action == "add" || action == "forget") {
                  if (ssid.empty()) {
                      c.message = "ssid is needed to " + action + " a network.";
                      c.next = "Call remote.wifi again with ssid (and password, to add one).";
                      return false;
                  }
                  auto nets = wifi();
                  std::vector<std::pair<std::string, std::string>> now;
                  if (action == "add") now.push_back({ssid, c.args["password"] | ""});
                  for (auto& n : nets)
                      if (n.first != ssid) now.push_back(n);
                  wifi_save(now);
              }
              JsonArray saved = c.result["saved"].to<JsonArray>();
              for (auto& n : wifi()) saved.add(n.first);
              c.result["in_use"] = board_.wifi_ssid();
              c.result["rssi"] = board_.wifi_rssi();
              return true;
          });

    w.cap("remote.update",
          "Update the remote's firmware over the air from a URL, as 0.5's remote.update did. url is where the build "
          "is (http or https, reachable from the remote's network) and sha256 its SHA-256 in hex; the remote "
          "downloads it into its spare slot, checks the hash, answers started and restarts into it. The new build "
          "has its trial window (five minutes unless the build says otherwise) to reach a Rook Core hub, or the "
          "remote goes back to the build before. Blank answers the running version and the update's state.",
          R"({"type":"object","properties":{"url":{"type":"string"},"sha256":{"type":"string"}}})",
          [this](rc::Call& c) {
              std::string url = c.args["url"] | "", sha = c.args["sha256"] | "";
              if (!url.empty()) {
                  uint8_t check[32];
                  if (!rc::unhex(sha, check, 32)) {
                      c.message = "sha256 is the build's SHA-256, 64 hex characters.";
                      c.next = "Give url and sha256 together.";
                      return false;
                  }
                  {
                      std::lock_guard<std::recursive_mutex> g(mu_);
                      up_state_ = "downloading";
                      up_got_ = 0;
                      up_size_ = 0;
                      up_error_.clear();
                  }
                  worker_.changed();
                  board_.spawn([this, url, sha]() { pull(url, sha); });
                  c.result["started"] = true;
              }
              c.result["version"] = board_.version();
              fill_update(c.result.as<JsonObject>());
              return true;
          });

    // The firmware feed's side (docs/firmware.md): the hub sends a build in pieces over the link.
    w.cap("firmware.status",
          "This device's kind and running version, the update's state, its firmware slots, the size of piece "
          "firmware.write takes (chunk), and asked: whether a person asked for an update from its menu since the last look.",
          R"({"type":"object","properties":{}})", [this](rc::Call& c) {
              c.result["kind"] = board_.kind();
              c.result["version"] = board_.version();
              c.result["chunk"] = CHUNK;
              c.result["asked"] = asked_.exchange(false);   // a person asked from the menu since the last look
              fill_update(c.result.as<JsonObject>());
              return true;
          });

    w.cap("firmware.begin",
          "Start taking a build into the spare slot: its version, size in bytes and SHA-256 (hex), and trial, the "
          "seconds the new build has to reach a Rook Core hub before the device goes back to this one (default 300).",
          R"({"type":"object","required":["size","sha256"],"properties":{"version":{"type":"string"},"size":{"type":"integer","minimum":1},"sha256":{"type":"string"},"trial":{"type":"integer","minimum":0}}})",
          [this](rc::Call& c) {
              std::string err;
              if (!update_begin((size_t)(c.args["size"] | 0), c.args["sha256"] | "", c.args["version"] | "",
                                (uint32_t)(c.args["trial"] | TRIAL), err)) {
                  c.message = "The update could not start: " + err + ".";
                  c.next = "firmware.status shows the spare slot's room; send a build that fits.";
                  return false;
              }
              c.result["chunk"] = CHUNK;
              c.result["offset"] = 0;
              return true;
          });

    w.cap("firmware.write",
          "The next piece of the build firmware.begin started: offset (bytes taken so far) and data (base64).",
          R"({"type":"object","required":["offset","data"],"properties":{"offset":{"type":"integer","minimum":0},"data":{"type":"string"}}})",
          [this](rc::Call& c) {
              size_t at = (size_t)(c.args["offset"] | (int64_t)0);
              std::string raw, err;
              {
                  std::lock_guard<std::recursive_mutex> g(mu_);
                  if (up_state_ != "receiving") {
                      c.message = "No update is being taken (state " + up_state_ + ").";
                      c.next = "Call firmware.begin first.";
                      return false;
                  }
                  if (at != up_got_) {
                      c.message = "This piece starts at " + std::to_string(at) + "; the next byte is " +
                                  std::to_string(up_got_) + ".";
                      c.next = "Send the piece that starts at " + std::to_string(up_got_) + ".";
                      c.result["offset"] = up_got_;
                      return false;
                  }
              }
              if (!rc::unb64(c.args["data"] | "", raw)) {
                  c.message = "data is not base64.";
                  c.next = "Send the piece as standard base64 with padding.";
                  return false;
              }
              if (!update_write((const uint8_t*)raw.data(), raw.size(), err)) {
                  update_failed(err);
                  c.message = "The piece could not be written: " + err + ".";
                  c.next = "Start again with firmware.begin.";
                  return false;
              }
              std::lock_guard<std::recursive_mutex> g(mu_);
              c.result["offset"] = up_got_;
              return true;
          });

    w.cap("firmware.finish",
          "Check the build firmware.begin and firmware.write sent against its SHA-256, boot it next, and restart "
          "into it. It is on trial until it reaches a Rook Core hub.",
          R"({"type":"object","properties":{}})", [this](rc::Call& c) {
              std::string err;
              if (!update_finish(err)) {
                  update_failed(err);
                  c.message = "The build was not taken: " + err + ".";
                  c.next = "Send it again from firmware.begin.";
                  return false;
              }
              c.result["restarting"] = true;
              c.result["version"] = up_version_;
              return true;
          });
    draw();
}

void App::tick() {
    uint64_t now = board_.ms();
    bool redraw = false, back = false, restart = false;
    {
        std::lock_guard<std::recursive_mutex> g(mu_);
        if (!flash_.empty() && now >= flash_until_) {
            flash_.clear();
            redraw = true;
        }
        if (mode_ == TEXT && text_until_ && now >= text_until_) {
            mode_ = STATUS;
            text_until_ = 0;
            redraw = true;
        }
        if (mode_ == MENU && now >= menu_until_) {
            mode_ = STATUS;
            redraw = true;
        }
        if (trial_ && now >= trial_until_) back = true;
        if (restart_at_ && now >= restart_at_) restart = true;
    }
    if (back) {
        board_.log("update: no Rook Core hub answered in the trial window; going back to the build before");
        flash("update\nfailed:\ngoing\nback");
        board_.sleep(1500);
        board_.prefs().erase(NS_CORE, "trial_s");
        board_.slots().back();
    }
    if (restart) {
        board_.log("update: written and checked; restarting into it");
        flash("update\ndone:\nrestart");
        board_.sleep(500);
        board_.restart();
    }
    if (redraw) draw();
}

}  // namespace remote
