"""Hardware encoder detection (NVENC) with a cached result."""
from __future__ import annotations

import json
import subprocess
import time

from app.core.config import get_settings
from app.core.ffmpeg import FFMPEG

_cache: dict | None = None
CACHE_TTL = 6 * 3600


def _test_encoder(name: str) -> bool:
    cmd = [FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x240:r=30:d=0.2",
           "-c:v", name, "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return r.returncode == 0


def detect(force: bool = False) -> dict:
    global _cache
    path = get_settings().storage_dir / "run" / "hwcaps.json"
    if not force and _cache and time.time() - _cache.get("checked_at", 0) < CACHE_TTL:
        return _cache
    if not force and path.exists():
        try:
            data = json.loads(path.read_text())
            if time.time() - data.get("checked_at", 0) < CACHE_TTL:
                _cache = data
                return data
        except (OSError, json.JSONDecodeError):
            pass
    data = {"h264_nvenc": _test_encoder("h264_nvenc"), "hevc_nvenc": _test_encoder("hevc_nvenc"), "checked_at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(data))
    except OSError:
        pass
    _cache = data
    return data


def choose_encoder(codec: str, preference: str) -> str:
    """Return ffmpeg encoder name for codec (h264|h265) and preference (auto|nvenc|cpu)."""
    caps = detect() if preference in ("auto", "nvenc") else {}
    if codec == "h265":
        if preference in ("auto", "nvenc") and caps.get("hevc_nvenc"):
            return "hevc_nvenc"
        return "libx265"
    if preference in ("auto", "nvenc") and caps.get("h264_nvenc"):
        return "h264_nvenc"
    return "libx264"
