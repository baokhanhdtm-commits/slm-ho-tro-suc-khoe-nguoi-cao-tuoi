"""Forward ESP32 BPM telemetry to the local MQTT broker over USB UART."""

import argparse
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import sys
from threading import Event
import time
from uuid import uuid4

import paho.mqtt.client as mqtt

from mqtt_telemetry.bpm_contract import BpmEvent, topic_for
from mqtt_telemetry.config import MQTT_BROKER_HOST, MQTT_BROKER_PORT

BAUD = 460800
START_RETRY_SECONDS = 3
USB_TIMEOUT_SECONDS = 3
HARD_FAILURES = {'sensor_io_error', 'stream_timeout', 'stream_ended', 'queue_overrun',
                 'ppg_timestamp_discontinuity', 'adc_out_of_range', 'fifo_overflow'}
BOARD_STATES = {'AWAIT_BASELINE': 'NO_CONTACT', 'NO_CONTACT': 'NO_CONTACT',
                'CONTACT_LOST': 'NO_CONTACT', 'CONTACT_DETECTED': 'CONTACT_SETTLING',
                'CONTACT_SETTLING': 'CONTACT_SETTLING', 'ACQUIRING': 'ACQUIRING',
                'EVALUATING': 'UPDATING', 'UPDATING': 'UPDATING',
                'SIGNAL_INVALID': 'LOW_QUALITY', 'BPM_AVAILABLE': 'BPM_AVAILABLE'}


class BoardBpmDecoder:
    def __init__(self, device_id: str, *, stream_number=time.monotonic_ns):
        topic_for(device_id)
        self.device_id = device_id
        self.stream_number = stream_number
        self.stream_id = ''
        self._stream_counter = -1
        self.seq = 0
        self.contact_id = 0
        self.clock_offset = None
        self.clock_tick = None
        self.active = False
        self.in_contact = False
        self.invalidation_tick = -1
        self.last_window_end = -1
        self.current = None

    def _new_stream(self):
        self._stream_counter = max(self._stream_counter + 1, self.stream_number())
        self.stream_id = f'{self._stream_counter:020d}-{uuid4().hex[:16]}'
        self.seq = self.contact_id = 0
        self.in_contact = False
        self.invalidation_tick = self.last_window_end = -1

    def _emit(self, state, reason=None, bpm=None, measured=None, expiry=None, window=None):
        if not self.stream_id:
            self._new_stream()
        self.seq += 1
        self.current = BpmEvent(self.device_id, self.stream_id, self.contact_id, self.seq, bpm,
                                bpm is not None, state, reason, measured, expiry, window)
        return self.current

    def disconnect(self, reason):
        self.active = self.in_contact = False
        self.clock_offset = self.clock_tick = None
        return self._emit('DISCONNECTED', reason)

    def heartbeat(self, now_ms):
        if self.current is None or self.current.valid and self.current.valid_until > now_ms:
            return None
        if self.current.valid:
            return self._emit('UPDATING', 'estimate_expired')
        self.seq += 1
        self.current = replace(self.current, seq=self.seq)
        return self.current

    def _clock(self, tick, now_ms):
        if self.clock_tick is not None and tick < self.clock_tick - 1000:
            event = self.disconnect('board_restarted')
        else:
            event = None
        self.clock_tick = max(tick, self.clock_tick or 0)
        offset = now_ms - tick
        self.clock_offset = offset if self.clock_offset is None else min(self.clock_offset, offset)
        return event

    def feed(self, line: str, now_ms: int) -> BpmEvent | None:
        """Use recent STATE/BPM_DIAG ticks as clock anchors, never BPM arrival time."""
        row = line.split(',')
        try:
            if row[0] == 'BOOT':
                return self.disconnect('board_restarted')
            if row[0] in ('BPM_DIAG', 'STATE'):
                reset = self._clock(int(row[1]), now_ms)
                if reset is not None:
                    return reset
                if row[0] == 'STATE' and self.active and row[2] != '1':
                    self.invalidation_tick = max(self.invalidation_tick, int(row[1]))
                    self.in_contact = False
                    return self._emit('DISCONNECTED', 'sensor_io_error')
                return None
            if row[0] == 'BPM_START' and row[2] in ('bpm30', 'bpmad'):
                self._new_stream()
                self.active = True
                return self._emit('NO_CONTACT')
            if row[0] == 'BPM' and len(row) == 14 and self.active:
                return self._bpm(row, now_ms)
        except (ValueError, IndexError, TypeError, OverflowError):
            return None
        return None

    def _bpm(self, row, now_ms):
        _, tick, board_state, reason, expiry, start, end, bpm, *_ = row
        tick, expiry, start, end = map(int, (tick, expiry, start, end))
        reason = reason or None
        state = BOARD_STATES.get(board_state)
        if state is None or tick < self.invalidation_tick:
            return None
        if reason == 'estimate_expired' and self.in_contact:
            state = 'UPDATING'
        if reason in HARD_FAILURES:
            state = 'DISCONNECTED'
        if state in ('NO_CONTACT', 'DISCONNECTED'):
            self.in_contact = False
            self.invalidation_tick = max(self.invalidation_tick, tick)
            if reason in ('stream_ended', 'queue_overrun'):
                self.active = False
        if board_state in ('CONTACT_DETECTED', 'CONTACT_SETTLING') and not self.in_contact:
            self.contact_id += 1
            self.in_contact = True
        window = end - start if 0 <= start < end else None
        if state == 'LOW_QUALITY':
            self.invalidation_tick = max(self.invalidation_tick, tick)
        if state != 'BPM_AVAILABLE':
            return self._emit(state, reason, window=window)
        if (not self.in_contact or self.clock_offset is None or tick <= self.invalidation_tick
                or end <= self.last_window_end):
            return None
        deadline = self.clock_offset + expiry
        if deadline <= now_ms:
            return self._emit('UPDATING', 'estimate_expired', window=window)
        event = self._emit(state, reason, float(bpm), self.clock_offset + end, deadline, window)
        self.last_window_end = end
        return event


