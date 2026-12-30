"""Wire contract for the experimental MAX30102 oxygen estimate."""
from dataclasses import asdict, dataclass
from math import isfinite

from mqtt_telemetry.bpm_contract import BpmEvent, topic_for as bpm_topic


ALGORITHM = 'max30102_ratio_reference_v1'


def topic_for(device_id):
    bpm_topic(device_id)
    return f'medical/telemetry/spo2/{device_id}'


@dataclass(frozen=True)
class Spo2Event:
    device_id: str
    stream_id: str
    contact_id: int
    seq: int
    spo2_percent: float | None
    valid: bool
    state: str
    reason: str | None
    measured_at: int | None
    valid_until: int | None
    window_ms: int | None
    source: str = 'sensor'
    algorithm: str = ALGORITHM

    def __post_init__(self):
        legacy_state = 'BPM_AVAILABLE' if self.state == 'SPO2_AVAILABLE' else self.state
        if self.state == 'BPM_AVAILABLE' or self.algorithm != ALGORITHM:
            raise ValueError('Invalid SpO2 state or algorithm')
        BpmEvent(self.device_id, self.stream_id, self.contact_id, self.seq, self.spo2_percent, self.valid,
                 legacy_state, self.reason, self.measured_at, self.valid_until, self.window_ms, self.source)
        if self.valid and (not isfinite(self.spo2_percent) or not 0 < self.spo2_percent <= 100):
            raise ValueError('Invalid SpO2 percentage')

    def wire(self):
        return asdict(self)
