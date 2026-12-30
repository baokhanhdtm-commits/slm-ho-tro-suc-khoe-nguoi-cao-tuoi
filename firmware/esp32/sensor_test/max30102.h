#pragma once

#include <cstddef>
#include <cstdint>

class TwoWire;

constexpr uint8_t kMax30102PartId = 0x15;
constexpr size_t kMax30102FifoDepth = 32;
constexpr uint32_t kMax30102SamplePeriodMs = 10;
constexpr uint8_t kMax30102DefaultLedAmplitude = 0x24;

struct Max30102Sample {
  uint32_t red;
  uint32_t ir;
};

struct Max30102Registers {
  uint8_t partId;
  uint8_t fifoConfig;
  uint8_t modeConfig;
  uint8_t spo2Config;
  uint8_t redLed;
  uint8_t irLed;
};

constexpr uint8_t kMax30102AlcOverflow = 0x20;
constexpr uint8_t kMax30102PowerReady = 0x01;

struct Max30102FifoStatus {
  uint8_t interrupts;
  uint8_t writePointer;
  uint8_t readPointer;
  uint8_t overflow;
  uint8_t pending;
  uint8_t interruptEnable;
};

// observedId is -1 if the identification register could not be read.
bool max30102Begin(TwoWire &bus, int16_t &observedId, uint8_t ledAmplitude, uint8_t &interrupts);
bool max30102SetLedAmplitude(TwoWire &bus, uint8_t amplitude);
bool max30102ReadConfig(TwoWire &bus, Max30102Registers &registers);
bool max30102ReadFifo(TwoWire &bus, Max30102Sample (&samples)[kMax30102FifoDepth],
                      uint8_t &sampleCount, Max30102FifoStatus &status);
