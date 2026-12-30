"""Regression coverage for the oxygen estimator, UART lifecycle and reviewed consent."""
from contextlib import closing
from datetime import datetime
from math import sin, tau
from io import BytesIO
import json
import sqlite3
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from mqtt_telemetry.bpm_usb_bridge import BoardBpmDecoder, read_board
from mqtt_telemetry.spo2_contract import Spo2Event
from mqtt_telemetry.spo2_usb import D3_REGS, Spo2Bridge, estimate
from mobile_app.backend import pwa_api
from mobile_app.backend.assessment_context import RecentSensorReading
from mobile_app.backend.bpm_manager import BpmManager
from mobile_app.backend.test_assessment_integration import DEVICE, STREAM, app_fixture, result, sensor
from mobile_app.backend.test_health_profile import ASSESS, draft, reviewed


def raw_fixture():
    for tick in range(0, 20_010, 10):
        wave = sin(tau * 1.2 * tick / 1_000)
        yield tick, round(150_000 + 150 * wave), round(160_000 + 320 * wave)


def upload_audio(client, **form):
    audio = BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * 32000)
    response = client.post("/v1/stt/transcriptions", data=form, files={
        "audio": ("synthetic.wav", audio.getvalue(), "audio/wav"),
    })
    assert response.status_code == 200, response.text
    return response.json()


def oxygen_event(now, *, value=98.8, seq=1, contact=1):
    return Spo2Event(DEVICE, STREAM, contact, seq, value, value is not None,
                     "SPO2_AVAILABLE" if value is not None else "NO_CONTACT", None,
                     now - 100 if value is not None else None,
                     now + 5000 if value is not None else None, 20_000 if value is not None else None)


def apply_oxygen(state, clock, **kwargs):
    state.spo2_manager.receive(oxygen_event(clock.ms, **kwargs))
    state.recent_spo2.observe(state.spo2_manager.snapshot(DEVICE))


