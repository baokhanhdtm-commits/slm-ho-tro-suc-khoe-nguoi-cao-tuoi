#include "../sensor_test/ppg_realtime_core.h"

#include <cstdio>
#include <cstring>

namespace {
ppg::RealtimeCore engine;

void event(void *, const ppg::Event &e, const uint16_t *peaks) {
  const auto &q = e.quality;
  std::printf("E,%lld,%s,%s,%lld,%lld,%lld,%d,%.17g,%.17g,%.17g,%.17g,%d,%s,%s",
              (long long)e.time, ppg::stateName(e.state), ppg::reasonName(e.reason),
              (long long)e.expiry, (long long)e.start, (long long)e.end, e.hasQuality,
              q.bpm(), q.intervalBpm, q.spectralBpm, q.regularity, q.intervalCount,
              ppg::reasonName(q.reasons[0]), ppg::reasonName(q.reasons[1]));
  for (int i = 0; e.hasQuality && i < q.peakCount; ++i) {
    std::printf(",%u", peaks[i]);
  }
  std::putchar('\n');
}

void trace(void *, ppg::Tick tick, double value) {
  std::printf("G,%lld,%.17g\n", (long long)tick, value);
}
}

int main(int argc, char **argv) {
  const auto mode = argc > 1 && std::strcmp(argv[1], "adaptive") == 0 ? ppg::Mode::Adaptive : ppg::Mode::Baseline30;
  engine.start(mode, nullptr, event, trace);
  char line[128];
  while (std::fgets(line, sizeof(line), stdin)) {
    long long now = 0, tick = 0;
    int red = 0, ir = 0;
    if (std::sscanf(line, "S,%lld,%lld,%d,%d", &now, &tick, &red, &ir) == 4) {
      engine.sample(now, tick, red, ir);
    } else if (std::sscanf(line, "T,%lld", &now) == 1) {
      engine.advance(now);
    } else if (std::sscanf(line, "F,%lld", &now) == 1) {
      engine.advance(now);
      engine.fault(now, ppg::Reason::SensorIoError);
    } else if (std::sscanf(line, "X,%lld", &now) == 1) {
      engine.finish(now);
    } else {
      std::fputs("bad replay input\n", stderr);
      return 2;
    }
  }
}
