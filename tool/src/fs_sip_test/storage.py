"""Private artifacts and bounded synthetic audio; no caller-controlled output names."""

import json
import math
import os
import secrets
import stat
import struct
import wave
from pathlib import Path

from .models import ErrorCode, SafeError


def no_symlinks(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for item in (path, *path.parents):
        if item.is_symlink():
            raise SafeError(ErrorCode.PATH_REJECTED)
    return path


def private_dir(path: Path) -> Path:
    path = no_symlinks(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise SafeError(ErrorCode.PATH_REJECTED)
    path.chmod(0o700)
    return path


def exclusive(path: Path):
    no_symlinks(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "wb")


class Artifacts:
    def __init__(self, root: Path, run_id: str | None = None):
        self.run_id = run_id or secrets.token_hex(8)
        if not all(c in "0123456789abcdef" for c in self.run_id) or len(self.run_id) != 16:
            raise SafeError(ErrorCode.PATH_REJECTED)
        self.path = private_dir(private_dir(root) / self.run_id)
        self.events = exclusive(self.path / "events.jsonl")

    def append(self, event: dict):
        self.events.write(json.dumps(event, separators=(",", ":")).encode() + b"\n")
        self.events.flush()

    def finish(self, report: dict):
        with exclusive(self.path / "report.pending") as stream:
            stream.write(json.dumps(report, indent=2).encode())
            stream.flush()
            os.fsync(stream.fileno())
        # This run directory is private and filenames are fixed, never supplied remotely.
        os.link(self.path / "report.pending", self.path / "report.json", follow_symlinks=False)
        (self.path / "report.pending").unlink()

    def close(self):
        self.events.close()


def media_file(root: Path, name: str) -> Path:
    if not name.endswith(".wav") or Path(name).name != name or ".." in name:
        raise SafeError(ErrorCode.PATH_REJECTED)
    path = no_symlinks(root / name)
    if not path.is_relative_to(no_symlinks(root)):
        raise SafeError(ErrorCode.PATH_REJECTED)
    if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
        raise SafeError(ErrorCode.MEDIA_ERROR)
    return path


def wav_metrics(path: Path) -> dict[str, float]:
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError("size")
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate()
            if (audio.getnchannels(), audio.getsampwidth()) != (1, 2):
                raise ValueError("format")
            if rate not in (8000, 16000, 48000) or audio.getcomptype() != "NONE":
                raise ValueError("format")
            frames = audio.getnframes()
            if not 0 < frames <= rate * 60:
                raise ValueError("duration")
            data = audio.readframes(frames)
            if len(data) != frames * 2:
                raise ValueError("truncated")
        squares = sum(sample[0] ** 2 for sample in struct.iter_unpack("<h", data))
        return {"record_duration": frames / rate, "record_rms": math.sqrt(squares / frames) / 32768}
    except (OSError, ValueError, EOFError, wave.Error):
        raise SafeError(ErrorCode.MEDIA_ERROR) from None


def generate_tone(root: Path, *, silent=False, duration=2.0) -> Path:
    if not 0 < duration <= 60:
        raise SafeError(ErrorCode.INVALID_CONFIG)
    root = private_dir(root)
    target = root / ("silence.wav" if silent else "tone.wav")
    with exclusive(target) as stream:
        with wave.open(stream, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(
                b"".join(
                    struct.pack(
                        "<h", 0 if silent else int(8000 * math.sin(2 * math.pi * 440 * n / 8000))
                    )
                    for n in range(int(8000 * duration))
                )
            )
    return target
