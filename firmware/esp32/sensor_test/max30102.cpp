#include "max30102.h"

#include "i2c_registers.h"

namespace {
constexpr uint8_t kAddress = 0x57;
constexpr uint8_t kInterruptStatus1 = 0x00;
constexpr uint8_t kInterruptEnable1 = 0x02;
constexpr uint8_t kFifoWritePointer = 0x04;
constexpr uint8_t kFifoData = 0x07;
constexpr uint8_t kFifoConfig = 0x08;
constexpr uint8_t kMode = 0x09;
constexpr uint8_t kSpo2Config = 0x0A;
constexpr uint8_t kLed1Current = 0x0C;
constexpr uint8_t kPartId = 0xFF;
constexpr uint8_t kModeReset = 0x40;
constexpr uint8_t kModeShutdown = 0x80;
constexpr uint8_t kModeRedIr = 0x03;
constexpr uint32_t kResetTimeoutMs = 20;

bool writeMode(TwoWire &bus, uint8_t mode) {
  return writeRegisters(bus, kAddress, kMode, &mode, 1);
}

bool clearFifo(TwoWire &bus) {
  const uint8_t pointers[3] = {};
  return writeRegisters(bus, kAddress, kFifoWritePointer, pointers, sizeof(pointers));
}

uint32_t decodeSample(const uint8_t *bytes) {
  return ((static_cast<uint32_t>(bytes[0]) << 16) |
          (static_cast<uint32_t>(bytes[1]) << 8) | bytes[2]) & 0x3FFFFU;
}
}

bool max30102SetLedAmplitude(TwoWire &bus, uint8_t amplitude) {
  const uint8_t currents[] = {amplitude, amplitude};
  uint8_t observed[sizeof(currents)];
  return writeRegisters(bus, kAddress, kLed1Current, currents, sizeof(currents)) &&
         readRegisters(bus, kAddress, kLed1Current, observed, sizeof(observed)) &&
         observed[0] == amplitude && observed[1] == amplitude;
}

bool max30102Begin(TwoWire &bus, int16_t &observedId, uint8_t ledAmplitude, uint8_t &interrupts) {
  observedId = -1;
  uint8_t value;
  if (!readRegisters(bus, kAddress, kPartId, &value, 1)) {
    return false;
  }
  observedId = value;
  if (value != kMax30102PartId ||
      !readRegisters(bus, kAddress, kInterruptStatus1, &interrupts, 1) ||
      !writeMode(bus, kModeReset)) {
    return false;
  }

  const uint32_t resetStarted = millis();
  do {
    if (millis() - resetStarted >= kResetTimeoutMs ||
        !readRegisters(bus, kAddress, kMode, &value, 1)) {
      return false;
    }
    if (value & kModeReset) {
      delay(1);
    }
  } while (value & kModeReset);

  const uint8_t fifoConfig = 0;  // No averaging or rollover.
  const uint8_t spo2Config = 0x27;  // 4096 nA, 100 Hz, 411 us and 18-bit ADC.
  const uint8_t interruptEnable = kMax30102AlcOverflow;
  return writeRegisters(bus, kAddress, kFifoConfig, &fifoConfig, 1) &&
         writeRegisters(bus, kAddress, kSpo2Config, &spo2Config, 1) &&
         writeRegisters(bus, kAddress, kInterruptEnable1, &interruptEnable, 1) &&
         max30102SetLedAmplitude(bus, ledAmplitude) &&
         clearFifo(bus) && writeMode(bus, kModeRedIr);
}

bool max30102ReadFifo(TwoWire &bus, Max30102Sample (&samples)[kMax30102FifoDepth],
                      uint8_t &sampleCount, Max30102FifoStatus &status) {
  sampleCount = 0;
  // Latch interrupt flags before FIFO_DATA can clear the status bits. Include
  // the FIFO pointers in the same I2C transaction as the previous poll.
  uint8_t snapshot[7];
  if (!readRegisters(bus, kAddress, kInterruptStatus1, snapshot, sizeof(snapshot))) {
    return false;
  }
  status.interrupts = snapshot[0];
  status.interruptEnable = snapshot[2];
  status.writePointer = snapshot[4] & 0x1F;
  status.overflow = snapshot[5] & 0x1F;
  status.readPointer = snapshot[6] & 0x1F;
  status.pending = (status.writePointer + kMax30102FifoDepth - status.readPointer) & 0x1F;
  if (status.interrupts & kMax30102PowerReady) {
    return true;  // The application will reinitialize after the power event.
  }

  if (status.overflow != 0) {
    return writeMode(bus, kModeShutdown | kModeRedIr) && clearFifo(bus) &&
           writeMode(bus, kModeRedIr);
  }

  // Equal pointers can also mean a full FIFO. The next dropped sample
  // increments the overflow counter and the next poll flushes that batch.
  const uint8_t pending = status.pending;
  if (pending == 0) {
    return true;
  }

  constexpr size_t kBytesPerPair = 6;
  uint8_t bytes[kMax30102FifoDepth * kBytesPerPair];
  if (!readRegisters(bus, kAddress, kFifoData, bytes, pending * kBytesPerPair)) {
    return false;
  }
  for (uint8_t i = 0; i < pending; ++i) {
    const uint8_t *pair = bytes + i * kBytesPerPair;
    samples[i] = {decodeSample(pair), decodeSample(pair + 3)};
  }
  sampleCount = pending;
  return true;
}

bool max30102ReadConfig(TwoWire &bus, Max30102Registers &registers) {
  uint8_t partId;
  uint8_t configuration[3];  // FIFO_CONFIG, MODE_CONFIG, SPO2_CONFIG.
  uint8_t led[2];
  if (!readRegisters(bus, kAddress, kPartId, &partId, 1) ||
      !readRegisters(bus, kAddress, kFifoConfig, configuration, sizeof(configuration)) ||
      !readRegisters(bus, kAddress, kLed1Current, led, sizeof(led))) {
    return false;
  }
  registers = {partId, configuration[0], configuration[1], configuration[2], led[0], led[1]};
  return true;
}
