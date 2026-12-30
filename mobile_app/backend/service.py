"""Shared local STT service for the private LAN API."""
import os
from pathlib import Path
import threading

from mobile_app.backend.whisper_engine import OfflineSTT

MAX_AUDIO_SECONDS = 30.0


class ServiceBusy(Exception):
    """Raised instead of queuing a second CPU transcription."""


class LocalSTTService:
    """Own one cached model and allow one active transcription at a time."""

    def __init__(self, engine, engine_name: str):
        self.engine = engine
        self.engine_name = engine_name
        self._lock = threading.Lock()

    @classmethod
    def load_demo_model(cls):
        threads = max(1, min(4, os.cpu_count() or 1))
        engine_name = os.environ.get("LOCAL_STT_ENGINE", "gipformer").strip().lower()
        if engine_name == "whisper":
            engine = OfflineSTT(
                size="small", device="cpu", compute_type="int8",
                cpu_threads=threads, denoise="none",
            )
        elif engine_name == "gipformer":
            from mobile_app.backend.gipformer_adapter import OfflineGipformerSTT

            engine = OfflineGipformerSTT(cpu_threads=threads)
        else:
            raise ValueError("LOCAL_STT_ENGINE must be 'whisper' or 'gipformer'")
        return cls(engine, engine_name)

    def transcribe(self, audio_path: Path):
        if not self._lock.acquire(blocking=False):
            raise ServiceBusy("The local STT engine is processing another recording")
        try:
            return self.engine.transcribe(audio_path, max_duration_seconds=MAX_AUDIO_SECONDS)
        finally:
            self._lock.release()
