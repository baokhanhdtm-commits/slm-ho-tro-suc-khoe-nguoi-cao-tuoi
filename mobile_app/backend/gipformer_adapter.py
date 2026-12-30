"""Local Gipformer/Sherpa-ONNX adapter for the existing PWA STT contract."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "mobile_app" / "models" / "gipformer"
SAMPLE_RATE = 16_000
MODEL_REPO = "g-group-ai-lab/gipformer1.5-68M-rnnt"
MODEL_REVISION = "dd9227dcd8705c13f33bdbe59728d546ab94480f"
MODEL_FILES = {
    "encoder.int8.onnx": "b528768939c7711a889be81a718ea7f2ee50d0d2d384d53f399e15b44bd9408c",
    "decoder.int8.onnx": "e0a156b5454722a524230f9e35d5d928cfcdd3723437b418e5bd5e04f1c3a101",
    "joiner.int8.onnx": "12636559d135315f002a1e1b477077d415e888477378db0fd450aee5b21ac551",
    "bpe.model": "289dbb44527c13c419ae3a4d8ce6a349f01a97f8777e69934a77e3692d2f10db",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify_model_files(model_dir: Path) -> None:
    missing = [name for name in (*MODEL_FILES, "tokens.txt") if not (model_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            "Gipformer chưa được chuẩn bị đầy đủ; thiếu " + ", ".join(missing)
            + ". Chạy: python mobile_app\\backend\\prepare_gipformer.py"
        )
    mismatched = [
        name for name, expected in MODEL_FILES.items()
        if sha256_file(model_dir / name) != expected
    ]
    if mismatched:
        raise RuntimeError("SHA-256 model Gipformer không khớp: " + ", ".join(mismatched))
    marker_path = model_dir / ".tokens.prepared.json"
    if not marker_path.is_file():
        raise RuntimeError("Thiếu marker xác minh tokens.txt; hãy chạy lại prepare_gipformer.py")
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Marker tokens Gipformer không đọc được") from exc
    if not isinstance(marker, dict):
        raise RuntimeError("Marker tokens Gipformer không đúng định dạng")
    if marker.get("model_revision") != MODEL_REVISION:
        raise RuntimeError("Revision tokenizer không khớp với revision Gipformer đã ghim")
    if marker.get("tokenizer_sha256") != MODEL_FILES["bpe.model"]:
        raise RuntimeError("Hash tokenizer trong marker không khớp")
    if marker.get("tokens_sha256") != sha256_file(model_dir / "tokens.txt"):
        raise RuntimeError("tokens.txt đã thay đổi; hãy chạy lại prepare_gipformer.py")


class OfflineGipformerSTT:
    """Transcribe audio locally with the pinned Gipformer ONNX transducer."""

    engine_label = "Gipformer 1.5 68M · Sherpa-ONNX CPU"

    def __init__(self, *, cpu_threads: int = 4, model_dir: Path = MODEL_DIR) -> None:
        self.model_dir = Path(model_dir)
        _verify_model_files(self.model_dir)
        try:
            import sherpa_onnx
        except ImportError as exc:
            raise RuntimeError(
                "Chưa cài Sherpa-ONNX CPU cho Python này; cần cài riêng runtime sherpa-onnx."
            ) from exc

        threads = max(1, int(cpu_threads))
        started = time.perf_counter()
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(self.model_dir / "encoder.int8.onnx"),
            decoder=str(self.model_dir / "decoder.int8.onnx"),
            joiner=str(self.model_dir / "joiner.int8.onnx"),
            tokens=str(self.model_dir / "tokens.txt"),
            num_threads=threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=80,
            decoding_method="modified_beam_search",
            provider="cpu",
        )
        self.model_load_seconds = time.perf_counter() - started
        self.settings = {
            "engine": "gipformer",
            "model": MODEL_REPO,
            "revision": MODEL_REVISION,
            "device": "cpu",
            "sample_rate_hz": SAMPLE_RATE,
            "cpu_threads": threads,
            "decoding_method": "modified_beam_search",
            "local_files_only": True,
            "model_dir": str(self.model_dir),
        }

    def transcribe(self, audio_path: Path, *, max_duration_seconds: float = 120) -> dict:
        import numpy as np
        from faster_whisper.audio import decode_audio

        audio_path = Path(audio_path).resolve()
        if not audio_path.is_file():
            raise FileNotFoundError(audio_path)

        started = time.perf_counter()
        audio = decode_audio(str(audio_path), sampling_rate=SAMPLE_RATE)
        decode_seconds = time.perf_counter() - started
        if audio.size == 0 or not np.isfinite(audio).all():
            raise ValueError("Empty or invalid decoded audio")
        duration = len(audio) / SAMPLE_RATE
        if not 0.25 <= duration <= max_duration_seconds:
            raise ValueError(
                f"Recordings must be between 0.25 and {max_duration_seconds:g} seconds"
            )

        peak = float(np.max(np.abs(audio)))
        metadata = {
            "audio_path": str(audio_path),
            "audio_sha256": sha256_file(audio_path),
            "audio_duration_seconds": duration,
            "decoded_sample_rate_hz": SAMPLE_RATE,
            "model": self.settings,
            "model_load_seconds": self.model_load_seconds,
            "decode_seconds": decode_seconds,
            "peak_abs": peak,
            "clipped_sample_fraction": float(np.mean(np.abs(audio) >= 0.999)),
            "clinical_interpretation_run": False,
            "text_postcorrection_applied": False,
        }
        if peak == 0:
            return {
                **metadata,
                "status": "no_speech",
                "usable_transcript": False,
                "text": "",
                "segments": [],
                "transcribe_seconds": 0.0,
                "file_processing_seconds": decode_seconds,
                "rtf": decode_seconds / duration,
                "note": "Digital silence; this does not prove the original recording was silent.",
            }

        started = time.perf_counter()
        stream = self.recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, np.asarray(audio, dtype=np.float32))
        self.recognizer.decode_stream(stream)
        transcribe_seconds = time.perf_counter() - started
        text = stream.result.text.strip()
        return {
            **metadata,
            "status": "transcribed" if text else "no_speech",
            "usable_transcript": bool(text),
            "text": text,
            "segments": [],
            "transcribe_seconds": transcribe_seconds,
            "file_processing_seconds": decode_seconds + transcribe_seconds,
            "rtf": (decode_seconds + transcribe_seconds) / duration,
            "manual_review_required": bool(text),
            "review_points": ["phủ định", "triệu chứng và diễn biến", "số đo, đơn vị và thời điểm"],
            "note": "Bản chép STT cần người dùng nghe và xác nhận trước khi sử dụng.",
        }
