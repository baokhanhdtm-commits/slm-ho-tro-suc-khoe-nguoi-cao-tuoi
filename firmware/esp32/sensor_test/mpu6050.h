#pragma once

#include <cstdint>

class TwoWire;

constexpr uint8_t kMpu6050WhoAmI = 0x68;

struct Mpu6050Sample {
  int16_t ax, ay, az;
  int16_t gx, gy, gz;
};

// address is the last responding 7-bit I2C address, or zero if neither replied.
bool mpu6050Begin(TwoWire &bus, uint8_t &address, int16_t &observedId);
bool mpu6050Read(TwoWire &bus, uint8_t address, Mpu6050Sample &sample, bool &dataReady);
