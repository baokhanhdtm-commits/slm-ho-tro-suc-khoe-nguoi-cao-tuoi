"""Review ECG-derived references and PPG peaks on synchronized BIDMC windows."""

from dataclasses import dataclass
import sys

import numpy as np

from bidmc_ppg_benchmark import monitor_reference, prepare_pleth, read_format16
from ppg_peak_check import EDGE_SECONDS, LOCKOUT_SECONDS, SAMPLE_HZ, plt
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    PreparedPPGWindow, QualityResult, WINDOW_SECONDS, evaluate_window, two_threshold_peaks,
)


ECG_HZ = 125
AGREEMENT_SAMPLES = round(0.08 * ECG_HZ)
REVIEW_WINDOWS = ((45, 210), (45, 240), (45, 60), (13, 0))


@dataclass(frozen=True)
class ECGReference:
    bpm: float
    mean_rate: float
    peak_times: np.ndarray


@dataclass(frozen=True)
class ReviewedWindow:
    name: str
    start: int
    time: np.ndarray
    ecg: np.ndarray
    ecg_reference: ECGReference
    monitor_bpm: float
    ppg_time: np.ndarray
    ppg: np.ndarray
    ppg_peaks: np.ndarray
    result: QualityResult
    matched_peaks: int
    median_delay_s: float | None


def load_xqrs(dependencies):
    import pandas as pd

    sys.path.insert(0, str(dependencies.resolve()))
    # WFDB 4.3.0's annotation tables expect pandas' legacy string inference.
    with pd.option_context("future.infer_string", False):
        from wfdb.processing import xqrs_detect
    return xqrs_detect


def consensus_qrs(samples_by_lead, detector):
    detections = [
        detector(samples, fs=ECG_HZ, verbose=False)
        for name, samples in samples_by_lead.items()
        if name in {"I", "II", "III", "AVR", "AVL", "AVF", "V", "MCL"}
        and np.all(np.isfinite(samples)) and np.ptp(samples) > 0
    ]
    if len(detections) < 2:
        return np.empty(0, dtype=int)

    events = np.unique(np.concatenate(detections))
    support = np.zeros(len(events), dtype=int)
    for lead in detections:
        first = np.searchsorted(lead, events - AGREEMENT_SAMPLES)
        last = np.searchsorted(lead, events + AGREEMENT_SAMPLES, side="right")
        support += last > first
    supported = events[support >= 2]
    if not len(supported):
        return supported
    groups = np.split(supported, np.flatnonzero(np.diff(supported) > AGREEMENT_SAMPLES) + 1)
    return np.asarray([round(np.median(group)) for group in groups], dtype=int)


def verify_window_reference(peak_times, start, end):
    """Build a retrospective reference after confirming enough ECG beat coverage."""
    peaks = peak_times[(peak_times >= start + EDGE_SECONDS) & (peak_times < end - EDGE_SECONDS)]
    if len(peaks) < 2 or peaks[-1] - peaks[0] < 25:
        return None
    gaps = np.diff(peaks)
    if gaps.max() > 2.0 or gaps.min() < 0.25:
        return None
    return ECGReference(float(60 / np.median(gaps)), float(60 / np.mean(gaps)), peaks)


def read_audit_record(directory, number_id, checksums, detector):
    name = f"bidmc{number_id:02d}"
    rate, waveforms, _ = read_format16(directory, name, checksums)
    monitor_rate, monitor, _ = read_format16(directory, name + "n", checksums)
    if (rate, monitor_rate) != (ECG_HZ, 1):
        raise ValueError(f"Unexpected sample rates for {name}")
    return name, waveforms, monitor["HR"], consensus_qrs(waveforms, detector) / ECG_HZ


def match_to_ecg(ppg_times, ecg_times):
    # The recordings can have a channel offset of either sign. Use the offset
    # only for this beat audit, never to estimate BPM or physiological delay.
    if not len(ppg_times) or not len(ecg_times):
        return 0, None
    nearest = np.argmin(np.abs(ppg_times[:, None] - ecg_times), axis=1)
    shift = float(np.median(ppg_times - ecg_times[nearest]))
    aligned = np.abs(ppg_times[:, None] - shift - ecg_times)
    nearest = np.argmin(aligned, axis=1)
    close = aligned[np.arange(len(ppg_times)), nearest] <= 0.12
    return len(np.unique(nearest[close])), shift


