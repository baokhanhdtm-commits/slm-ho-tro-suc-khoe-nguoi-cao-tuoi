#include "app_sensors.h"

#include <Arduino.h>

#include "telemetry.h"
#ifdef PPG_BRIDGE_DIAGNOSTICS
#include "ppg_runtime.h"
#endif

namespace {
constexpr uint32_t kPollMs = 5;
constexpr uint32_t kRetryMs = 1000;
constexpr uint32_t kStatusMs = 1000;
SensorState ppgState = SensorState::NotProbed;
SensorState imuState = SensorState::NotProbed;
int16_t ppgId = -1;
int16_t imuId = -1;
uint8_t imuAddress = 0;
uint32_t lastPollMs;
uint32_t lastStatusMs;
uint32_t lastPpgAttemptMs;
uint32_t lastImuAttemptMs;
uint32_t lastFifoReadUs;
bool haveFifoReadTime = false;
uint32_t ppgOverflows = 0;
uint32_t latePolls = 0;
uint8_t ppgLedAmplitude = kMax30102DefaultLedAmplitude;
Max30102Sample ppgSamples[kMax30102FifoDepth];
PpgDiagnostics ppgDiagnostics{};

SensorState probeState(bool success, int16_t observed, int16_t expected) {
  if (success) {
    return SensorState::Ready;
  }
  if (observed >= 0 && observed != expected) {
    return SensorState::WrongId;
  }
  return SensorState::IoError;
}

void sendState(uint32_t now) {
  lastStatusMs = now;
  telemetryState(now, ppgState, ppgId, imuState, imuAddress, imuId, ppgOverflows, latePolls);
  if (telemetryPpgDiagnostics(now, ppgDiagnostics)) {
    ppgDiagnostics.statusBits = 0;
    ppgDiagnostics.maxPending = 0;
    ppgDiagnostics.maxReadGapUs = 0;
  }
}

void observePpgInterrupts(uint8_t flags) {
  ppgDiagnostics.statusBits |= flags;
  ppgDiagnostics.alcEvents += (flags & kMax30102AlcOverflow) != 0;
  ppgDiagnostics.powerEvents += (flags & kMax30102PowerReady) != 0;
}
}

void sensorsBegin() {
  const uint32_t now = millis();
  lastPollMs = now - kPollMs;
  lastPpgAttemptMs = now - kRetryMs;
  lastImuAttemptMs = now - kRetryMs;
  sendState(now);
}

bool sensorsSetPpgLedAmplitude(TwoWire &bus, uint8_t amplitude) {
  if (ppgState != SensorState::Ready) {
    return false;
  }
  if (!max30102SetLedAmplitude(bus, amplitude)) {
    ++ppgDiagnostics.ppgIoErrors;
    ppgState = SensorState::IoError;
    lastPpgAttemptMs = millis();
#ifdef PPG_BRIDGE_DIAGNOSTICS
    telemetryPpgI2cError(lastPpgAttemptMs, "set_led");
#endif
    sendState(lastPpgAttemptMs);
    return false;
  }
  ppgLedAmplitude = amplitude;
  return true;
}

