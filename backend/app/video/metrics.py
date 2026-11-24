"""Frame-sampled visual metrics with OpenCV (streaming, bounded memory).

Samples ~``sample_fps`` frames/s from the (already upright) proxy and computes:
* motion   – mean optical-flow magnitude, in frame-widths per second
* global   – mean flow vector (camera motion) used for shake estimation
* sharpness – variance of the Laplacian at 320px width
* brightness / contrast – mean / std of luma
* hist     – normalized HSV histogram (8x4x4 = 128 bins)
* subjects – AI reframe subject detections (faces / people / motion / saliency)
* tiny     – 16x9 grayscale thumbnail (clip extractor duplicate matching)
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

HIST_BINS = (8, 4, 4)
TINY_SIZE = (16, 9)


@dataclass
class FrameSamples:
    fps: float
    duration: float
    times: list[float] = field(default_factory=list)
    motion: list[float] = field(default_factory=list)
    global_dx: list[float] = field(default_factory=list)
    global_dy: list[float] = field(default_factory=list)
    sharpness: list[float] = field(default_factory=list)
    brightness: list[float] = field(default_factory=list)
    contrast: list[float] = field(default_factory=list)
    hists: list[np.ndarray] = field(default_factory=list)
    subjects: list = field(default_factory=list)  # reframe.Subject per sample
    tiny: list[np.ndarray] = field(default_factory=list)  # TINY_SIZE uint8 grayscale per sample
    frames_for_thumbs: dict[int, np.ndarray] = field(default_factory=dict)


def sample_metrics(
    path: str | Path,
    sample_fps: float = 4.0,
    width: int = 320,
    thumb_times: list[float] | None = None,
    progress: Callable[[float], None] | None = None,
    detect_subjects: bool = True,
) -> FrameSamples:
    import cv2

    detector = None
    if detect_subjects:
        from app.video.reframe import SubjectDetector

        detector = SubjectDetector()

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV cannot open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = n_frames / fps if n_frames else 0.0
    step = max(1, int(round(fps / sample_fps)))
    thumb_frames = {int(round(t * fps)): i for i, t in enumerate(thumb_times or [])}
    out = FrameSamples(fps=float(fps), duration=float(duration))
    prev_small = None
    prev_t = 0.0
    idx = 0
    try:
        while True:
            ok = cap.grab()
            if not ok:
                break
            want_thumb = idx in thumb_frames
            if idx % step == 0 or want_thumb:
                ok, frame = cap.retrieve()
                if not ok or frame is None:
                    idx += 1
                    continue
                if want_thumb:
                    out.frames_for_thumbs[thumb_frames[idx]] = frame.copy()
                if idx % step == 0:
                    h, w = frame.shape[:2]
                    scale = width / float(w)
                    small = cv2.resize(frame, (width, max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
                    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                    t = idx / fps
                    out.times.append(round(t, 3))
                    out.sharpness.append(float(cv2.Laplacian(gray, cv2.CV_64F).var()))
                    out.brightness.append(float(gray.mean()))
                    out.contrast.append(float(gray.std()))
                    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
                    hist = cv2.calcHist([hsv], [0, 1, 2], None, list(HIST_BINS), [0, 180, 0, 256, 0, 256]).flatten()
                    out.hists.append((hist / (hist.sum() + 1e-9)).astype(np.float32))
                    out.tiny.append(cv2.resize(gray, TINY_SIZE, interpolation=cv2.INTER_AREA))
                    flow_small = cv2.resize(gray, (width // 2, max(2, gray.shape[0] // 2)), interpolation=cv2.INTER_AREA)
                    flow = None
                    if prev_small is not None and prev_small.shape == flow_small.shape:
                        flow = cv2.calcOpticalFlowFarneback(prev_small, flow_small, None, 0.5, 2, 13, 2, 5, 1.1, 0)
                        dt = max(1e-3, t - prev_t)
                        fw = float(flow_small.shape[1])
                        mag = np.linalg.norm(flow, axis=2)
                        out.motion.append(float(mag.mean() / fw / dt))
                        out.global_dx.append(float(flow[..., 0].mean() / fw / dt))
                        out.global_dy.append(float(flow[..., 1].mean() / fw / dt))
                    else:
                        out.motion.append(0.0)
                        out.global_dx.append(0.0)
                        out.global_dy.append(0.0)
                    if detector is not None:
                        out.subjects.append(detector.detect(small, gray, flow))
                    prev_small = flow_small
                    prev_t = t
                    if progress and n_frames:
                        progress(min(1.0, idx / n_frames))
            idx += 1
    finally:
        cap.release()
    if out.motion and len(out.motion) > 1:
        out.motion[0] = out.motion[1]
    if not out.duration and out.times:
        out.duration = out.times[-1] + 1.0 / sample_fps
    return out
