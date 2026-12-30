"""Explicit one-time download and integrity check for the local Gipformer model."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from mobile_app.backend.gipformer_adapter import (
    MODEL_DIR,
    MODEL_FILES,
    MODEL_REPO,
    MODEL_REVISION,
    sha256_file,
)


def _read_varint(data: bytes, offset: int, limit: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if offset >= limit:
            raise ValueError("Truncated SentencePiece protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
    raise ValueError("SentencePiece protobuf varint is too long")


def _skip_field(data: bytes, offset: int, limit: int, wire_type: int) -> int:
    if wire_type == 0:
        _, offset = _read_varint(data, offset, limit)
    elif wire_type == 1:
        offset += 8
    elif wire_type == 2:
        length, offset = _read_varint(data, offset, limit)
        offset += length
    elif wire_type == 5:
        offset += 4
    else:
        raise ValueError(f"Unsupported SentencePiece protobuf wire type: {wire_type}")
    if offset > limit:
        raise ValueError("SentencePiece protobuf field exceeds its containing message")
    return offset


def _write_tokens(bpe_path: Path, tokens_path: Path) -> None:
    """Write Sherpa token IDs by reading SentencePiece ModelProto piece strings."""
    data = bpe_path.read_bytes()
    offset = 0
    pieces: list[str] = []
    while offset < len(data):
        tag, offset = _read_varint(data, offset, len(data))
        if tag >> 3 != 1 or tag & 7 != 2:
            offset = _skip_field(data, offset, len(data), tag & 7)
            continue
        message_length, offset = _read_varint(data, offset, len(data))
        message_end = offset + message_length
        if message_end > len(data):
            raise ValueError("SentencePiece entry exceeds the model size")
        piece = None
        while offset < message_end:
            sub_tag, offset = _read_varint(data, offset, message_end)
            if sub_tag >> 3 == 1 and sub_tag & 7 == 2:
                piece_length, offset = _read_varint(data, offset, message_end)
                piece_end = offset + piece_length
                if piece_end > message_end:
                    raise ValueError("SentencePiece text exceeds its entry")
                piece = data[offset:piece_end].decode("utf-8")
                offset = piece_end
            else:
                offset = _skip_field(data, offset, message_end, sub_tag & 7)
        if piece is None:
            raise ValueError("SentencePiece entry has no piece text")
        pieces.append(piece)
    if not pieces:
        raise ValueError("SentencePiece model contains no token pieces")

    tokens_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = tokens_path.with_name(f".{tokens_path.name}.{os.getpid()}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as output:
            for index, piece in enumerate(pieces):
                output.write(f"{piece} {index}\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_path, tokens_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _write_marker(tokens_path: Path) -> None:
    payload = {
        "model_revision": MODEL_REVISION,
        "tokenizer_sha256": MODEL_FILES["bpe.model"],
        "tokens_sha256": sha256_file(tokens_path),
    }
    marker_path = MODEL_DIR / ".tokens.prepared.json"
    temporary_path = marker_path.with_name(f".{marker_path.name}.{os.getpid()}.tmp")
    try:
        temporary_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(temporary_path, marker_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def main() -> int:
    from huggingface_hub import snapshot_download

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Downloading only pinned Gipformer STT artifacts into: {MODEL_DIR}")
    snapshot_download(
        repo_id=MODEL_REPO,
        revision=MODEL_REVISION,
        local_dir=str(MODEL_DIR),
        allow_patterns=list(MODEL_FILES),
    )
    for filename, expected in MODEL_FILES.items():
        path = MODEL_DIR / filename
        if not path.is_file():
            raise FileNotFoundError(f"Model download is incomplete: {path}")
        actual = sha256_file(path)
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch for {filename}: {actual}")

    tokens_path = MODEL_DIR / "tokens.txt"
    _write_tokens(MODEL_DIR / "bpe.model", tokens_path)
    _write_marker(tokens_path)
    print("Model artifacts and hashes verified; tokens.txt prepared.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
