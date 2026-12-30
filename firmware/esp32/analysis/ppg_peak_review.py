"""Plot raw and filtered PPG against the current detector for visual review."""

import argparse
import json
from pathlib import Path

import numpy as np

from ppg_peak_check import LOCKOUT_SECONDS, SAMPLE_HZ, hysteresis_peaks, plt, read_ppg_log
from ppg_quality_check import PreparedPPGWindow, prepare_window


def plot_trials(entries, root, output):
    plt.rcParams.update({"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"]})
    figure, axes = plt.subplots(len(entries), 3, figsize=(16, 2.3 * len(entries)),
                               sharey="row", layout="constrained", squeeze=False)
    figure.suptitle("Rà đỉnh MAX30102 — tín hiệu thô, tín hiệu lọc và bộ hai ngưỡng")
    for entry, panels in zip(entries, axes):
        samples, metadata = read_ppg_log(root / entry["log"])
        ir = prepare_window(samples, metadata)
        red = prepare_window(samples, metadata, channel="red")
        if not isinstance(ir, PreparedPPGWindow) or not isinstance(red, PreparedPPGWindow):
            for panel in panels:
                panel.set_title(entry["id"] + " | Không có cửa sổ tiếp xúc đạt")
            continue
        time = ir.time - ir.time[0]
        origin_ms = samples[0, 0] + round(ir.time[0] * 1000)
        raw_time = (samples[:, 0] - origin_ms) / 1000
        peaks, _ = hysteresis_peaks(ir.trace, ir.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
        center = np.median(ir.trace[ir.valid])
        mad_scale = 1.4826 * np.median(np.abs(ir.trace[ir.valid] - center)) or 1
        ir_scaled = (ir.trace - center) / mad_scale
        red_scale = np.percentile(np.abs(red.trace[red.valid]), 95) or 1
        raw = samples[(raw_time >= 0) & (raw_time < 30), 2]
        raw_center = np.median(raw)
        raw_scale = np.percentile(np.abs(raw - raw_center), 95) or 1
        for block, panel in enumerate(panels):
            left, right = block * 10, (block + 1) * 10
            chosen = (raw_time >= left) & (raw_time < right)
            panel.plot(raw_time[chosen], 6 + (samples[chosen, 2] - raw_center) / raw_scale,
                       color="black", linewidth=0.45, linestyle=":")
            panel.plot(time[ir.valid], ir_scaled[ir.valid], color="black", linewidth=0.7)
            panel.plot(time[red.valid], -6 + red.trace[red.valid] / red_scale,
                       color="black", linewidth=0.55)
            for threshold in (-0.15, 0.60):
                panel.axhline(threshold, color="black", linewidth=0.5, linestyle="--")
            panel.scatter(time[peaks], ir_scaled[peaks], facecolors="none", edgecolors="black", s=14)
            # The full amplitude is retained for analysis. Limit only the drawing to keep the pulse visible.
            panel.set(xlim=(left, right), ylim=(-9, 9), xticks=np.arange(left, right + 1),
                      title=f"{entry['id']} | {left}–{right} giây")
            panel.set_yticks((-6, 0, 6), ("Red lọc", "IR lọc", "IR thô"))
            panel.grid(axis="x", color="#dddddd", linewidth=0.4)
    figure.supxlabel("Giây từ đầu cửa sổ | vòng tròn là đỉnh IR được giữ | nét đứt là hai ngưỡng")
    figure.savefig(output, dpi=160)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    entries = json.loads(args.manifest.read_text(encoding="utf-8"))
    args.output.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(entries), 5):
        batch = entries[start:start + 5]
        name = f"peak_review_{batch[0]['id']}_{batch[-1]['id']}.png"
        plot_trials(batch, args.manifest.parent, args.output / name)


if __name__ == "__main__":
    main()
