#include "telemetry.h"

#include <Arduino.h>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <esp_system.h>

#include "ppg_runtime.h"
#ifdef PPG_BRIDGE_DIAGNOSTICS
#include "i2c_registers.h"
#endif

namespace {
constexpr unsigned long kSerialBaud = 460800;
constexpr uint32_t kViewIntervalMs = 500;
constexpr float kAccelCountsPerG = 4096.0f;
constexpr float kGyroCountsPerDps = 32.8f;
bool rawMode = false;
uint32_t sequence = 0;
uint32_t serialErrors = 0;
uint32_t lastImuViewMs = 0;
uint32_t lastPpgViewMs = 0;

bool sendLine(const char *line, int length, size_t capacity) {
  // Skip a line when the output queue is full so Serial doesn't delay I2C.
  if (length < 0 || static_cast<size_t>(length) >= capacity ||
      Serial.availableForWrite() < length ||
      Serial.write(reinterpret_cast<const uint8_t *>(line), length) != static_cast<size_t>(length)) {
    ++serialErrors;
    return false;
  }
  return true;
}

void setViewMode() {
  rawMode = false;
  const uint32_t now = millis();
  lastImuViewMs = now - kViewIntervalMs;
  lastPpgViewMs = now - kViewIntervalMs;
  static const char message[] = "MODE,VIEW,2_hz_per_sensor,send_raw_for_csv\r\n";
  sendLine(message, sizeof(message) - 1, sizeof(message));
}

void setRawMode() {
  rawMode = true;
  static const char message[] = "MODE,RAW,send_view_for_slow_output\r\n";
  sendLine(message, sizeof(message) - 1, sizeof(message));
}

void showImu(const SensorFrame &frame) {
  const float ax = frame.imu.ax / kAccelCountsPerG;
  const float ay = frame.imu.ay / kAccelCountsPerG;
  const float az = frame.imu.az / kAccelCountsPerG;
  const float acceleration = std::sqrt(ax * ax + ay * ay + az * az);
  char line[160];
  const int length = std::snprintf(
      line, sizeof(line),
      "MPU6050 %lu ms | Acc(g) X=%+.3f Y=%+.3f Z=%+.3f | |a|=%.3f g"
      " | Gyro(deg/s) X=%+.2f Y=%+.2f Z=%+.2f\r\n",
      static_cast<unsigned long>(frame.imuMs), ax, ay, az, acceleration,
      frame.imu.gx / kGyroCountsPerDps, frame.imu.gy / kGyroCountsPerDps,
      frame.imu.gz / kGyroCountsPerDps);
  sendLine(line, length, sizeof(line));
}

void showPpg(const SensorFrame &frame) {
  char line[80];
  const int length = std::snprintf(
      line, sizeof(line), "MAX30102 %lu ms | Red=%lu IR=%lu\r\n",
      static_cast<unsigned long>(frame.ppgMs), static_cast<unsigned long>(frame.ppg.red),
      static_cast<unsigned long>(frame.ppg.ir));
  sendLine(line, length, sizeof(line));
}
}

void telemetryBegin() {
#if ARDUINO_USB_CDC_ON_BOOT
  Serial.setTxTimeoutMs(0);
#else
  Serial.setTxBufferSize(512);
#endif
  Serial.begin(kSerialBaud);
  static const char banner[] =
      "BOOT,esp32s3,raw_v1,ppg_hz=100,imu_hz=100,accel_lsb_g=4096,gyro_lsb_dps=32.8\r\n";
  sendLine(banner, sizeof(banner) - 1, sizeof(banner));
  char reset[40];
  const int resetLength = std::snprintf(reset, sizeof(reset), "RESET_REASON,%u\r\n",
                                        static_cast<unsigned>(esp_reset_reason()));
  sendLine(reset, resetLength, sizeof(reset));
  setViewMode();
}

TelemetryRequest telemetryPollCommands() {
  static char command[7];
  static size_t length = 0;
  static bool tooLong = false;
  TelemetryRequest request{};

  // Bound time spent on serial input so commands can't starve sensor polling.
  for (int count = 0; count < 32 && Serial.available() > 0; ++count) {
    const int byte = Serial.read();
    if (byte < 0) {
      break;
    }
    if (byte == '\n' || byte == '\r') {
      if (!tooLong && length > 0) {
        command[length] = '\0';
        if (std::strcmp(command, "raw") == 0) {
          setRawMode();
        } else if (std::strcmp(command, "view") == 0) {
          setViewMode();
        } else if (std::strcmp(command, "regs") == 0) {
          request.readRegisters = true;
        } else if (std::strcmp(command, "bpm30") == 0) {
          request.bpm = BpmCommand::Baseline30;
        } else if (std::strcmp(command, "bpmad") == 0) {
          request.bpm = BpmCommand::Adaptive;
        } else if (std::strcmp(command, "bpmoff") == 0) {
          request.bpm = BpmCommand::Stop;
        } else if (std::strncmp(command, "led", 3) == 0) {
          constexpr uint8_t amplitudes[] = {0x18, 0x24, 0x30, 0x40};
          const char level = command[3];
          if (length == 4 && level >= '1' && level <= '4') {
            request.ledAmplitude = amplitudes[level - '1'];
          } else {
            telemetryPpgLedError();
          }
        }
      }
      length = 0;
      tooLong = false;
    } else if (length < sizeof(command) - 1) {
      command[length++] = static_cast<char>(byte);
    } else {
      tooLong = true;
    }
  }
  return request;
}

