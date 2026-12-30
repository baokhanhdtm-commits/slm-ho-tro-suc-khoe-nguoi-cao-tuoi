#pragma once

#include "ppg_dsp.h"

namespace ppg {
using Tick = int64_t;
constexpr Tick kNoTick = -1;
constexpr Tick kUpdateMs = 5000;
constexpr Tick kWatchdogMs = 500;

enum class Mode : uint8_t { Baseline30, Adaptive };
enum class State : uint8_t {
  Idle, AwaitBaseline, NoContact, ContactDetected, ContactSettling, Acquiring,
  Evaluating, BpmAvailable, SignalInvalid, ContactLost,
};

struct Event {
  Tick time, expiry, start, end;
  State state;
  Reason reason;
  bool hasQuality;
  Quality quality;
};

const char *stateName(State state);
const char *reasonName(Reason reason);

using EventSink = void (*)(void *, const Event &, const uint16_t *);
using TraceSink = void (*)(void *, Tick, double);

template <typename T, size_t Capacity>
class Ring {
 public:
  bool empty() const { return size_ == 0; }
  bool full() const { return size_ == Capacity; }
  size_t size() const { return size_; }
  void clear() { start_ = size_ = 0; }
  const T &operator[](size_t index) const { return data_[(start_ + index) % Capacity]; }
  const T &front() const { return data_[start_]; }
  const T &back() const { return (*this)[size_ - 1]; }
  void pop() { start_ = (start_ + 1) % Capacity; --size_; }
  void push(const T &value) {
    if (full()) {
      pop();
    }
    data_[(start_ + size_) % Capacity] = value;
    ++size_;
  }

 private:
  T data_[Capacity]{};
  size_t start_ = 0, size_ = 0;
};

class RealtimeCore {
 public:
  void start(Mode mode, void *context, EventSink emit, TraceSink trace = nullptr);
  void sample(Tick now, Tick tick, int32_t red, int32_t ir);
  void advance(Tick now);
  void fault(Tick now, Reason reason, bool forgetBaseline = false);
  void finish(Tick now);

 private:
  struct Levels {
    double red, ir;
  };
  struct Native {
    Tick tick;
    int32_t red, ir;
  };
  struct Grid {
    Tick tick;
    double ir;
  };
  struct Scored {
    Quality quality;
    bool hasAnchor = false;
    Levels anchor{};
  };
  static constexpr size_t kNativeCapacity = 3300;
  static constexpr int kBaselineCount = 160;
  static constexpr Tick kBufferMs = 30150;

  void publish(Tick now, State state, Reason reason = Reason::None,
               const Quality *quality = nullptr, Tick start = kNoTick, Tick end = kNoTick,
               bool force = false);
  void addBaseline(const Native &point, Tick now);
  void resetContact();
  bool append(const Native &point, Tick now);
  bool dcSettled(Tick tick);
  Scored prepare(Tick end, int length);
  void score(Tick now);
  bool changed(const Native &point, const Levels &base) const;

  Mode mode_ = Mode::Baseline30;
  void *context_ = nullptr;
  EventSink emit_ = nullptr;
  TraceSink trace_ = nullptr;
  State state_ = State::Idle;
  Tick expiry_ = kNoTick, lastArrival_ = kNoTick, lastTick_ = kNoTick;
  Tick contact_ = kNoTick, release_ = kNoTick, nextGrid_ = kNoTick;
  Tick nextWindow_ = kNoTick, nextSettling_ = kNoTick;
  bool hasBaseline_ = false, hasAnchor_ = false, hasPrevious_ = false;
  Levels on_{}, off_{}, anchor_{};
  Native previous_{};
  SosFilter filter_;
  PeakDsp dsp_;
  Ring<Native, kNativeCapacity> native_;
  Ring<Grid, kBufferMs / 10 + 2> grid_;
  Ring<Native, kBaselineCount> baseline_;
  Ring<Native, 351> pending_;
  double temporary_[kNativeCapacity]{};
  double scoring_[kMaxSamples]{};
  uint16_t peaks_[kMaxPeaks]{};
};
}  // namespace ppg