class Publisher:
    def __init__(self, topic, host, port):
        self.topic = topic
        self.ready = Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.max_queued_messages_set(4)
        self.client.on_connect = self._connected
        self.client.on_disconnect = lambda *_: self.ready.clear()
        self.client.connect_async(host, port, keepalive=5)
        self.client.loop_start()

    def _connected(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            self.ready.set()

    def send(self, event):
        if event is not None and self.ready.is_set():
            return self.client.publish(self.topic, json.dumps(event.wire(), allow_nan=False), qos=1, retain=False)
        return None

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def read_board(port, decoder, publish, mode, raw, uart_log, spo2=None):
    leftover = b''
    last_line = last_bpm_diag = time.monotonic()
    next_start = next_heartbeat = last_line
    ready = False
    if raw:
        port.write(b'raw\n')
    while True:
        chunk = port.read(min(4096, max(1, port.in_waiting)))
        now = time.monotonic()
        wall = time.time_ns() // 1_000_000
        if chunk:
            if uart_log is not None:
                uart_log.write(chunk)
            rows = (leftover + chunk).split(b'\n')
            leftover = rows.pop()
            if len(leftover) > 512:
                leftover = b''
            for data in rows:
                line = data.strip().decode('ascii', errors='replace')
                if line.startswith(('STATE,', 'BPM_DIAG,', 'BPM_START,')):
                    last_line = now
                if line.startswith('BOOT,'):
                    ready = False
                    if raw:
                        port.write(b'raw\n')
                elif line.startswith('STATE,'):
                    ready = line.split(',')[2:3] == ['1']
                elif line.startswith(('BPM_DIAG,', 'BPM_START,')):
                    last_bpm_diag = now
                publish(decoder.feed(line, wall))
                if spo2 is not None:
                    spo2.feed(line, wall)
        if now - last_line > USB_TIMEOUT_SECONDS:
            raise TimeoutError('ESP32 telemetry stopped')
        if decoder.active and now - last_bpm_diag > USB_TIMEOUT_SECONDS:
            publish(decoder.disconnect('stream_timeout'))
        if ready and not decoder.active and now >= next_start:
            port.write((mode + '\n').encode('ascii'))
            next_start = now + START_RETRY_SECONDS
        if spo2 is not None:
            spo2.poll(wall)
        if now >= next_heartbeat:
            publish(decoder.heartbeat(wall))
            if uart_log is not None:
                uart_log.flush()
            next_heartbeat = now + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', required=True, help='Serial port, e.g. COM9')
    parser.add_argument('--device-id', required=True)
    parser.add_argument('--host', default=MQTT_BROKER_HOST)
    parser.add_argument('--mqtt-port', type=int, default=MQTT_BROKER_PORT)
    parser.add_argument('--mode', choices=('bpmad', 'bpm30'), default='bpmad')
    parser.add_argument('--spo2', action='store_true', help='Publish experimental SpO2 from RAW; enables RAW over USB')
    parser.add_argument('--raw', action='store_true', help='Enable RAW on UART for diagnostics only')
    parser.add_argument('--uart-log', type=Path, help='Write a new local serial log. Use with --raw to log PPG samples.')
    args = parser.parse_args()
    try:
        import serial
    except ImportError:
        parser.error('USB needs pyserial. Install with: python -m pip install pyserial')
    if args.spo2:
        try:
            from mqtt_telemetry.spo2_contract import topic_for as spo2_topic
            from mqtt_telemetry.spo2_usb import Spo2Bridge
        except ImportError:
            parser.error('SpO2 needs numpy and scipy. Install with: python -m pip install numpy scipy')
    topic = topic_for(args.device_id)
    decoder = BoardBpmDecoder(args.device_id)
    publisher = Publisher(topic, args.host, args.mqtt_port)
    oxygen_publisher = Publisher(spo2_topic(args.device_id), args.host, args.mqtt_port) if args.spo2 else None
    oxygen = Spo2Bridge(decoder, oxygen_publisher.send) if oxygen_publisher else None
    print(f'{args.port} @ {BAUD} → {args.host}:{args.mqtt_port}/{topic} ({args.mode})', flush=True)
    try:
        with ExitStack() as resources:
            uart_log = resources.enter_context(args.uart_log.open('xb')) if args.uart_log else None
            while True:
                try:
                    with serial.Serial(args.port, BAUD, timeout=0.2, write_timeout=1) as port:
                        port.reset_input_buffer()
                        read_board(port, decoder, publisher.send, args.mode, args.raw or args.spo2, uart_log, oxygen)
                except (serial.SerialException, OSError) as exc:
                    reason = 'stream_timeout' if isinstance(exc, TimeoutError) else 'usb_disconnected'
                    publisher.send(decoder.disconnect(reason))
                    if oxygen:
                        oxygen.disconnect(reason)
                    print(f'{reason}: {exc}', file=sys.stderr, flush=True)
                    time.sleep(1)
    except KeyboardInterrupt:
        notification = publisher.send(decoder.disconnect('stream_ended'))
        if oxygen:
            oxygen.disconnect('stream_ended')
        if notification is not None and notification.rc == mqtt.MQTT_ERR_SUCCESS:
            notification.wait_for_publish(timeout=1)
    finally:
        if oxygen:
            oxygen.close()
            oxygen_publisher.close()
        publisher.close()


if __name__ == '__main__':
    main()
