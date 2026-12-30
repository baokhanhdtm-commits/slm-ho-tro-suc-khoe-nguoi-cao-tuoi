"""Compare Python and portable ESP32-S3 C++ on clocked, archived telemetry."""

import argparse
from collections import Counter
import json
from math import isfinite
from pathlib import Path
import subprocess

import numpy as np

from ppg_peak_check import LOCKOUT_SECONDS, SAMPLE_HZ
from ppg_quality_check import PreparedPPGWindow, negative_two_threshold_peaks
from ppg_realtime import RealtimePPG, raw_sample
from ppg_realtime_replay import catalogue

FILTER_ATOL = 1e-5
BPM_ATOL = 1e-6
REGULARITY_ATOL = 1e-9
PEAK_TOL_SAMPLES = 1
MODES = {"baseline": (30,), "adaptive": (30, 20, 15, 10)}


def input_rows(path):
    now = 0
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            sample = raw_sample(line.rstrip())
            if sample:
                arrival, tick, red, ir = sample
                now = max(now, arrival, tick)
                yield "S", now, tick, red, ir
            elif line.startswith(("STATE,", "PPG_DIAG,", "RAW,")):
                fields = line.split(",")
                try:
                    now = max(now, int(fields[2 if fields[0] == "RAW" else 1]))
                except (ValueError, IndexError):
                    continue
                yield ("F" if fields[0] == "STATE" and fields[2] != "1" else "T"), now
    yield "X", now


def synthetic():
    for t in range(0, 120000, 10):
        if 47000 <= t < 47600:
            if t == 47500:
                yield "T", t
            continue
        if t < 2000 or 38000 <= t < 40000 or t >= 118000:
            red, ir = 700, 800
        elif 85000 <= t < 85050:
            red, ir = 250000, 260000
        else:
            wave = np.cos(t * (2 * np.pi * 1.1 / 1000))
            red, ir = int(120000 + 400 * wave), int(121000 + 400 * wave)
        yield "S", t + 2, t, red, ir
    yield "F", 120000
    yield "X", 120010


