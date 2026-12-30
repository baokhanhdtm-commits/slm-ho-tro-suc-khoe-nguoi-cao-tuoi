#include "ppg_realtime_core.h"

#include <algorithm>
#include <cmath>

namespace ppg {
namespace {
constexpr Tick kGapMs = 50;
constexpr Tick kPresenceMs = 350;
constexpr Tick kGuardMs = 100;
constexpr int kRail = 259522;
constexpr int kAdcMax = 262143;
constexpr double kDcTolerance = 0.05;
}  // namespace

const char *stateName(State state) {
  static constexpr const char *names[] = {
      "IDLE", "AWAIT_BASELINE", "NO_CONTACT", "CONTACT_DETECTED", "CONTACT_SETTLING",
      "ACQUIRING", "EVALUATING", "BPM_AVAILABLE", "SIGNAL_INVALID", "CONTACT_LOST"};
  return names[static_cast<int>(state)];
}

const char *reasonName(Reason reason) {
  static constexpr const char *names[] = {
      "", "off_finger_level_too_high", "optical_level_low", "release_confirmed",
      "adc_near_rail", "optical_level_changed", "ppg_timestamp_discontinuity",
      "adc_out_of_range", "stream_timeout", "estimate_expired", "sensor_io_error",
      "stream_ended", "insufficient_ppg_samples", "unstable_raw_contact_in_window",
      "flat_ir_signal", "current_contact_unstable", "too_few_ir_peak_intervals",
      "ir_peak_intervals_irregular", "spectral_and_interval_bpm_disagree", "queue_overrun"};
  return names[static_cast<int>(reason)];
}

void RealtimeCore::start(Mode mode, void *context, EventSink emit, TraceSink trace) {
  mode_ = mode;
  context_ = context;
  emit_ = emit;
  trace_ = trace;
  state_ = State::Idle;
  expiry_ = lastArrival_ = lastTick_ = kNoTick;
  hasBaseline_ = false;
  baseline_.clear();
  resetContact();
}

void RealtimeCore::publish(Tick now, State state, Reason reason, const Quality *quality,
                           Tick start, Tick end, bool force) {
  if (!force && state_ == state && expiry_ == kNoTick) {
    return;
  }
  state_ = state;
  expiry_ = quality && std::isfinite(quality->bpm()) ? now + kUpdateMs : kNoTick;
  if (emit_) {
    const Event event{now, expiry_, start, end, state, reason, quality != nullptr,
                      quality ? *quality : Quality{}};
    emit_(context_, event, quality ? peaks_ : nullptr);
  }
}

void RealtimeCore::resetContact() {
  filter_.reset();
  native_.clear();
  grid_.clear();
  pending_.clear();
  contact_ = release_ = nextGrid_ = nextWindow_ = nextSettling_ = kNoTick;
  hasAnchor_ = hasPrevious_ = false;
}

void RealtimeCore::fault(Tick now, Reason reason, bool forgetBaseline) {
  resetContact();
  baseline_.clear();
  lastArrival_ = lastTick_ = kNoTick;
  if (forgetBaseline) {
    hasBaseline_ = false;
  }
  publish(now, State::SignalInvalid, reason);
}

void RealtimeCore::advance(Tick now) {
  if (lastArrival_ != kNoTick && now - lastArrival_ >= kWatchdogMs) {
    fault(lastArrival_ + kWatchdogMs, Reason::StreamTimeout);
  } else if (expiry_ != kNoTick && now >= expiry_) {
    publish(expiry_, State::Acquiring, Reason::EstimateExpired);
  }
}

void RealtimeCore::finish(Tick now) {
  advance(now);
  publish(now, State::SignalInvalid, Reason::StreamEnded, nullptr, kNoTick, kNoTick, true);
}

void RealtimeCore::addBaseline(const Native &point, Tick now) {
  if (std::max(point.red, point.ir) >= 20000) {
    baseline_.clear();
    publish(now, State::AwaitBaseline, Reason::OffFingerHigh);
    return;
  }
  baseline_.push(point);
  publish(now, State::AwaitBaseline);
  if (!baseline_.full()) {
    return;
  }
  double dc[2];
  for (int channel = 0; channel < 2; ++channel) {
    for (int i = 0; i < kBaselineCount; ++i) {
      temporary_[i] = channel == 0 ? baseline_[i].red : baseline_[i].ir;
    }
    const auto bounds = std::minmax_element(temporary_, temporary_ + kBaselineCount);
    const double span = *bounds.second - *bounds.first;
    std::nth_element(temporary_, temporary_ + kBaselineCount / 2, temporary_ + kBaselineCount);
    dc[channel] = temporary_[kBaselineCount / 2];
    if (span > std::max(600.0, 0.1 * dc[channel])) {
      baseline_.clear();
      return;
    }
  }
  const Levels margin{std::max(3000.0, 0.3 * dc[0]), std::max(3000.0, 0.3 * dc[1])};
  on_ = {std::ceil(dc[0] + margin.red), std::ceil(dc[1] + margin.ir)};
  if (on_.red >= kRail || on_.ir >= kRail) {
    baseline_.clear();
    return;
  }
  off_ = {dc[0] + margin.red / 2, dc[1] + margin.ir / 2};
  hasBaseline_ = true;
  publish(now, State::NoContact);
}

bool RealtimeCore::changed(const Native &point, const Levels &base) const {
  return std::abs(point.red - base.red) > kDcTolerance * base.red ||
         std::abs(point.ir - base.ir) > kDcTolerance * base.ir;
}

void RealtimeCore::sample(Tick now, Tick tick, int32_t red, int32_t ir) {
  advance(now);
  if (lastTick_ != kNoTick) {
    const Tick gap = tick - lastTick_;
    if (gap < 0 || gap > kGapMs) {
      fault(now, Reason::TimestampGap, gap < 0);
    } else if (gap == 0) {
      return;
    }
  }
  if (std::min(red, ir) < 0 || std::max(red, ir) > kAdcMax) {
    fault(now, Reason::AdcRange);
    return;
  }
  lastArrival_ = now;
  lastTick_ = tick;
  const Native point{tick, red, ir};
  if (!hasBaseline_) {
    addBaseline(point, now);
    return;
  }
  if (contact_ == kNoTick) {
    if (red < on_.red || ir < on_.ir) {
      pending_.clear();
      publish(now, State::NoContact);
      return;
    }
    pending_.push(point);
    if (tick - pending_.front().tick < kPresenceMs) {
      return;
    }
    contact_ = pending_.front().tick;
    nextWindow_ = contact_ + (mode_ == Mode::Baseline30 ? 30000 : 10000) + kGuardMs;
    nextSettling_ = contact_ + 3000;
    publish(now, State::ContactDetected);
    for (size_t i = 0; i < pending_.size(); ++i) {
      if (!append(pending_[i], now)) {
        return;
      }
    }
    pending_.clear();
    return;
  }
  if (red < off_.red && ir < off_.ir) {
    if (release_ == kNoTick) {
      release_ = tick;
      nextSettling_ = tick + 3000;
      publish(now, State::ContactLost, Reason::OpticalLow);
    }
    if (tick - release_ >= kPresenceMs) {
      resetContact();
      publish(now, State::NoContact, Reason::ReleaseConfirmed);
    } else {
      append(point, now);
    }
    return;
  }
  release_ = kNoTick;
  if (!append(point, now)) {
    return;
  }
  if (std::max(red, ir) >= kRail) {
    hasAnchor_ = false;
    publish(now, State::SignalInvalid, Reason::AdcNearRail);
  } else if (hasAnchor_ && changed(point, anchor_)) {
    hasAnchor_ = false;
    publish(now, State::SignalInvalid, Reason::OpticalChanged);
  } else if (state_ == State::ContactDetected || state_ == State::ContactSettling || state_ == State::ContactLost) {
    State phase = State::ContactSettling;
    if (tick >= nextSettling_) {
      nextSettling_ = tick + 1000;
      if (dcSettled(tick)) {
        phase = State::Acquiring;
      }
    }
    publish(now, phase);
  }
  if (tick >= nextWindow_) {
    nextWindow_ = tick + kUpdateMs;
    score(now);
  }
}

bool RealtimeCore::append(const Native &point, Tick now) {
  while (!native_.empty() && native_.front().tick < point.tick - kBufferMs) {
    native_.pop();
  }
  if (native_.full()) {
    fault(now, Reason::QueueOverrun);
    return false;
  }
  native_.push(point);
  if (!hasPrevious_) {
    nextGrid_ = ((point.tick + 9) / 10) * 10;
    previous_ = point;
    hasPrevious_ = true;
  }
  const Tick span = point.tick - previous_.tick;
  for (; nextGrid_ <= point.tick; nextGrid_ += 10) {
    const double ir = span ? previous_.ir + static_cast<double>(point.ir - previous_.ir) / span *
                                            (nextGrid_ - previous_.tick) : point.ir;
    const double filtered = filter_.push(ir);
    grid_.push({nextGrid_, filtered});
    if (trace_) {
      trace_(context_, nextGrid_, filtered);
    }
  }
  previous_ = point;
  return true;
}

bool RealtimeCore::dcSettled(Tick tick) {
  double prevDc[2]{};
  for (int block = 0; block < 3; ++block) {
    const Tick first = tick - 3000 + 1000 * block;
    for (int channel = 0; channel < 2; ++channel) {
      size_t n = 0;
      for (size_t i = 0; i < native_.size(); ++i) {
        const auto &point = native_[i];
        if (point.tick >= first && point.tick < first + 1000) {
          temporary_[n++] = channel == 0 ? point.red : point.ir;
        }
      }
      if (!n) {
        return false;
      }
      const double dc = median(temporary_, n);
      if (block && std::abs(dc - prevDc[channel]) > 0.02 * prevDc[channel]) {
        return false;
      }
      prevDc[channel] = dc;
    }
  }
  return true;
}

RealtimeCore::Scored RealtimeCore::prepare(Tick end, int length) {
  Scored result{};
  const Tick start = end - 1000 * length;
  int count = 0;
  for (size_t i = 0; i < grid_.size(); ++i) {
    const auto &point = grid_[i];
    if (point.tick >= start && point.tick < end) {
      scoring_[count++] = point.ir;
    }
  }
  size_t nativeCount = 0;
  size_t indices[2]{native_.size(), native_.size()};
  for (size_t i = 0; i < native_.size(); ++i) {
    const auto &point = native_[i];
    if (point.tick >= start && point.tick < end) {
      if (nativeCount == 0) {
        indices[0] = i;
      }
      ++nativeCount;
      indices[1] = i + 1;
    }
  }
  if (count != length * kSampleHz || nativeCount < static_cast<size_t>(99 * length)) {
    result.quality.reasons[0] = Reason::InsufficientSamples;
    return result;
  }
  double dc[2]{};
  bool rail = false;
  bool flatIr = false;
  for (int channel = 0; channel < 2; ++channel) {
    size_t n = 0;
    for (size_t i = indices[0]; i < indices[1]; ++i) {
      temporary_[n++] = channel == 0 ? native_[i].red : native_[i].ir;
    }
    const auto mm = std::minmax_element(temporary_, temporary_ + n);
    const double lo = *mm.first, hi = *mm.second;
    dc[channel] = median(temporary_, n);
    if (dc[channel] <= 0 || std::max(dc[channel] - lo, hi - dc[channel]) > kDcTolerance * dc[channel]) {
      result.quality.reasons[0] = Reason::UnstableWindow;
      return result;
    }
    rail |= hi >= kRail;
    flatIr = channel == 1 && hi == lo;
  }
  if (rail || flatIr) {
    result.quality.reasons[0] = rail ? Reason::AdcNearRail : Reason::FlatIr;
    return result;
  }
  result.anchor = {dc[0], dc[1]};
  for (size_t i = indices[1]; i < native_.size(); ++i) {
    const auto &point = native_[i];
    if (std::max(point.red, point.ir) >= kRail || changed(point, result.anchor)) {
      result.quality.reasons[0] = Reason::UnstableCurrent;
      return result;
    }
  }
  result.hasAnchor = true;
  const double startSeconds = start / 1000.0;
  const double low = startSeconds + 1.0;
  const double high = (end - 10) / 1000.0 - 1.0;
  int first = 0;
  while ((start + 10 * first) / 1000.0 < low) {
    ++first;
  }
  int last = count;
  while ((start + 10 * (last - 1)) / 1000.0 >= high) {
    --last;
  }
  const int minimumIntervals = (12 * (length - 2) + 27) / 28;
  result.quality = dsp_.analyze(scoring_, count, startSeconds, first, last, minimumIntervals, peaks_);
  return result;
}

void RealtimeCore::score(Tick now) {
  if (grid_.empty()) {
    return;
  }
  const Tick end = grid_.back().tick - kGuardMs + 10;
  constexpr int lengths[] = {30, 20, 15, 10};
  const int count = mode_ == Mode::Baseline30 ? 1 : 4;
  Scored best{};
  Tick start = kNoTick;
  for (int i = 0; i < count; ++i) {
    const int length = lengths[i];
    start = end - 1000 * length;
    best = prepare(end, length);
    if (std::isfinite(best.quality.bpm())) {
      break;
    }
  }
  hasAnchor_ = best.hasAnchor;
  anchor_ = best.anchor;
  publish(now, State::Evaluating, Reason::None, nullptr, start, end, true);
  publish(now, std::isfinite(best.quality.bpm()) ? State::BpmAvailable : State::SignalInvalid,
          best.quality.reasons[0], &best.quality, start, end, true);
}
}  // namespace ppg
