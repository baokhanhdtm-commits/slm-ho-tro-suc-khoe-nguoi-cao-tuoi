"""Regression cases for local profile storage, reviewed evidence and provider boundaries."""
from contextlib import closing
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from mobile_app.backend import pwa_api
from mobile_app.backend.assessment_context import MeasurementSnapshot
from mobile_app.backend.health_history import HealthHistoryStore
from mobile_app.backend.test_assessment_integration import DEVICE, app_fixture, result, sensor


ASSESS = "/v1/health/assess"
PROFILE = "/v1/health/profile"
TEXT = "Tôi vừa đi bộ về, muốn hiểu ý nghĩa của con số vừa đo."


def draft(state, text=TEXT, **fields):
    state.transcriptions["draft"] = dict(
        text=text, engine="test-stt", created_at=time.time(), client="127.0.0.1", follow_up=None,
        bound_bpm=state.recent_sensor.recent(DEVICE),
        measurement_snapshot=MeasurementSnapshot.capture(state),
    )
    return dict(transcription_request_id="draft", stt_text=text, confirmed_text=text,
                confirmed=True, use_sensor=True, profile_excluded=[], **fields)


def reviewed(client, body):
    response = client.post(ASSESS + "/preview", json=body)
    assert response.status_code == 200, response.text
    return response.json()


