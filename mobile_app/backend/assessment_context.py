"""Bind sensor evidence to one contact and build the shared assessment input."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import re
from threading import Lock
import time
from uuid import uuid4

from data_pipeline.dialogue_controller import normalize
from data_pipeline.local_backend import telemetry_to_input


RECENT_MS = 120_000
_PREVIOUS = re.compile(r'\b(?:phien truoc|lan (?:do|nhan dinh) truoc|so do da dung)\b')
_CURRENT = re.compile(r'\b(?:nhip tim|bpm|mach|spo\s*2|do bao hoa oxy|so do|chi so) (?:hien tai|bay gio)\b')
_RECENT = re.compile(r'\b(?:vua do|vua roi|vua nhan)\b')
_OTHER_SUBJECT = re.compile(
    r'\b(?:khong phai (?:so do )?cua (?:toi|minh|bac)|'
    r'(?:nhip tim|mach|bpm|so do|chi so) (?:nay )?cua '
    r'(?:me|bo|ba|vo|chong|con|ban|ong) (?:toi|minh|bac)|'
    r'(?:nhip tim|mach|bpm|so do) (?:nay )?cua nguoi khac|'
    r'hoi cho (?:me|bo|ba|vo|chong|con|ban|ong) (?:toi|minh|bac))\b'
)


def time_reference(text, *, default="current"):
    words = normalize(text.replace("₂", "2"))
    if _PREVIOUS.search(words):
        return 'session'
    if _CURRENT.search(words):
        return 'current'
    if _RECENT.search(words) or 'lúc nãy' in text.casefold():
        return 'recent'
    return default


def refers_to_another_person(text):
    words = normalize(text.replace("₂", "2"))
    words = re.sub(r"\b(?:spo\s*2|do bao hoa oxy)\b", "so do", words)
    return bool(_OTHER_SUBJECT.search(words))


@dataclass(frozen=True)
class Measurement:
    value: float
    source: str
    sampled_at: int | None = None
    valid_until: int | None = None
    device_id: str | None = None
    stream_id: str | None = None
    contact_id: int | None = None
    window_ms: int | None = None
    algorithm: str | None = None

    @property
    def contact(self):
        return self.device_id, self.stream_id, self.contact_id

    @property
    def measured_time(self):
        return datetime.fromtimestamp(self.sampled_at / 1000).strftime("%H:%M:%S")

    @property
    def display_value(self):
        return float(Decimal(str(self.value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))

    @classmethod
    def sensor(cls, reading, field='bpm'):
        return cls(reading[field], 'sensor', reading['measured_at'], reading['valid_until'],
                   reading['device_id'], reading['stream_id'], reading['contact_id'], reading['window_ms'], reading.get('algorithm'))

    def snapshot(self, status):
        data = dict(asdict(self), status=status)
        if self.algorithm is None:
            del data["algorithm"]
        return data


class RecentSensorReading:
    """In-memory history for the configured device. A different contact supersedes it."""

    def __init__(self, now_ms=None, *, field="bpm"):
        self.field = field
        self._now = now_ms or (lambda: time.time_ns() // 1_000_000)
        self._lock = Lock()
        self._reading = None

    def observe(self, reading):
        with self._lock:
            if reading is None or reading['state'] == 'DISCONNECTED':
                self._reading = None
                return
            contact = reading['device_id'], reading.get('stream_id'), reading.get('contact_id')
            if self._reading and contact != self._reading.contact:
                self._reading = None
            if reading['valid']:
                self._reading = Measurement.sensor(reading, self.field)

    def recent(self, device_id):
        with self._lock:
            reading = self._reading
            if reading and reading.device_id == device_id and 0 <= self._now() - reading.sampled_at <= RECENT_MS:
                return reading
            return None


def latest_contact(state):
    device = state.bpm_device_id
    known = (state.bpm_manager.last_contact(device), state.spo2_manager.last_contact(device))
    newest = max((contact for contact in known if contact is not None), default=None)
    return (device, *newest) if newest is not None else None


@dataclass(frozen=True)
class MeasurementSnapshot:
    id: str
    captured_at: int
    bpm: Measurement | None
    spo2: Measurement | None

    @classmethod
    def capture(cls, state):
        with state.measurement_lock:
            contact = latest_contact(state)
            now = state.measurement_clock()

            def capture_metric(store):
                reading = store.recent(state.bpm_device_id)
                if reading and reading.contact == contact and 0 <= now - reading.sampled_at < RECENT_MS:
                    return reading
                return None

            return cls(uuid4().hex, now, capture_metric(state.recent_sensor), capture_metric(state.recent_spo2))

    def available(self, state):
        with state.measurement_lock:
            contact = latest_contact(state)
            now = state.measurement_clock()
        current = self.bpm or self.spo2
        if current and contact is not None and contact != current.contact:
            return replace(self, bpm=None, spo2=None), "snapshot_contact_changed"

        def fresh(reading):
            return reading if reading and 0 <= now - reading.sampled_at < RECENT_MS else None

        available = replace(self, bpm=fresh(self.bpm), spo2=fresh(self.spo2))
        return available, "snapshot_expired" if available != self else None


def sensor_measurements(manager, recent_store, device_id, bound):
    """Read live and last-known values only for the contact bound to the transcript."""
    if not device_id or bound is None:
        return None, None
    live = manager.snapshot(device_id)
    contact = live['device_id'], live.get('stream_id'), live.get('contact_id')
    if contact != bound.contact and live['state'] != 'DISCONNECTED':
        return None, None
    current = Measurement.sensor(live, recent_store.field) if live['valid'] and contact == bound.contact else None
    last = recent_store.recent(device_id)
    if last and last.contact != bound.contact:
        last = None
    if current and (last is None or current.sampled_at > last.sampled_at):
        last = current
    return current, last


@dataclass(frozen=True)
class BpmContext:
    source: str
    current_measurement: Measurement | None
    last_valid_measurement: Measurement | None
    session_measurement: Measurement | None
    reference: str
    oxygen: "BpmContext | None" = None
    snapshot_id: str | None = None

    def selected(self):
        if self.reference == 'session':
            return self.session_measurement
        if self.reference == 'recent':
            return self.last_valid_measurement
        return self.current_measurement

    def used_snapshot(self):
        selected = self.selected()
        if selected is None:
            return None
        status = {'current': 'current', 'recent': 'recent', 'session': 'historical'}[self.reference]
        if self.source == 'simulated':
            status = 'simulated'
        result = selected.snapshot(status)
        if self.snapshot_id:
            result["snapshot_id"] = self.snapshot_id
        return result

    def confirmed_measurements(self):
        results = {}
        for field, context, unit in (
            ("heart_rate_bpm", self, "nhịp/phút"), ("spo2_percent", self.oxygen, "%"),
        ):
            reading = context.selected() if context and context.snapshot_id else None
            if reading is None:
                continue
            metric = {
                "value": reading.display_value,
                "unit": unit,
                "source": "MAX30102",
                "reference": "previous_session" if context.reference == "session" else "captured_for_turn",
                "measured_time": reading.measured_time,
            }
            if field == "spo2_percent":
                metric["experimental_estimate"] = True
            results[field] = metric
        return results

    def model_instruction(self):
        if self.source != 'sensor':
            return ''
        if self.snapshot_id:
            return (
                'Nếu JSON có confirmed_measurements, trường đó chứa các số đo MAX30102 được người dùng duyệt '
                'cho lượt này. Dùng đúng giá trị và ghi giờ đo (đo lúc HH:MM:SS). '
                'Với reference=captured_for_turn, đây là số đã chốt của chính lượt nhận định đang trả lời. '
                'Chỉ nói “phiên trước” nếu reference=previous_session. '
                'Các trường heart_rate_bpm và spo2_percent ở cấp ngoài chỉ mô tả giá trị trực tiếp. '
                'Nếu chúng là null, các số đã chốt trong confirmed_measurements vẫn có giá trị cho nhận định này. '
                'Khi có số đã chốt, hãy nêu số đó kèm giờ đo. Đừng nói lượt thiếu số đó hoặc gọi đó là số hiện tại. '
                'Nếu người dùng hỏi giá trị đang đo, phân biệt số đã chốt với giá trị trực tiếp và đề nghị lấy số mới khi cần. '
                'SpO₂ là ước tính thử nghiệm, không tự dùng để kết luận an toàn, chẩn đoán hay phân mức nguy cơ. '
                'Tôn trọng đúng người được hỏi và lời đính chính mới nhất.'
            )
        selected = self.selected()
        instruction = (
            'Nguồn BPM là MAX30102 thử nghiệm. Chỉ giá trị heart_rate_bpm trong dữ kiện đầu tiên '
            'mới là BPM hiện tại. Nếu trường đó là null, nói rõ chưa có số hiện tại. '
            'Phân biệt số vừa đo, số đã dùng trong phiên và lời người dùng tự báo. '
            'Tôn trọng lời đính chính mới nhất và đúng chủ thể. Không suy chẩn đoán từ BPM.'
        )
        if selected and self.reference != 'current':
            label = 'vừa đo' if self.reference == 'recent' else 'đã dùng trong phiên trước'
            value = str(selected.value).removesuffix('.0')
            instruction += f' BPM {label} là {value} nhịp/phút. Khi nhắc lại, ghi rõ đây là số {label}.'
        elif self.reference != 'current':
            instruction += ' Phiên này thiếu số đo lịch sử tương ứng với yêu cầu.'
        if self.oxygen:
            oxygen = self.oxygen.selected()
            instruction += (
                ' SpO₂ của MAX30102 là ước tính thử nghiệm chưa đối chiếu tham chiếu. '
                'Nếu nhắc số đo, ghi rõ là ước tính và đúng thời điểm. '
                'Không dùng ước tính này để tự phân mức nguy cơ, chẩn đoán hay kết luận sức khỏe an toàn. '
                'Ưu tiên triệu chứng và dữ kiện đã được xác nhận.'
            )
            if oxygen and self.oxygen.reference != 'current':
                when = 'vừa đo' if self.oxygen.reference == 'recent' else 'của phiên trước'
                instruction += f' SpO2 ước tính {when} là {oxygen.value}%.'
        return instruction


def different_subject(text):
    return refers_to_another_person(text) or bool(re.search(
        r"\b(?:me|bo|ba|vo|chong|con|ong|ban) (?:toi|minh|bac) "
        r"(?:dang|vua|bi|thay|co|khong|moi|da)\b", normalize(text)
    ))


def build_assessment_input(payload, measurements, bpm_context):
    """Keep the existing five-key model schema and preserve metadata locally."""
    if bpm_context.source == 'sensor':
        current = bpm_context.current_measurement
        measurements['heart_rate_bpm'] = (current.snapshot('current') if current else
                                          {'value': None, 'status': 'not_provided', 'source': 'sensor'})
    if bpm_context.oxygen:
        current = bpm_context.oxygen.current_measurement
        measurements['spo2_percent'] = (current.snapshot('current') if current else
                                        {'value': None, 'status': 'not_provided', 'source': 'sensor'})
    built = telemetry_to_input({
        'speech_text': payload.confirmed_text.strip(), 'age_group': payload.age_group,
        'activity_context': payload.activity_context, 'measurements': measurements,
    })
    for field in ('heart_rate_bpm', 'spo2_percent'):
        if field in measurements:
            built['provenance'][field]['source'] = measurements[field]['source']
    return built


def comparison_key(controller, snapshot, reference, *, profile=None, oxygen=None):
    """Local join key for auditing repeated model runs with the same evidence."""
    evidence = {
        'input': controller.initial_input,
        'replies': [item['content'] for item in controller.generated_history if item['role'] == 'user'],
        'bpm_snapshot': snapshot,
        'time_reference': reference,
    }
    if oxygen:
        evidence["spo2_snapshot"] = oxygen
    if profile:
        evidence["profile"] = profile
    return sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


_EMAIL = re.compile(r'\b[^\s<>@]+@[^\s<>@]+\.[a-zA-Z]{2,}\b')
_LONG_NUMBER = re.compile(r'(?<!\w)(?:\+?\d[ .-]?){8,}\d(?!\w)')
_IDENTITY = re.compile(r'(?i)\b(?:tôi tên(?: là)?|tên tôi là|địa chỉ(?: của tôi)?(?: là)?|tôi ở địa chỉ)\s+[^,.!?;\n]+')


def minimize_external_text(text):
    text = _EMAIL.sub('[email đã ẩn]', text)
    text = _LONG_NUMBER.sub('[dãy số định danh đã ẩn]', text)
    return _IDENTITY.sub('[thông tin định danh đã ẩn]', text)
