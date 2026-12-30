#include "ppg_runtime.h"

#include <Arduino.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>

#include "telemetry.h"

namespace {
constexpr unsigned kQueueSamples = 192;
constexpr unsigned kQueueEvents = 20;
constexpr uint32_t kModeMask = 3;
struct SampleMessage {
  uint32_t token;
  ppg::Tick now;
  ppg::Tick sampleTime;
  int32_t red;
  int32_t ir;
  bool fault;
};
struct EventMessage {
  uint32_t token;
  ppg::Event event;
};

ppg::RealtimeCore core;
QueueHandle_t samples = nullptr;
QueueHandle_t events = nullptr;
std::atomic<uint32_t> control{0};
std::atomic<uint32_t> sinkFailure{0};
std::atomic<uint32_t> sampleDrops{0};
std::atomic<uint32_t> eventDrops{0};
std::atomic<uint32_t> maxWorkUs{0};
std::atomic<uint32_t> maxScoreUs{0};
std::atomic<uint32_t> evaluations{0};
std::atomic<uint32_t> workerStackFree{0};
uint32_t queueHighWater = 0;  // producer owns these fields
bool ready = false;
bool havePending = false;
EventMessage pending{};
ppg::Tick publishedExpiry = ppg::kNoTick;
ppg::Tick samplesAfter = 0;
ppg::Tick lastSensorFault = ppg::kNoTick;
uint32_t lastStats = 0;
uint32_t workerToken = 0;  // worker owns and tags every event
bool scored = false;

ppg::Tick hostMs() { return esp_timer_get_time() / 1000; }

void emit(void *, const ppg::Event &event, const uint16_t *) {
  scored |= event.state == ppg::State::Evaluating;
  const EventMessage message{workerToken, event};
  if (xQueueSend(events, &message, 0) != pdTRUE) {
    ++eventDrops;
    sinkFailure.store(workerToken);
  }
}

void worker(void *) {
  for (;;) {
    SampleMessage input{};
    const bool received = xQueueReceive(samples, &input, pdMS_TO_TICKS(10)) == pdTRUE;
    const uint32_t requested = control.load();
    if (requested != workerToken) {
      workerToken = requested;
      const uint32_t mode = requested & kModeMask;
      if (mode) {
        core.start(mode == 1 ? ppg::Mode::Baseline30 : ppg::Mode::Adaptive, nullptr, emit);
      }
    }
    if (!(workerToken & kModeMask)) {
      continue;
    }
    if (received && input.token != workerToken) {
      continue;
    }
    const int64_t startedUs = esp_timer_get_time();
    scored = false;
    if (!received) {
      core.advance(startedUs / 1000);
    } else if (input.fault) {
      core.advance(input.now);
      core.fault(input.now, ppg::Reason::SensorIoError);
    } else {
      core.sample(input.now, input.sampleTime, input.red, input.ir);
    }
    const auto cost = static_cast<uint32_t>(esp_timer_get_time() - startedUs);
    if (cost > maxWorkUs.load()) {
      maxWorkUs.store(cost);
    }
    if (scored) {
      maxScoreUs.store(std::max(cost, maxScoreUs.load()));
      ++evaluations;
    }
    workerStackFree.store(uxTaskGetStackHighWaterMark(nullptr));
  }
}

void clearPublished(ppg::Reason reason, ppg::State state) {
  const ppg::Tick now = hostMs();
  pending = {control.load(), {now, ppg::kNoTick, ppg::kNoTick, ppg::kNoTick, state, reason, false, {}}};
  havePending = true;
  publishedExpiry = ppg::kNoTick;
}

void stop(ppg::Reason reason) {
  const uint32_t previous = control.load();
  control.store((previous & ~kModeMask) + 4);
  ready = false;
  if (previous & kModeMask) {
    clearPublished(reason, ppg::State::SignalInvalid);
  }
}

void enqueue(const SampleMessage &message) {
  if (xQueueSend(samples, &message, 0) != pdTRUE) {
    ++sampleDrops;
    stop(ppg::Reason::QueueOverrun);
  } else {
    queueHighWater = std::max(queueHighWater, static_cast<uint32_t>(uxQueueMessagesWaiting(samples)));
  }
}
}  // namespace

