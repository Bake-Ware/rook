// Colours, for the build whose screen has them (the gamepad's LCD). On the
// one-colour screens every ink is 1: lit. Never 0, 1 or 2 on a colour screen
// (those stay off, lit and turned-over, as the OLED has them).
#pragma once
#include <Arduino.h>

#define INK(r, g, b) ((uint16_t)1)
