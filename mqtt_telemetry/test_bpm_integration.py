"""Loopback test with a real Mosquitto, Uvicorn and PWA browser session."""

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import uvicorn

from mobile_app.backend import pwa_api
from mobile_app.backend.test_assessment_integration import result
from mqtt_telemetry.bpm_contract import topic_for
from mqtt_telemetry.bpm_usb_bridge import BoardBpmDecoder, Publisher, read_board
from mqtt_telemetry.spo2_contract import Spo2Event, topic_for as spo2_topic
from mqtt_telemetry.test_bpm import DEVICE, LOG

TOKEN = 'test_token_' * 5
HEADERS = {'Authorization': f'Bearer {TOKEN}'}


def wait_for(predicate, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError('Timed out waiting for the integration test condition')


@contextmanager
def mosquitto(executable, directory):
    with socket.socket() as port_picker:
        port_picker.bind(('127.0.0.1', 0))
        port = port_picker.getsockname()[1]
    config = directory / 'mosquitto-test.conf'
    config.write_text(f'listener {port} 127.0.0.1\nallow_anonymous true\n', encoding='ascii')
    process = subprocess.Popen([executable, '-c', str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        def listening():
            if process.poll() is not None:
                raise RuntimeError('Mosquitto did not start')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.1):
                    return True
            except OSError:
                return False

        wait_for(listening)
        yield port, process
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)


@contextmanager
def api_server(directory, mqtt_port):
    tls = directory / 'tls'
    tls.mkdir()
    token = tls / 'pairing_token.txt'
    allowlist = tls / 'allowed_clients.txt'
    token.write_text(TOKEN, encoding='ascii')
    allowlist.write_text('127.0.0.1', encoding='ascii')
    environment = {'PWA_BPM_DEVICE_ID': DEVICE, 'PWA_BPM_MQTT_PORT': str(mqtt_port)}
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, environment))
        stack.enter_context(patch.multiple(pwa_api, RUNTIME_DIR=directory, TLS_DIR=tls,
                                           PAIRING_TOKEN_PATH=token, ALLOWED_CLIENTS_PATH=allowlist))
        stack.enter_context(patch.object(pwa_api.LocalSTTService, 'load_demo_model',
                                         return_value=SimpleNamespace(
                                             engine_name='fixture',
                                             engine=SimpleNamespace(engine_label='STT kiểm thử', model_load_seconds=0),
                                         )))
        listener = stack.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        address = f'http://127.0.0.1:{listener.getsockname()[1]}'
        server = uvicorn.Server(uvicorn.Config(pwa_api.app, log_level='warning'))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started)
            yield address
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            if thread.is_alive():
                raise AssertionError('Uvicorn did not shut down')


def recorded_reading():
    """Load one real valid update and its setup events at test-clock timestamps."""
    wanted = {('BPM_START', 52604), ('BPM', 151156), ('BPM', 185901)}
    records = {}
    with LOG.open(encoding='ascii', errors='replace') as source:
        for line in source:
            fields = line.strip().split(',')
            if fields[0] in ('BPM_START', 'BPM'):
                key = (fields[0], int(fields[1]))
                if key in wanted:
                    records[key] = line.strip()
    decoder = BoardBpmDecoder(DEVICE)
    epoch = time.time_ns() // 1_000_000 - 185901 - 100
    decoder.feed('STATE,52254,1,21,1,104,104,0,0,0', epoch + 52254)
    decoder.feed(records['BPM_START', 52604], epoch + 52604)
    decoder.feed(records['BPM', 151156], epoch + 151156)
    # EVALUATING is emitted at the same tick as the final result. Pick that final row.
    reading = decoder.feed(records['BPM', 185901], epoch + 185901)
    assert reading is not None and reading.valid
    return reading


