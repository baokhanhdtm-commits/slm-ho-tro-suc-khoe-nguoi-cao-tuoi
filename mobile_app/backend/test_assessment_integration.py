"""Exercise HTTP, shared evidence, SQLite and router with local test providers."""

from contextlib import ExitStack, closing, contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient

from mobile_app.backend import pwa_api
from mobile_app.backend.assessment_context import RecentSensorReading, time_reference
from mobile_app.backend.bpm_manager import BpmManager
from mobile_app.backend.deepseek_inference import DeepSeekUnavailable
from mqtt_telemetry.bpm_contract import BpmEvent


DEVICE = 'ESP_TEST_DEVICE'
STREAM = '00000000000000001000-abcdefabcdefabcd'
TEXT = 'Tôi muốn hiểu ý nghĩa của chỉ số nhịp tim khi đang ngồi nghỉ.'
TOKEN = 'test-token-' * 6


def result(backend, recommendation='Con sẽ giải thích theo thông tin bác đã cung cấp.', question=None):
    return dict(inference_backend=backend, raw=json.dumps({
        'intent': 'request_guidance', 'emotion': 'unclear', 'risk_level': None,
        'risk_reason': 'Chưa đủ dữ kiện để đưa ra nhận định cụ thể.',
        'recommendation': recommendation, 'follow_up_question': question,
    }, ensure_ascii=False))


@contextmanager
def app_fixture(*, allowed=False, demo=False):
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        tls = root / 'tls'
        tls.mkdir()
        token = tls / 'token'
        allowlist = tls / 'clients'
        token.write_text(TOKEN, encoding='ascii')
        allowlist.write_text('127.0.0.1\n', encoding='ascii')
        stack.enter_context(patch.dict(os.environ, {
            'PWA_BPM_DEVICE_ID': DEVICE, 'PWA_SENSOR_DEMO': '1' if demo else '0',
            'PWA_DEEPSEEK_REAL_ALLOWED': '1' if allowed else '0',
            'VILAO_API_KEY': 'fixture-key',
        }))
        stack.enter_context(patch.multiple(pwa_api, RUNTIME_DIR=root, TLS_DIR=tls,
                                           PAIRING_TOKEN_PATH=token, ALLOWED_CLIENTS_PATH=allowlist))
        stack.enter_context(patch.object(pwa_api, 'BpmSubscriber'))
        stack.enter_context(patch.object(pwa_api.LocalSTTService, 'load_demo_model',
                                         return_value=SimpleNamespace(engine_name='test-stt',
                                                                      engine=SimpleNamespace(
                                                                          engine_label='STT kiểm thử', model_load_seconds=0,
                                                                      ),
                                                                      transcribe=lambda path: {'text': 'Đọc BPM vừa đo.'})))
        client = stack.enter_context(TestClient(pwa_api.app, client=('127.0.0.1', 25000)))
        client.headers['Authorization'] = f'Bearer {TOKEN}'
        clock = SimpleNamespace(ms=1_790_000_000_000)
        clock.now_ms = lambda: clock.ms
        state = pwa_api.app.state
        state.measurement_clock = clock.now_ms
        state.bpm_manager = BpmManager(wall_ms=clock.now_ms, monotonic=lambda: clock.ms / 1000)
        state.bpm_manager.set_connected(True)
        state.recent_sensor = RecentSensorReading(clock.now_ms)
        yield client, state, clock, root / 'health_history.sqlite3'


def sensor(state, clock, value, *, seq, contact=1, status=None):
    event = BpmEvent(DEVICE, STREAM, contact, seq, value, value is not None,
                     status or ('BPM_AVAILABLE' if value is not None else 'NO_CONTACT'), None,
                     clock.ms - 100 if value is not None else None,
                     clock.ms + 5000 if value is not None else None, 10000 if value is not None else None)
    assert state.bpm_manager.receive(event)
    state.recent_sensor.observe(state.bpm_manager.snapshot(DEVICE))


def assessment(client, state, text=TEXT, *, req='request', **fields):
    state.transcriptions[req] = dict(text=text, engine='test-stt', created_at=time.time(), follow_up=None,
                                     client='127.0.0.1', bound_bpm=state.recent_sensor.recent(DEVICE))
    payload = dict(transcription_request_id=req, stt_text=text, confirmed_text=text,
                   confirmed=True, use_sensor=not state.sensor_demo)
    payload.update(fields)
    return client.post('/v1/health/assess', json=payload)