void sensorsPoll(TwoWire &bus) {
  const uint32_t pollMs = millis();
  const uint32_t elapsed = pollMs - lastPollMs;
  if (elapsed < kPollMs) {
    return;
  }
  lastPollMs = pollMs - elapsed % kPollMs;
  latePolls += elapsed / kPollMs - 1;

  const SensorState oldPpgState = ppgState;
  const SensorState oldImuState = imuState;
  SensorFrame frame{};

  if (imuState == SensorState::Ready) {
    const uint32_t readMs = millis();
    if (!mpu6050Read(bus, imuAddress, frame.imu, frame.imuValid)) {
      ++ppgDiagnostics.imuIoErrors;
      imuState = SensorState::IoError;
      lastImuAttemptMs = millis();
    }
    if (frame.imuValid) {
      frame.imuMs = readMs;
    }
  }

  uint8_t count = 0;
  Max30102FifoStatus fifo{};
  uint32_t fifoReadMs = 0;
  if (ppgState == SensorState::Ready) {
    const uint32_t readUs = micros();
    if (haveFifoReadTime) {
      const uint32_t gap = readUs - lastFifoReadUs;
      if (gap > ppgDiagnostics.maxReadGapUs) {
        ppgDiagnostics.maxReadGapUs = gap;
      }
    }
    lastFifoReadUs = readUs;
    haveFifoReadTime = true;
    fifoReadMs = millis();
    if (!max30102ReadFifo(bus, ppgSamples, count, fifo)) {
      ++ppgDiagnostics.ppgIoErrors;
      ppgState = SensorState::IoError;
      lastPpgAttemptMs = millis();
#ifdef PPG_BRIDGE_DIAGNOSTICS
      telemetryPpgI2cError(lastPpgAttemptMs, "read_fifo");
#endif
    } else if (fifo.interrupts & kMax30102PowerReady) {
      ppgState = SensorState::IoError;
      lastPpgAttemptMs = millis();
    }
    observePpgInterrupts(fifo.interrupts);
    ppgDiagnostics.fifo = fifo;
    if (fifo.pending > ppgDiagnostics.maxPending) {
      ppgDiagnostics.maxPending = fifo.pending;
    }
    if (fifo.overflow != 0) {
      ++ppgOverflows;
#ifdef PPG_BRIDGE_DIAGNOSTICS
      // Clearing a FIFO starts a new PPG segment even when the time gap is short.
      ppgRuntimeSensorState(false);
      ppgRuntimeSensorState(ppgState == SensorState::Ready);
#endif
    }
  }

  frame.recordMs = millis();
  frame.ppgState = ppgState;
  frame.imuState = imuState;
  for (uint8_t i = 0; i < count; ++i) {
    SensorFrame sampleFrame = frame;
    sampleFrame.ppgValid = true;
    sampleFrame.ppg = ppgSamples[i];
    sampleFrame.ppgMs = fifoReadMs - (count - 1U - i) * kMax30102SamplePeriodMs;
    if (i + 1U < count) {
      sampleFrame.imuValid = false;  // Report the IMU once, on the last FIFO row.
      sampleFrame.imuMs = 0;
      sampleFrame.imu = {};
    }
    telemetryFrame(sampleFrame);
  }
  if (count == 0 && frame.imuValid) {
    telemetryFrame(frame);
  }

  if (ppgState != SensorState::Ready &&
      static_cast<uint32_t>(millis()) - lastPpgAttemptMs >= kRetryMs) {
    uint8_t interrupts = 0;
    const bool initialized = max30102Begin(bus, ppgId, ppgLedAmplitude, interrupts);
    observePpgInterrupts(interrupts);
    ppgState = probeState(initialized, ppgId, kMax30102PartId);
    ppgDiagnostics.ppgIoErrors += ppgState == SensorState::IoError;
    lastPpgAttemptMs = millis();
#ifdef PPG_BRIDGE_DIAGNOSTICS
    if (ppgState == SensorState::IoError) {
      telemetryPpgI2cError(lastPpgAttemptMs, "initialize");
    } else if (ppgState == SensorState::Ready && oldPpgState == SensorState::IoError) {
      telemetryPpgI2cRecovered(lastPpgAttemptMs);
    }
#endif
  }
  if (imuState != SensorState::Ready &&
      static_cast<uint32_t>(millis()) - lastImuAttemptMs >= kRetryMs) {
    const bool initialized = mpu6050Begin(bus, imuAddress, imuId);
    imuState = probeState(initialized, imuId, kMpu6050WhoAmI);
    ppgDiagnostics.imuIoErrors += imuState == SensorState::IoError;
    lastImuAttemptMs = millis();
  }

  const uint32_t now = millis();
  if (ppgState != oldPpgState || imuState != oldImuState ||
      fifo.overflow != 0 || now - lastStatusMs >= kStatusMs) {
    sendState(now);
  }
}
