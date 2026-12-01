// Stage 1: no microphone or speaker yet.
#include "voice.h"
namespace voice {
void begin(rc::Worker*, void (*)(const char*, ...)) {}
void ready(bool) {}
void button(bool) {}
bool busy() { return false; }
bool mode(led::Mode&) { return false; }
int level() { return 0; }
void heard_chat(const std::string&, const std::string&) {}
void say(const std::string&) {}
void hush() {}
bool tone(int, int, std::string& err) { err = "not in this build"; return false; }
void fill(JsonObject) {}
void set_volume(int) {}
void set_gain(int) {}
void reload() {}
}  // namespace voice
