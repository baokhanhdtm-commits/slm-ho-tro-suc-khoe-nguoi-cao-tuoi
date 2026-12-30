"""Compare Red and IR and replay an IR-first fallback on recorded MAX30102 data."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

from ppg_peak_check import (
    LOCKOUT_SECONDS, SAMPLE_HZ, hysteresis_peaks, match_peaks, plt, read_ppg_log,
)
from ppg_periodicity import MIN_AUTOCORRELATION, Periodicity, evaluate_periodicity
from ppg_periodicity_benchmark import number, percent, table
from ppg_quality_check import (
    PreparedPPGWindow, QualityResult, evaluate_window, prepare_window, two_threshold_peaks,
)


@dataclass(frozen=True)
class Channel:
    window: PreparedPPGWindow | QualityResult
    quality: QualityResult
    repeated: QualityResult
    periodicity: Periodicity
    peaks: np.ndarray
    suppressed: int

    @property
    def bpm(self):
        return self.quality.bpm


@dataclass(frozen=True)
class Trial:
    name: str
    log: str
    reference: float
    ir: Channel
    red: Channel

    @property
    def fallback(self):
        return self.ir.bpm if self.ir.bpm is not None else self.red.bpm

    @property
    def periodic_fallback(self):
        if self.ir.bpm is not None:
            return self.ir.bpm
        return self.red.repeated.bpm


def analyze_channel(samples, metadata, name):
    window = prepare_window(samples, metadata, channel=name)
    quality = evaluate_window(window, two_threshold_peaks)
    repeated, periodicity = evaluate_periodicity(window, quality)
    if isinstance(window, QualityResult):
        return Channel(window, quality, repeated, periodicity, np.empty(0, dtype=int), 0)
    peaks, suppressed = hysteresis_peaks(window.trace, window.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
    return Channel(window, quality, repeated, periodicity, peaks, suppressed)


def read_trials(manifest):
    trials = []
    for entry in json.loads(manifest.read_text(encoding="utf-8")):
        samples, metadata = read_ppg_log(manifest.parent / entry["log"])
        ir = analyze_channel(samples, metadata, "ir")
        red = analyze_channel(samples, metadata, "red")
        if isinstance(ir.window, PreparedPPGWindow) and isinstance(red.window, PreparedPPGWindow):
            np.testing.assert_array_equal(ir.window.time, red.window.time)
            np.testing.assert_array_equal(ir.window.valid, red.window.valid)
        trials.append(Trial(entry["id"], entry["log"], entry["watch_bpm"], ir, red))
    if not trials:
        raise ValueError("The log manifest contains no trials.")
    return trials


def summarize(trials, title, estimate):
    errors = [abs(bpm - trial.reference) for trial in trials if (bpm := estimate(trial)) is not None]
    return [title, f"{len(errors)}/{len(trials)}", str(sum(error <= 5 for error in errors)),
            str(sum(error > 5 for error in errors)), number(np.mean(errors) if errors else None, 3),
            number(max(errors, default=None), 3)]


def compare_segments(trial):
    rows = []
    for index, (ir, red) in enumerate(zip(trial.ir.periodicity.segments, trial.red.periodicity.segments), 1):
        span = f"{number(ir.start_s, 2)}–{number(ir.end_s, 2)}"
        ir_bpm = number(60 / ir.period_s if ir.period_s else None)
        red_bpm = number(60 / red.period_s if red.period_s else None)
        rows.append([trial.name, str(index), span, ir_bpm, number(ir.correlation, 2),
                     red_bpm, number(red.correlation, 2)])
    return rows


def diagnostic_row(trial, name, channel):
    quality = channel.quality
    count = len(channel.periodicity.agreeing_segments)
    return [trial.name, name, number(quality.spectral_candidate_bpm), number(quality.interval_candidate_bpm),
            percent(quality.regular_interval_fraction), str(len(channel.peaks)), str(channel.suppressed),
            str(count), ", ".join(quality.reasons).replace("ir_peak", "peak") or "Đạt"]


def both_channel_match(trial):
    matched = len(match_peaks(trial.ir.peaks, trial.red.peaks))
    return f"{matched} ({len(trial.ir.peaks)}/{len(trial.red.peaks)})"


def render_report(trials):
    summary = [
        summarize(trials, "Chỉ IR", lambda t: t.ir.bpm),
        summarize(trials, "Chỉ Red", lambda t: t.red.bpm),
        summarize(trials, "IR, dự phòng Red", lambda t: t.fallback),
        summarize(trials, "IR, Red cần thêm đồng thuận đoạn", lambda t: t.periodic_fallback),
    ]
    results = []
    for trial in trials:
        source = "IR" if trial.ir.bpm is not None else "Red" if trial.red.bpm is not None else "—"
        error = abs(trial.fallback - trial.reference) if trial.fallback is not None else None
        results.append([trial.name, number(trial.reference), number(trial.ir.bpm, 3), number(trial.red.bpm, 3),
                        source, number(error, 3), number(trial.periodic_fallback, 3), both_channel_match(trial)])
    diagnostics = [diagnostic_row(trial, name, channel) for trial in trials
                   for name, channel in (("IR", trial.ir), ("Red", trial.red))]
    ungated_errors = [
        abs(bpm - trial.reference) for trial in trials
        if trial.ir.bpm is None and trial.red.bpm is None
        and (bpm := trial.red.quality.interval_candidate_bpm) is not None
    ]
    outside_tolerance = sum(error > 5 for error in ungated_errors)
    return "\n".join([
        "ĐỐI CHIẾU RED VÀ IR TRÊN MAX30102",
        "- Áp dụng cùng cửa sổ tiếp xúc 30 s, cắt đoạn nhấc ngón trước khi lọc, thông dải 0,6–5 Hz, bỏ hai biên 1 s.",
        "- Hai kênh dùng cùng bộ chọn hai ngưỡng, khoảng cách tối thiểu 0,50 s. Chỉ xuất trung vị BPM theo khoảng đỉnh nếu đạt bộ kiểm tra cũ.",
        "- Phương án dự phòng xét Red khi IR bị loại. Phương án chặt hơn giữ thêm yêu cầu Red có đồng thuận ít nhất 3/4 đoạn và chu kỳ khớp đỉnh phổ.",
        "- Đồng hồ cho một BPM mỗi lượt. Sai lệch tính trên các lượt có đầu ra. Dùng mốc kỹ thuật ±5 BPM để đếm các lượt gần đồng hồ.",
        "- BPM từng đoạn xấp xỉ 7 s lấy từ tự tương quan. Tín hiệu có đỉnh phụ hoặc nhiễu lặp có thể cho chu kỳ bội. Dùng các đoạn để chẩn đoán.",
        "", "KẾT QUẢ TỔNG HỢP",
        table(["Phương án", "Có BPM", "Lệch ≤5", "Lệch >5", "MAE (BPM)", "Lệch lớn nhất"], summary),
        f"- Kiểm tra chẩn đoán khi ép xuất ứng viên Red đã bị loại ở các lượt IR không đạt. "
        f"Có {outside_tolerance}/{len(ungated_errors)} lượt lệch hơn 5 BPM so với đồng hồ.",
        "", "KẾT QUẢ TỪNG LƯỢT",
        "- Cột Đỉnh trùng đếm số cặp trong dung sai 0,15 s, kèm số đỉnh IR/Red.",
        table(["Lượt", "Đồng hồ", "IR", "Red", "Kênh chọn", "Lệch BPM", "Dự phòng chặt hơn", "Đỉnh trùng"], results),
        "", "KIỂM TRA CÁC ĐỈNH",
        "- Đỉnh gần bị bỏ là số ứng viên bị loại vì cách đỉnh khác dưới 0,50 s. Chỉ dấu này không xác định được nguyên nhân của từng đỉnh.",
        table(["Lượt", "Kênh", "BPM phổ", "BPM khoảng đỉnh", "Khoảng đều %", "Đỉnh giữ",
               "Đỉnh gần bị bỏ", "Đoạn đồng thuận", "Lý do"], diagnostics),
        "", "ĐỘ LẶP DẠNG SÓNG THEO TỪNG ĐOẠN",
        f"- Thời gian tính từ đầu cửa sổ tiếp xúc. Độ tương quan r dùng ngưỡng {number(MIN_AUTOCORRELATION, 2)} khi đếm đoạn đồng thuận.",
        table(["Lượt", "Đoạn", "Giây", "IR BPM", "IR r", "Red BPM", "Red r"],
              [row for trial in trials for row in compare_segments(trial)]),
        "", "LOG ĐẦU VÀO", *(f"- {trial.name}  {trial.log}" for trial in trials), "",
    ])


def draw_traces(trials, output):
    plt.rcParams.update({"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"]})
    row_count = (len(trials) + 1) // 2
    figure, axes = plt.subplots(row_count, 2, figsize=(13, 2.1 * row_count), squeeze=False, layout="constrained")
    figure.suptitle("Dạng sóng Red và IR sau lọc trên các lượt đo MAX30102")
    for axis, trial in zip(axes.flat, trials):
        axis.set_title(f"{trial.name} | đồng hồ {number(trial.reference, 0)} BPM", loc="left")
        for offset, channel in ((0, trial.ir), (5, trial.red)):
            if not isinstance(channel.window, PreparedPPGWindow):
                continue
            window = channel.window
            time = window.time - window.time[0]
            trace = window.trace[window.valid]
            amplitude = np.percentile(np.abs(trace), 98)
            if amplitude == 0:
                amplitude = np.max(np.abs(trace)) or 1
            scale = offset + window.trace / amplitude
            axis.plot(time[window.valid], scale[window.valid], color="black", linewidth=0.7)
            axis.scatter(time[channel.peaks], scale[channel.peaks], color="black", s=6, zorder=3)
        for segment in trial.ir.periodicity.segments[1:]:
            axis.axvline(segment.start_s, color="black", linestyle=":", linewidth=0.5)
        axis.set(xlim=(0, 30), yticks=(0, 5), yticklabels=("IR", "Red"))
    for axis in list(axes.flat)[len(trials):]:
        axis.set_visible(False)
    figure.supxlabel("Giây tính từ đầu cửa sổ | tín hiệu chuẩn hóa theo từng kênh | chấm là đỉnh được giữ")
    figure.savefig(output, dpi=170)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    trials = read_trials(args.manifest)
    args.output.mkdir(parents=True, exist_ok=True)
    report = render_report(trials)
    (args.output / "red_ir_report.txt").write_text(report, encoding="utf-8")
    draw_traces(trials, args.output / "red_ir_traces.png")


if __name__ == "__main__":
    main()
