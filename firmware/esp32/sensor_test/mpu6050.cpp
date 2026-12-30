#include "mpu6050.h"

#include "i2c_registers.h"

namespace {
constexpr uint8_t kSampleRateDivider = 0x19;
constexpr uint8_t kInterruptEnable = 0x38;
constexpr uint8_t kInterruptStatus = 0x3A;
constexpr uint8_t kAccelXOutHigh = 0x3B;
constexpr uint8_t kPowerManagement = 0x6B;
constexpr uint8_t kWhoAmI = 0x75;

int16_t decodeAxis(const uint8_t *bytes) {
  const uint16_t word = (static_cast<uint16_t>(bytes[0]) << 8) | bytes[1];
  const int32_t signedValue = word >= 0x8000U ? static_cast<int32_t>(word) - 0x10000 : word;
  return static_cast<int16_t>(signedValue);
}
}

bool mpu6050Begin(TwoWire &bus, uint8_t &address, int16_t &observedId) {
  address = 0;
  observedId = -1;
  for (uint8_t candidate = 0x68; candidate <= 0x69; ++candidate) {
    uint8_t id;
    if (readRegisters(bus, candidate, kWhoAmI, &id, 1)) {
      address = candidate;
      observedId = id;
      if (id == kMpu6050WhoAmI) {
        break;
      }
    }
  }
  if (observedId != kMpu6050WhoAmI) {
    return false;
  }

  const uint8_t powerConfig[] = {0x01, 0x00};  // Wake, X gyro PLL, all axes.
  // DLPF enabled, 1000 / (1 + 9) = 100 Hz, gyro +/-1000 dps, accel +/-8 g.
  const uint8_t sampleConfig[] = {9, 3, 0x10, 0x10};
  const uint8_t dataReadyEnable = 1;
  return writeRegisters(bus, address, kPowerManagement, powerConfig, sizeof(powerConfig)) &&
         writeRegisters(bus, address, kSampleRateDivider, sampleConfig, sizeof(sampleConfig)) &&
         writeRegisters(bus, address, kInterruptEnable, &dataReadyEnable, 1);
}

bool mpu6050Read(TwoWire &bus, uint8_t address, Mpu6050Sample &sample, bool &dataReady) {
  dataReady = false;
  uint8_t status;
  if (!readRegisters(bus, address, kInterruptStatus, &status, 1)) {
    return false;
  }
  if ((status & 1U) == 0) {
    return true;
  }

  uint8_t bytes[14];  // Acceleration, temperature, then gyroscope.
  if (!readRegisters(bus, address, kAccelXOutHigh, bytes, sizeof(bytes))) {
    return false;
  }
  sample = {
      decodeAxis(bytes), decodeAxis(bytes + 2), decodeAxis(bytes + 4),
      decodeAxis(bytes + 8), decodeAxis(bytes + 10), decodeAxis(bytes + 12),
  };
  dataReady = true;
  return true;
}
