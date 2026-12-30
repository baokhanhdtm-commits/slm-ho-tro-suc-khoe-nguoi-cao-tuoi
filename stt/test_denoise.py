"""Technical integration tests. Not a controlled STT quality comparison."""
from collections import deque
from contextlib import redirect_stdout
from io import BytesIO, TextIOWrapper
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np
from stt.core import OfflineSTT, sha
from stt.denoise import RNNoiseDenoiser
from stt import voice_to_text as cli


class DenoiseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = RNNoiseDenoiser()

    def test_native_output_length_finite_and_state_isolated(self):
        # Non-frame-aligned signal checks that the last partial frame is retained.
        t = np.arange(18437, dtype=np.float32)/48000
        signal = (.1*np.sin(2*np.pi*220*t) + .03*np.sin(2*np.pi*440*t)).astype(np.float32)
        first, stats = self.backend.process(signal)
        self.backend.process(np.zeros(48000, dtype=np.float32))
        second, _ = self.backend.process(signal)
        self.assertEqual(first.shape, signal.shape)
        self.assertTrue(np.isfinite(first).all())
        np.testing.assert_array_equal(first, second)
        self.assertFalse(stats['probabilities_used_as_acceptance_gate'])

    def test_invalid_signal_rejected(self):
        for signal in (np.array([]), np.array([np.nan]), np.ones((2, 480))):
            with self.subTest(shape=signal.shape):
                with self.assertRaises(ValueError):
                    self.backend.process(signal)

    def test_native_silence_remains_zero(self):
        result, _ = self.backend.process(np.zeros(17013, dtype=np.float32))
        np.testing.assert_array_equal(result, np.zeros(17013, dtype=np.float32))

    def test_file_keeps_original_and_writes_mono_48khz_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp)/'source.wav', Path(tmp)/'filtered.wav'
            samples = np.zeros((16321, 2), dtype='<i2')
            with wave.open(str(source), 'wb') as writer:
                writer.setnchannels(2); writer.setsampwidth(2); writer.setframerate(16000)
                writer.writeframes(samples.tobytes())
            before = sha(source)
            info = self.backend.denoise_file(source, target)
            self.assertEqual(before, sha(source))
            self.assertEqual(info['source_audio_sha256'], before)
            self.assertEqual(info['denoised_audio_sha256'], sha(target))
            self.assertEqual(info['input_samples_48khz'], info['output_samples_48khz'])
            with wave.open(str(target), 'rb') as reader:
                self.assertEqual(reader.getframerate(), 48000)
                self.assertEqual(reader.getnchannels(), 1)
                self.assertEqual(reader.getnframes(), 16321*3)
            with self.assertRaises(FileExistsError): self.backend.denoise_file(source, target)
            with self.assertRaises(ValueError): self.backend.denoise_file(source, source)

    def test_delay_flush_preserves_first_and_last_samples(self):
        backend = object.__new__(RNNoiseDenoiser)
        backend.frame_size = 480; backend.delay = 960
        queue = deque([np.zeros(480, dtype=np.float32), np.zeros(480, dtype=np.float32)])
        def process_frame(state, target, source):
            np.ctypeslib.as_array(target, shape=(480,))[:] = queue.popleft()
            queue.append(np.ctypeslib.as_array(source, shape=(480,)).copy())
            return .5
        backend.lib = SimpleNamespace(rnnoise_create=Mock(return_value=1), rnnoise_destroy=Mock(),
                                      rnnoise_process_frame=process_frame)
        signal = np.linspace(-.25, .25, 997, dtype=np.float32)
        result, _ = backend.process(signal)
        np.testing.assert_array_equal(result, signal)
        backend.lib.rnnoise_destroy.assert_called_once_with(1)

    def test_wrong_binary_hash_is_not_loaded(self):
        with patch('stt.denoise.file_sha', return_value='wrong'), patch('stt.denoise.ctypes.CDLL') as load:
            with self.assertRaisesRegex(RuntimeError, 'hash differs'):
                RNNoiseDenoiser()
            load.assert_not_called()

    def test_missing_runtime_fails_without_unfiltered_fallback_or_model_load(self):
        with patch('stt.denoise.RNNoiseDenoiser', side_effect=FileNotFoundError('missing runtime')), \
                patch('faster_whisper.WhisperModel') as model:
            with self.assertRaises(FileNotFoundError):
                OfflineSTT(denoise='rnnoise')
            model.assert_not_called()

    def test_stt_uses_filtered_wave_and_keeps_original_provenance_and_preprocess_time(self):
        engine = object.__new__(OfflineSTT)
        engine.settings = {'denoise': 'rnnoise'}; engine.model_load_seconds = 0
        engine.model = Mock()
        engine.model.transcribe.return_value = (iter([SimpleNamespace(start=0, end=1, text=' Tôi chưa đo lại.',
            avg_logprob=-.2, no_speech_prob=.1, compression_ratio=1)]), SimpleNamespace(duration_after_vad=1))
        engine.denoiser = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            source, filtered = Path(tmp)/'source.wav', Path(tmp)/'filtered.wav'
            source.write_bytes(b'original'); filtered.write_bytes(b'filtered')
            engine.denoiser.denoise_file.return_value = {'mode': 'rnnoise',
                'denoised_audio_path': str(filtered), 'preprocessing_seconds': 2.0}
            with patch('faster_whisper.audio.decode_audio', return_value=np.ones(16000, dtype=np.float32)*.1) as decode:
                result = engine.transcribe(source, denoised_path=filtered)
            decode.assert_called_once_with(str(filtered), sampling_rate=16000)
            self.assertEqual(result['audio_path'], str(source.resolve()))
            self.assertEqual(result['audio_sha256'], sha(source))
            self.assertEqual(result['stt_audio_path'], str(filtered))
            self.assertEqual(result['text'], 'Tôi chưa đo lại.')
            self.assertGreaterEqual(result['file_processing_seconds'], 2.0)
            self.assertFalse(result['text_postcorrection_applied'])

    def test_same_stem_different_formats_have_distinct_derived_paths(self):
        engine = Mock(); engine.settings = {'denoise': 'rnnoise'}
        cli.recognize(engine, Path('voice.wav'), Path('run'), 'voice.wav')
        cli.recognize(engine, Path('voice.m4a'), Path('run'), 'voice.m4a')
        first, second = engine.transcribe.call_args_list
        self.assertNotEqual(first.kwargs['denoised_path'], second.kwargs['denoised_path'])

    def test_cli_prints_vietnamese_through_legacy_windows_encoding(self):
        buffer = BytesIO()
        terminal = TextIOWrapper(buffer, encoding='cp1252')
        engine = SimpleNamespace(settings={}, transcribe=Mock(return_value={
            'text': 'Tôi chưa đo lại.', 'file_processing_seconds': .1, 'rtf': .1, 'model_load_seconds': .1}))
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli, 'OUTPUT', Path(tmp)), patch.object(cli, 'make_engine', return_value=engine), \
                    redirect_stdout(terminal):
                code = cli.main(['transcribe', '--audio', 'voice.wav', '--model', 'small'])
            terminal.flush()
            self.assertEqual(code, 0)
            self.assertIn('Tôi chưa đo lại.', buffer.getvalue().decode('utf-8'))
        terminal.detach()


if __name__ == '__main__':
    unittest.main(verbosity=2)
