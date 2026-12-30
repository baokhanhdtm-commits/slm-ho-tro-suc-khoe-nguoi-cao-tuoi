#pragma once

#include <cstddef>
#include <cstdint>
#include <limits>

namespace ppg {
constexpr int kSampleHz = 100;
constexpr int kMaxSamples = 3000;
constexpr int kMaxPeaks = kMaxSamples / 50 + 2;
constexpr double kMissingBpm = std::numeric_limits<double>::quiet_NaN();

enum class Reason : uint8_t {
  None, OffFingerHigh, OpticalLow, ReleaseConfirmed, AdcNearRail, OpticalChanged,
  TimestampGap, AdcRange, StreamTimeout, EstimateExpired, SensorIoError, StreamEnded,
  InsufficientSamples, UnstableWindow, FlatIr, UnstableCurrent, TooFewIntervals,
  IrregularIntervals, SpectralDisagreement, QueueOverrun,
};

struct Quality {
  double intervalBpm = kMissingBpm;
  double spectralBpm = kMissingBpm;
  double regularity = kMissingBpm;
  int intervalCount = 0;
  int peakCount = 0;
  Reason reasons[2] = {Reason::None, Reason::None};
  double bpm() const { return reasons[0] == Reason::None ? intervalBpm : kMissingBpm; }
};

class SosFilter {
 public:
  void reset() { initialized_ = false; }
  double push(double sample);

 private:
  bool initialized_ = false;
  double z_[3][2]{};
};

class PeakDsp {
 public:
  Quality analyze(const double *ir, int count, double startSeconds, int validFirst, int validEnd,
                  int minimumIntervals, uint16_t *selected);

 private:
  double spectralBpm(const double *ir, int first, int end);
  double scalar_[kMaxSamples]{};
  uint16_t candidates_[kMaxSamples / 2 + 1]{};
};

double median(double *samples, size_t count);
}  // namespace ppg