void telemetryPpgLedError() {
  static const char message[] = "ERROR,ppg_led_config\r\n";
  sendLine(message, sizeof(message) - 1, sizeof(message));
}

void telemetryPpgLedChanged(uint32_t timeMs, uint8_t amplitude) {
  char line[48];
  const int length = std::snprintf(line, sizeof(line), "PPG_LED_CHANGE,%lu,0x%02X\r\n",
                                   static_cast<unsigned long>(timeMs),
                                   static_cast<unsigned>(amplitude));
  sendLine(line, length, sizeof(line));
}

void telemetryPpgRegisters(const Max30102Registers &registers, bool available) {
  if (!available) {
    static const char message[] = "ERROR,ppg_config_read\r\n";
    sendLine(message, sizeof(message) - 1, sizeof(message));
    return;
  }
  char line[128];
  const int length = std::snprintf(
      line, sizeof(line), "PPG_REGS,PART_ID=0x%02X,FIFO_CONFIG=0x%02X,MODE_CONFIG=0x%02X,"
      "SPO2_CONFIG=0x%02X,LED1_PA=0x%02X,LED2_PA=0x%02X\r\n",
      static_cast<unsigned>(registers.partId), static_cast<unsigned>(registers.fifoConfig),
      static_cast<unsigned>(registers.modeConfig), static_cast<unsigned>(registers.spo2Config),
      static_cast<unsigned>(registers.redLed), static_cast<unsigned>(registers.irLed));
  sendLine(line, length, sizeof(line));
}

void telemetryFrame(const SensorFrame &frame) {
  ppgRuntimeFrame(frame);
  if (!rawMode) {
    if (frame.imuValid && frame.recordMs - lastImuViewMs >= kViewIntervalMs) {
      lastImuViewMs = frame.recordMs;
      showImu(frame);
    }
    if (frame.ppgValid && frame.recordMs - lastPpgViewMs >= kViewIntervalMs) {
      lastPpgViewMs = frame.recordMs;
      showPpg(frame);
    }
    return;
  }

  char line[150];
  const int length = std::snprintf(
      line, sizeof(line),
      "RAW,%lu,%lu,%u,%u,%lu,%lu,%lu,%u,%u,%lu,%d,%d,%d,%d,%d,%d\r\n",
      static_cast<unsigned long>(sequence++), static_cast<unsigned long>(frame.recordMs),
      static_cast<unsigned int>(frame.ppgState), static_cast<unsigned int>(frame.ppgValid),
      static_cast<unsigned long>(frame.ppgMs), static_cast<unsigned long>(frame.ppg.red),
      static_cast<unsigned long>(frame.ppg.ir),
      static_cast<unsigned int>(frame.imuState), static_cast<unsigned int>(frame.imuValid),
      static_cast<unsigned long>(frame.imuMs),
      frame.imu.ax, frame.imu.ay, frame.imu.az, frame.imu.gx, frame.imu.gy, frame.imu.gz);
  sendLine(line, length, sizeof(line));
}

void telemetryState(uint32_t now, SensorState ppgState, int16_t ppgId,
                    SensorState imuState, uint8_t imuAddress, int16_t imuId,
                    uint32_t ppgOverflows, uint32_t latePolls) {
  ppgRuntimeSensorState(ppgState == SensorState::Ready);
  char line[96];
  const int length = std::snprintf(
      line, sizeof(line), "STATE,%lu,%u,%d,%u,%u,%d,%lu,%lu,%lu\r\n",
      static_cast<unsigned long>(now), static_cast<unsigned int>(ppgState), ppgId,
      static_cast<unsigned int>(imuState), static_cast<unsigned int>(imuAddress), imuId,
      static_cast<unsigned long>(ppgOverflows), static_cast<unsigned long>(latePolls),
      static_cast<unsigned long>(serialErrors));
  sendLine(line, length, sizeof(line));
}

