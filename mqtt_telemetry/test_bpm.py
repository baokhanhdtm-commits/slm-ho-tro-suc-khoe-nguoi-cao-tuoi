from dataclasses import replace
from pathlib import Path
import unittest

from mobile_app.backend.bpm_manager import BpmManager
from mqtt_telemetry.bpm_contract import BpmEvent
from mqtt_telemetry.bpm_usb_bridge import BoardBpmDecoder

WALL = 1_760_000_000_000
DEVICE = 'ESP32_PPG_01'
STREAM = '00000000000000000001-0123456789abcdef'
NEW_STREAM = '00000000000000000002-0123456789abcdef'
LOG = Path(__file__).resolve().parents[1] / (
    'outputs/sensor_tests/ppg_realtime/cpp_port/board_live_02/board.log'
)


def available(seq=1, **overrides):
    return replace(BpmEvent(DEVICE, STREAM, 1, seq, 62.5, True, 'BPM_AVAILABLE', None,
                            WALL - 100, WALL + 5000, 30000), **overrides)


def null_event(seq, state='NO_CONTACT', reason=None, **overrides):
    return replace(BpmEvent(DEVICE, STREAM, 1, seq, None, False, state, reason, None, None, None), **overrides)


class BpmManagerTest(unittest.TestCase):
    def setUp(self):
        self.wall, self.mono = WALL, 10.0
        self.manager = BpmManager(wall_ms=lambda: self.wall, monotonic=lambda: self.mono)
        self.manager.set_connected(True)

    def test_ttl_expires_without_new_messages_even_if_wall_clock_is_set_back(self):
        self.assertTrue(self.manager.receive(available()))
        self.assertEqual(self.manager.snapshot(DEVICE)['bpm'], 62.5)
        self.wall -= 1000
        self.mono += 5.0
        snapshot = self.manager.snapshot(DEVICE)
        self.assertEqual((snapshot['bpm'], snapshot['state'], snapshot['remaining_ms']), (None, 'UPDATING', 0))

    def test_delayed_event_never_acquires_a_new_deadline(self):
        self.wall += 4700
        self.assertTrue(self.manager.receive(available()))
        self.assertLessEqual(self.manager.snapshot(DEVICE)['remaining_ms'], 300)
        self.wall += 400
        self.mono += 0.4
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])
        self.assertFalse(self.manager.receive(available(seq=2)))
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])
        self.assertTrue(self.manager.receive(available(seq=3, measured_at=WALL, valid_until=WALL + 5010)))
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])

    def test_duplicate_out_of_order_and_closed_contact_are_rejected(self):
        self.assertTrue(self.manager.receive(available(seq=4)))
        self.assertFalse(self.manager.receive(null_event(4)))
        self.assertFalse(self.manager.receive(null_event(2)))
        self.assertTrue(self.manager.receive(null_event(5)))
        self.assertFalse(self.manager.receive(available(seq=6)))
        self.assertTrue(self.manager.receive(available(seq=7, contact_id=2)))
        self.assertFalse(self.manager.receive(null_event(8)))

    def test_low_quality_clears_bpm_without_closing_contact(self):
        self.assertTrue(self.manager.receive(available()))
        self.assertTrue(self.manager.receive(null_event(2, 'LOW_QUALITY', 'unstable_raw_contact_in_window')))
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])
        self.assertFalse(self.manager.receive(available(seq=3)))
        self.assertTrue(self.manager.receive(available(seq=4, measured_at=WALL)))

    def test_new_stream_supersedes_preceding_stream(self):
        self.assertTrue(self.manager.receive(available(seq=4)))
        self.assertTrue(self.manager.receive(null_event(1, stream_id=NEW_STREAM, contact_id=0)))
        self.assertFalse(self.manager.receive(available(seq=50)))
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])

    def test_disconnect_and_idle_clear_bpm(self):
        self.manager.receive(available())
        self.manager.set_connected(False)
        self.assertEqual(self.manager.snapshot(DEVICE)['reason'], 'mqtt_disconnected')
        self.manager.set_connected(True)
        self.assertFalse(self.manager.receive(available()))
        self.assertIsNone(self.manager.snapshot(DEVICE)['bpm'])
        self.assertTrue(self.manager.receive(available(seq=2, measured_at=WALL)))
        self.mono += 8
        self.assertEqual(self.manager.snapshot(DEVICE)['state'], 'DISCONNECTED')

    def test_contract_excludes_unreliable_or_other_sources(self):
        with self.assertRaises(ValueError):
            available(source='simulated')
        with self.assertRaises(ValueError):
            available(bpm=float('nan'))
        with self.assertRaises(ValueError):
            available(valid_until=WALL + 9000)


