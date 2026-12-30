"""Offline checks for STT plumbing; these do not measure human speech accuracy."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stt import core, voice_to_text as cli


class STTTests(unittest.TestCase):
    def test_negation_not_dropped_in_wer(self):
        score = core.word_errors('Tôi không đau ngực.', 'Tôi đau ngực')
        self.assertEqual(score['deletions'], 1)
        self.assertEqual(score['wer'], .25)

    def test_number_changes_count_as_errors(self):
        score = core.word_errors('nhịp tim 78', 'nhịp tim 87')
        self.assertEqual(score['substitutions'], 1)

    def test_silence_is_not_zero_wer(self):
        self.assertIsNone(core.word_errors('', 'lời nói bịa')['wer'])

    def test_normalization_preserves_accents(self):
        self.assertTrue(core.word_errors('TÔI, không mệt!', 'tôi không mệt')['exact_normalized'])
        self.assertFalse(core.word_errors('mệt', 'met')['exact_normalized'])

    def test_insertions_and_empty_hypothesis(self):
        self.assertEqual(core.word_errors('tôi mệt', '')['deletions'], 2)
        self.assertEqual(core.word_errors('tôi mệt', 'tôi hơi mệt')['insertions'], 1)

    def test_local_model_never_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ('config.json', 'model.bin', 'tokenizer.json'):
                (folder / name).touch()
            with patch('huggingface_hub.snapshot_download', return_value=tmp) as download:
                self.assertEqual(core.local_model('base'), folder)
                self.assertTrue(download.call_args.kwargs['local_files_only'])
                self.assertIn('model.bin', download.call_args.kwargs['allow_patterns'])

    def test_reference_never_given_to_decoder_and_generator_consumed(self):
        import numpy as np
        engine = object.__new__(core.OfflineSTT)
        engine.settings = {}; engine.model_load_seconds = 0
        engine.model = Mock()
        consumed = []
        def generator():
            consumed.append(True)
            yield SimpleNamespace(start=0, end=1, text=' Tôi chưa đo.', avg_logprob=-.5,
                                  no_speech_prob=.01, compression_ratio=1)
        engine.model.transcribe.return_value = (generator(), SimpleNamespace(duration_after_vad=1))
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / 'fixture.wav'; audio.touch()
            with patch('faster_whisper.audio.decode_audio', return_value=np.full(16000, .01, dtype=np.float32)):
                result = engine.transcribe(audio)
        self.assertEqual(result['text'], 'Tôi chưa đo.')
        self.assertEqual(consumed, [True])
        kwargs = engine.model.transcribe.call_args.kwargs
        self.assertNotIn('initial_prompt', kwargs); self.assertNotIn('hotwords', kwargs)
        self.assertEqual(kwargs['language'], 'vi'); self.assertTrue(kwargs['vad_filter'])

    def test_digital_silence_is_empty_without_model_text(self):
        import numpy as np
        engine = object.__new__(core.OfflineSTT)
        engine.settings = {}; engine.model_load_seconds = 0; engine.model = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / 'silence.wav'; audio.touch()
            with patch('faster_whisper.audio.decode_audio', return_value=np.zeros(16000, dtype=np.float32)):
                result = engine.transcribe(audio)
        self.assertEqual(result['status'], 'no_speech'); self.assertEqual(result['text'], '')
        engine.model.transcribe.assert_not_called()

    def test_bridge_requires_confirmed_nonempty_transcript(self):
        with self.assertRaises(ValueError):
            core.make_backend_input({'usable_transcript': True, 'text': 'Tôi hơi mệt.'})
        with self.assertRaises(ValueError):
            core.make_backend_input({'usable_transcript': False, 'text': ''}, confirmed=True)

    def test_bridge_does_not_convert_spoken_numbers_to_current_vitals(self):
        text = 'Nhịp 91 của hôm qua, nay chưa đo.'
        result = core.make_backend_input({'usable_transcript': True, 'text': text}, confirmed=True)
        payload = result['input']
        self.assertEqual(len(payload), 5)
        self.assertEqual(payload['speech_text'], text)
        for field in ('heart_rate_bpm', 'spo2_percent', 'age_group', 'activity_context'):
            self.assertIsNone(payload[field])
        self.assertFalse(result['model_inference_run'])

    def test_explicit_measurement_status_is_preserved(self):
        result = core.make_backend_input({'usable_transcript': True, 'text': 'Tôi hơi mệt.'}, confirmed=True,
            measurements={'heart_rate_bpm': {'status': 'current', 'value': 78},
                          'spo2_percent': {'status': 'historical', 'value': 97}})
        self.assertEqual(result['input']['heart_rate_bpm'], 78)
        self.assertIsNone(result['input']['spo2_percent'])

    def test_recording_failure_saves_no_partial_success(self):
        import pyaudio
        interface = Mock()
        interface.get_default_input_device_info.return_value = {
            'index': 1, 'name': 'mock', 'defaultSampleRate': 16000, 'maxInputChannels': 1}
        interface.is_format_supported.return_value = True
        interface.get_sample_size.return_value = 2
        stream = interface.open.return_value
        stream.read.side_effect = OSError('input overflow')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'no_partial.wav'
            with patch.object(pyaudio, 'PyAudio', return_value=interface), redirect_stdout(StringIO()):
                with self.assertRaises(OSError):
                    cli.record_audio(path, seconds=2)
            self.assertFalse(path.exists())
        self.assertTrue(stream.read.call_args.kwargs['exception_on_overflow'])
        interface.terminate.assert_called_once()

    def test_recording_does_not_overwrite_and_writes_exact_frames(self):
        import pyaudio
        interface = Mock()
        interface.get_default_input_device_info.return_value = {
            'index': 1, 'name': 'mock', 'defaultSampleRate': 16000, 'maxInputChannels': 1}
        interface.is_format_supported.return_value = True
        interface.get_sample_size.return_value = 2
        interface.open.return_value.read.side_effect = lambda n, **kwargs: b'\0' * n * 2
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'mock.wav'
            with patch.object(pyaudio, 'PyAudio', return_value=interface), redirect_stdout(StringIO()):
                cli.record_audio(path, seconds=2)
                with self.assertRaises(FileExistsError): cli.record_audio(path, seconds=2)
            with wave.open(str(path), 'rb') as stream:
                self.assertEqual(stream.getnframes(), 32000)

    def test_stale_reference_is_rejected_before_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'audio').mkdir()
            (root / 'audio' / 'A01.wav').write_bytes(b'changed audio')
            (root / 'references.json').write_text(json.dumps({'A01': {'text': 'Old', 'human_listened': True,
                'audio_sha256': 'oldhash', 'expected_silence': False}}), encoding='utf-8')
            with patch.object(cli, 'OUTPUT', root):
                with self.assertRaisesRegex(ValueError, 'Audio changed'):
                    cli.load_references()

    def test_comparison_scores_silence_separately_and_saves_configs(self):
        references = {c['id']: {'text': '' if c['condition'] == 'silence' else 'tôi không mệt',
            'expected_silence': c['condition'] == 'silence'} for c in cli.CASES}
        def fake_engine(size, **kwargs):
            def transcribe(path):
                silent = path.stem == 'A12'
                text = ('bịa' if size == 'base' else '') if silent else ('tôi mệt' if size == 'base' else 'tôi không mệt')
                return {'text': text, 'file_processing_seconds': .2, 'audio_duration_seconds': 12}
            return SimpleNamespace(transcribe=transcribe, model_load_seconds=.1, settings={'size': size})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'references.json').write_text('{}', encoding='utf-8')
            with patch.object(cli, 'OUTPUT', root), patch.object(cli, 'load_references', return_value=references), \
                    patch.object(cli, 'OfflineSTT', side_effect=fake_engine), redirect_stdout(StringIO()):
                cli.evaluate(SimpleNamespace(models=['base', 'small'], threads=4))
            run = next((root / 'runs').iterdir())
            metrics = json.loads((run / 'metrics.json').read_text(encoding='utf-8'))
            self.assertTrue(metrics['completed'])
            self.assertEqual(metrics['models']['base']['corpus_wer'], 1/3)
            self.assertEqual(metrics['models']['base']['silence_false_speech'], 1)
            self.assertEqual(metrics['models']['small']['corpus_wer'], 0)
            self.assertEqual(len((run / 'predictions.jsonl').read_text(encoding='utf-8').splitlines()), 24)

    def test_failed_comparison_does_not_claim_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'references.json').write_text('{}', encoding='utf-8')
            with patch.object(cli, 'OUTPUT', root), patch.object(cli, 'load_references', return_value={}), \
                    patch.object(cli, 'OfflineSTT', side_effect=RuntimeError('load failed')), redirect_stdout(StringIO()):
                with self.assertRaises(RuntimeError):
                    cli.evaluate(SimpleNamespace(models=['base', 'small'], threads=4))
            run = next((root / 'runs').iterdir())
            self.assertFalse(json.loads((run / 'metrics.json').read_text(encoding='utf-8'))['completed'])

    def test_folder_handles_bad_audio_and_keeps_raw_text_and_inputs(self):
        def transcribe(path):
            if path.name == 'bad.wav':
                raise ValueError('corrupt audio')
            return {'text': 'Tôi chưa đo lại.', 'status': 'transcribed', 'usable_transcript': True}
        engine = SimpleNamespace(settings={'size': 'small'}, model_load_seconds=.1, transcribe=transcribe)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'input'; folder.mkdir()
            for name in ('bad.wav', 'good.M4A', 'ignore.txt'):
                (folder / name).write_bytes(b'original')
            with patch.object(cli, 'OUTPUT', root / 'output'), patch.object(cli, 'OfflineSTT', return_value=engine), \
                    redirect_stdout(StringIO()):
                code = cli.transcribe_folder(SimpleNamespace(folder=folder, recursive=False, model='small', threads=4))
            self.assertEqual(code, 1)
            run = next((root / 'output' / 'runs').iterdir())
            result = json.loads((run / 'results.json').read_text(encoding='utf-8'))
            self.assertTrue(result['completed']); self.assertFalse(result['all_files_succeeded'])
            self.assertEqual(result['failed_files'], 1); self.assertEqual(result['input_files'], 2)
            self.assertFalse(result['results'][1]['transcript_human_confirmed'])
            self.assertEqual(result['results'][1]['result']['text'], 'Tôi chưa đo lại.')
            self.assertIn('Tôi chưa đo lại.', (run / 'BAN_CHEP.txt').read_text(encoding='utf-8-sig'))
            self.assertEqual((folder / 'good.M4A').read_bytes(), b'original')

    def test_empty_input_folder_does_not_load_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli, 'OfflineSTT') as engine:
                with self.assertRaisesRegex(ValueError, 'No supported audio'):
                    cli.transcribe_folder(SimpleNamespace(folder=Path(tmp), recursive=False))
                engine.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
