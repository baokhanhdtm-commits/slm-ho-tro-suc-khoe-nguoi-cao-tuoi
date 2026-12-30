"""Call the offline NF4 runtime in its own Python environment."""
import json
import os
from pathlib import Path
import subprocess
from threading import Lock


ROOT = Path(__file__).resolve().parents[2]
NF4_PYTHON = ROOT / ".venv-qlora-merge" / "Scripts" / "python.exe"
INFERENCE_TIMEOUT_SECONDS = 120
_gpu_request = Lock()


class NF4Busy(RuntimeError):
    """A separate assessment is already using the NF4 runtime."""


class NF4Timeout(OSError):
    """The local inference exceeded its deadline."""


def call_nf4(payload: dict, history: list[dict] | None = None) -> dict:
    if not NF4_PYTHON.is_file():
        raise OSError("Không tìm thấy môi trường Python của NF4.")
    if not _gpu_request.acquire(blocking=False):
        raise NF4Busy("Laptop đang xử lý một lượt nhận định khác.")
    try:
        try:
            completed = subprocess.run(
                [str(NF4_PYTHON), "-m", "data_pipeline.run_nf4_local", "--stdin"],
                cwd=ROOT,
                input=json.dumps({"input": payload, "history": history or []}, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                timeout=INFERENCE_TIMEOUT_SECONDS,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise NF4Timeout("NF4 xử lý quá thời gian cho phép.") from None
        if completed.returncode:
            raise OSError(f"NF4 chưa tạo được phản hồi dùng được (mã thoát {completed.returncode}).")
        raw = completed.stdout.decode("utf-8").strip()
        if not isinstance(json.loads(raw), dict):
            raise ValueError("NF4 trả về dữ liệu khác dạng đối tượng JSON.")
        return {"raw": raw, "inference_backend": "nf4"}
    finally:
        _gpu_request.release()
