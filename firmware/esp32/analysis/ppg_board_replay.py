"""Compare board decisions against Python using the timestamps emitted in RAW."""

import argparse
from collections import Counter
import json
from pathlib import Path

from ppg_realtime import RealtimePPG, raw_sample


MODES = {"bpm30": (30,), "bpmad": (30, 20, 15, 10)}


def nullable(field):
    return None if field == "null" else float(field)


def event_from_board(fields):
    _, tick, state, reason, expiry, left, right, bpm, interval, spectral, regular, count, *reasons = fields
    return (int(tick), state, reason or None, int(left), int(right), int(expiry),
            nullable(bpm), nullable(interval), nullable(spectral), nullable(regular),
            int(count), tuple(filter(None, reasons)))


def event_from_python(event):
    q = event["quality"] or {}
    return (event["time_ms"], event["state"], event["reason"],
            *(event[key] if event[key] is not None else -1 for key in (
                "window_start_ms", "window_end_ms", "valid_until_ms")),
            event["bpm"], q.get("interval_candidate_bpm"), q.get("spectral_candidate_bpm"),
            q.get("regular_interval_fraction"), q.get("interval_count", 0), tuple(q.get("reasons", ())))


def rows_match(board, python):
    if board[:6] != python[:6] or board[10:] != python[10:]:
        return False
    return all(x == y if x is None or y is None else abs(x - y) <= 1e-6
               for x, y in zip(board[6:10], python[6:10]))


def compare_session(session):
    board = session['board']
    python = session['python']
    # The runtime publishes the initial null and may publish the identical fault
    # again on the worker. The first AwaitBaseline also has a host-independent tick.
    def comparable(rows):
        return list(dict.fromkeys(row for row in rows if row[1] != "AWAIT_BASELINE"
                                  and row[2] != "stream_ended"))

    b, p = comparable(board), comparable(python)
    # The producer independently clears an expired display while the worker
    # evaluates. Keep observable wrapper notifications separate from core parity.
    expiry_ticks = {row[0] for row in p if row[2] == 'estimate_expired'}
    extra_expiries = [row[0] for row in b if row[2] == 'estimate_expired'
                      and row[0] not in expiry_ticks
                      and any(0 <= row[0] - tick <= 20 for tick in expiry_ticks)]
    b = [row for row in b if not (row[2] == 'estimate_expired' and row[0] in extra_expiries)]
    # Match against the same board tick and event type. Diagnostics may omit the
    # final worker notification when the capture is stopped, so keep extra rows visible.
    python_lookup = {(row[0], row[1], row[2]): row for row in p}
    missing = {(row[0], row[1], row[2]) for row in p}
    differences = []
    matches = 0
    for row in b:
        key = row[:3]
        ref = python_lookup.get(key)
        missing.discard(key)
        if ref is not None and rows_match(row, ref):
            matches += 1
        else:
            differences.append({"board": row, "python": ref})
    differences.extend({"board": None, "python": python_lookup[key]} for key in sorted(missing, key=str))
    contacts = []
    current = None
    stale = []
    for row in b:
        if row[1] == 'CONTACT_DETECTED':
            current = {'detected_ms': row[0], 'accepted_ms': [], 'bpm': [], 'reject_reasons': []}
            contacts.append(current)
        elif row[1] == 'CONTACT_LOST' and current is not None:
            current['lost_ms'] = row[0]
            current = None
        elif row[6] is not None:
            if current is None:
                stale.append(row[0])
            else:
                current['accepted_ms'].append(row[0])
                current['bpm'].append(row[6])
        elif current is not None and row[1] == 'SIGNAL_INVALID':
            current['reject_reasons'].append([row[0], row[2]])

    return {"mode": session['mode'], "cutoff_ms": session['cutoff'], "board_events": len(b),
            "python_events": len(p), "matched": matches, "differences": differences,
            "extra_display_expiry_ticks_ms": extra_expiries,
            "decisions": sum(row[3] >= 0 and row[1] != "EVALUATING" for row in b),
            "accepted": sum(row[6] is not None for row in b),
            "contacts": contacts, "stale_after_release_ms": stale,
            "states": dict(Counter(row[1] for row in b))}


