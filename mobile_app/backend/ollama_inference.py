"""Run the v4 health model through the laptop's loopback Ollama API."""
from threading import Lock
from urllib.error import URLError

from data_pipeline.local_backend import call_ollama


MODEL = "qwen25-health-v4:q4-k-m"
_inference_lock = Lock()


class OllamaBusy(RuntimeError):
    """Another assessment is already using the model."""


def call_health_model(messages: list[dict]) -> dict:
    if not _inference_lock.acquire(blocking=False):
        raise OllamaBusy
    try:
        try:
            result = call_ollama(messages, model=MODEL)
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise TimeoutError("Timed out contacting local Ollama") from exc
            raise
        return {**result, "inference_backend": f"ollama:{MODEL}"}
    finally:
        _inference_lock.release()
