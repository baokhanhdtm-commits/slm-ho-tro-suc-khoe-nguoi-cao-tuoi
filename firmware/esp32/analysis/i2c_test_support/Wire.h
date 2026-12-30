#pragma once

#include <cstddef>
#include <cstdint>

class TwoWire {
 public:
  bool queue = true;
  uint8_t status = 0;
  size_t bytes = 0;
  int requests = 0;

  void beginTransmission(uint8_t) {}
  size_t write(uint8_t) { return queue ? 1 : 0; }
  size_t write(const uint8_t *, size_t count) { return queue ? count : 0; }
  uint8_t endTransmission(bool) { return status; }
  size_t requestFrom(uint8_t, size_t, bool) { ++requests; return bytes; }
  int read() { return 0x77; }
};
