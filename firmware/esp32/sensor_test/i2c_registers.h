#pragma once

#include <Wire.h>

#ifdef PPG_BRIDGE_DIAGNOSTICS
struct PpgI2cFailure {
  const char *phase = nullptr;
  uint8_t reg = 0;
  uint8_t status = 0;
  size_t expected = 0;
  size_t received = 0;
};

inline PpgI2cFailure ppgI2cFailure;

inline void recordPpgI2cFailure(uint8_t address, uint8_t reg, const char *phase,
                                uint8_t status = 0, size_t expected = 0, size_t received = 0) {
  if (address == 0x57) {
    ppgI2cFailure = {phase, reg, status, expected, received};
  }
}
#endif

inline bool readRegisters(TwoWire &bus, uint8_t address, uint8_t reg,
                          uint8_t *data, size_t count) {
  bus.beginTransmission(address);
  if (bus.write(reg) != 1) {
    bus.endTransmission(true);
#ifdef PPG_BRIDGE_DIAGNOSTICS
    recordPpgI2cFailure(address, reg, "queue_read_register");
#endif
    return false;
  }
  const uint8_t status = bus.endTransmission(false);
  if (status != 0) {
#ifdef PPG_BRIDGE_DIAGNOSTICS
    recordPpgI2cFailure(address, reg, "address_read_register", status);
#endif
    return false;
  }
  const size_t received = bus.requestFrom(address, count, true);
  if (received != count) {
#ifdef PPG_BRIDGE_DIAGNOSTICS
    recordPpgI2cFailure(address, reg, "read_payload", 0, count, received);
#endif
    return false;
  }
  for (size_t i = 0; i < count; ++i) {
    data[i] = static_cast<uint8_t>(bus.read());
  }
  return true;
}

inline bool writeRegisters(TwoWire &bus, uint8_t address, uint8_t reg,
                           const uint8_t *data, size_t count) {
  bus.beginTransmission(address);
  const bool queued = bus.write(reg) == 1 && bus.write(data, count) == count;
  const uint8_t status = bus.endTransmission(true);
#ifdef PPG_BRIDGE_DIAGNOSTICS
  if (!queued || status != 0) {
    recordPpgI2cFailure(address, reg, queued ? "write_payload" : "queue_write", status);
  }
#endif
  return status == 0 && queued;
}
