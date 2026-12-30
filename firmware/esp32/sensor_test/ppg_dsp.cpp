#include "ppg_dsp.h"

#include <algorithm>
#include <cmath>
#include <numeric>

namespace ppg {
namespace {
constexpr double kPi = 3.14159265358979323846;
constexpr int kNfft = 4096;
constexpr int kFirstBin = 29;   // ceil(0.7 * 4096 / 100)
constexpr int kLastBin = 143;   // floor(3.5 * 4096 / 100)
constexpr int kLockout = 50;

struct Section {
  double b0, b1, b2, a1, a2, zi0, zi1;
};

// scipy.signal.butter(3, (0.6, 5), fs=100, btype="bandpass", output="sos")
// followed by sosfilt_zi. Keep the SOS order and initialize with the first IR.
constexpr Section kSections[] = {
    {0.002040279141686726, 0.0040805582833734521, 0.002040279141686726,
     -1.7039857983431592, 0.7845000906241425, 0.099322054619700437, -0.077478480879996078},
    {1, 0, -1, -1.7452919773737352, 0.75574548004840403, -0.10136233376138608, -0.10136233376138795},
    {1, -2, 1, -1.9670278508099139, 0.96854805679788425, 0, 0},
};
}  // namespace

double median(double *samples, size_t count) {
  const size_t mid = count / 2;
  std::nth_element(samples, samples + mid, samples + count);
  return count % 2 ? samples[mid] : (samples[mid] + *std::max_element(samples, samples + mid)) / 2.0;
}

double SosFilter::push(double sample) {
  if (!initialized_) {
    for (int i = 0; i < 3; ++i) {
      z_[i][0] = kSections[i].zi0 * sample;
      z_[i][1] = kSections[i].zi1 * sample;
    }
    initialized_ = true;
  }
  for (int i = 0; i < 3; ++i) {
    const auto &s = kSections[i];
    const double y = s.b0 * sample + z_[i][0];
    z_[i][0] = s.b1 * sample - s.a1 * y + z_[i][1];
    z_[i][1] = s.b2 * sample - s.a2 * y;
    sample = y;
  }
  return sample;
}

double PeakDsp::spectralBpm(const double *ir, int first, int end) {
  const int n = end - first;
  const double mean = std::accumulate(ir + first, ir + end, 0.0) / n;
  for (int i = 0; i < n; ++i) {
    const double hann = 0.5 - 0.5 * std::cos(2 * kPi * i / n);
    scalar_[i] = (ir[first + i] - mean) * hann;
  }
  // Goertzel evaluates exactly the periodogram bins in the accepted band
  // without allocating a 4096-point complex FFT buffer.
  double best = -1;
  int bestBin = kFirstBin;
  for (int bin = kFirstBin; bin <= kLastBin; ++bin) {
    const double coefficient = 2 * std::cos(2 * kPi * bin / kNfft);
    double a = 0, b = 0;
    for (int i = 0; i < n; ++i) {
      const double c = scalar_[i] + coefficient * a - b;
      b = a;
      a = c;
    }
    const double power = a * a + b * b - coefficient * a * b;
    if (power > best) {
      best = power;
      bestBin = bin;
    }
  }
  return 60.0 * bestBin * kSampleHz / kNfft;
}

Quality PeakDsp::analyze(const double *ir, int count, double startSeconds, int first, int end,
                         int minimumIntervals, uint16_t *selected) {
  Quality result{};
  result.spectralBpm = spectralBpm(ir, first, end);
  for (int i = first; i < end; ++i) {
    scalar_[i - first] = -ir[i];
  }
  const double center = median(scalar_, end - first);
  for (int i = first; i < end; ++i) {
    scalar_[i - first] = std::abs(-ir[i] - center);
  }
  const double scale = 1.4826 * median(scalar_, end - first);
  int candidateCount = 0;
  if (scale > 0) {
    const double low = center - 0.15 * scale;
    const double high = center + 0.60 * scale;
    int peak = -1;
    for (int i = 0; i <= count; ++i) {
      if (i < count && -ir[i] > low) {
        if (peak < 0 || ir[i] < ir[peak]) {
          peak = i;
        }
      } else if (peak >= 0) {
        if (peak >= first && peak < end && -ir[peak] >= high) {
          candidates_[candidateCount++] = static_cast<uint16_t>(peak);
        }
        peak = -1;
      }
    }
  }
  std::sort(candidates_, candidates_ + candidateCount, [ir](uint16_t a, uint16_t b) {
    return ir[a] == ir[b] ? a < b : ir[a] < ir[b];
  });
  int picked = 0;
  for (int i = 0; i < candidateCount; ++i) {
    const int x = candidates_[i];
    if (std::none_of(selected, selected + picked,
                     [x](uint16_t y) { return std::abs(x - y) < kLockout; })) {
      selected[picked++] = static_cast<uint16_t>(x);
    }
  }
  std::sort(selected, selected + picked);
  result.peakCount = picked;
  if (picked == 0) {
    selected[0] = UINT16_MAX;
  }
  result.intervalCount = std::max(0, picked - 1);
  if (result.intervalCount < minimumIntervals) {
    result.reasons[0] = Reason::TooFewIntervals;
    return result;
  }

  // Time values are obtained from integer ticks, as in NumPy's time grid.
  const auto seconds = [startSeconds](int index) {
    return (std::llround(startSeconds * 1000) + 10 * index) / 1000.0;
  };
  double intervals[kMaxPeaks];
  for (int i = 0; i < result.intervalCount; ++i) {
    intervals[i] = seconds(selected[i + 1]) - seconds(selected[i]);
  }
  const double period = median(intervals, result.intervalCount);
  int regular = 0;
  for (int i = 0; i < result.intervalCount; ++i) {
    regular += std::abs(intervals[i] - period) <= 0.25 * period;
  }
  result.regularity = static_cast<double>(regular) / result.intervalCount;
  result.intervalBpm = 60.0 / period;
  if (result.regularity < 0.80) {
    result.reasons[0] = Reason::IrregularIntervals;
  }
  if (std::abs(result.spectralBpm - result.intervalBpm) > 5.0) {
    result.reasons[result.reasons[0] == Reason::None ? 0 : 1] = Reason::SpectralDisagreement;
  }
  return result;
}
}  // namespace ppg
