#include <Wire.h>

#include "app_sensors.h"
#include "max30102.h"
#include "ppg_runtime.h"
#include "telemetry.h"

namespace {
constexpr int kSdaPin = SDA;
constexpr int kSclPin = SCL;
constexpr uint32_t kI2cClockHz = 100000;
constexpr uint16_t kI2cTimeoutMs = 25;
constexpr uint8_t kBpmLedD3 = 0x30;
bool busReady = false;

void handleBpmCommand(BpmCommand command) {
  ppgRuntimeStop();
  if (command == BpmCommand::Stop) {
    return;
  }
  Max30102Registers registers{};
  if (!busReady || !sensorsSetPpgLedAmplitude(Wire, kBpmLedD3) ||
      !max30102ReadConfig(Wire, registers) ||
      registers.partId != kMax30102PartId || registers.fifoConfig != 0x00 ||
      registers.modeConfig != 0x03 || registers.spo2Config != 0x27 ||
      registers.redLed != kBpmLedD3 || registers.irLed != kBpmLedD3) {
    telemetryPpgLedError();
    return;
  }
  telemetryPpgRegisters(registers, true);
  if (!ppgRuntimeStart(command == BpmCommand::Baseline30 ? ppg::Mode::Baseline30 : ppg::Mode::Adaptive)) {
    telemetryPpgLedError();
  }
}
}

void setup() {
  telemetryBegin();
  ppgRuntimeBegin();
  Wire.setTimeOut(kI2cTimeoutMs);
  busReady = Wire.setBufferSize(kMax30102FifoDepth * 6) >= kMax30102FifoDepth * 6 &&
             Wire.begin(kSdaPin, kSclPin, kI2cClockHz);
  if (busReady) {
    sensorsBegin();
  }
}

void loop() {
  const TelemetryRequest request = telemetryPollCommands();
  if (request.ledAmplitude) {
    ppgRuntimeStop();
  }
  if (request.bpm != BpmCommand::None) {
    handleBpmCommand(request.bpm);
  }
  if (request.ledAmplitude && (!busReady || !sensorsSetPpgLedAmplitude(Wire, request.ledAmplitude))) {
    telemetryPpgLedError();
  } else if (request.readRegisters || request.ledAmplitude) {
    Max30102Registers registers{};
    const bool available = busReady && max30102ReadConfig(Wire, registers);
    if (request.ledAmplitude && available &&
        registers.redLed == request.ledAmplitude && registers.irLed == request.ledAmplitude) {
      // This board tick is after both LED registers have been verified.
      telemetryPpgLedChanged(millis(), request.ledAmplitude);
    }
    telemetryPpgRegisters(registers, available);
  }
  if (busReady) {
    sensorsPoll(Wire);
    ppgRuntimePoll();
    delay(1);
  } else {
    telemetryBusError();
    delay(1000);
  }
}