class ProfileTests(unittest.TestCase):
    def test_migration_preserves_legacy_history_and_profile_reopens(self):
        with app_fixture() as (client, _, _, database):
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("ALTER TABLE health_sessions DROP COLUMN profile_snapshot_json")
                db.execute("""
                    INSERT INTO health_sessions VALUES (
                        'old', 'rec', '2026-01-01', 'stt', '', '', NULL, NULL,
                        '{}', '{}', '{}', NULL, '{"recommendation":"Phiên cũ"}', '{}', 0, 0
                    )
                """)
            store = HealthHistoryStore(database)
            store.initialize()
            store.initialize()
            self.assertEqual(client.get("/v1/health/history").json()["sessions"][0]["summary"], "Phiên cũ")
            self.assertEqual(client.get(PROFILE).json()["allowed_groups"], [])
            self.assertEqual(client.get(PROFILE, headers={"Authorization": "Bearer wrong"}).status_code, 401)
            self.assertEqual(client.put(PROFILE, json={"age": 65, "birth_year": 1961}).status_code, 422)
            self.assertEqual(client.put(PROFILE, json={"display_name": "Bác An", "age": 66}).status_code, 200)
            self.assertEqual(HealthHistoryStore(database).read_profile().display_name, "Bác An")

    def test_cloud_consent_selection_exact_projection_and_immutable_snapshot(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
            pwa_api, "call_deepseek", return_value=result("vilao:test")
        ) as cloud:
            client.put(PROFILE, json={
                "age": 66, "display_name": "Tên riêng", "conditions": "Bệnh mẫu",
                "medications": "Thuốc riêng", "notes": "Bệnh sử riêng",
                "allowed_groups": ["age_group", "conditions", "medications"],
            })
            clock.ms = time.time_ns() // 1_000_000
            sensor(state, clock, 62.5, seq=1)
            body = draft(state, provider="deepseek")
            preview = reviewed(client, body)
            self.assertEqual(preview["profile"], {"age_group": "60-69", "conditions": "Bệnh mẫu"})
            self.assertEqual(preview["bpm"]["status"], "recent")
            self.assertIsNone(preview["spo2_percent"])
            self.assertEqual(client.post(ASSESS, json={**body, "review_id": preview["review_id"]}).status_code, 403)
            cloud.assert_not_called()
            response = client.post(ASSESS, json={**body, "review_id": preview["review_id"], "cloud_consent": True})
            self.assertEqual(response.status_code, 200, response.text)
            messages = cloud.call_args.args[0]
            user_input = json.loads(messages[1]["content"])
            self.assertEqual(user_input["age_group"], "60-69")
            self.assertIsNone(user_input["spo2_percent"])
            self.assertIn("after_activity", messages[0]["content"])
            self.assertEqual(json.loads(messages[-1]["content"]), {"self_reported_profile": {"conditions": "Bệnh mẫu"}})
            self.assertNotIn("Tên riêng", str(messages))
            self.assertNotIn("Thuốc riêng", str(messages))
            self.assertNotIn(DEVICE, str(messages))
            client.put(PROFILE, json={"age": 77, "conditions": "Sửa sau", "allowed_groups": []})
            history = client.get("/v1/health/history").json()["sessions"][0]
            self.assertEqual(history["profile_used"], preview["profile"])

    def test_change_after_preview_requires_new_confirmation(self):
        with app_fixture(allowed=True) as (client, state, _, _), patch.object(pwa_api, "call_deepseek") as cloud:
            client.put(PROFILE, json={"conditions": "Bệnh A", "allowed_groups": ["conditions"]})
            body = draft(state, provider="deepseek")
            before = reviewed(client, body)
            body.update(profile_excluded=["conditions"], cloud_consent=True)
            response = client.post(ASSESS, json={**body, "review_id": before["review_id"]})
            self.assertEqual(response.json()["detail"]["code"], "review_changed")
            self.assertEqual(reviewed(client, body)["profile"], {})
            cloud.assert_not_called()

    def test_current_expiry_recent_cutoff_and_other_subject(self):
        with app_fixture() as (client, state, clock, _):
            clock.ms = time.time_ns() // 1_000_000
            sensor(state, clock, 64, seq=1)
            client.put(PROFILE, json={"age": 71, "allowed_groups": ["age_group"]})
            current = draft(state, "Giúp tôi giải thích nhịp tim hiện tại.")
            pinned = reviewed(client, current)
            self.assertEqual(pinned["bpm"]["status"], "recent")
            clock.ms += 6000
            sensor(state, clock, None, seq=2)
            self.assertEqual(reviewed(client, current)["bpm"], pinned["bpm"])
            self.assertIsNone(client.get("/v1/health/measurements/current").json()["bpm"])
            recent = draft(state)
            self.assertEqual(reviewed(client, recent)["bpm"]["status"], "recent")
            other = draft(state, "Mẹ tôi vừa đi bộ, tôi muốn hiểu chỉ số.")
            self.assertIsNone(reviewed(client, other)["bpm"])
            self.assertEqual(reviewed(client, other)["profile"], {})
            clock.ms += 120_000
            self.assertIsNone(reviewed(client, draft(state))["bpm"])

    def test_reviewed_follow_up_respects_withdrawal_and_uses_latest_speech(self):
        with app_fixture(allowed=True) as (client, state, _, _), patch.object(
            pwa_api, "call_deepseek", side_effect=[
                result("vilao:test", question="Bác đo trong hoàn cảnh nào ạ?"),
                result("vilao:test"),
            ]
        ) as cloud:
            client.put(PROFILE, json={"conditions": "Dữ kiện rút lại", "allowed_groups": ["conditions"]})
            body = draft(state, "Tôi muốn hỏi về cách theo dõi sức khỏe.", provider="deepseek")
            body.update(review_id=reviewed(client, body)["review_id"], cloud_consent=True)
            first = client.post(ASSESS, json=body)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["follow_up_turn"], 1, first.text)
            path = f'{ASSESS}/{first.json()["session_id"]}/follow-up'
            client.put(PROFILE, json={"allowed_groups": []})
            reply = dict(turn=1, answer="Tôi nói nhầm, tôi đang vận động.", profile_excluded=[],
                         omit_bpm=True, cloud_consent=True)
            preview = client.post(path + "/preview", json=reply).json()
            self.assertEqual(preview["profile"], {})
            response = client.post(path, json={**reply, "review_id": preview["review_id"]})
            self.assertEqual(response.status_code, 200, response.text)
            messages = cloud.call_args.args[0]
            self.assertIn("during_activity", messages[0]["content"])
            self.assertIn("đang vận động", messages[-1]["content"])
            self.assertNotIn("Dữ kiện rút lại", str(messages))

    def test_qwen_review_with_no_measurement_keeps_contract(self):
        with app_fixture() as (client, state, _, _), patch.object(
            pwa_api, "call_health_model", return_value=result("ollama:test")
        ) as model:
            body = draft(state, "Tôi đang ngồi nghỉ và muốn hỏi cách theo dõi sức khỏe.", provider="qwen")
            body["use_sensor"] = False
            body["review_id"] = reviewed(client, body)["review_id"]
            response = client.post(ASSESS, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(response.json()["bpm_used"])
            messages = model.call_args.args[0]
            self.assertIn("resting", messages[0]["content"])
            self.assertIn("unknown", messages[0]["content"])
            self.assertEqual(set(json.loads(messages[1]["content"])),
                             {"speech_text", "age_group", "activity_context", "heart_rate_bpm", "spo2_percent"})
