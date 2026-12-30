"""Thread-safe current measurements for the LAN API and MQTT callbacks."""

from dataclasses import dataclass, replace
import json
import logging
from threading import RLock
import time

from mqtt_telemetry.bpm_contract import BpmEvent, NO_MEASUREMENT, SOURCE_SENSOR, topic_for

_LOG = logging.getLogger(__name__)
IDLE_SECONDS = 7.0


@dataclass(frozen=True)
class _Reading:
    event: BpmEvent
    deadline: float
    last_seen: float
    closed_contact: int
    latest_measurement: int | None


class BpmManager:
    def __init__(self, *, wall_ms=None, monotonic=time.monotonic, field='bpm', lock=None):
        self._field = field
        self._wall_ms = wall_ms if wall_ms is not None else lambda: time.time_ns() // 1_000_000
        self._monotonic = monotonic
        self._lock = lock if lock is not None else RLock()
        self._connected = False
        self._readings: dict[str, _Reading] = {}

    def set_connected(self, connected: bool):
        with self._lock:
            self._connected = connected
            if not connected:
                # Keep ordering watermarks across broker reconnects.
                self._readings = {k: replace(v, last_seen=float('-inf')) for k, v in self._readings.items()}

    def receive(self, event: BpmEvent) -> bool:
        with self._lock:
            if not self._connected:
                return False
            previous = self._readings.get(event.device_id)
            same_stream = previous is not None and event.stream_id == previous.event.stream_id
            if previous is not None and event.stream_id < previous.event.stream_id:
                return False
            closed = previous.closed_contact if same_stream else -1
            if same_stream and (event.seq <= previous.event.seq or event.contact_id < previous.event.contact_id):
                return False
            if event.valid and event.contact_id <= closed:
                return False
            same_contact = same_stream and previous.event.contact_id == event.contact_id
            latest_measurement = previous.latest_measurement if same_contact else None
            mono, wall = self._monotonic(), self._wall_ms()
            deadline = mono
            if event.valid:
                if event.measured_at > wall + 250 or (
                        latest_measurement is not None and event.measured_at <= latest_measurement):
                    return False
                latest_measurement = event.measured_at
                if event.valid_until <= wall:
                    event = replace(event, valid=False, state='UPDATING', reason='estimate_expired',
                                    measured_at=None, valid_until=None, **{self._field: None})
                else:
                    deadline = mono + (event.valid_until - wall) / 1000
            if event.state in (NO_MEASUREMENT - {'CONTACT_SETTLING', 'ACQUIRING'}):
                closed = max(closed, event.contact_id)
            self._readings[event.device_id] = _Reading(event, deadline, mono, closed, latest_measurement)
            return True

    def snapshot(self, device_id: str) -> dict:
        with self._lock:
            reading = self._readings.get(device_id)
            mono, wall = self._monotonic(), self._wall_ms()
            if not self._connected or reading is None or mono - reading.last_seen >= IDLE_SECONDS:
                reason = 'mqtt_disconnected' if not self._connected else 'stream_timeout'
                return dict(device_id=device_id, source=SOURCE_SENSOR, valid=False, **{self._field: None},
                            state='DISCONNECTED', reason=reason, measured_at=None, valid_until=None,
                            window_ms=None, age_ms=None, remaining_ms=0)
            result = reading.event.wire()
            remaining = 0
            age = None
            if reading.event.valid:
                remaining = max(0, min(int((reading.deadline - mono) * 1000), reading.event.valid_until - wall))
                if remaining:
                    age = max(0, wall - reading.event.measured_at)
                else:
                    result.update(valid=False, state='UPDATING', reason='estimate_expired',
                                  measured_at=None, valid_until=None, **{self._field: None})
            return dict(result, age_ms=age, remaining_ms=remaining)

    def last_contact(self, device_id: str):
        with self._lock:
            reading = self._readings.get(device_id)
            if reading is not None:
                return reading.event.stream_id, reading.event.contact_id
            return None


class BpmSubscriber:
    def __init__(self, manager: BpmManager, device_id: str, host: str, port: int, *, on_snapshot=None,
                 event_type=BpmEvent, topic_factory=topic_for, lock=None):
        import paho.mqtt.client as mqtt

        self.manager = manager
        self.topic = topic_factory(device_id)
        self.event_type, self.topic_factory = event_type, topic_factory
        self.host = host
        self.port = port
        self.on_snapshot = on_snapshot
        self._lock = lock if lock is not None else RLock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.on_connect = self._connect
        self.client.on_subscribe = self._subscribed
        self.client.on_disconnect = self._disconnect
        self.client.on_message = self._message

    def _connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client.subscribe(self.topic, qos=1)

    def _subscribed(self, client, userdata, mid, reason_codes, properties):
        self.manager.set_connected(bool(reason_codes) and not any(code.is_failure for code in reason_codes))

    def _disconnect(self, client, userdata, flags, reason_code, properties):
        with self._lock:
            self.manager.set_connected(False)
            if self.on_snapshot:
                self.on_snapshot(None)

    def _message(self, client, userdata, message):
        if message.retain or len(message.payload) > 2048 or message.topic != self.topic:
            return
        try:
            event = self.event_type(**json.loads(message.payload))
            with self._lock:
                if self.topic_factory(event.device_id) == self.topic and self.manager.receive(event) and self.on_snapshot:
                    self.on_snapshot(self.manager.snapshot(event.device_id))
        except (ValueError, TypeError, OverflowError):
            _LOG.debug('Ignored malformed BPM telemetry')

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=5)
        self.client.loop_start()

    def stop(self):
        try:
            self.client.disconnect()
            self.client.loop_stop()
        finally:
            self.manager.set_connected(False)
