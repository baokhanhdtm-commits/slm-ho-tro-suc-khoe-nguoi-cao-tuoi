"""Check the preregistered realtime window policies on archived PPG–ECG."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

from bidmc_ppg_benchmark import DEVELOPMENT, read_checksums, subject_id
from ppg_ablation import PTT_HOLDOUT
from ppg_ecg_audit import ECG_HZ, load_xqrs, read_audit_record
from ppg_low_hr_benchmark import ptt_pleth, sitting_record, verified_bytes
from ppg_peak_check import EDGE_SECONDS, LOCKOUT_SECONDS, SAMPLE_HZ
from ppg_periodicity_benchmark import number, table
from ppg_polarity_benchmark import harm_label
from ppg_quality_check import PreparedPPGWindow, QualityResult, evaluate_window, negative_two_threshold_peaks
from ppg_realtime import CONTACT_GUARD_MS, UPDATE_MS, CausalBandpass, min_intervals_for
from ppg_window_study import POLICIES, percent, write_jsonl

ALL_LENGTHS = (10, 15, 20, 30)
NONINFERIORITY_BPM = 1.0
BOOTSTRAP_SEED = 42


def valid_slices(signal):
    indices = np.flatnonzero(np.diff(np.r_[False, np.isfinite(signal), False]))
    return [slice(first, last) for first, last in indices.reshape(-1, 2)]


def causal_pleth(pleth, rate):
    # PTT/BIDMC have higher native sampling rates. Low-pass before downsampling
    # and hold the last arrived raw-rate value (never interpolate from ahead).
    sos = butter(4, 30, fs=rate, output="sos")
    filtered = np.full(len(pleth), np.nan)
    for segment in valid_slices(pleth):
        values = pleth[segment]
        filtered[segment] = sosfilt(sos, values, zi=sosfilt_zi(sos) * values[0])[0]
    native_indices = np.arange(len(pleth) * SAMPLE_HZ // rate, dtype=np.int64) * rate // SAMPLE_HZ
    grid = filtered[native_indices]
    result = np.full(len(grid), np.nan)
    for segment in valid_slices(grid):
        result[segment] = CausalBandpass().push(grid[segment])
    return grid, result


def ecg_reference(peaks, left, right):
    a, b = np.searchsorted(peaks, (left, right))
    inside = peaks[a:b]
    if len(inside) < 4 or inside[-1] - inside[0] < 0.75 * (right - left):
        return None
    gaps = np.diff(inside)
    if gaps.min() < 0.25 or gaps.max() > 2.0:
        return None
    return float(60 / np.median(gaps))


def assess_window(grid, trace, end, length):
    n = SAMPLE_HZ * length
    start = end - n
    if start < 0:
        return QualityResult(reasons=("insufficient_ppg_samples",))
    timing = QualityResult(window_start_ms=10 * start, window_end_ms=10 * end)
    prepared = trace[start:end]
    if not np.all(np.isfinite(prepared)):
        return QualityResult(reasons=("missing_pleth",), window_start_ms=10 * start, window_end_ms=10 * end)
    if np.ptp(grid[start:end]) == 0:
        return QualityResult(reasons=("flat_pleth",), window_start_ms=10 * start, window_end_ms=10 * end)
    time = np.arange(n) / SAMPLE_HZ
    valid = (time >= EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
    window = PreparedPPGWindow(time, prepared, valid, timing)
    return evaluate_window(window, negative_two_threshold_peaks, min_intervals=min_intervals_for(length))


def ecg_records(root):
    ptt = root / "ptt_records"
    checksums = read_checksums(ptt)
    for path in sorted(ptt.glob("s*_sit.dat")):
        person = int(path.stem[1:].split("_", 1)[0])
        specs, rate, frames, peaks = sitting_record(ptt, path.stem, checksums)
        pleth = ptt_pleth(ptt, path.stem, specs, frames, checksums)
        split = "test" if person in PTT_HOLDOUT else "dev"
        yield "PTT", split, str(person), path.stem, rate, pleth, peaks
    bidmc = root / "records"
    checksums = read_checksums(bidmc)
    detector = load_xqrs(root / "bpm_tuning/deps")
    headers = {}
    for path in sorted(bidmc.glob("bidmc??.dat")):
        verified = verified_bytes(path.with_suffix(".hea"), checksums).decode("ascii")
        headers[path.stem] = subject_id(verified, path.stem)
    dev = {headers[f"bidmc{n:02}"] for n in DEVELOPMENT}
    for name, subject in headers.items():
        _, waveforms, _, peaks = read_audit_record(bidmc, int(name[-2:]), checksums, detector)
        split = "dev" if subject in dev else "test"
        yield "BIDMC", split, subject, name, ECG_HZ, waveforms["PLETH"], peaks


def score_record(dataset, split, subject, name, rate, pleth, peaks):
    grid, trace = causal_pleth(pleth, rate)
    guard = CONTACT_GUARD_MS * SAMPLE_HZ // 1000
    step = UPDATE_MS * SAMPLE_HZ // 1000
    bad = np.flatnonzero(~np.isfinite(grid))
    duration_ms = len(grid) * 1000 // SAMPLE_HZ
    for end in range(10 * SAMPLE_HZ, len(grid) - guard + 1, step):
        observed = end + guard
        rough = {length: assess_window(grid, trace, end, length) for length in ALL_LENGTHS}
        results = {}
        for policy, lengths in POLICIES.items():
            if end < min(lengths) * SAMPLE_HZ:
                continue
            chosen = next((length for length in lengths if rough[length].bpm is not None), min(lengths))
            item = rough[chosen]
            # The last 100 ms are known by decision time. Do not publish a
            # previously valid window if the input is already missing.
            current_available = bool(np.all(np.isfinite(grid[end:observed])))
            bpm = item.bpm if current_available else None
            ttl_end = min(observed + step, len(grid))
            next_gap = np.searchsorted(bad, observed)
            if next_gap < len(bad):
                ttl_end = min(ttl_end, bad[next_gap])
            results[policy] = {
                "bpm": bpm, "chosen_s": chosen, "valid_ms": 10 * (ttl_end - observed) if bpm is not None else 0,
                "reasons": item.reasons if current_available else (*item.reasons, "current_pleth_missing"),
            }
        end_s = end / SAMPLE_HZ
        # ECG is evaluated afterwards. These references are never used above.
        common = ecg_reference(peaks, end_s - 9, end_s - 1)
        refs = {length: ecg_reference(peaks, end_s - length + EDGE_SECONDS, end_s - EDGE_SECONDS)
                for length in ALL_LENGTHS if length * SAMPLE_HZ <= end}
        for result in results.values():
            result["reference_own"] = refs[result["chosen_s"]]
        yield {
            "dataset": dataset, "split": split, "subject": subject, "record": name,
            "duration_ms": duration_ms, "observed_ms": 10 * observed, "window_end_ms": 10 * end,
            "reference_common": common, "policies": results,
            "fixed_quality": {length: asdict(quality) for length, quality in rough.items()},
        }


def errors(pairs):
    if not pairs:
        return {"n": 0, "mae": None, "rmse": None, "half": 0, "double": 0}
    estimated, reference = np.array(pairs).T
    delta = estimated - reference
    harmonics = Counter(harm_label(q, r) for q, r in pairs)
    return {"n": len(pairs), "mae": float(np.mean(np.abs(delta))), "rmse": float(np.sqrt(np.mean(delta**2))),
            "half": harmonics["half"], "double": harmonics["double"]}


def summarize(rows, policy):
    scoped = [row for row in rows if policy in row["policies"]]
    accepted = [row for row in scoped if row["policies"][policy]["bpm"] is not None]
    records = {row["record"]: row["duration_ms"] for row in rows}
    firsts = {}
    for row in accepted:
        firsts.setdefault(row["record"], row["observed_ms"] / 1000)
    refs = [(row["policies"][policy]["bpm"], row["reference_common"])
            for row in accepted if row["reference_common"] is not None]
    own = [(row["policies"][policy]["bpm"], row["policies"][policy]["reference_own"])
           for row in accepted if row["policies"][policy]["reference_own"] is not None]
    return {
        "records": len(records), "with_bpm": len(firsts),
        "median_first_s": median(firsts.values()) if firsts else None,
        "full_ms": sum(records.values()), "valid_ms": sum(row["policies"][policy]["valid_ms"] for row in accepted),
        "accepted": len(accepted), "evaluated": len(scoped),
        "reference_available": sum(row["reference_common"] is not None for row in scoped),
        "common": errors(refs), "own": errors(own),
    }


def compare_common(rows, policy, *, own_reference=False):
    pairs_base, pairs_new, clusters = [], [], defaultdict(list)
    for row in rows:
        old = row["policies"].get("30s", {})
        new = row["policies"].get(policy, {})
        base, candidate = old.get("bpm"), new.get("bpm")
        ref_base = old.get("reference_own") if own_reference else row["reference_common"]
        ref_candidate = new.get("reference_own") if own_reference else row["reference_common"]
        if all(v is not None for v in (ref_base, ref_candidate, base, candidate)):
            pairs_base.append((base, ref_base))
            pairs_new.append((candidate, ref_candidate))
            clusters[row["subject"]].append(abs(candidate - ref_candidate) - abs(base - ref_base))
    if not clusters:
        return {"baseline": errors([]), "candidate": errors([]), "delta": None, "ci95": None, "subjects": 0}
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    sums = np.array([sum(errors_by_person) for errors_by_person in clusters.values()])
    counts = np.array([len(errors_by_person) for errors_by_person in clusters.values()])
    indices = rng.integers(0, len(clusters), size=(2000, len(clusters)))
    bootstrap = sums[indices].sum(axis=1) / counts[indices].sum(axis=1)
    limits = np.percentile(bootstrap, [2.5, 97.5]).tolist() if len(clusters) > 1 else None
    return {"baseline": errors(pairs_base), "candidate": errors(pairs_new),
            "delta": float(sums.sum() / counts.sum()), "ci95": limits, "subjects": len(clusters)}


def intersect_all(rows):
    shared = [
        row for row in rows if row["reference_common"] is not None and
        all(row["policies"].get(name, {}).get("bpm") is not None for name in POLICIES)
    ]
    return {policy: errors([(row["policies"][policy]["bpm"], row["reference_common"]) for row in shared])
            for policy in POLICIES}


def only_new_windows(rows, policy):
    early, uncovered = [], []
    for row in rows:
        reference = row["reference_common"]
        estimate = row["policies"].get(policy, {}).get("bpm")
        baseline = row["policies"].get("30s")
        if reference is None or estimate is None:
            continue
        if baseline is None:
            early.append((estimate, reference))
        elif baseline["bpm"] is None:
            uncovered.append((estimate, reference))
    return {"before_30s": errors(early), "null_at_30s": errors(uncovered)}


def high_rate(rows, policy):
    high = [row for row in rows if row["reference_common"] is not None and row["reference_common"] > 120
            and policy in row["policies"]]
    accepted = [(row["policies"][policy]["bpm"], row["reference_common"])
                for row in high if row["policies"][policy]["bpm"] is not None]
    return {"eligible": len(high), "records": len({row["record"] for row in high}),
            "max_estimated": max((p for p, _ in accepted), default=None), **errors(accepted)}


def score_synthetic_high_rate():
    report = []
    for rate_bpm in (120, 125, 135, 150, 175):
        time = np.arange(35 * SAMPLE_HZ) / SAMPLE_HZ
        samples = np.cos(2 * np.pi * rate_bpm / 60 * time)
        filtered = CausalBandpass().push(samples)
        values = {}
        for length in ALL_LENGTHS:
            quality = assess_window(samples, filtered, 35 * SAMPLE_HZ, length)
            values[str(length)] = {
                "bpm": quality.bpm, "candidate": quality.interval_candidate_bpm,
                "spectral": quality.spectral_candidate_bpm, "reasons": quality.reasons,
            }
        report.append({"input_bpm": rate_bpm, "lengths": values})
    return report


def write_report(path, stats, synthetic):
    lines = [
        "KIỂM CHỨNG CỬA SỔ BPM VỚI PPG–ECG",
        "- PTT dùng đỉnh R đã chú thích. BIDMC dùng QRS đồng thuận ít nhất hai chuyển đạo. Chia theo người. PTT dùng tập giữ lại s2, s4, s5, s6, s8. BIDMC dùng nhóm phát triển đã định trước (02, 08, 16, 18, 41, 48) và đưa mọi bản ghi của cùng bệnh nhân vào cùng một phía.",
        "- Dùng các waveform thô đang lưu. Xử lý giám sát không có Red–IR và nền ADC của MAX30102. Kết quả kiểm chứng bộ chọn nhịp và BPM, các đặc tính tiếp xúc được kiểm tra riêng trên MAX30102.",
        "- Bộ lọc chống alias 30 Hz nhân quả rồi lấy mẫu cuối đã đến trên lưới 100 Hz. Bộ lọc thông dải nhân quả dùng chung. Chấm ở các mốc cách nhau 5 giây với guard 100 ms.",
        "- MAE/RMSE chính dùng chung khoảng ECG 8 giây cuối có hiệu lực ở mỗi mốc, tương ứng vùng đã bỏ mép của cửa sổ 10 giây. Tham chiếu riêng theo chiều dài cửa sổ cũng được báo. ECG chỉ được gắn sau khi thuật toán đã quyết định.",
        "- Cột phủ tính trên toàn bản ghi PPG, gồm khởi tạo. Cột có BPM tính số cửa sổ xuất BPM trên số đã đến lịch chấm. So chung theo cùng mốc ECG, theo cặp với 30 s và giao của cả năm lựa chọn. Bảng theo tham chiếu riêng cặp cùng mốc nhưng lấy ECG đúng độ dài của từng phương án.",
        "- ΔMAE so với 30 s tính theo cặp. CI 95% bootstrap 2.000 lần theo người. Chọn trước biên sàng lọc không kém hơn +1 BPM cho cận trên. Đây là biên kỹ thuật của thử nghiệm, không phải ngưỡng lâm sàng.",
        "",
    ]
    for group, result in stats.items():
        lines += [
            f"{group.upper()} | {result['subjects']} người, {result['records']} bản ghi",
            table(["Phương án", "Có BPM", "Phủ %", "Đợi (s)", "N ECG chung", "MAE", "RMSE", "½", "2×", "MAE riêng", "RMSE riêng"], [
                [policy, f"{s['accepted']}/{s['evaluated']}", percent(s["valid_ms"], s["full_ms"]),
                 number(s["median_first_s"], 2), str(s["common"]["n"]), number(s["common"]["mae"], 2),
                 number(s["common"]["rmse"], 2), str(s["common"]["half"]), str(s["common"]["double"]),
                 number(s["own"]["mae"], 2), number(s["own"]["rmse"], 2)]
                for policy, s in result["policies"].items()
            ]), "",
        ]
        lines += [
            "CÙNG MỐC VỚI CỬA SỔ 30 s VÀ CÙNG ECG 8 GIÂY",
            table(["Phương án", "N", "Người", "MAE 30 → mới", "RMSE 30 → mới", "ΔMAE", "CI 95%"], [
                [policy, str(s["baseline"]["n"]), str(s["subjects"]),
                 f"{number(s['baseline']['mae'], 2)} → {number(s['candidate']['mae'], 2)}",
                 f"{number(s['baseline']['rmse'], 2)} → {number(s['candidate']['rmse'], 2)}",
                 number(s["delta"], 2), " đến ".join(number(v, 2) for v in s["ci95"]) if s["ci95"] else "—"]
                for policy, s in result["against_30s"].items()
            ]), "",
            "CÙNG MỐC VỚI CỬA SỔ 30 s VÀ ECG RIÊNG THEO ĐỘ DÀI",
            table(["Phương án", "N", "Người", "MAE 30 → mới", "RMSE 30 → mới", "ΔMAE", "CI 95%"], [
                [policy, str(s["baseline"]["n"]), str(s["subjects"]),
                 f"{number(s['baseline']['mae'], 2)} → {number(s['candidate']['mae'], 2)}",
                 f"{number(s['baseline']['rmse'], 2)} → {number(s['candidate']['rmse'], 2)}",
                 number(s["delta"], 2), " đến ".join(number(v, 2) for v in s["ci95"]) if s["ci95"] else "—"]
                for policy, s in result["against_30s_own"].items()
            ]), "",
            "SAI SỐ TRÊN CÁC CỬA SỔ MỚI SO VỚI 30 s",
            table(["Phương án", "Tình trạng 30 s", "N", "MAE", "RMSE", "½", "2×"], [
                [policy, {"before_30s": "Chưa tới 30 s", "null_at_30s": "30 s từ chối"}[key],
                 str(s["n"]), number(s["mae"], 2), number(s["rmse"], 2), str(s["half"]), str(s["double"])]
                for policy, results in result["extra"].items() for key, s in results.items()
            ]), "",
            "CÙNG MỐC MÀ CẢ NĂM PHƯƠNG ÁN ĐỀU XUẤT",
            table(["Phương án", "N", "MAE", "RMSE", "½", "2×"], [
                [policy, str(s["n"]), number(s["mae"], 2), number(s["rmse"], 2), str(s["half"]), str(s["double"])]
                for policy, s in result["intersection"].items()
            ]), "",
            "ECG TRÊN 120 BPM",
            table(["Phương án", "Bản ghi", "Có BPM/tổng", "BPM lớn nhất", "MAE", "RMSE", "½", "2×"], [
                [policy, str(s["records"]), f"{s['n']}/{s['eligible']}", number(s["max_estimated"], 2),
                 number(s["mae"], 2), number(s["rmse"], 2), str(s["half"]), str(s["double"])]
                for policy, s in result["high_rate"].items()
            ]), "",
            "LÝ DO CỬA SỔ BỊ LOẠI",
            *[f"- {policy} | {', '.join(f'{reason} {count}' for reason, count in reasons.items()) or '—'}"
              for policy, reasons in result["rejections"].items()],
            "",
        ]
    lines += [
        "GIỚI HẠN KHOẢNG KHÓA",
        f"- Khoảng khóa {LOCKOUT_SECONDS:g} s giới hạn BPM từ trung vị khoảng nhịp ở {60/LOCKOUT_SECONDS:g}. "
        "Dải FFT vẫn rộng hơn. Khi nhịp nhanh thật, BPM từ khoảng nhịp có thể giảm xuống khoảng một nửa và bị FFT loại.",
        table(["Nhịp tổng hợp", "10 s", "15 s", "20 s", "30 s"],
              [[str(row["input_bpm"]), *[
                  f"{number(row['lengths'][str(n)]['candidate'], 1)} / {'đạt' if row['lengths'][str(n)]['bpm'] is not None else 'loại'}"
                  for n in ALL_LENGTHS
              ]] for row in synthetic]),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ecg_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    collection = defaultdict(list)
    for dataset, split, subject, name, rate, pleth, peaks in ecg_records(args.ecg_root):
        collection[f"{dataset}_{split}"].extend(score_record(dataset, split, subject, name, rate, pleth, peaks))
        print(f"{dataset} {split} {name}", flush=True)
    stats = {}
    for group, rows in collection.items():
        stats[group] = {
            "subjects": len({r["subject"] for r in rows}), "records": len({r["record"] for r in rows}),
            "policies": {policy: summarize(rows, policy) for policy in POLICIES},
            "against_30s": {policy: compare_common(rows, policy) for policy in POLICIES if policy != "30s"},
            "against_30s_own": {policy: compare_common(rows, policy, own_reference=True)
                                for policy in POLICIES if policy != "30s"},
            "extra": {policy: only_new_windows(rows, policy) for policy in POLICIES if policy != "30s"},
            "intersection": intersect_all(rows), "high_rate": {policy: high_rate(rows, policy) for policy in POLICIES},
            "rejections": {policy: dict(Counter(
                reason for row in rows if policy in row["policies"] for reason in row["policies"][policy]["reasons"]
            )) for policy in POLICIES},
        }
    synthetic = score_synthetic_high_rate()
    write_jsonl(args.output / "ecg_windows.jsonl", (row for rows in collection.values() for row in rows))
    (args.output / "ecg_summary.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    (args.output / "high_rate_synthetic.json").write_text(json.dumps(synthetic, indent=2), encoding="utf-8")
    write_report(args.output / "ecg_report.txt", stats, synthetic)


if __name__ == "__main__":
    main()
