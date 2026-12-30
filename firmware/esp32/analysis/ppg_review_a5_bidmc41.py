"""Review A5 candidates and plot the BIDMC 41 half-rate case without retuning."""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.signal import find_peaks

from bidmc_ppg_benchmark import monitor_reference, prepare_pleth, read_checksums
from ppg_ablation import MSPTD_NAME, V0_NEGATIVE
from ppg_ecg_audit import ECG_HZ, load_xqrs, read_audit_record, verify_window_reference
from ppg_peak_check import SAMPLE_HZ, plt
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import LOCKOUT_SECONDS


START = 60
STOP = 90
ZOOM = (61.2, 68.9)


def review_a5(row):
    results = []
    for method in ("V0", V0_NEGATIVE):
        quality = row[method]["quality"]
        results.append([method, number(quality["interval_candidate_bpm"], 2),
                        number(quality["spectral_candidate_bpm"], 2),
                        number(100 * quality["regular_interval_fraction"]), "null",
                        "Độ đều dưới 80%"])
    windows = row[MSPTD_NAME]["windows"]
    for window in windows:
        intervals = np.diff(window["peaks"]) / SAMPLE_HZ
        candidate = 60 / np.median(intervals) if len(intervals) else None
        start, end = window["start"] / SAMPLE_HZ, window["stop"] / SAMPLE_HZ
        results.append([f"MSPTD {start:g}–{end:g} s", number(candidate, 2),
                        number(window["spectral_bpm"], 2), number(100 * window["regular_fraction"]),
                        "null", "Chỉ 10 s đồng thuận ở cấp lượt" if window["bpm"] is not None else "Độ đều dưới 80%"])
    return table(["Phương án", "BPM ứng viên", "BPM phổ", "Độ đều %", "BPM cuối lượt", "Lý do"], results)