@unittest.skipUnless(os.environ.get('PPG_TEST_MOSQUITTO') and LOG.exists(), 'Set PPG_TEST_MOSQUITTO and provide the board log')
class LiveBpmIntegrationTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('PPG_TEST_BROWSER'), 'Set PPG_TEST_BROWSER for the snapshot PWA test')
    def test_pwa_sends_reviewed_snapshot_after_three_mqtt_updates(self):
        from playwright.sync_api import expect, sync_playwright

        environment = {'PWA_SENSOR_DEMO': '0', 'PWA_DEEPSEEK_REAL_ALLOWED': '1', 'VILAO_API_KEY': 'fixture'}
        with TemporaryDirectory() as temporary, patch.dict(os.environ, environment), patch.object(
            pwa_api, 'call_deepseek', return_value=result(
                'vilao:test', 'Bác vừa đi tập thể dục về, nhưng chưa có số đo hiện tại '
                '(nhịp tim và SpO₂ đều chưa có trong lần đo này).',
            ),
        ) as model, mosquitto(os.environ['PPG_TEST_MOSQUITTO'], Path(temporary)) as (port, _):
            with api_server(Path(temporary), port) as address, sync_playwright() as playwright:
                speech = 'Tôi vừa đi tập thể dục về và thấy hơi mệt. Tôi muốn hiểu hai chỉ số vừa đo.'
                pwa_api.app.state.service.transcribe = lambda path: {'text': speech}
                base = recorded_reading()
                bpm = Publisher(topic_for(DEVICE), '127.0.0.1', port)
                oxygen = Publisher(spo2_topic(DEVICE), '127.0.0.1', port)
                browser = playwright.chromium.launch(
                    executable_path=os.environ['PPG_TEST_BROWSER'], headless=True,
                    args=['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'],
                )
                try:
                    self.assertTrue(bpm.ready.wait(5) and oxygen.ready.wait(5))

                    def publish(index, hr, spo2):
                        now = time.time_ns() // 1_000_000
                        bpm.send(replace(base, seq=base.seq + index, bpm=hr, measured_at=now - 100,
                                         valid_until=now + 5000)).wait_for_publish(timeout=2)
                        oxygen.send(Spo2Event(DEVICE, base.stream_id, base.contact_id, index + 1,
                                               spo2, True, 'SPO2_AVAILABLE', None, now - 100,
                                               now + 5800, 20_000)).wait_for_publish(timeout=2)

                    page = browser.new_page(viewport={'width': 390, 'height': 844}, permissions=['microphone'])
                    page.add_init_script(f"localStorage.setItem('lang-nghe.pairing-token.v1', '{TOKEN}')")
                    page.goto(address)
                    expect(page.locator('#connection-title')).to_have_text('Đã kết nối laptop')
                    expect(page.locator('#processing-model')).to_have_value('deepseek')
                    page.locator('#record-button').click()
                    expect(page.locator('#stop-button')).to_be_visible()
                    page.wait_for_timeout(700)
                    page.locator('#stop-button').click()
                    expect(page.locator('#upload-button')).to_be_enabled()
                    publish(0, 61.85567, 99.9)
                    expect(page.locator('#bpm-value')).to_have_text('61,9')
                    expect(page.locator('#spo2-value')).to_have_text('99,9')
                    page.locator('#upload-button').click()
                    preview = page.locator('#assessment-review')
                    expect(preview).to_contain_text('61,9 BPM')
                    expect(preview).to_contain_text('99,9%')
                    with page.expect_response(lambda response: response.url.endswith('/v1/health/assess/preview')):
                        page.locator('#use-sensor').check()
                    page.locator('#confirm-session').check()
                    page.locator('#cloud-consent').check()
                    for index, (hr, spo2) in enumerate(((63.1, 99.5), (64.2, 99.2), (65.3, 98.9)), start=1):
                        page.wait_for_timeout(5000)
                        publish(index, hr, spo2)
                        expect(page.locator('#bpm-value')).to_have_text(str(hr).replace('.', ','))
                        expect(page.locator('#spo2-value')).to_have_text(str(spo2).replace('.', ','))
                        expect(preview).to_contain_text('61,9 BPM')
                        expect(preview).to_contain_text('99,9%')
                        expect(page.locator('#cloud-consent')).to_be_checked()
                    with page.expect_response(lambda response: response.url.endswith('/v1/health/assess')) as sent:
                        page.locator('#assess-button').click()
                    self.assertEqual(sent.value.status, 200, sent.value.text())
                    payload = sent.value.json()
                    self.assertEqual((payload['bpm_used']['value'], payload['spo2_used']['value']), (61.85567, 99.9))
                    self.assertEqual(payload['response_source'], 'controller_fallback')
                    panel = page.locator('#assessment-result')
                    expect(panel).to_be_visible()
                    expect(panel).to_contain_text('61,9 nhịp/phút')
                    expect(panel).to_contain_text('99,9%')
                    expect(panel).not_to_contain_text('chưa có số đo hiện tại')
                    expect(panel).not_to_contain_text('chưa có trong lần đo này')
                    model.assert_called_once()
                    data = json.loads(model.call_args.args[0][1]['content'])['confirmed_measurements']
                    self.assertEqual((data['heart_rate_bpm']['value'], data['spo2_percent']['value']), (61.9, 99.9))
                finally:
                    browser.close()
                    oxygen.close()
                    bpm.close()

    def test_replay_board_telemetry_mqtt_api_and_pwa(self):
        with TemporaryDirectory() as temporary, mosquitto(os.environ['PPG_TEST_MOSQUITTO'], Path(temporary)) as (port, broker):
            with api_server(Path(temporary), port) as address, httpx.Client(base_url=address, trust_env=False) as http:
                path = '/v1/health/measurements/current'
                self.assertEqual(http.get(path).status_code, 401)
                response = http.get(path, headers=HEADERS)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertIsNone(response.json()['bpm'])
                wait_for(lambda: http.get(path, headers=HEADERS).json()['reason'] != 'mqtt_disconnected')

                publisher = Publisher(topic_for(DEVICE), '127.0.0.1', port)
                try:
                    self.assertTrue(publisher.ready.wait(timeout=5))
                    reading = recorded_reading()
                    publisher.send(reading).wait_for_publish(timeout=3)
                    wait_for(lambda: http.get(path, headers=HEADERS).json()['bpm'] == reading.bpm)
                    browser_path = os.environ.get('PPG_TEST_BROWSER')
                    if browser_path:
                        self._assert_pwa(browser_path, publisher, reading, address)
                        seq = reading.seq + 5
                    else:
                        seq = reading.seq + 1
                    publisher.send(replace(reading, seq=seq, bpm=None, valid=False, state='NO_CONTACT',
                                           measured_at=None, valid_until=None)).wait_for_publish(timeout=3)
                    publisher.send(replace(reading, seq=seq + 1)).wait_for_publish(timeout=3)
                    wait_for(lambda: http.get(path, headers=HEADERS).json()['state'] == 'NO_CONTACT')
                    broker.terminate()
                    broker.wait(timeout=4)
                    wait_for(lambda: http.get(path, headers=HEADERS).json()['reason'] == 'mqtt_disconnected')
                    self.assertIsNone(http.get(path, headers=HEADERS).json()['bpm'])
                finally:
                    publisher.close()

    def _assert_pwa(self, executable, publisher, reading, address):
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=executable, headless=True)
            try:
                page = browser.new_page(viewport={'width': 390, 'height': 844})
                page.add_init_script(f"localStorage.setItem('lang-nghe.pairing-token.v1', '{TOKEN}')")
                page.goto(address)
                expect(page.locator('#connection-title')).to_have_text('Đã kết nối laptop')
                expect(page.locator('#bpm-value')).to_have_text('61,5')
                expect(page.locator('#bpm-age')).to_be_visible()
                now = time.time_ns() // 1_000_000
                fresh = replace(reading, seq=reading.seq + 1, bpm=64.0, measured_at=now - 100,
                                valid_until=now + 2300)
                publisher.send(fresh).wait_for_publish(timeout=2)
                expect(page.locator('#bpm-value')).to_have_text('64')
                expect(page.locator('#bpm-value')).to_have_text('--', timeout=5000)
                expect(page.locator('#bpm-state')).to_have_text('Đang cập nhật')
                expect(page.locator('#bpm-age')).to_be_hidden()
            finally:
                browser.close()

    @unittest.skipUnless(os.environ.get('PPG_TEST_SERIAL'), 'Set PPG_TEST_SERIAL for a short USB handshake')
    def test_live_usb_handshake_without_ppg_capture(self):
        import serial

        class HandshakeComplete(Exception):
            pass

        class HandshakePort:
            def __init__(self, port):
                self.port = port
                self.started = False
                self.verified = False
                self.deadline = time.monotonic() + 12
                self.tail = b''

            def __getattr__(self, key):
                return getattr(self.port, key)

            def read(self, size):
                if time.monotonic() >= self.deadline:
                    raise TimeoutError('Timed out waiting for ESP32 Adaptive startup')
                data = self.port.read(size)
                rows = (self.tail + data).split(b'\n')
                self.tail = rows.pop()
                for line in rows:
                    if line.startswith(b'BPM_START,') and line.strip().endswith(b',bpmad'):
                        self.started = True
                    if line.startswith(b'PPG_REGS,') and b'SPO2_CONFIG=0x27,LED1_PA=0x30,LED2_PA=0x30' in line:
                        self.verified = True
                return data

        with TemporaryDirectory() as temporary, mosquitto(os.environ['PPG_TEST_MOSQUITTO'], Path(temporary)) as (port, _):
            with api_server(Path(temporary), port) as address, httpx.Client(base_url=address, trust_env=False) as http:
                path = '/v1/health/measurements/current'
                wait_for(lambda: http.get(path, headers=HEADERS).json()['reason'] != 'mqtt_disconnected')
                publisher = Publisher(topic_for(DEVICE), '127.0.0.1', port)
                with serial.Serial(os.environ['PPG_TEST_SERIAL'], 460800, timeout=0.2, write_timeout=1) as port:
                    port.reset_input_buffer()
                    decoder = BoardBpmDecoder(DEVICE)
                    tracked = HandshakePort(port)

                    def publish(event):
                        publisher.send(event)
                        if tracked.started and tracked.verified and event and event.state == 'NO_CONTACT':
                            raise HandshakeComplete

                    try:
                        self.assertTrue(publisher.ready.wait(timeout=4))
                        with self.assertRaises(HandshakeComplete):
                            read_board(tracked, decoder, publish, 'bpmad', False, None)
                        wait_for(lambda: http.get(path, headers=HEADERS).json()['state'] == 'NO_CONTACT')
                        self.assertIsNone(http.get(path, headers=HEADERS).json()['bpm'])
                    finally:
                        try:
                            port.write(b'bpmoff\n')
                        finally:
                            publisher.close()
