// The mote's voice: the microphone to the hub, the answers to the speaker.
// Press-to-talk as on the other remotes: a press starts it; another press, or
// letting go after holding it, sends. It ends by itself at 30 s (the hub
// hears no more). A press while the mote speaks stops it and listens.
#pragma once
#include <Arduino.h>
#include <ArduinoJson.h>
#include <string>
#include "led.h"
#include "rc_worker.h"

namespace voice {

void begin(rc::Worker* worker, void (*log)(const char*, ...));
void ready(bool on);                       // the worker runs (enrolled)
void button(bool down);                    // the talk button changed
bool busy();                               // recording, sending, fetching or speaking
bool mode(led::Mode& m);                   // what it is doing; false: nothing
int level();                               // while listening, 0-100
void heard_chat(const std::string& who, const std::string& text);     // remote.chat
void say(const std::string& text);
void hush();                               // stop speaking, forget what waits
bool tone(int hz, int ms, std::string& err);
void fill(JsonObject o);
void set_volume(int v);                    // 0-100, kept
void set_gain(int g);                      // 1-32, kept
void reload();                             // the speech server's settings changed

}  // namespace voice