class UsbDecoderTest(unittest.TestCase):
    def setUp(self):
        self.decoder = BoardBpmDecoder(DEVICE, stream_number=lambda: 1)
        self.decoder.feed('STATE,50000,1,21,1,104,104,0,0,0', WALL + 50000)
        self.decoder.feed('BPM_START,50350,bpmad', WALL + 50001)
        self.decoder.feed('BPM,50900,CONTACT_DETECTED,,-1,-1,-1,null,null,null,null,0,,', WALL + 50900)

    def test_late_uart_event_uses_board_epoch(self):
        late = self.decoder.feed('BPM,61000,BPM_AVAILABLE,,66000,50900,60900,62.5,62.5,62.99,1,8,,', WALL + 65900)
        self.assertEqual(late.valid_until, WALL + 66000)
        expired = self.decoder.feed('BPM,66100,BPM_AVAILABLE,,71100,56000,66000,62.5,62.5,62.99,1,8,,', WALL + 71500)
        self.assertEqual((expired.state, expired.bpm), ('UPDATING', None))

    def test_restart_and_late_result_from_previous_contact(self):
        release = self.decoder.feed('BPM,61500,CONTACT_LOST,optical_level_low,-1,-1,-1,null,null,null,null,0,,', WALL + 61500)
        self.assertEqual((release.state, release.bpm), ('NO_CONTACT', None))
        self.decoder.feed('BPM,62200,CONTACT_DETECTED,,-1,-1,-1,null,null,null,null,0,,', WALL + 62200)
        self.assertIsNone(self.decoder.feed('BPM,61000,BPM_AVAILABLE,,66000,50900,60900,62,62,62,1,8,,', WALL + 62400))
        reset = self.decoder.feed('STATE,1200,1,21,1,104,104,0,0,0', WALL + 63000)
        self.assertEqual(reset.reason, 'board_restarted')
        after = self.decoder.feed('BPM_START,1600,bpmad', WALL + 63100)
        self.assertGreater(after.stream_id, reset.stream_id)

    def test_diagnostics_compatible_with_new_updating_state(self):
        event = self.decoder.feed('BPM,61000,UPDATING,estimate_expired,-1,-1,-1,null,null,null,null,0,,', WALL + 61000)
        self.assertEqual((event.state, event.valid, event.bpm), ('UPDATING', False, None))
        self.assertIsNone(self.decoder.feed('PPG_I2C_ERROR,61001,read_fifo,read_payload,7,0,6,0', WALL + 61001))
        fault = self.decoder.feed('STATE,61002,2,21,1,104,104,0,0,0', WALL + 61002)
        self.assertEqual((fault.state, fault.reason), ('DISCONNECTED', 'sensor_io_error'))

    def test_board_log_preserves_all_accepted_bpm_and_no_contact_null(self):
        if not LOG.exists():
            self.skipTest('Archived ESP32 board log not installed')
        decoder = BoardBpmDecoder(DEVICE, stream_number=lambda: 1)
        manager = BpmManager(wall_ms=lambda: WALL + now, monotonic=lambda: now / 1000)
        manager.set_connected(True)
        now = 0
        accepted = []
        lost = 0
        with LOG.open(encoding='ascii', errors='replace') as source:
            for line in source:
                fields = line.strip().split(',')
                if fields[0] in ('BPM', 'STATE', 'BPM_DIAG'):
                    now = max(now, int(fields[1]))
                elif fields[0] == 'RAW':
                    now = max(now, int(fields[2]))
                event = decoder.feed(line.strip(), WALL + now)
                if event is None:
                    continue
                self.assertTrue(manager.receive(event), event)
                snapshot = manager.snapshot(DEVICE)
                if event.valid:
                    accepted.append(event.bpm)
                    self.assertEqual(snapshot['bpm'], event.bpm)
                elif event.reason == 'optical_level_low':
                    lost += 1
                    self.assertIsNone(snapshot['bpm'])
        self.assertEqual((len(accepted), lost), (25, 4))
        self.assertAlmostEqual(min(accepted), 59.701493)
        self.assertAlmostEqual(max(accepted), 65.934066)
        self.assertIsNone(manager.snapshot(DEVICE)['bpm'])


if __name__ == '__main__':
    unittest.main()
