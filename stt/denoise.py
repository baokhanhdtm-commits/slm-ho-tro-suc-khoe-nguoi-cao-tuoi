"""Pinned RNNoise native backend. Offline only; never changes the source recording.

Use the DLL from the official PyRNNoise wheel directly through its C ABI; the
high-level wrapper and its audiolab/plotting dependencies are not imported.
"""
import ctypes
import hashlib
import json
from pathlib import Path
import struct
import sys
import time
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
LOCK = Path(__file__).with_name('rnnoise_runtime.json')


def file_sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class RNNoiseDenoiser:
    """Library shared, recurrent state allocated and destroyed separately per file."""
    def __init__(self):
        self.lock = json.loads(LOCK.read_text(encoding='utf-8'))
        if sys.platform != 'win32' or struct.calcsize('P') != 8:
            raise RuntimeError('The bundled RNNoise build requires 64-bit Windows/Python')
        path = ROOT / self.lock['library']
        if not path.is_file():
            raise FileNotFoundError(f'RNNoise runtime missing: {path}. See stt/RNNOISE_RUNTIME.md; no automatic download.')
        if file_sha(path) != self.lock['library_sha256']:
            raise RuntimeError('RNNoise DLL hash differs from the pinned runtime; not loading it')
        self.lib = ctypes.CDLL(str(path))
        self.lib.rnnoise_get_frame_size.argtypes = []
        self.lib.rnnoise_get_frame_size.restype = ctypes.c_int
        self.lib.rnnoise_create.argtypes = [ctypes.c_void_p]
        self.lib.rnnoise_create.restype = ctypes.c_void_p
        self.lib.rnnoise_destroy.argtypes = [ctypes.c_void_p]
        self.lib.rnnoise_destroy.restype = None
        pointer = ctypes.POINTER(ctypes.c_float)
        self.lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p, pointer, pointer]
        self.lib.rnnoise_process_frame.restype = ctypes.c_float
        self.frame_size = self.lib.rnnoise_get_frame_size()
        self.sample_rate = self.lock['sample_rate_hz']
        self.delay = self.lock['delay_compensation_samples']
        if self.frame_size != self.lock['frame_size_samples']:
            raise RuntimeError('Unexpected RNNoise frame size')
        if self.sample_rate != 48000 or self.delay != self.frame_size*2:
            raise RuntimeError('Unexpected rate/delay configuration for the pinned RNNoise build')
        self.settings = {'backend': 'rnnoise', 'distribution': 'pyrnnoise',
                         'distribution_version': self.lock['distribution_version'],
                         'library_sha256': self.lock['library_sha256'],
                         'sample_rate_hz': self.sample_rate, 'frame_size_samples': self.frame_size,
                         'delay_compensation_samples': self.delay,
                         'model': self.lock['model'], 'automatic_downloads': False,
                         'gain_normalization_applied': False, 'version': 'rnnoise-file-v1'}

    def process(self, audio):
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim != 1 or not audio.size or not np.isfinite(audio).all():
            raise ValueError('RNNoise requires finite, nonempty mono audio sampled at 48kHz')
        # RNNoise consumes float buffers at PCM16 amplitude, NOT normalized [-1,1].
        padding = (-len(audio)) % self.frame_size + self.delay
        padded = np.pad(np.clip(audio, -1, 1), (0, padding))
        output = np.empty(len(padded), dtype=np.float32)
        state = self.lib.rnnoise_create(None)  # default weights embedded in DLL
        if not state:
            raise RuntimeError('Could not allocate RNNoise state')
        probabilities = []
        pointer = ctypes.POINTER(ctypes.c_float)
        try:
            for start in range(0, len(padded), self.frame_size):
                frame = np.ascontiguousarray(padded[start:start+self.frame_size] * 32768, dtype=np.float32)
                target = output[start:start+self.frame_size]
                probability = float(self.lib.rnnoise_process_frame(state, target.ctypes.data_as(pointer),
                                                                  frame.ctypes.data_as(pointer)))
                if not np.isfinite(probability) or not 0 <= probability <= 1:
                    raise RuntimeError('RNNoise returned an invalid diagnostic value')
                probabilities.append(probability)
        finally:
            self.lib.rnnoise_destroy(state)
        # Flush padded frames, compensate the pinned build's 20ms look-ahead,
        # and keep every original sample position, including the last partial frame.
        result = output[self.delay:self.delay+len(audio)] / 32768
        if len(result) != len(audio) or not np.isfinite(result).all():
            raise RuntimeError('Invalid RNNoise output length or samples')
        return result, {'frames_processed_including_flush': len(probabilities),
                        'speech_probability_mean': float(np.mean(probabilities)),
                        'speech_probability_min': min(probabilities),
                        'speech_probability_max': max(probabilities),
                        'probabilities_used_as_acceptance_gate': False}

    def denoise_file(self, source, target):
        from faster_whisper.audio import decode_audio
        source, target = Path(source).resolve(), Path(target).resolve()
        if source == target:
            raise ValueError('Denoised output must not overwrite the source audio')
        if target.exists():
            raise FileExistsError(f'Derived recording already exists: {target}')
        if not source.is_file():
            raise FileNotFoundError(source)
        started = time.perf_counter()
        audio = decode_audio(str(source), sampling_rate=self.sample_rate)
        if not .25 <= len(audio)/self.sample_rate <= 120:
            raise ValueError('Pilot recordings must be between 0.25 and 120 seconds')
        filtered, diagnostics = self.process(audio)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Preserve fixed gain. Clamp only when encoding PCM16; do not amplify quiet noise.
        pcm = np.clip(np.rint(filtered*32768), -32768, 32767).astype('<i2')
        with target.open('xb') as raw:
            with wave.open(raw, 'wb') as writer:
                writer.setnchannels(1); writer.setsampwidth(2); writer.setframerate(self.sample_rate)
                writer.writeframes(pcm.tobytes())
        elapsed = time.perf_counter()-started
        return {'mode': 'rnnoise', 'settings': self.settings, 'source_audio_path': str(source),
                'source_audio_sha256': file_sha(source), 'denoised_audio_path': str(target),
                'denoised_audio_sha256': file_sha(target), 'sample_rate_hz': self.sample_rate,
                'input_samples_48khz': len(audio), 'output_samples_48khz': len(filtered),
                'audio_duration_seconds': len(audio)/self.sample_rate,
                'preprocessing_seconds': elapsed, 'diagnostics': diagnostics,
                'input_peak_abs': float(np.max(np.abs(audio))),
                'output_peak_abs_before_pcm_encoding': float(np.max(np.abs(filtered))),
                'output_clipped_fraction': float(np.mean((filtered < -1) | (filtered > 32767/32768))),
                'note': 'Noise suppression is not proof of speech/transcript accuracy; original audio is unchanged.'}