def analyze(path):
    sessions, marks, raw_times, gaps, sensor, fifo, worker, resets = ([] for _ in range(8))
    engine = None
    session = None
    last_status = None
    last_sequence = None
    statuses = []
    bpm_lifetimes = []
    published_bpm = None
    raw_rows = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(",")
        kind = fields[0]
        if kind == "BPM_START":
            session = {"mode": fields[2], "cutoff": int(fields[1]), "board": [], "python": []}
            engine = RealtimePPG(lambda event: session['python'].append(event_from_python(event)),
                                 window_lengths=MODES[fields[2]])
            sessions.append(session)
        elif kind == "BPM" and session:
            row = event_from_board(fields)
            session['board'].append(row)
            if published_bpm is not None and (row[6] is None or row[0] >= published_bpm[5]):
                bpm_lifetimes.append({"start_ms": published_bpm[0], "end_ms": row[0],
                                     "end_state": row[1], "end_reason": row[2]})
            published_bpm = row if row[6] is not None else None
            if row[2] == "stream_ended":
                engine = session = None
        elif kind == "HOST" and len(fields) >= 4 and fields[1] == "SEND":
            marks.append(fields[2:])
        elif kind == "RESET_REASON":
            resets.append(int(fields[1]))
        elif kind == "RAW" and len(fields) == 17:
            serial_seq = int(fields[1])
            raw_rows += 1
            if last_sequence is not None and serial_seq != last_sequence + 1:
                gaps.append([last_sequence, serial_seq])
            last_sequence = serial_seq
            data = raw_sample(line)
            if data:
                now, tick, red, ir = data
                raw_times.append(tick)
                if engine and tick >= session['cutoff']:
                    engine.feed(now, tick, red, ir)
        elif kind == "STATE":
            tick, ppg, *_ = map(int, fields[1:])
            sensor.append(list(map(int, fields[1:])))
            if ppg != last_status:
                statuses.append([tick, ppg])
                if engine and last_status == 1 and ppg != 1:
                    engine.advance(tick)
                    engine.fault(tick, "sensor_io_error")
                last_status = ppg
        elif kind == "PPG_DIAG" and len(fields) == 13:
            fifo.append([int(field, 16) if field.startswith('0x') else int(field) for field in fields[1:]])
        elif kind == "BPM_DIAG" and len(fields) == 13:
            worker.append(list(map(int, fields[1:])))

    samples = Counter(b - a for a, b in zip(raw_times, raw_times[1:]))
    missing_serial = sum(right - left - 1 for left, right in gaps if right > left)
    result = {"capture": {"marks": marks, "raw_rows": raw_rows, "ppg_samples": len(raw_times),
                          "serial_missing": missing_serial, "serial_gaps": gaps, "state_changes": statuses,
                          "reset_reason_records": resets, "ppg_tick_delta_ms_counts": dict(sorted(samples.items())),
                          "samples_over_50_ms_apart": sum(n for d, n in samples.items() if d > 50)},
              "python_atol": 1e-6, "sessions": [compare_session(s) for s in sessions],
              "bpm_lifetimes": bpm_lifetimes}
    if fifo and sensor:
        result['fifo'] = {"max_poll_gap_us": max(row[11] for row in fifo),
                          "max_pending_samples": max(row[9] for row in fifo),
                          "overflows": sensor[-1][6], "late_poll_slots": sensor[-1][7],
                          "serial_tx_errors": sensor[-1][8], "ppg_i2c_errors": fifo[-1][4],
                          "imu_i2c_errors": fifo[-1][5], "ppg_power_ready_events": fifo[-1][3]}
    if worker:
        result['runtime'] = {"sample_queue_drops": worker[-1][1], "event_queue_drops": worker[-1][2],
                             "sample_queue_high_water": max(row[3] for row in worker),
                             "max_worker_call_us": max(row[4] for row in worker),
                             "min_worker_stack_bytes": min(row[5] for row in worker),
                             "heap_bytes_at_end": worker[-1][6], "min_heap_bytes": min(row[7] for row in worker),
                             "min_largest_internal_block_bytes": min(row[8] for row in worker),
                             "min_loop_stack_bytes": min(row[9] for row in worker),
                             "max_dsp_score_us": max(row[10] for row in worker), "evaluations": worker[-1][11]}
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    result = analyze(args.log)
    args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
