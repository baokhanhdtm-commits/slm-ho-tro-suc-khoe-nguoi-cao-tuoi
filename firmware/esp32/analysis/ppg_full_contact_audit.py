"""Describe the entire contact timeline without changing the production BPM gate."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

from ppg_acquisition_audit import MAX_18_BIT_CODE
from ppg_peak_check import EDGE_SECONDS, LOCKOUT_SECONDS, SAMPLE_HZ, filter_ppg, plt, read_ppg_log
from ppg_periodicity import measure_segment
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    MAX_INTERVAL_DEVIATION,
    MAX_SAMPLE_GAP_MS,
    PreparedPPGWindow,
    evaluate_window,
    negative_two_threshold_peaks,
    prepare_window,
    two_threshold_peaks,
)

DETECTORS = {"V0": two_threshold_peaks, "V0-Negative": negative_two_threshold_peaks}
FIXED_SEGMENTS = ((0, 5), (5, 15), (15, 25), (25, 35), (35, 45), (45, 55))
DIAGNOSTIC_PAIRS = ((5, 25), (30, 50))
F_ORDERS = {"F1": (0x24, 0x30, 0x40), "F2": (0x30, 0x40, 0x24), "F3": (0x40, 0x24, 0x30)}


@dataclass(frozen=True)
class Trace:
    raw_time: np.ndarray
    raw: np.ndarray
    time: np.ndarray
    values: np.ndarray
    valid: np.ndarray


def phase_windows(metadata):
    """Return the 30-second slices for F, relative to first contact."""
    trial = metadata["trial"]
    origin = int(metadata["contact_start_ms"])
    end = int(metadata.get("finger_release_ms") or metadata["capture_end_ms"])
    starts, levels = zip(*[
        (int(start), int(led, 16))
        for start, led in (metadata[f"led_phase_{n}"].split(",") for n in range(1, 4))
    ])
    if starts[0] != origin or levels != F_ORDERS[trial]:
        raise ValueError(f"{trial}: unexpected LED order or first phase marker")
    segments = []
    for start, stop, level in zip(starts, (*starts[1:], end), levels, strict=True):
        if stop - start < 45000:
            raise ValueError(f"{trial}: LED phase 0x{level:02X} shorter than 45 s")
        left = (start - origin) / 1000 + 10
        segments.append((f"0x{level:02X}", left, left + 30))
    return segments


def make_trace(samples, origin, left, right):
    times = (samples[:, 0] - origin) / 1000
    chosen = (times >= left) & (times < right)
    times, levels = times[chosen], samples[chosen, 1:]
    if len(times) < round(0.99 * (right - left) * SAMPLE_HZ):
        raise ValueError(f"Insufficient samples in {left:g}–{right:g} s")
    gaps = np.diff(times)
    limit = MAX_SAMPLE_GAP_MS / 1000 + 1e-9
    if np.any((gaps < 0) | (gaps > limit)) or times[0] - left > limit or right - times[-1] > limit:
        raise ValueError(f"Discontinuous PPG timestamps in {left:g}–{right:g} s")
    ticks, index, counts = np.unique(times, return_inverse=True, return_counts=True)
    averaged = np.column_stack([np.bincount(index, weights=col) / counts for col in levels.T])
    grid, values = filter_ppg(ticks, averaged)
    valid = (grid >= left + EDGE_SECONDS) & (grid < right - EDGE_SECONDS)
    return Trace(times, levels, grid, values, valid)


def interval_details(time, points):
    distances = np.diff(time[points])
    if not len(distances):
        return {"intervals": 0, "median_s": None, "unusual": []}
    typical = float(np.median(distances))
    unusual = []
    for index in np.flatnonzero(np.abs(distances - typical) > MAX_INTERVAL_DEVIATION * typical):
        duration = float(distances[index])
        unusual.append({
            "first_s": float(time[points[index]]), "second_s": float(time[points[index + 1]]),
            "interval_s": duration, "ratio": duration / typical,
            "kind": "long" if duration > typical else "short",
        })
    return {"intervals": len(distances), "median_s": typical, "unusual": unusual}


def segment_metrics(trace, left, right):
    mask = trace.valid & (trace.time >= left) & (trace.time < right)
    samples = trace.values[mask]
    raw = trace.raw[(trace.raw_time >= left) & (trace.raw_time < right)]
    if len(samples) < 2 * SAMPLE_HZ or len(raw) < 2 * SAMPLE_HZ:
        raise ValueError(f"Too few samples after removing filter edges in {left:g}–{right:g} s")
    moments = {}
    for idx, name in enumerate(("red", "ir")):
        signal = samples[:, idx]
        channel = raw[:, idx]
        scale = float(np.median(channel))
        ac = float(np.diff(np.percentile(signal, [5, 95]))[0])
        drift = float(np.median(channel[-200:]) - np.median(channel[:200]))
        acf = measure_segment(trace.time[mask], signal)
        moments[name] = {
            "dc": scale, "ac": ac, "ac_dc_pct": 100 * ac / scale if scale > 0 else None,
            "dc_drift_pct": 100 * drift / scale if scale > 0 else None,
            "acf": acf.correlation, "acf_period_s": acf.period_s,
            "max_adc": int(channel.max()), "rail_samples": int(np.count_nonzero(channel >= MAX_18_BIT_CODE)),
        }
    rr = {}
    for method, detector in DETECTORS.items():
        window_time = trace.time[mask]
        peaks = detector(samples[:, 1], np.ones(len(samples), dtype=bool), round(LOCKOUT_SECONDS * SAMPLE_HZ))
        rr[method] = interval_details(window_time, peaks)
    correlation = float(np.corrcoef(samples.T)[0, 1]) if np.all(samples.std(axis=0) > 0) else None
    return {"segment_s": [left, right], "red_ir_corr": correlation, **moments, "intervals": rr}


def from_d_trial(entry, directory):
    samples, metadata = read_ppg_log(directory / entry["log"])
    name = entry["id"]
    start = int(metadata["contact_start_ms"])
    end = int(metadata["capture_end_ms"])
    if end - start != 55000:
        raise ValueError(f"{name} has an unexpected contact duration")
    trace = make_trace(samples, start, 0, 55)
    return samples, metadata, {
        "trial": name, "source": entry["log"], "max_adc": int(trace.raw.max()),
        "headroom_pct": float(100 * (1 - trace.raw.max() / MAX_18_BIT_CODE)),
        "fixed": [segment_metrics(trace, a, b) for a, b in FIXED_SEGMENTS],
        "paired": [segment_metrics(trace, a, b) for a, b in DIAGNOSTIC_PAIRS],
    }


def from_experiment(path):
    samples, metadata = read_ppg_log(path)
    name = metadata["trial"]
    start = int(metadata["contact_start_ms"])
    if metadata["capture_status"] not in {"complete", "complete_timed"}:
        raise ValueError(f"{name} has an incomplete recording")
    if name in F_ORDERS:
        # Slice before filtering so filtfilt cannot spread a LED step into the scored data.
        segments = [
            {"led": led, **segment_metrics(make_trace(samples, start, a, b), a, b)}
            for led, a, b in phase_windows(metadata)
        ]
    else:
        if name not in {"E1", "E2", "E3"} or int(metadata.get("finger_release_ms") or metadata["capture_end_ms"]) - start < 120000:
            raise ValueError(f"{name} does not contain a complete E trial")
        trace = make_trace(samples, start, 0, 120)
        segments = [segment_metrics(trace, a, a + 20) for a in range(0, 120, 20)]
    return {"trial": name, "source": path.name, "fixed": segments}


def plot_review(name, samples, metadata, output):
    ir = prepare_window(samples, metadata)
    red = prepare_window(samples, metadata, channel="red")
    if not isinstance(ir, PreparedPPGWindow) or not isinstance(red, PreparedPPGWindow):
        raise ValueError(f"{name} has no production window to inspect")
    zero = (int(metadata["contact_start_ms"]) - samples[0, 0]) / 1000
    time = ir.time - zero
    rows, selected = {}, {}
    for name_of_method, detector in DETECTORS.items():
        quality = evaluate_window(ir, detector)
        points = detector(ir.trace, ir.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
        rows[name_of_method] = {"final_bpm": quality.bpm, **interval_details(time, points)}
        selected[name_of_method] = points

    anomalies = sorted([(method, interval) for method, row in rows.items() for interval in row["unusual"]],
                       key=lambda item: abs(np.log(item[1]["ratio"])), reverse=True)[:4]
    panels = [(None, time[0], time[-1])]
    panels.extend((method, item["first_s"] - 1.15, item["second_s"] + 1.15) for method, item in anomalies)
    plt.rcParams.update({"font.family": ["Times New Roman", "DejaVu Serif"], "font.size": 11})
    fig, axes = plt.subplots(len(panels), 1, figsize=(12, 2.25 * len(panels)), layout="constrained", squeeze=False)
    fig.suptitle(f"{name} | Rà khoảng nhịp trong cửa sổ BPM gốc", fontsize=16, fontweight="bold")
    for index, ((method, left, right), ax) in enumerate(zip(panels, axes.ravel(), strict=True)):
        mask = (time >= left) & (time <= right)
        # Scale each channel once within the production window to make morphology comparable.
        ir_scale = np.percentile(np.abs(ir.trace[ir.valid]), 95) or 1
        red_scale = np.percentile(np.abs(red.trace[red.valid]), 95) or 1
        ax.plot(time[mask], ir.trace[mask] / ir_scale, color="black", linewidth=0.8, label="IR")
        ax.plot(time[mask], red.trace[mask] / red_scale + 3, color="black", alpha=0.65, linewidth=0.7, label="Red")
        for key, marker in (("V0", "o"), ("V0-Negative", "v")):
            visible = selected[key][mask[selected[key]]]
            ax.scatter(time[visible], ir.trace[visible] / ir_scale, edgecolor="black",
                       facecolor="none" if key == "V0" else "black", marker=marker, s=22, label=key)
        if method:
            _, item = anomalies[index - 1]
            ax.axvspan(item["first_s"], item["second_s"], color="black", alpha=0.13)
            ax.set_title(f"{method} | {item['first_s']:.2f}–{item['second_s']:.2f} s | "
                         f"{item['interval_s']:.2f} s, {item['ratio']:.2f} lần trung vị", loc="left")
        ax.set_xlim(left, right)
        ax.set_ylabel("Biên độ chuẩn hóa")
        ax.grid(alpha=0.12)
    axes[0, 0].legend(loc="upper right", ncol=4, frameon=False)
    axes[-1, 0].set_xlabel("Giây từ lúc nhận tiếp xúc")
    fig.savefig(output / f"{name}_interval_review.png", dpi=145)
    plt.close(fig)
    return rows


def summary_report(rows, findings):
    lines = [
        "KIỂM TRA TOÀN BỘ 55 GIÂY TIẾP XÚC MAX30102",
        "- Đoạn cố định bao phủ [0,55) s từ mốc tiếp xúc. Hai đoạn 5–25 và 30–50 s dùng để đối chiếu cặp.",
        "- DC là trung vị số đếm. AC là P95 trừ P5 sau lọc. Trôi DC so sánh trung vị 2 s cuối với 2 s đầu. Red–IR là r ở độ trễ 0.",
        "- Bỏ 1 s mỗi đầu khỏi chỉ số dùng tín hiệu lọc. Mẫu đầu và cuối vẫn tham gia thống kê ADC thô. ACF dùng các đỉnh tương quan trễ 0,50–1,43 s.",
        "- Các khoảng nhịp lệch trên 25% trung vị của đoạn được đánh dấu để rà soát. Các cờ này không sửa kết quả BPM từ bộ đối chứng.",
        "",
    ]
    for key in ("fixed", "paired"):
        details = []
        for row in rows:
            for metrics in row[key]:
                a, b = metrics["segment_s"]
                red, ir = metrics["red"], metrics["ir"]
                details.append([
                    row["trial"], f"{a:g}–{b:g}", number(red["acf"], 3), number(ir["acf"], 3),
                    number(red["ac_dc_pct"], 3), number(ir["ac_dc_pct"], 3), number(red["dc_drift_pct"], 3),
                    number(ir["dc_drift_pct"], 3), number(metrics["red_ir_corr"], 3),
                    *[f"{len(item['unusual'])}/{item['intervals']}" for item in metrics["intervals"].values()],
                ])
        lines.extend([
            "ĐOẠN CỐ ĐỊNH" if key == "fixed" else "ĐỐI CHIẾU ĐOẠN SỚM VÀ MUỘN",
            table(["Lượt", "Giây", "ACF Red", "ACF IR", "AC/DC Red %", "AC/DC IR %", "Trôi Red %", "Trôi IR %",
                   "r Red–IR", "Lệch V0", "Lệch V0-Negative"], details), "",
        ])
    lines.append("KHOẢNG NHỊP BẤT THƯỜNG TRONG CỬA SỔ BPM GỐC")
    for name, methods in findings.items():
        for method, result in methods.items():
            lines.append(f"{name} | {method} | BPM cuối {number(result['final_bpm'], 2)} | trung vị {number(result['median_s'], 2)} s")
            for interval in result["unusual"]:
                lines.append(f"- {interval['first_s']:.2f}–{interval['second_s']:.2f} s, "
                             f"Δ {interval['interval_s']:.2f} s, {interval['ratio']:.2f} lần trung vị")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--experiment-log", type=Path, action="append", default=[])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows, findings = [], {}
    for entry in json.loads(args.manifest.read_text(encoding="utf-8")):
        samples, metadata, row = from_d_trial(entry, args.manifest.parent)
        rows.append(row)
        if entry["id"] in {"D2-4", "D4-4"}:
            findings[entry["id"]] = plot_review(entry["id"], samples, metadata, args.output)
    (args.output / "full_contact_segments.jsonl").write_text(
        "\n".join(json.dumps(row, allow_nan=False) for row in rows) + "\n", encoding="utf-8")
    (args.output / "full_contact_report.txt").write_text(summary_report(rows, findings), encoding="utf-8")
    (args.output / "anomalous_intervals.json").write_text(json.dumps(findings, indent=2), encoding="utf-8")
    if args.experiment_log:
        experiments = [from_experiment(path) for path in args.experiment_log]
        (args.output / "experiment_segments.jsonl").write_text(
            "\n".join(json.dumps(row, allow_nan=False) for row in experiments) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