bool telemetryBpm(const ppg::Event &event) {
  // A null BPM is explicit even when candidates are available for diagnostics.
  const auto formatNumber = [](char *target, size_t size, double value) {
    if (std::isfinite(value)) {
      std::snprintf(target, size, "%.6f", value);
    } else {
      std::snprintf(target, size, "null");
    }
  };
  char finalBpm[24], interval[24], spectral[24], regularity[24], line[310];
  formatNumber(finalBpm, sizeof(finalBpm), event.quality.bpm());
  formatNumber(interval, sizeof(interval), event.quality.intervalBpm);
  formatNumber(spectral, sizeof(spectral), event.quality.spectralBpm);
  formatNumber(regularity, sizeof(regularity), event.quality.regularity);
  const char *state = ppg::stateName(event.state);
#ifdef PPG_BRIDGE_DIAGNOSTICS
  if (event.state == ppg::State::Evaluating || event.reason == ppg::Reason::EstimateExpired) {
    state = "UPDATING";
  }
#endif
  const int length = std::snprintf(
      line, sizeof(line), "BPM,%lld,%s,%s,%lld,%lld,%lld,%s,%s,%s,%s,%d,%s,%s\r\n",
      static_cast<long long>(event.time), state, ppg::reasonName(event.reason),
      static_cast<long long>(event.expiry), static_cast<long long>(event.start), static_cast<long long>(event.end),
      finalBpm, interval, spectral, regularity, event.quality.intervalCount,
      ppg::reasonName(event.quality.reasons[0]), ppg::reasonName(event.quality.reasons[1]));
  return sendLine(line, length, sizeof(line));
}

void telemetryBpmStart(ppg::Tick sampleCutoff, ppg::Mode mode) {
  char line[64];
  const int length = std::snprintf(line, sizeof(line), "BPM_START,%lld,%s\r\n",
                                   static_cast<long long>(sampleCutoff),
                                   mode == ppg::Mode::Baseline30 ? "bpm30" : "bpmad");
  sendLine(line, length, sizeof(line));
}

void telemetryBpmDiagnostics(ppg::Tick now, uint32_t sampleDrops, uint32_t eventDrops,
                             uint32_t highWater, uint32_t maxWorkUs, uint32_t workerStackFree,
                             uint32_t freeHeap, uint32_t minFreeHeap, uint32_t largestInternalBlock,
                             uint32_t loopStackFree, uint32_t maxScoreUs, uint32_t evaluations) {
  char line[180];
  const int length = std::snprintf(
      line, sizeof(line), "BPM_DIAG,%lld,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu\r\n",
      static_cast<long long>(now), static_cast<unsigned long>(sampleDrops), static_cast<unsigned long>(eventDrops),
      static_cast<unsigned long>(highWater), static_cast<unsigned long>(maxWorkUs),
      static_cast<unsigned long>(workerStackFree), static_cast<unsigned long>(freeHeap),
      static_cast<unsigned long>(minFreeHeap), static_cast<unsigned long>(largestInternalBlock),
      static_cast<unsigned long>(loopStackFree), static_cast<unsigned long>(maxScoreUs),
      static_cast<unsigned long>(evaluations));
  sendLine(line, length, sizeof(line));
}

void telemetryBusError() {
  static const char message[] = "ERROR,i2c_begin\r\n";
  sendLine(message, sizeof(message) - 1, sizeof(message));
}

bool telemetryPpgDiagnostics(uint32_t now, const PpgDiagnostics &d) {
  char line[132];
  const int length = std::snprintf(
      line, sizeof(line), "PPG_DIAG,%lu,0x%02X,%lu,%lu,%lu,%lu,%u,%u,%u,%u,0x%02X,%lu\r\n",
      static_cast<unsigned long>(now), static_cast<unsigned>(d.statusBits),
      static_cast<unsigned long>(d.alcEvents), static_cast<unsigned long>(d.powerEvents),
      static_cast<unsigned long>(d.ppgIoErrors), static_cast<unsigned long>(d.imuIoErrors),
      static_cast<unsigned>(d.fifo.writePointer), static_cast<unsigned>(d.fifo.readPointer),
      static_cast<unsigned>(d.fifo.overflow), static_cast<unsigned>(d.maxPending),
      static_cast<unsigned>(d.fifo.interruptEnable), static_cast<unsigned long>(d.maxReadGapUs));
  return sendLine(line, length, sizeof(line));
}

#ifdef PPG_BRIDGE_DIAGNOSTICS
void telemetryPpgI2cError(uint32_t now, const char *operation) {
  const PpgI2cFailure error = ppgI2cFailure;
  ppgI2cFailure = {};
  char line[112];
  const int length = std::snprintf(line, sizeof(line), "PPG_I2C_ERROR,%lu,%s,%s,%u,%u,%u,%u\r\n",
      static_cast<unsigned long>(now), operation, error.phase ? error.phase : "unknown",
      static_cast<unsigned>(error.reg), static_cast<unsigned>(error.status),
      static_cast<unsigned>(error.expected), static_cast<unsigned>(error.received));
  sendLine(line, length, sizeof(line));
}

void telemetryPpgI2cRecovered(uint32_t now) {
  char line[40];
  const int length = std::snprintf(line, sizeof(line), "PPG_I2C_READY,%lu\r\n", static_cast<unsigned long>(now));
  sendLine(line, length, sizeof(line));
}
#endif
