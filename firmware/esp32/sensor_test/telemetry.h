#pragma once

#include "max30102.h"
#include "mpu6050.h"
#include "ppg_realtime_core.h"

enum class SensorState : uint8_t {
  NotProbed = 0,
  Ready = 1,
  IoError = 2,
  WrongId = 3,
};

struct SensorFrame {
  uint32_t recordMs;
  uint32_t ppgMs;
  uint32_t imuMs;
  SensorState ppgState;
  SensorState imuState;
  bool ppgValid;
  bool imuValid;
  Max30102Sample ppg;
  Mpu6050Sample imu;
};

void telemetryBegin();
enum class BpmCommand : uint8_t { None, Baseline30, Adaptive, Stop };
struct TelemetryRequest {
  bool readRegisters;
  uint8_t ledAmplitude;  // Zero when no LED change was requested.
  BpmCommand bpm;
};

TelemetryRequest telemetryPollCommands();
void telemetryPpgRegisters(const Max30102Registers &registers, bool available);
void telemetryPpgLedError();
void telemetryPpgLedChanged(uint32_t timeMs, uint8_t amplitude);
void telemetryFrame(const SensorFrame &frame);
void telemetryState(uint32_t now, SensorState ppgState, int16_t ppgId,
                    SensorState imuState, uint8_t imuAddress, int16_t imuId,
                    uint32_t ppgOverflows, uint32_t latePolls);
void telemetryBusError();
bool telemetryBpm(const ppg::Event &event);
void telemetryBpmStart(ppg::Tick sampleCutoff, ppg::Mode mode);
void telemetryBpmDiagnostics(ppg::Tick now, uint32_t sampleDrops, uint32_t eventDrops,
                             uint32_t highWater, uint32_t maxWorkUs, uint32_t workerStackFree,
                             uint32_t freeHeap, uint32_t minFreeHeap, uint32_t largestInternalBlock,
                             uint32_t loopStackFree, uint32_t maxScoreUs, uint32_t evaluations);

struct PpgDiagnostics {
  uint32_t alcEvents;
  uint32_t powerEvents;
  uint32_t ppgIoErrors;
  uint32_t imuIoErrors;
  uint32_t maxReadGapUs;
  uint8_t statusBits;  // All bits observed since the last diagnostic line.
  uint8_t maxPending;
  Max30102FifoStatus fifo;
};

bool telemetryPpgDiagnostics(uint32_t now, const PpgDiagnostics &diagnostics);
#ifdef PPG_BRIDGE_DIAGNOSTICS
void telemetryPpgI2cError(uint32_t now, const char *operation);
void telemetryPpgI2cRecovered(uint32_t now);
#endif
