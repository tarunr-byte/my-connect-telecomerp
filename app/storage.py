import math
import os
import re
import struct
import time
from pathlib import Path
from app.config import STORAGE_LOCAL_DIR

RECORDINGS_DIR = STORAGE_LOCAL_DIR / "recordings"


def ensure_storage_dirs() -> None:
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)


def resolve_recording_path(key: str) -> Path:
    safe_key = os.path.basename(key)
    if not safe_key or safe_key != key:
        raise ValueError("Invalid recording key")
    return RECORDINGS_DIR / safe_key


def save_recording(call_id: str, data: bytes, ext: str = "webm") -> str:
    ensure_storage_dirs()
    safe_ext = re.sub(r"[^a-zA-Z0-9]", "", ext).lower() or "webm"
    key = f"call_{call_id}_{int(time.time() * 1000)}.{safe_ext}"
    target = resolve_recording_path(key)
    target.write_bytes(data)
    return key


def generate_synthetic_wav_recording(call_id: str, duration_seconds: int = 4) -> str:
    ensure_storage_dirs()
    clamped = max(2, min(duration_seconds, 8))
    sample_rate = 8000
    num_samples = sample_rate * clamped
    data_size = num_samples * 2

    header = bytearray()
    header.extend(b"RIFF")
    header.extend(struct.pack("<I", 36 + data_size))
    header.extend(b"WAVE")
    header.extend(b"fmt ")
    header.extend(struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16))
    header.extend(b"data")
    header.extend(struct.pack("<I", data_size))

    samples = bytearray(data_size)
    for i in range(num_samples):
        t = i / sample_rate
        envelope = max(0.0, math.sin(math.pi * (t % 1.0)))
        freq = 440.0 if (t % 2.0) < 1.0 else 523.25
        val = int(round(math.sin(2.0 * math.pi * freq * t) * 4500 * envelope))
        struct.pack_into("<h", samples, i * 2, val)

    return save_recording(call_id, bytes(header) + bytes(samples), "wav")


def recording_exists(key: str) -> bool:
    try:
        return resolve_recording_path(key).is_file()
    except ValueError:
        return False


def read_recording(key: str) -> bytes:
    return resolve_recording_path(key).read_bytes()