def review_windows(records):
    for number_id, start in REVIEW_WINDOWS:
        name, waveforms, monitor, peaks = records[number_id]
        end = start + WINDOW_SECONDS
        reference = verify_window_reference(peaks, start, end)
        if reference is None:
            raise ValueError(f"ECG reference requires review for {name} at {start} s")
        slice_ecg = slice(ECG_HZ * start, ECG_HZ * end)
        prepared = prepare_pleth(waveforms["PLETH"][slice_ecg], start, end)
        if not isinstance(prepared, PreparedPPGWindow):
            raise ValueError(f"PPG review requires usable samples for {name} at {start} s")
        ppg_idx = two_threshold_peaks(prepared.trace, prepared.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
        ppg_times = prepared.time[ppg_idx] + start
        matched, delay = match_to_ecg(ppg_times, reference.peak_times)
        yield ReviewedWindow(
            name, start, np.arange(ECG_HZ * WINDOW_SECONDS) / ECG_HZ, waveforms["II"][slice_ecg],
            reference, monitor_reference(monitor, start, end), prepared.time, prepared.trace,
            ppg_idx, evaluate_window(prepared, two_threshold_peaks), matched, delay,
        )


def save_audit(views, output_dir):
    columns = ["Bản ghi", "Giây", "Monitor ECG", "ECG R–R", "ECG theo số nhịp",
               "PPG phổ", "PPG khoảng đỉnh", "Xuất A", "Ghép PPG–ECG", "Dịch mốc (s)"]
    rows = [
        [case.name, str(case.start), number(case.monitor_bpm, 2), number(case.ecg_reference.bpm, 2),
         number(case.ecg_reference.mean_rate, 2), number(case.result.spectral_candidate_bpm, 2),
         number(case.result.interval_candidate_bpm, 2), number(case.result.accepted_spectral_bpm, 2),
         f"{case.matched_peaks}/{len(case.ecg_reference.peak_times)}", number(case.median_delay_s, 3)]
        for case in views
    ]
    text = [
        "RÀ THAM CHIẾU ECG VÀ ĐỈNH PPG",
        "Đỉnh R được chọn theo đồng thuận ít nhất hai chuyển đạo với XQRS của WFDB 4.3.0.",
        "ECG R–R là 60 chia trung vị khoảng R–R. Cột ECG theo số nhịp dùng khoảng R–R trung bình.",
        "Các chỉ số tính trên phần cửa sổ bỏ mép. Dịch mốc hai kênh chỉ dùng để rà đỉnh, không dùng để tính BPM.",
        "Nguồn dữ liệu https://physionet.org/content/bidmc/1.0.0/",
        "XQRS https://wfdb.readthedocs.io/en/latest/processing.html",
        "",
        table(columns, rows),
    ]
    (output_dir / "ecg_ppg_audit.txt").write_text("\n".join(text) + "\n", encoding="utf-8")

    plt.rcParams.update({"font.family": ["Times New Roman", "DejaVu Sans"], "font.size": 11.5})
    fig, axes = plt.subplots(len(views), 2, figsize=(13.4, 10.5), sharex=True, layout="constrained")
    fig.suptitle("Đối chiếu đỉnh R ECG với các đỉnh PPG của phương án A", fontsize=20, fontweight="bold")
    for case, (left, right) in zip(views, axes):
        times = case.ecg_reference.peak_times - case.start
        left.plot(case.time, case.ecg, color="black", lw=0.65)
        left.scatter(times, np.interp(times, case.time, case.ecg), marker="o", s=11, color="black", zorder=3)
        left.set(ylabel="ECG II (mV)", xlim=(0, 30))
        left.set_title(f"{case.name} · {case.start}–{case.start+30} s · R–R {number(case.ecg_reference.bpm)} BPM",
                       loc="left", fontweight="bold", fontsize=12)
        right.plot(case.ppg_time, case.ppg, color="black", lw=0.85)
        right.scatter(case.ppg_time[case.ppg_peaks], case.ppg[case.ppg_peaks], s=14, marker="o", color="black")
        right.set(ylabel="PPG đã lọc", xlim=(0, 30))
        right.set_title(f"Phổ {number(case.result.spectral_candidate_bpm)} BPM · "
                        f"Khoảng đỉnh {number(case.result.interval_candidate_bpm)} BPM",
                        loc="left", fontweight="bold", fontsize=12)
        for axis in (left, right):
            axis.axvspan(0, 1, color=".89")
            axis.axvspan(29, 30, color=".89")
            axis.grid(alpha=.18)
            axis.spines[["top", "right"]].set_visible(False)
    for axis in axes[-1]:
        axis.set_xlabel("Thời gian trong cửa sổ (s)")
    fig.savefig(output_dir / "ecg_ppg_audit.png", dpi=150, facecolor="white")
    plt.close(fig)