def plot_case(raw_time, signals, r_peaks, window, detected, local_maxima, threshold, output):
    plt.rcParams.update({"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"]})
    figure, axes = plt.subplots(3, 2, figsize=(13, 7), sharex="col", layout="constrained")
    figure.suptitle("BIDMC 41 | ECG, PPG và các điểm được giữ ở giây 60–90")
    time = window.time + START
    for col, bounds in enumerate(((START, STOP), ZOOM)):
        ecg, raw, filtered = axes[:, col]
        ecg.plot(raw_time, signals["II"], color="black", linewidth=0.75)
        ecg_y = np.interp(r_peaks, raw_time, signals["II"])
        ecg.scatter(r_peaks, ecg_y, color="black", marker="x", s=20, label="Đỉnh R đồng thuận")
        raw.plot(raw_time, signals["PLETH"], color="black", linewidth=0.75)
        for axis in (raw, filtered):
            axis.vlines(r_peaks, 0, 1, transform=axis.get_xaxis_transform(), color="0.78", linewidth=0.55)
        filtered.plot(time, window.trace, color="black", linewidth=0.8)
        filtered.axhline(threshold, color="0.4", linewidth=0.7, linestyle="--", label="Ngưỡng cao V0")
        filtered.scatter(time[local_maxima], window.trace[local_maxima], marker="+", color="0.4", s=18,
                         label="Cực đại cục bộ trước chọn")
        for method, marker in (("V0", "o"), (V0_NEGATIVE, "v"), (MSPTD_NAME, "s")):
            indices = detected[method]
            filtered.scatter(time[indices], window.trace[indices], marker=marker, s=30, facecolors="none",
                             edgecolors="black", label=method)
        ecg.set(xlim=bounds, title="Toàn cửa sổ" if col == 0 else "Phóng to chu kỳ xen kẽ")
        ecg.set_ylabel("ECG II (mV)")
        raw.set_ylabel("PPG thô (đv. WFDB)")
        filtered.set(xlabel="Thời gian bản ghi (s)", ylabel="PPG sau lọc")
    axes[0, 0].legend(loc="lower right")
    axes[2, 0].legend(loc="upper center", ncols=2, fontsize=8)
    figure.savefig(output, dpi=180)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ecg_dir", type=Path)
    parser.add_argument("polarity_details", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.polarity_details.read_text(encoding="utf-8").splitlines()]
    a5 = next(r for r in rows if r["group"] == "MAX30102 ABC" and r["trial"] == "A5")
    half = next(r for r in rows if r["group"] == "bidmc_local" and r["trial"] == "bidmc41/60")

    directory = args.ecg_dir / "records"
    detect = load_xqrs(args.ecg_dir / "bpm_tuning" / "deps")
    _, full, monitor, ecg = read_audit_record(directory, 41, read_checksums(directory), detect)
    reference = verify_window_reference(ecg, START, STOP)
    cut = slice(START * ECG_HZ, STOP * ECG_HZ)
    signals = {key: full[key][cut] for key in ("II", "PLETH")}
    window = prepare_pleth(signals["PLETH"], START, STOP, ECG_HZ)
    r_peaks = ecg[(ecg >= START) & (ecg < STOP)]
    raw_time = np.arange(cut.start, cut.stop) / ECG_HZ
    detected = {m: np.array(half[m]["peaks"], dtype=int) for m in ("V0", V0_NEGATIVE, MSPTD_NAME)}
    selected = window.trace[window.valid]
    center = np.median(selected)
    threshold = center + 0.60 * 1.4826 * np.median(np.abs(selected - center))
    maxima, _ = find_peaks(window.trace, distance=round(0.15 * SAMPLE_HZ))
    raw_maxima, _ = find_peaks(signals["PLETH"], distance=round(0.15 * ECG_HZ))
    rows_zoom = []
    for a, b in zip(detected["V0"][:-1], detected["V0"][1:]):
        time_a = window.time[a] + START
        time_b = window.time[b] + START
        if time_a < ZOOM[0] or time_b > ZOOM[1]:
            continue
        between = maxima[(maxima - a >= 30) & (b - maxima >= 30)]
        if not len(between):
            continue
        weak = between[np.argmax(window.trace[between])]
        weak_time = window.time[weak] + START
        raw_gap = np.min(np.abs(raw_time[raw_maxima] - weak_time))
        rows_zoom.append([number(time_a, 2), number(weak_time, 2), number(time_b, 2),
                          number(weak_time - time_a, 2), number(window.trace[a], 3),
                          number(window.trace[weak], 3), number(raw_gap * 1000, 0)])
    args.output.mkdir(parents=True, exist_ok=True)
    plot_case(raw_time, signals, r_peaks, window, detected, maxima, threshold,
              args.output / "bidmc41_60_ppg_ecg.png")
    intervals = np.diff(reference.peak_times)
    lines = [
        "ĐỐI CHIẾU A5 VÀ BIDMC41 Ở GIÂY 60",
        "", f"A5 | Đồng hồ {number(a5['reference_bpm'], 0)} BPM", review_a5(a5),
        "- Cửa sổ MSPTD 11–21 s đạt 73,17 BPM. Chỉ 10/15 s cần thiết để xuất BPM theo lượt. BPM phổ MSPTD là thông tin chẩn đoán.",
        "", "BIDMC41 | Cửa sổ 60–90 s",
        f"- Vùng ECG 61–89 s có {len(reference.peak_times)} đỉnh R. Trung vị R–R cho {number(reference.bpm, 2)} BPM và trung bình khoảng R–R cho {number(reference.mean_rate, 2)} BPM.",
        f"- Trung vị hai pha xen kẽ của R–R {number(np.median(intervals[::2]), 3)} và {number(np.median(intervals[1::2]), 3)} s. HR monitor trung vị {number(monitor_reference(monitor, START, STOP), 2)} BPM.",
        f"- Ngưỡng cao V0 {number(threshold, 3)}. Khoảng khóa V0 {number(LOCKOUT_SECONDS, 2)} s. Đỉnh phổ của V0 là {number(half['V0']['quality']['spectral_candidate_bpm'], 2)} BPM.",
        "- Cả ba bộ dò giữ chuỗi đỉnh hoặc đáy trội khoảng 1,19 s mỗi chu kỳ. Ở đoạn phóng to, các đỉnh nhỏ giữa hai đỉnh trội có cực đại tương ứng trên PPG thô.",
        "- Bảng rà chọn cực đại nhỏ cao nhất trong khoảng giữa hai đỉnh V0, cách mỗi đỉnh ít nhất 0,30 s. Đây là phép kiểm tra hình thái cho đoạn phóng to.",
        table(["Đỉnh trội trước (s)", "Đỉnh nhỏ (s)", "Đỉnh trội sau (s)", "Cách đỉnh trước (s)",
               "Biên độ trội", "Biên độ nhỏ", "Lệch cực đại PPG thô (ms)"], rows_zoom),
        "- Dạng sóng có thành phần quang học lớn/nhỏ xen kẽ. Các bộ dò đếm theo thành phần trội. Đỉnh nhỏ dưới ngưỡng hoặc sát đỉnh trước hơn khoảng khóa là cơ chế thấy trực tiếp với V0. Dữ liệu không đủ để xác nhận nguồn sinh lý của mọi đỉnh nhỏ.",
        "",
    ]
    (args.output / "a5_bidmc41_review.txt").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