class AssessmentIntegrationTests(unittest.TestCase):
    def test_health_separates_stt_readiness_and_deepseek_configuration(self):
        with app_fixture(allowed=True) as (client, state, _, _):
            ready = client.get('/health')
            self.assertEqual(ready.status_code, 200)
            self.assertIs(ready.json()['deepseek_configured'], True)
            self.assertEqual(pwa_api.default_provider(state), 'deepseek')
            state.deepseek_configured = False
            self.assertEqual(pwa_api.default_provider(state), 'qwen')
            state.service = None
            degraded = client.get('/health')
            self.assertEqual(degraded.status_code, 503)
            self.assertEqual(degraded.json()['status'], 'unavailable')
            self.assertIs(degraded.json()['sensor_assessment'], True)
            self.assertIs(degraded.json()['deepseek_configured'], False)

    def test_time_reference_is_for_the_measurement_not_the_prior_activity(self):
        self.assertEqual(time_reference('Vừa rồi tôi đi bộ, nhịp tim hiện tại là bao nhiêu?'), 'current')
        self.assertEqual(time_reference('Đọc nhịp tim lúc nãy.'), 'recent')
        self.assertEqual(time_reference('Đọc nhịp tim của phiên trước.'), 'session')

    def test_qwen_uses_fresh_snapshot_and_persists_original(self):
        with app_fixture() as (client, state, clock, database), patch.object(
                pwa_api, 'call_health_model', return_value=result('ollama:test')) as qwen:
            sensor(state, clock, 62.5, seq=1)
            response = assessment(client, state).json()
            self.assertEqual(response['provider'], 'qwen', response)
            self.assertEqual(response['bpm_used']['status'], 'current')
            self.assertEqual(json.loads(qwen.call_args.args[0][1]['content'])['heart_rate_bpm'], 62.5)
            clock.ms += 3000
            sensor(state, clock, 68, seq=2)
            with closing(sqlite3.connect(database)) as db:
                stored, decision = db.execute('SELECT measurements_json, controller_result_json FROM health_sessions').fetchone()
            self.assertEqual(json.loads(stored)['bpm_used']['value'], 62.5)
            self.assertEqual(json.loads(decision)['inference_backend'], 'ollama:test')

    def test_release_distinguishes_current_recent_and_previous_contact(self):
        with app_fixture() as (client, state, clock, _), patch.object(pwa_api, 'call_health_model') as model:
            sensor(state, clock, 62.5, seq=1)
            sensor(state, clock, None, seq=2)
            recent = assessment(client, state, 'Đọc BPM vừa đo.', req='recent').json()
            self.assertEqual(recent['action'], 'read_measurement', recent)
            self.assertEqual((recent['bpm_used']['value'], recent['bpm_used']['status']), (62.5, 'recent'))
            current = assessment(client, state, 'Đọc nhịp tim hiện tại.', req='current').json()
            self.assertIsNone(current['bpm_used'])
            self.assertIn('Chưa có nhịp tim hiện tại', current['assessment']['recommendation'])
            clock.ms += 2000
            sensor(state, clock, 68, seq=3, contact=2)
            previous = assessment(client, state, 'Đọc nhịp tim của phiên trước.', req='previous',
                                  previous_session_id=recent['session_id']).json()
            self.assertEqual((previous['bpm_used']['value'], previous['bpm_used']['status']), (62.5, 'historical'))
            model.assert_not_called()

    def test_bound_transcript_cannot_take_another_contact(self):
        with app_fixture() as (client, state, clock, _):
            sensor(state, clock, 62.5, seq=1)
            bound = state.recent_sensor.recent(DEVICE)
            clock.ms += 2000
            sensor(state, clock, 68, seq=2, contact=2)
            text = 'Đọc nhịp tim hiện tại.'
            state.transcriptions['bound'] = dict(text=text, engine='test-stt', created_at=time.time(),
                                                follow_up=None, client='127.0.0.1', bound_bpm=bound)
            response = client.post('/v1/health/assess', json=dict(transcription_request_id='bound', stt_text=text,
                                   confirmed_text=text, confirmed=True, use_sensor=True)).json()
            self.assertIsNone(response['bpm_used'])

    def test_cloud_denied_without_approval_even_with_consent(self):
        with app_fixture() as (client, state, clock, _), patch.object(pwa_api, 'call_deepseek') as cloud:
            sensor(state, clock, 62.5, seq=1)
            response = assessment(client, state, provider='deepseek', cloud_consent=True)
            self.assertEqual(response.status_code, 403)
            cloud.assert_not_called()

    def test_deepseek_default_only_with_approval_and_explicit_consent(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
                pwa_api, 'call_deepseek', return_value=result('vilao:test')) as cloud:
            sensor(state, clock, 62.5, seq=1)
            self.assertEqual(assessment(client, state).status_code, 403)
            cloud.assert_not_called()
            text = 'Tôi tên Nguyễn Ví Dụ, số của tôi là 0901234567. ' + TEXT
            response = assessment(client, state, text, cloud_consent=True).json()
            self.assertEqual(response['provider'], 'deepseek', response)
            messages = cloud.call_args.args[0]
            serialized = json.dumps(messages, ensure_ascii=False)
            data = json.loads(messages[1]['content'])
            self.assertEqual(data['heart_rate_bpm'], 62.5)
            for absent in (DEVICE, STREAM, 'Nguyễn Ví Dụ', '0901234567', 'sampled_at', 'raw_model_output'):
                self.assertNotIn(absent, serialized)

    def test_simulated_mode_defaults_to_deepseek_and_keeps_sources_apart(self):
        with app_fixture(demo=True) as (client, state, clock, _), patch.object(
                pwa_api, 'call_deepseek', return_value=result('vilao:test')) as cloud:
            sensor(state, clock, 42.5, seq=1)
            self.assertEqual(assessment(client, state).status_code, 403)
            cloud.assert_not_called()
            response = assessment(client, state, cloud_consent=True).json()
            self.assertEqual((response['provider'], response['bpm_source']), ('deepseek', 'simulated'), response)
            self.assertNotEqual(json.loads(cloud.call_args.args[0][1]['content'])['heart_rate_bpm'], 42.5)
            self.assertEqual(assessment(client, state, use_sensor=True).status_code, 422)

    def test_same_evidence_has_shared_comparison_key(self):
        with app_fixture(allowed=True) as (client, state, clock, database), patch.object(
                pwa_api, 'call_health_model', return_value=result('ollama:test')), patch.object(
                pwa_api, 'call_deepseek', return_value=result('vilao:test')):
            sensor(state, clock, 62.5, seq=1)
            self.assertEqual(assessment(client, state, provider='qwen').status_code, 200)
            self.assertEqual(assessment(client, state, provider='deepseek', cloud_consent=True).status_code, 200)
            with closing(sqlite3.connect(database)) as db:
                snapshots = [json.loads(row[0]) for row in db.execute('SELECT controller_result_json FROM health_sessions')]
            self.assertEqual(snapshots[0]['comparison_key'], snapshots[1]['comparison_key'])
            self.assertNotEqual(snapshots[0]['inference_backend'], snapshots[1]['inference_backend'])

    def test_qwen_timeout_does_not_call_cloud_even_with_consent(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
                pwa_api, 'call_health_model', side_effect=TimeoutError), patch.object(pwa_api, 'call_deepseek') as cloud:
            sensor(state, clock, 62.5, seq=1)
            self.assertEqual(assessment(client, state, provider='qwen', cloud_consent=True).status_code, 504)
            cloud.assert_not_called()

    def test_follow_up_rechecks_expiry_and_records_fresh_readout(self):
        with app_fixture() as (client, state, clock, database), patch.object(
                pwa_api, 'call_health_model', return_value=result('ollama:test', question='Bác thấy số này ở đâu ạ?')) as model:
            sensor(state, clock, 62.5, seq=1)
            first = assessment(client, state).json()
            self.assertEqual(first['follow_up_turn'], 1, first)
            clock.ms += 6000
            endpoint = f"/v1/health/assess/{first['session_id']}/follow-up"
            reply = client.post(endpoint, json={'turn': 1, 'answer': 'Đọc nhịp tim hiện tại.'}).json()
            self.assertEqual(reply['action'], 'read_measurement', reply)
            self.assertIsNone(reply['bpm_used'])
            self.assertEqual(model.call_count, 1)
            with closing(sqlite3.connect(database)) as db:
                original = json.loads(db.execute('SELECT measurements_json FROM health_sessions').fetchone()[0])
                later = json.loads(db.execute('SELECT controller_result_json FROM health_follow_ups').fetchone()[0])
            self.assertEqual(original['bpm_used']['value'], 62.5)
            self.assertIsNone(later['bpm_used'])

    def test_follow_up_reloads_same_contact_and_keeps_model(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
                pwa_api, 'call_health_model', return_value=result('ollama:test', question='Bác thấy số này ở đâu ạ?')) as qwen, patch.object(
                pwa_api, 'call_deepseek') as cloud:
            sensor(state, clock, 62.5, seq=1)
            first = assessment(client, state, provider='qwen').json()
            self.assertEqual(first['follow_up_turn'], 1, first)
            clock.ms += 5000
            sensor(state, clock, 67, seq=2)
            reply = client.post(f"/v1/health/assess/{first['session_id']}/follow-up", json={
                'turn': 1, 'answer': 'Đọc BPM hiện tại.',
            }).json()
            self.assertEqual((reply['bpm_used']['value'], reply['provider']), (67, 'qwen'), reply)
            self.assertEqual(qwen.call_count, 1)
            cloud.assert_not_called()

    def test_follow_up_subject_correction_removes_sensor_evidence(self):
        with app_fixture() as (client, state, clock, _), patch.object(
                pwa_api, 'call_health_model', side_effect=[result('ollama:test', question='Bác thấy số này ở đâu ạ?'),
                                                         result('ollama:test')]) as qwen:
            sensor(state, clock, 62.5, seq=1)
            first = assessment(client, state).json()
            reply = client.post(f"/v1/health/assess/{first['session_id']}/follow-up", json={
                'turn': 1, 'answer': 'Tôi nói nhầm, đây là số đo của mẹ tôi.',
            }).json()
            self.assertIsNone(reply['bpm_used'], reply)
            messages = qwen.call_args.args[0]
            self.assertIsNone(json.loads(messages[1]['content'])['heart_rate_bpm'])
            self.assertNotIn('62.5', json.dumps(messages))

    def test_follow_up_cloud_consent_and_model_failure_do_not_switch_provider(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(
                pwa_api, 'call_deepseek', side_effect=[result('vilao:test', question='Bác thấy số này ở đâu ạ?'),
                                                       DeepSeekUnavailable('test upstream')]) as cloud, patch.object(
                pwa_api, 'call_health_model') as qwen:
            sensor(state, clock, 62.5, seq=1)
            first = assessment(client, state, cloud_consent=True).json()
            path = f"/v1/health/assess/{first['session_id']}/follow-up"
            reply = {'turn': 1, 'answer': 'Trên màn hình, lúc nãy tôi nói nhầm.'}
            self.assertEqual(client.post(path, json=reply).status_code, 403)
            self.assertEqual(cloud.call_count, 1)
            self.assertEqual(client.post(path, json=dict(reply, cloud_consent=True)).status_code, 502)
            qwen.assert_not_called()

    def test_historical_value_cannot_be_called_current_by_model(self):
        with app_fixture() as (client, state, clock, _), patch.object(
                pwa_api, 'call_health_model', return_value=result('ollama:test', 'Nhịp tim hiện tại là 62,5 nhịp/phút.')):
            sensor(state, clock, 62.5, seq=1)
            sensor(state, clock, None, seq=2)
            reply = assessment(client, state, 'Giải thích nhịp tim vừa đo của tôi.').json()
            self.assertEqual(reply['response_source'], 'controller_fallback', reply)

    def test_upload_binds_recent_contact_and_recovers_readout_without_cloud(self):
        with app_fixture(allowed=True) as (client, state, clock, _), patch.object(pwa_api, 'call_deepseek') as cloud:
            sensor(state, clock, 61.538462, seq=1)
            sensor(state, clock, None, seq=2)
            audio = BytesIO()
            with wave.open(audio, 'wb') as wav:
                wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\0' * 32000)
            transcribed = client.post('/v1/stt/transcriptions', files={'audio': ('synthetic.wav', audio.getvalue(), 'audio/wav')})
            self.assertEqual(transcribed.status_code, 200, transcribed.text)
            draft = transcribed.json()
            self.assertTrue(draft['sensor_assessment'])
            response = client.post('/v1/health/assess', json={
                'transcription_request_id': draft['request_id'], 'stt_text': draft['text'],
                'confirmed_text': draft['text'], 'confirmed': True, 'use_sensor': True,
            }).json()
            self.assertEqual(response['bpm_used']['value'], 61.538462, response)
            self.assertIn('61,538462', response['assessment']['recommendation'])
            cloud.assert_not_called()


if __name__ == '__main__':
    unittest.main()
