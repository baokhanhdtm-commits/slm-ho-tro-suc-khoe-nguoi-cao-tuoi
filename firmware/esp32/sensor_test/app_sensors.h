#pragma once

#include <cstdint>

class TwoWire;

void sensorsBegin();
void sensorsPoll(TwoWire &bus);
bool sensorsSetPpgLedAmplitude(TwoWire &bus, uint8_t amplitude);
