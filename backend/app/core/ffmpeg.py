"""Safe FFmpeg / FFprobe execution.

* argument lists only (never a shell)
* inputs/outputs must resolve inside the storage root (or an explicit allowlist)
* a cross-process slot semaphore (flock files) caps concurrent ffmpeg processes
* wall-clock timeouts, ``-progress`` parsing, stderr tail captured into errors
"""
from __future__ import annotations

import collections
import fcntl
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import get_settings

log = logging.getLogger(__name__)

FFMPEG = os.environ.get("BS_FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("BS_FFPROBE_BIN", "ffprobe")


class FFmpegError(RuntimeError):
    def __init__(self, message: str, returncode: int | None = None, stderr: str = "", retryable: bool = False):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr
        self.retryable = retryable


class NVENCError(FFmpegError):
    """NVENC session/device failure – callers fall back to CPU encoding."""


class PathNotAllowed(ValueError):
    pass


_extra_roots: list[Path] = []


def allow_root(path: Path) -> None:
    """Allow an extra directory (used by tests / smoke scripts for fixture media)."""
    _extra_roots.append(path.resolve())


def ensure_safe_path(path: str | Path) -> Path:
    p = Path(path).resolve()
    roots = [get_settings().storage_dir.resolve(), *_extra_roots]
    if not any(p == r or r in p.parents for r in roots):
        raise PathNotAllowed(f"Path outside storage: {p}")
    return p


@contextmanager
def ffmpeg_slot() -> Iterator[None]:
    """Cross-process semaphore limiting concurrent ffmpeg processes."""
    s = get_settings()
    slot_dir = s.storage_dir / "run" / "ffmpeg-slots"
    slot_dir.mkdir(parents=True, exist_ok=True)
    while True:
        for i in range(max(1, s.max_ffmpeg_procs)):
            fh = open(slot_dir / f"slot{i}.lock", "w")  # noqa: SIM115
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                continue
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
                fh.close()
            return
        time.sleep(0.2)


def ffprobe_json(path: str | Path, timeout: float = 60) -> dict:
    p = ensure_safe_path(path)
    cmd = [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as e:
        raise FFmpegError("ffprobe timed out", retryable=True) from e
    if out.returncode != 0:
        msg = out.stderr.decode(errors="replace").strip().splitlines()
        last = msg[-1] if msg else "unreadable media"
        last = last.replace(str(p) + ": ", "").replace(str(p), "<file>")  # never leak server paths
        raise FFmpegError(f"ffprobe: {last}", out.returncode)
    try:
        return json.loads(out.stdout or b"{}")
    except json.JSONDecodeError as e:
        raise FFmpegError("ffprobe returned invalid JSON") from e


_NVENC_MARKERS = ("nvenc", "OpenEncodeSessionEx", "No capable devices", "CUDA", "No NVENC capable")


def run_ffmpeg(
    args: list[str],
    *,
    timeout: float,
    duration: float | None = None,
    progress: Callable[[float], None] | None = None,
    on_start: Callable[[int], None] | None = None,
    check_paths: list[str | Path] | None = None,
) -> None:
    """Run ffmpeg with ``args`` (inputs/outputs included). Raises FFmpegError."""
    for p in check_paths or []:
        ensure_safe_path(p)
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", *args]
    log.debug("ffmpeg %s", " ".join(cmd))
    with ffmpeg_slot():
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        if on_start:
            on_start(proc.pid)
        tail: collections.deque[str] = collections.deque(maxlen=40)

        def _read_err() -> None:
            assert proc.stderr is not None
            for line in iter(proc.stderr.readline, b""):
                tail.append(line.decode(errors="replace").rstrip())

        def _read_out() -> None:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode(errors="replace").strip()
                if progress and duration and line.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        us = int(line.split("=", 1)[1])
                    except ValueError:
                        continue
                    progress(max(0.0, min(1.0, us / 1e6 / duration)))

        t_err = threading.Thread(target=_read_err, daemon=True)
        t_out = threading.Thread(target=_read_out, daemon=True)
        t_err.start()
        t_out.start()
        start = time.monotonic()
        while True:
            try:
                rc = proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() - start > timeout:
                    proc.kill()
                    proc.wait()
                    raise FFmpegError(f"ffmpeg timed out after {timeout:.0f}s", retryable=True)
        t_err.join(timeout=2)
        t_out.join(timeout=2)
    if rc != 0:
        stderr = "\n".join(tail)
        last = next((ln for ln in reversed(tail) if ln.strip()), "unknown error")
        last = last.replace(str(get_settings().storage_dir.resolve()), "<storage>")
        cls = NVENCError if any(m in stderr for m in _NVENC_MARKERS) else FFmpegError
        raise cls(f"ffmpeg failed ({rc}): {last}", rc, stderr, retryable=rc < 0)
    if progress:
        progress(1.0)
