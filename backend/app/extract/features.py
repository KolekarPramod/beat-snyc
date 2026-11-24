"""Cached analysis signals for the clip extractor.

``samples.npz`` holds the dense ~4 Hz signals of ``video.metrics.sample_metrics`` (written by the
normal video analysis; recomputed from the 360p proxy for media analysed before it existed).
``objects_<model>.json`` holds object detections on a fixed time grid of the 720p proxy.
Both depend only on the media, never on extraction settings, so re-running the extractor with
different settings costs no decoding at all.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import numpy as np

SAMPLES_VERSION = 1
OBJECT_STEP_S = 2.0  # object-detection grid (seconds)
_KINDS = ["none", "saliency", "motion", "person", "face"]


def cache_dir(media_dir: Path) -> Path:
    return media_dir / "extract"


def samples_path(media_dir: Path) -> Path:
    return cache_dir(media_dir) / "samples.npz"


def save_samples(path: Path, s) -> None:  # type: ignore[no-untyped-def]
    """Store a ``FrameSamples`` compactly (≈ 0.5 MB per 10 min of video)."""
    n = len(s.times)
    subj = np.zeros((n, 5), dtype=np.float32)
    kinds = np.zeros(n, dtype=np.int8)
    for i, sub in enumerate(s.subjects[:n]):
        subj[i] = (sub.x, sub.y, sub.w, sub.h, sub.conf)
        kinds[i] = _KINDS.index(sub.kind) if sub.kind in _KINDS else 0
    tiny = np.stack(s.tiny[:n]).astype(np.uint8) if len(s.tiny) >= n and n else np.zeros((n, 9, 16), np.uint8)
    hists = np.asarray(s.hists[:n], dtype=np.float16) if n else np.zeros((0, 128), np.float16)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(
        tmp, version=np.int32(SAMPLES_VERSION), fps=np.float32(s.fps),
        times=np.asarray(s.times, np.float32), motion=np.asarray(s.motion[:n], np.float32),
        gdx=np.asarray(s.global_dx[:n], np.float32), gdy=np.asarray(s.global_dy[:n], np.float32),
        sharpness=np.asarray(s.sharpness[:n], np.float32), brightness=np.asarray(s.brightness[:n], np.float32),
        contrast=np.asarray(s.contrast[:n], np.float32), hists=hists, subj=subj, subj_kind=kinds, tiny=tiny,
        has_tiny=np.bool_(len(s.tiny) >= n),
    )
    os.replace(tmp, path)


def load_samples(path: Path) -> dict[str, np.ndarray] | None:
    if not path.exists():
        return None
    try:
        with np.load(path) as z:
            if int(z["version"]) != SAMPLES_VERSION:
                return None
            d = {k: z[k] for k in z.files}
    except (OSError, ValueError, KeyError):
        return None
    d["hists"] = d["hists"].astype(np.float32)
    d["subj_kind_names"] = np.asarray(_KINDS)
    return d


def ensure_samples(media_dir: Path, proxy_360: Path, progress: Callable[[float], None] | None = None) -> dict[str, np.ndarray]:
    """Load cached samples, or compute them once from the 360p proxy (older analyses)."""
    path = samples_path(media_dir)
    d = load_samples(path)
    if d is not None:
        return d
    from app.video.metrics import sample_metrics

    s = sample_metrics(proxy_360, progress=progress)
    save_samples(path, s)
    d = load_samples(path)
    if d is None:
        raise RuntimeError("could not cache analysis samples")
    return d


# ------------------------------------------------------------------ objects
def objects_path(media_dir: Path, model_tag: str) -> Path:
    return cache_dir(media_dir) / f"objects_{model_tag}.json"


def load_objects(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and "frames" in data else None


def ensure_objects(media_dir: Path, proxy_720: Path, detector, duration: float,  # type: ignore[no-untyped-def]
                   progress: Callable[[float], None] | None = None,
                   cancelled: Callable[[], bool] | None = None) -> dict:
    """Detections ``{"step", "frames": [[t, [[label, conf, cx, cy, w, h], …]], …]}`` (normalized boxes), cached."""
    import cv2

    path = objects_path(media_dir, detector.tag)
    cached = load_objects(path)
    if cached is not None:
        return cached
    cap = cv2.VideoCapture(str(proxy_720))
    if not cap.isOpened():
        raise RuntimeError("cannot open the 720p proxy")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) or int(duration * fps)
    step = max(1, int(round(OBJECT_STEP_S * fps)))
    frames: list = []
    idx = 0
    try:
        while True:
            if not cap.grab():
                break
            if idx % step == 0:
                ok, frame = cap.retrieve()
                if ok and frame is not None:
                    frames.append([round(idx / fps, 3), detector.detect(frame)])
                if progress and n_frames:
                    progress(min(1.0, idx / n_frames))
                if cancelled and cancelled():
                    raise InterruptedError("cancelled")
            idx += 1
    finally:
        cap.release()
    data = {"model": detector.tag, "step": OBJECT_STEP_S, "frames": frames}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.replace(tmp, path)
    return data