def python_run(lengths, rows):
    grid, events = [], []

    def observe_window(_now, window, _raw, _quality):
        if isinstance(window, PreparedPPGWindow):
            points = negative_two_threshold_peaks(window.trace, window.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
            events[-1]["peaks"] = points.tolist()

    engine = RealtimePPG(events.append, window_lengths=lengths, observe_window=observe_window,
                         observe_filter=lambda tick, value: grid.append((tick, value)))
    for kind, now, *sample in rows:
        if kind == "S":
            engine.feed(now, *sample)
        elif kind == "X":
            engine.finish(now)
        else:
            engine.advance(now)
            if kind == "F":
                engine.fault(now, "sensor_io_error")
    return grid, events


def cpp_run(executable, mode, rows):
    data = "".join(",".join(map(str, row)) + "\n" for row in rows)
    completed = subprocess.run([str(executable.resolve()), mode], input=data, text=True,
                               capture_output=True, check=True, timeout=60)
    grid, events = [], []
    for line in completed.stdout.splitlines():
        kind, *row = line.split(",")
        if kind == "G":
            grid.append((int(row[0]), float(row[1])))
            continue
        time, state, reason, expire, start, end, has_q, bpm, interval, spectral, regularity, n, r0, r1, *peaks = row
        values = [float(value) for value in (bpm, interval, spectral, regularity)]
        bpm, interval, spectral, regularity = [n if isfinite(n) else None for n in values]
        expires, left, right = [int(value) if int(value) >= 0 else None for value in (expire, start, end)]
        events.append({
            "time_ms": int(time), "state": state, "reason": reason or None, "valid_until_ms": expires,
            "window_start_ms": left, "window_end_ms": right, "bpm": bpm,
            "quality": {"interval_candidate_bpm": interval, "spectral_candidate_bpm": spectral,
                        "regular_interval_fraction": regularity, "interval_count": int(n),
                        "reasons": tuple(reason for reason in (r0, r1) if reason)} if has_q == "1" else None,
            "peaks": list(map(int, peaks)),
        })
    return grid, events


def compare(python, cpp):
    grid, events = python
    other_grid, other_events = cpp
    mismatches = []
    maxima = {"filter_abs": 0.0, "peak_samples": 0, "bpm_abs": 0.0, "regularity_abs": 0.0}
    if len(grid) != len(other_grid):
        mismatches.append(f"grid rows {len(grid)} vs {len(other_grid)}")
    if grid and other_grid and len(grid) == len(other_grid):
        a = np.asarray(grid)
        b = np.asarray(other_grid)
        maxima["filter_abs"] = float(np.max(np.abs(a[:, 1] - b[:, 1])))
        if not np.array_equal(a[:, 0], b[:, 0]) or maxima["filter_abs"] > FILTER_ATOL:
            mismatches.append("filter values or ticks")
    if len(events) != len(other_events):
        mismatches.append(f"events {len(events)} vs {len(other_events)}")
    exact_fields = "time_ms state reason valid_until_ms window_start_ms window_end_ms".split()
    numeric_fields = ("interval_candidate_bpm", "spectral_candidate_bpm", "regular_interval_fraction")

    def compare_numeric(x, y, tolerance, bound, label):
        if x is None or y is None:
            if x != y:
                mismatches.append(label)
            return
        delta = abs(x - y)
        maxima[bound] = max(maxima[bound], delta)
        if delta > tolerance:
            mismatches.append(label)

    for e, other in zip(events, other_events):
        label = str(e["time_ms"])
        for field in exact_fields:
            if e[field] != other[field]:
                mismatches.append(f"{label} {field} {e[field]} vs {other[field]}")
        compare_numeric(e["bpm"], other["bpm"], BPM_ATOL, "bpm_abs", label + " BPM")
        q, ref = e["quality"], other["quality"]
        if q is None or ref is None:
            if q != ref:
                mismatches.append(label + " missing quality")
            continue
        for field in ("reasons", "interval_count"):
            if q[field] != ref[field]:
                mismatches.append(f"{label} {field} {q[field]} vs {ref[field]}")
        for field in numeric_fields:
            regular = field == "regular_interval_fraction"
            compare_numeric(q[field], ref[field], REGULARITY_ATOL if regular else BPM_ATOL,
                            "regularity_abs" if regular else "bpm_abs", f"{label} {field} {q[field]} vs {ref[field]}")
        a, b = e.get("peaks", []), other["peaks"]
        if len(a) != len(b):
            mismatches.append(f"{label} peak count {len(a)} vs {len(b)}")
        elif a:
            discrepancy = max(abs(x - y) for x, y in zip(a, b))
            maxima["peak_samples"] = max(maxima["peak_samples"], discrepancy)
            if discrepancy > PEAK_TOL_SAMPLES:
                mismatches.append(f"{label} peak positions differ by {discrepancy} samples")
    return {
        "grid_samples": len(grid), "events": len(events), "accepted": sum(e["bpm"] is not None for e in events),
        "decisions": sum(e["quality"] is not None for e in events),
        "diagnosed_peaks": sum(len(e.get("peaks", [])) for e in events),
        "maxima": maxima, "mismatch_count": len(mismatches), "examples": mismatches[:12],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensor_root", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--trial", action="append", help="Limit to specific replay names for debugging")
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    all_captures = [(c.name, c.archive_status, c.file) for c in catalogue(args.sensor_root)
                    if c.archive_status in {"completed", "failed"}]
    all_captures.append(("synthetic", "fixture", None))
    results = []
    for trial, status, path in all_captures:
        if args.trial and trial not in args.trial:
            continue
        rows = list(input_rows(path) if path else synthetic())
        for mode, lengths in MODES.items():
            result = compare(python_run(lengths, rows), cpp_run(args.binary, mode, rows))
            results.append({"trial": trial, "mode": mode, "archive_status": status, **result})
            if result["mismatch_count"]:
                print(trial, mode, result["examples"][:3], flush=True)
    args.report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print("Replay", dict(Counter(row["archive_status"] for row in results)), flush=True)
    print("Maxima", {key: max(row["maxima"][key] for row in results) for key in results[0]["maxima"]}, flush=True)
    if any(result["mismatch_count"] for result in results):
        raise SystemExit("C++ replay differs from Python")


if __name__ == "__main__":
    main()