bool ppgRuntimeBegin() {
  samples = xQueueCreate(kQueueSamples, sizeof(SampleMessage));
  events = xQueueCreate(kQueueEvents, sizeof(EventMessage));
  if (!samples || !events) {
    if (samples) vQueueDelete(samples);
    if (events) vQueueDelete(events);
    samples = events = nullptr;
    return false;
  }
#if CONFIG_FREERTOS_UNICORE
  const BaseType_t cpu = 0;
#else
  const BaseType_t cpu = xPortGetCoreID() == 0 ? 1 : 0;
#endif
  if (xTaskCreatePinnedToCore(worker, "ppg-bpm", 6144, nullptr, 1, nullptr, cpu) != pdPASS) {
    vQueueDelete(samples);
    vQueueDelete(events);
    samples = events = nullptr;
    return false;
  }
  return true;
}

bool ppgRuntimeStart(ppg::Mode mode) {
  if (!samples || !events) {
    return false;
  }
  const uint32_t nextMode = mode == ppg::Mode::Baseline30 ? 1 : 2;
  control.store(((control.load() & ~kModeMask) + 4) | nextMode);
  samplesAfter = hostMs() + 350; // Allow the prior LED's FIFO samples to drain.
  lastSensorFault = ppg::kNoTick;
  ready = true;
  clearPublished(ppg::Reason::None, ppg::State::AwaitBaseline);
  telemetryBpmStart(samplesAfter, mode);
  return true;
}

void ppgRuntimeStop() { stop(ppg::Reason::StreamEnded); }

void ppgRuntimeFrame(const SensorFrame &frame) {
  const uint32_t token = control.load();
  if (!(token & kModeMask) || !frame.ppgValid || frame.ppgState != SensorState::Ready) {
    return;
  }
  const ppg::Tick now = hostMs();
  // The FIFO timestamps are in millis() and may wrap. Translate their age
  // to the worker's 64-bit monotonic clock.
  const ppg::Tick age = static_cast<uint32_t>(static_cast<uint32_t>(now) - frame.ppgMs);
  if (now - age < samplesAfter) {
    return;
  }
  const ppg::Tick arrival = now - static_cast<uint32_t>(static_cast<uint32_t>(now) - frame.recordMs);
  enqueue({token, arrival, now - age, static_cast<int32_t>(frame.ppg.red), static_cast<int32_t>(frame.ppg.ir), false});
}

void ppgRuntimeSensorState(bool currentReady) {
  const uint32_t token = control.load();
  if (!(token & kModeMask)) {
    return;
  }
  if (ready && !currentReady) {
    lastSensorFault = hostMs();
    clearPublished(ppg::Reason::SensorIoError, ppg::State::SignalInvalid);
    enqueue({token, lastSensorFault, 0, 0, 0, true});
  }
  ready = currentReady;
}

void ppgRuntimePoll() {
  if (!events) {
    return;
  }
  const uint32_t token = control.load();
  if ((token & kModeMask) && sinkFailure.load() == token) {
    stop(ppg::Reason::QueueOverrun);
  }
  const ppg::Tick now = hostMs();
  if (publishedExpiry != ppg::kNoTick && now >= publishedExpiry) {
    clearPublished(ppg::Reason::EstimateExpired, ppg::State::Acquiring);
  }
  if (!havePending) {
    havePending = xQueueReceive(events, &pending, 0) == pdTRUE;
  }
  if (havePending) {
    if (pending.token != control.load() ||
        (pending.event.expiry != ppg::kNoTick && pending.event.time <= lastSensorFault)) {
      havePending = false;
    } else {
      if (pending.event.expiry != ppg::kNoTick && now >= pending.event.expiry) {
        clearPublished(ppg::Reason::EstimateExpired, ppg::State::Acquiring);
      }
      if (telemetryBpm(pending.event)) {
        publishedExpiry = pending.event.expiry;
        havePending = false;
      }
    }
  }
  const uint32_t uptime = millis();
  if ((control.load() & kModeMask) && uptime - lastStats >= 1000) {
    lastStats = uptime;
    telemetryBpmDiagnostics(now, sampleDrops.load(), eventDrops.load(), queueHighWater,
                            maxWorkUs.load(), workerStackFree.load(), ESP.getFreeHeap(), ESP.getMinFreeHeap(),
                            heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                            uxTaskGetStackHighWaterMark(nullptr), maxScoreUs.load(), evaluations.load());
  }
}
