"""Clip audio activity: loudness curve and silent ranges (for silence removal + highlights).

Decoded from the 360p proxy's AAC track at 8 kHz mono, so it is cheap.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

RATE = 10.0  # loudness samples per second
SR = 8000
SILENCE_FLOOR_DB = -45.0  # anything quieter is silence
SILENCE_REL_DB = 30.0  # ... or this far below the clip's loud parts
MIN_SILENCE = 0.4  # seconds


def loudness_db(y: np.ndarray, sr: int = SR, rate: float = RATE) -> np.ndarray:
    hop = int(sr / rate)
    n = len(y) // hop
    if n == 0:
        return np.zeros(0)
    frames = y[: n * hop].reshape(n, hop).astype(np.float64)
    rms = np.sqrt((frames**2).mean(axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9)


def silent_ranges(db: np.ndarray, rate: float = RATE, min_len: float = MIN_SILENCE) -> list[list[float]]:
    if db.size == 0:
        return []
    loud = float(np.percentile(db, 90))
    thr = max(SILENCE_FLOOR_DB, loud - SILENCE_REL_DB)
    quiet = db < thr
    out: list[list[float]] = []
    i = 0
    n = len(quiet)
    while i < n:
        if quiet[i]:
            j = i
            while j < n and quiet[j]:
                j += 1
            if (j - i) / rate >= min_len:
                out.append([round(i / rate, 3), round(j / rate, 3)])
            i = j
        else:
            i += 1
    return out


def analyze_activity(y: np.ndarray, duration: float, sr: int = SR) -> dict:
    db = loudness_db(y, sr)
    sil = silent_ranges(db)
    silent_s = sum(b - a for a, b in sil)
    return {
        "rate": RATE,
        "db": [round(float(v), 1) for v in db],
        "silent": sil,
        "silent_ratio": round(silent_s / max(1e-6, duration), 3),
        "loud_db": round(float(np.percentile(db, 90)), 1) if db.size else None,
    }


def clip_activity(path: str | Path, duration: float) -> dict | None:
    """Loudness + silent ranges of a clip's audio, or None when the clip has no audio."""
    from app.audio.analyzer import AudioAnalysisError, decode_audio

    try:
        y = decode_audio(path, sr=SR)
    except AudioAnalysisError:
        return None
    return analyze_activity(y, duration)