class Spo2Tests(unittest.TestCase):
    def test_signal_estimator_detects_stable_ratio_and_rejects_bad_samples(self):
        samples = list(raw_fixture())
        self.assertEqual(estimate(samples), (98.8, None))
        self.assertEqual(estimate(samples[:900]+samples[910:])[1], "timestamp_gap")
        self.assertEqual(estimate([(t, r, 160_000) for t, r, _ in samples])[1], "red_ir_disagree")
        samples[1] = (10, 262143, 160000)
        self.assertEqual(estimate(samples)[1], "adc_clipping")

    def test_usb_publisher_uses_contact_and_discards_late_measurement(self):
        decoder = BoardBpmDecoder(DEVICE)
        published = []
        bridge = Spo2Bridge(decoder, published.append)
        epoch = 1_790_000_000_000

        def feed(line, tick):
            now = epoch + tick
            decoder.feed(line, now)
            bridge.feed(line, now)
            return now

        try:
            feed('STATE,0,1,21,1,104,104,0,0,0', 0)
            feed('PPG_REGS,' + ','.join(sorted(D3_REGS)), 1)
            feed('BPM_START,1,bpmad', 1)
            feed('BPM,2,CONTACT_DETECTED,,-1,-1,-1,,,,,0,,', 2)
            for i, (elapsed, red, ir) in enumerate(raw_fixture()):
                tick = elapsed + 10
                now = feed(f'RAW,{i},{tick},1,1,{tick},{red},{ir},1,0,0,0,0,0,0,0,0', tick)
            bridge.future[2].result(timeout=5)
            bridge.poll(now)
            self.assertTrue(published[-1].valid, published[-1])
            self.assertEqual(published[-1].contact_id, decoder.contact_id)
            self.assertEqual(published[-1].stream_id, decoder.stream_id)
            tick += 10
            now = feed(f'BPM,{tick},CONTACT_LOST,,-1,-1,-1,,,,,0,,', tick)
            bridge.poll(now)
            self.assertEqual(published[-1].state, 'NO_CONTACT')
            self.assertIsNone(published[-1].spo2_percent)
        finally:
            bridge.close()

    def test_manager_expires_and_rejects_out_of_order(self):
        clock = [1_790_000_000_000]
        manager = BpmManager(field="spo2_percent", wall_ms=lambda: clock[0], monotonic=lambda: clock[0] / 1000)
        manager.set_connected(True)
        self.assertTrue(manager.receive(oxygen_event(clock[0], seq=2)))
        self.assertFalse(manager.receive(oxygen_event(clock[0], seq=1)))
        clock[0] += 5200
        reading = manager.snapshot(DEVICE)
        self.assertEqual(reading["state"], "UPDATING")
        self.assertIsNone(reading["spo2_percent"])

    def test_serial_loop_keeps_spo2_alive_and_publishes_finished_window(self):
        decoder = BoardBpmDecoder(DEVICE)
        epoch = 1_790_000_000_000
        tick = 0
        manager = BpmManager(field="spo2_percent", wall_ms=lambda: epoch + tick, monotonic=lambda: tick / 1000)
        manager.set_connected(True)
        bridge = Spo2Bridge(decoder, manager.receive)
        port = Mock(in_waiting=1)

        def chunks():
            yield 0, "STATE,0,1,21,1,104,104,0,0,0\n"
            yield 1, "PPG_REGS," + ",".join(sorted(D3_REGS)) + "\nBPM_START,1,bpmad\n"
            yield 2, "BPM,2,CONTACT_DETECTED,,-1,-1,-1,,,,,0,,\n"
            for i, (elapsed, red, ir) in enumerate(raw_fixture()):
                sample_tick = elapsed + 10
                diag = f"BPM_DIAG,{sample_tick}\n" if i % 100 == 0 else ""
                yield sample_tick, diag + f"RAW,{i},{sample_tick},1,1,{sample_tick},{red},{ir},1,0,0,0,0,0,0,0,0\n"
                if i == 1500:
                    snapshot = manager.snapshot(DEVICE)
                    self.assertEqual(snapshot["state"], "ACQUIRING", snapshot)
            if bridge.future is not None:
                bridge.future[2].result(timeout=5)
            yield 20_100, ""
            snapshot = manager.snapshot(DEVICE)
            self.assertEqual(snapshot["state"], "SPO2_AVAILABLE", snapshot)
            self.assertEqual(snapshot["spo2_percent"], 98.8)
            yield 20_110, "BPM,20110,CONTACT_LOST,,-1,-1,-1,,,,,0,,\n"
            snapshot = manager.snapshot(DEVICE)
            self.assertEqual(snapshot["state"], "NO_CONTACT", snapshot)
            self.assertIsNone(snapshot["spo2_percent"])
            raise EOFError

        replay = chunks()

        def read(_size):
            nonlocal tick
            tick, chunk = next(replay)
            return chunk.encode("ascii")

        port.read.side_effect = read
        clock = SimpleNamespace(monotonic=lambda: tick / 1000, time_ns=lambda: (epoch + tick) * 1_000_000)
        try:
            with patch("mqtt_telemetry.bpm_usb_bridge.time", clock), self.assertRaises(EOFError):
                read_board(port, decoder, lambda event: None, "bpmad", True, None, bridge)
        finally:
            bridge.close()

    def setup_oxygen(self, state, clock):
        clock.ms = time.time_ns() // 1_000_000
        state.spo2_manager = BpmManager(field="spo2_percent", wall_ms=clock.now_ms, monotonic=lambda: clock.ms / 1000)
        state.spo2_manager.set_connected(True)
        state.recent_spo2 = RecentSensorReading(clock.now_ms, field="spo2_percent")

    def test_review_binds_actual_current_value_and_persists_for_both_providers(self):
        for provider, attr in (("qwen", "call_health_model"), ("deepseek", "call_deepseek")):
            with self.subTest(provider=provider), app_fixture(allowed=True) as (client, state, clock, _), patch.object(
                pwa_api, attr, return_value=result("vilao:test" if provider == "deepseek" else "ollama:test")
            ) as model:
                self.setup_oxygen(state, clock)
                sensor(state, clock, 64, seq=1)
                apply_oxygen(state, clock)
                body = draft(state, "Giải thích giúp tôi ý nghĩa của SpO2 hiện tại.", provider=provider)
                review = reviewed(client, body)
                self.assertEqual(review["spo2_percent"], 98.8)
                if provider == "deepseek":
                    denied = client.post(ASSESS, json={**body, "review_id": review["review_id"]})
                    self.assertEqual(denied.status_code, 403)
                    model.assert_not_called()
                res = client.post(ASSESS, json={**body, "review_id": review["review_id"], "cloud_consent": True})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json()["spo2_used"]["value"], 98.8)
                messages = model.call_args.args[0]
                user_input = json.loads(messages[1]["content"])
                self.assertIsNone(user_input["spo2_percent"])
                self.assertEqual(user_input["confirmed_measurements"]["spo2_percent"]["value"], 98.8)
                self.assertTrue(user_input["confirmed_measurements"]["spo2_percent"]["experimental_estimate"])
                self.assertIn("ước tính thử nghiệm", messages[0]["content"])
                self.assertNotIn(STREAM, str(messages))
                saved = client.get("/v1/health/history").json()["sessions"][0]
                self.assertEqual(saved["spo2"]["value"], 98.8)

    def test_optional_oxygen_and_contact_change_invalidate_preview(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
            pwa_api, "call_deepseek", return_value=result("vilao:test")
        ) as model:
            self.setup_oxygen(state, clock)
            sensor(state, clock, 65, seq=1)
            apply_oxygen(state, clock)
            body = draft(state, "Giải thích số SpO2 vừa đo.", provider="deepseek")
            preview = reviewed(client, body)
            self.assertEqual(preview["spo2"]["status"], "recent")
            dropped = reviewed(client, {**body, "omit_spo2": True})
            self.assertIsNone(dropped["spo2"])
            self.assertEqual(dropped["candidate_spo2"]["value"], 98.8)
            clock.ms += 100
            sensor(state, clock, 72, seq=2, contact=2)
            response = client.post(ASSESS, json={**body, "review_id": preview["review_id"], "cloud_consent": True})
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"]["code"], "snapshot_contact_changed")
            self.assertIsNone(reviewed(client, body)["candidate_spo2"])
            model.assert_not_called()

    def test_upload_snapshot_survives_stt_and_three_live_updates_for_both_providers(self):
        for provider, attr in (("qwen", "call_health_model"), ("deepseek", "call_deepseek")):
            with self.subTest(provider=provider), app_fixture(allowed=True) as (client, state, clock, database), patch.object(
                pwa_api, attr, return_value=result(provider + ":test")
            ) as model:
                self.setup_oxygen(state, clock)
                when = "16:34:19"
                measured = datetime.now().replace(hour=16, minute=34, second=19, microsecond=0)
                clock.ms = int(measured.timestamp()) * 1000 + 100
                sensor(state, clock, 61.85567, seq=1)
                apply_oxygen(state, clock, value=99.9)
                sampled_at = clock.ms - 100
                speech = "Tôi vừa đi tập thể dục về và thấy hơi mệt. Tôi muốn hiểu hai chỉ số vừa đo."

                def transcribe(_path):
                    clock.ms += 5000
                    sensor(state, clock, 62, seq=2)
                    apply_oxygen(state, clock, value=99.7, seq=2)
                    return {"text": speech}

                with patch.object(state.service, "transcribe", side_effect=transcribe):
                    upload = upload_audio(client)
                body = dict(transcription_request_id=upload["request_id"], stt_text=speech,
                            confirmed_text=speech, confirmed=True, use_sensor=True, cloud_consent=True,
                            profile_excluded=[], provider=provider)
                preview = reviewed(client, body)
                self.assertEqual((preview["bpm"]["value"], preview["spo2"]["value"]), (61.85567, 99.9))
                self.assertEqual(preview["bpm"]["sampled_at"], sampled_at)
                model.return_value = result(
                    provider + ":test",
                    f"Nhịp tim đo lúc {when} là 61,9 nhịp/phút. SpO₂ ước tính đo lúc {when} là 99,9%.",
                )
                for seq in (3, 4, 5):
                    clock.ms += 5000
                    sensor(state, clock, 60 + seq, seq=seq)
                    apply_oxygen(state, clock, value=98 + seq / 10, seq=seq)
                    current = client.get("/v1/health/measurements/current").json()
                    self.assertEqual(current["bpm"], 60 + seq)
                    self.assertEqual(current["spo2"]["spo2_percent"], 98 + seq / 10)
                self.assertEqual(reviewed(client, body)["review_id"], preview["review_id"])
                reply = client.post(ASSESS, json={**body, "review_id": preview["review_id"]})
                self.assertEqual(reply.status_code, 200, reply.text)
                model.assert_called_once()
                messages = model.call_args.args[0]
                user_input = json.loads(messages[1]["content"])
                self.assertIsNone(user_input["heart_rate_bpm"])
                self.assertIsNone(user_input["spo2_percent"])
                self.assertEqual(user_input["confirmed_measurements"], {
                    "heart_rate_bpm": {"value": 61.9, "unit": "nhịp/phút", "source": "MAX30102",
                                       "reference": "captured_for_turn", "measured_time": when},
                    "spo2_percent": {"value": 99.9, "unit": "%", "source": "MAX30102",
                                     "reference": "captured_for_turn", "measured_time": when,
                                     "experimental_estimate": True},
                })
                reading = reply.json()
                self.assertEqual(reading["response_source"], "model", reading)
                self.assertNotIn("chưa có", reading["assessment"]["recommendation"])
                with closing(sqlite3.connect(database)) as db:
                    record = db.execute("SELECT measurements_json, controller_result_json FROM health_sessions").fetchone()
                stored, decision = map(json.loads, record)
                self.assertEqual(decision["confirmed_measurements"], user_input["confirmed_measurements"])
                for field in ("bpm_used", "spo2_used"):
                    self.assertEqual(stored[field], reading[field])
                    self.assertEqual(stored[field]["sampled_at"], sampled_at)
                self.assertEqual(stored["snapshot_id"], preview["snapshot_id"])
                self.assertEqual(stored["bpm_used"]["value"], 61.85567)

    def test_omitted_metrics_are_excluded_from_model_context(self):
        for use_sensor in (True, False):
            with self.subTest(use_sensor=use_sensor), app_fixture() as (client, state, clock, _), patch.object(
                pwa_api, "call_health_model", return_value=result("ollama:test", "Chưa có số đo SpO₂ trong lượt này.")
            ) as model:
                self.setup_oxygen(state, clock)
                sensor(state, clock, 61.85567, seq=1)
                apply_oxygen(state, clock, value=99.9)
                body = draft(state, "Tôi muốn hỏi cách theo dõi sức khỏe.", provider="qwen", omit_spo2=True)
                body["use_sensor"] = use_sensor
                preview = reviewed(client, body)
                sent = client.post(ASSESS, json={**body, "review_id": preview["review_id"]})
                self.assertEqual(sent.status_code, 200, sent.text)
                self.assertEqual(sent.json()["response_source"], "model")
                data = json.loads(model.call_args.args[0][1]["content"])
                self.assertEqual(set(data.get("confirmed_measurements", {})), {"heart_rate_bpm"} if use_sensor else set())
                self.assertIsNone(sent.json()["spo2_used"])

    def test_snapshot_expiry_is_per_metric_and_refresh_requires_new_preview(self):
        with app_fixture() as (client, state, clock, _), patch.object(
            pwa_api, "call_health_model", return_value=result("ollama:test")
        ) as model:
            self.setup_oxygen(state, clock)
            sensor(state, clock, 61.2, seq=1)
            clock.ms += 1000
            apply_oxygen(state, clock, value=99.8)
            body = draft(state, "Tôi muốn hỏi cách theo dõi sức khỏe.", provider="qwen")
            before = reviewed(client, body)
            clock.ms = before["bpm"]["sampled_at"] + 120_000
            rejected = client.post(ASSESS, json={**body, "review_id": before["review_id"]})
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.json()["detail"]["code"], "snapshot_expired")
            after_expiry = reviewed(client, body)
            self.assertIsNone(after_expiry["bpm"])
            self.assertEqual(after_expiry["spo2"]["value"], 99.8)
            self.assertEqual(after_expiry["snapshot_id"], before["snapshot_id"])
            sensor(state, clock, 66.4, seq=2)
            refreshed = client.post(ASSESS + "/preview?refresh_measurements=true", json=body).json()
            self.assertNotEqual(refreshed["snapshot_id"], before["snapshot_id"])
            self.assertEqual(refreshed["bpm"]["value"], 66.4)
            # Acceptance at refresh uses readings valid within the approved time horizon.
            clock.ms += 1001
            reply = client.post(ASSESS, json={**body, "review_id": refreshed["review_id"]})
            self.assertEqual(reply.status_code, 409, reply.text)
            self.assertEqual(reply.json()["detail"]["code"], "snapshot_expired")
            model.assert_not_called()
            partial = reviewed(client, body)
            sent = client.post(ASSESS, json={**body, "review_id": partial["review_id"]})
            self.assertEqual(sent.status_code, 200, sent.text)
            self.assertEqual(sent.json()["bpm_used"]["value"], 66.4)
            self.assertIsNone(sent.json()["spo2_used"])

    def test_second_topic_cannot_attach_another_contact_to_the_snapshot(self):
        with app_fixture() as (client, state, clock, _):
            self.setup_oxygen(state, clock)
            sensor(state, clock, 61.2, seq=1)
            apply_oxygen(state, clock, value=99.8, contact=2)
            body = draft(state, "Tôi muốn hiểu các chỉ số đã đo.", provider="qwen")
            preview = reviewed(client, body)
            self.assertIsNone(preview["bpm"])
            self.assertEqual(preview["spo2"]["value"], 99.8)

    def test_follow_up_reuses_approved_snapshot_or_uses_its_own_upload_for_current_request(self):
        with app_fixture() as (client, state, clock, database), patch.object(
            pwa_api, "call_health_model", side_effect=[
                result("ollama:test", question="Bác muốn theo dõi chỉ số nào ạ?"),
                result("ollama:test"),
            ],
        ):
            self.setup_oxygen(state, clock)
            sensor(state, clock, 61.2, seq=1)
            apply_oxygen(state, clock, value=99.8)
            body = draft(state, "Tôi muốn hỏi về cách theo dõi sức khỏe.", provider="qwen")
            first = reviewed(client, body)
            reply = client.post(ASSESS, json={**body, "review_id": first["review_id"]})
            self.assertEqual(reply.status_code, 200, reply.text)
            self.assertEqual(reply.json()["follow_up_turn"], 1, reply.text)
            session = reply.json()["session_id"]
            clock.ms += 5000
            sensor(state, clock, 63.5, seq=2)
            apply_oxygen(state, clock, value=99.3, seq=2)
            follow = upload_audio(client, session_id=session, turn="1")
            path = f"{ASSESS}/{session}/follow-up"
            follow_body = dict(turn=1, transcription_request_id=follow["request_id"], profile_excluded=[],
                               answer="Tôi muốn tìm hiểu cách theo dõi các chỉ số khi nghỉ.")
            previous = client.post(path + "/preview", json=follow_body).json()
            self.assertEqual(previous["snapshot_id"], first["snapshot_id"])
            self.assertEqual(previous["bpm"]["value"], 61.2)
            follow_body["answer"] = "Tôi muốn hiểu ý nghĩa của nhịp tim hiện tại khi nghỉ."
            current = client.post(path + "/preview", json=follow_body).json()
            self.assertNotEqual(current["snapshot_id"], first["snapshot_id"])
            self.assertEqual(current["bpm"]["value"], 63.5)
            self.assertEqual(current["spo2"]["value"], 99.3)
            clock.ms += 15_000
            sensor(state, clock, 67, seq=3)
            apply_oxygen(state, clock, value=99.0, seq=3)
            sent = client.post(path, json={**follow_body, "review_id": current["review_id"]})
            self.assertEqual(sent.status_code, 200, sent.text)
            self.assertEqual(sent.json()["bpm_used"]["value"], 63.5)
            with closing(sqlite3.connect(database)) as db:
                stored = json.loads(db.execute("SELECT controller_result_json FROM health_follow_ups").fetchone()[0])
            self.assertEqual(stored["snapshot_id"], current["snapshot_id"])
            self.assertEqual(stored["spo2_used"]["value"], 99.3)


if __name__ == "__main__":
    unittest.main()
