"""Wire format for live BPM. All wire timestamps are Unix milliseconds."""

from dataclasses import asdict, dataclass
from math import isfinite
import re
from typing import Literal

TOPIC_ROOT = 'medical/telemetry/bpm'
SOURCE_SENSOR = 'sensor'
MeasurementSource = Literal['sensor', 'manual', 'simulated']
MAX_LIFETIME_MS = 6500  # Board TTL plus the age of the scored window boundary.
DEVICE_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
STREAM_ID = re.compile(r'[0-9]{20}-[a-f0-9]{16}')
STATES = frozenset({'NO_CONTACT', 'CONTACT_SETTLING', 'ACQUIRING', 'BPM_AVAILABLE',
                    'UPDATING', 'LOW_QUALITY', 'DISCONNECTED'})
NO_MEASUREMENT = frozenset({'NO_CONTACT', 'CONTACT_SETTLING', 'ACQUIRING', 'DISCONNECTED'})


def topic_for(device_id: str) -> str:
    if not DEVICE_ID.fullmatch(device_id):
        raise ValueError('Invalid BPM device ID')
    return f'{TOPIC_ROOT}/{device_id}'


@dataclass(frozen=True)
class BpmEvent:
    device_id: str
    stream_id: str
    contact_id: int
    seq: int
    bpm: float | None
    valid: bool
    state: str
    reason: str | None
    measured_at: int | None
    valid_until: int | None
    window_ms: int | None
    source: MeasurementSource = SOURCE_SENSOR

    def __post_init__(self):
        topic_for(self.device_id)
        if not STREAM_ID.fullmatch(self.stream_id) or self.source != SOURCE_SENSOR:
            raise ValueError('Invalid BPM stream or source')
        if any(type(x) is not int or not 0 <= x < 2**63 for x in (self.contact_id, self.seq)):
            raise ValueError('Invalid BPM sequence or contact')
        if self.state not in STATES or type(self.valid) is not bool:
            raise ValueError('Invalid BPM state or validity')
        if self.reason is not None and (not isinstance(self.reason, str) or len(self.reason) > 80):
            raise ValueError('Invalid BPM reason')
        if self.window_ms is not None and (type(self.window_ms) is not int or not 0 < self.window_ms <= 30000):
            raise ValueError('Invalid BPM window')
        if self.valid:
            if (self.state != 'BPM_AVAILABLE' or self.contact_id == 0 or type(self.bpm) not in (int, float)
                    or not 0 < self.bpm <= 300 or not isfinite(self.bpm) or self.window_ms is None
                    or type(self.measured_at) is not int or type(self.valid_until) is not int
                    or self.measured_at <= 0 or not 0 < self.valid_until - self.measured_at <= MAX_LIFETIME_MS):
                raise ValueError('Invalid current BPM')
        elif self.state == 'BPM_AVAILABLE' or any(x is not None for x in (self.bpm, self.measured_at, self.valid_until)):
            raise ValueError('Unavailable BPM must be null')

    def wire(self) -> dict:
        return asdict(self)
