"""Turn scene boundaries + frame samples into scored scene segments."""
from __future__ import annotations

import math

import numpy as np

from app.video.metrics import FrameSamples

BLUR_THRESHOLD = 35.0  # Laplacian variance @320px
DARK_THRESHOLD = 35.0  # mean luma
SHAKE_THRESHOLD = 0.35  # jitter of global motion (frame widths / s)
CURVE_RATE = 4.0


def _sharp_score(v: float) -> float:
    return float(np.clip((math.log(max(v, 1.0)) - math.log(20)) / (math.log(500) - math.log(20)), 0, 1))


def _bright_score(b: float) -> float:
    if b < DARK_THRESHOLD:
        return max(0.0, b / DARK_THRESHOLD) * 0.5
    if b > 225:
        return max(0.0, 1 - (b - 225) / 30)
    return 1.0


def build_segments(scenes: list[tuple[float, float]], s: FrameSamples) -> list[dict]:
    times = np.asarray(s.times, dtype=float)
    motion = np.asarray(s.motion, dtype=float)
    gdx = np.asarray(s.global_dx, dtype=float)
    gdy = np.asarray(s.global_dy, dtype=float)
    sharp = np.asarray(s.sharpness, dtype=float)
    bright = np.asarray(s.brightness, dtype=float)
    contr = np.asarray(s.contrast, dtype=float)
    hists = np.asarray(s.hists, dtype=float) if s.hists else np.zeros((0, 128))
    out: list[dict] = []
    for i, (a, b) in enumerate(scenes):
        m = (times >= a - 1e-6) & (times < b)
        if not m.any() and times.size:
            m = np.zeros_like(times, dtype=bool)
            m[int(np.argmin(np.abs(times - (a + b) / 2)))] = True
        if not m.any():
            out.append({"index": i, "start": a, "end": b, "duration": round(b - a, 4), "motion_mean": 0.0, "motion_peak": 0.0,
                        "motion_peak_t": a, "motion_curve": [], "sharpness": 0.0, "brightness": 0.0, "contrast": 0.0,
                        "shake": 0.0, "hist": [0.0] * 128, "flags": {"blurry": True, "dark": True, "shaky": False}, "quality": 0.0})
            continue
        mm, ts = motion[m], times[m]
        jitter = 0.0
        if m.sum() >= 3:
            gv = np.stack([gdx[m], gdy[m]], axis=1)
            jitter = float(np.linalg.norm(np.diff(gv, axis=0), axis=1).mean())
        sh = float(np.median(sharp[m]))
        br = float(np.mean(bright[m]))
        co = float(np.mean(contr[m]))
        peak_i = int(np.argmax(mm))
        flags = {"blurry": sh < BLUR_THRESHOLD, "dark": br < DARK_THRESHOLD, "shaky": jitter > SHAKE_THRESHOLD}
        quality = (
            0.5 * _sharp_score(sh)
            + 0.25 * _bright_score(br)
            + 0.15 * float(np.clip(co / 55.0, 0, 1))
            + 0.10 * float(np.clip(1 - jitter / (2 * SHAKE_THRESHOLD), 0, 1))
        )
        if flags["blurry"]:
            quality *= 0.6
        hist = hists[m].mean(axis=0) if hists.size else np.zeros(128)
        # resample motion curve at CURVE_RATE across the scene
        grid = np.arange(a, b, 1.0 / CURVE_RATE)
        curve = np.interp(grid, ts, mm) if ts.size > 1 else np.full(grid.shape, float(mm.mean()))
        out.append({
            "index": i,
            "start": round(a, 4),
            "end": round(b, 4),
            "duration": round(b - a, 4),
            "motion_mean": round(float(mm.mean()), 5),
            "motion_peak": round(float(mm.max()), 5),
            "motion_peak_t": round(float(ts[peak_i]), 3),
            "motion_curve": [round(float(v), 5) for v in curve],
            "sharpness": round(sh, 2),
            "brightness": round(br, 2),
            "contrast": round(co, 2),
            "shake": round(jitter, 4),
            "hist": [round(float(v), 5) for v in hist],
            "flags": flags,
            "quality": round(float(np.clip(quality, 0, 1)), 4),
        })
    return out
