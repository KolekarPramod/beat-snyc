"""Video analysis engine entry point (pure; no DB / HTTP).

Runs on the low-res proxy (never decodes the 4K/1080p original again).
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.video.activity import clip_activity
from app.video.metrics import sample_metrics
from app.video.reframe import build_track
from app.video.scenes import detect_scenes
from app.video.segments import CURVE_RATE, build_segments


def analyze_video(
    proxy_path: str | Path,
    duration: float,
    thumbs_dir: Path | None = None,
    progress: Callable[[float], None] | None = None,
    samples_path: Path | None = None,
) -> dict:
    import cv2

    def p(x: float) -> None:
        if progress:
            progress(x)

    p(0.02)
    scenes = detect_scenes(proxy_path, duration)
    p(0.35)
    mids = [(a + b) / 2 for a, b in scenes]
    samples = sample_metrics(proxy_path, thumb_times=mids, progress=lambda x: p(0.35 + 0.55 * x))
    segs = build_segments(scenes, samples)
    if samples_path is not None:  # dense per-sample signals, reused by the clip extractor (no second decode)
        from app.extract.features import save_samples

        save_samples(samples_path, samples)
    # AI auto reframe: smoothed subject path per scene
    subject = build_track(samples.times, samples.subjects, scenes, float(duration))
    for seg, st in zip(segs, subject["scenes"]):
        seg["subject"] = {k: st[k] for k in ("subject_conf", "face_ratio", "person_ratio", "x", "y")}
    p(0.93)
    # clip audio activity (silence removal, highlight detection)
    activity = clip_activity(proxy_path, float(duration))
    if thumbs_dir is not None:
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        for i, seg in enumerate(segs):
            frame = samples.frames_for_thumbs.get(i)
            if frame is None:
                continue
            h, w = frame.shape[:2]
            tw = 320
            small = cv2.resize(frame, (tw, max(2, int(h * tw / w))), interpolation=cv2.INTER_AREA)
            name = f"scene_{i:03d}.jpg"
            cv2.imwrite(str(thumbs_dir / name), small, [cv2.IMWRITE_JPEG_QUALITY, 80])
            seg["thumb"] = name
    usable = sum(s["duration"] for s in segs if not s["flags"]["blurry"] and not s["flags"]["dark"])
    p(1.0)
    return {
        "duration": round(float(duration), 4),
        "analysis_fps": round(samples.fps, 3),
        "curve_rate": CURVE_RATE,
        "scenes": segs,
        "subject": {k: subject[k] for k in ("t", "x", "y", "summary")},
        "audio_activity": activity,
        "summary": {
            "scene_count": len(segs),
            "motion_mean": round(sum(s["motion_mean"] * s["duration"] for s in segs) / max(1e-6, sum(s["duration"] for s in segs)), 5),
            "quality_mean": round(sum(s["quality"] for s in segs) / max(1, len(segs)), 4),
            "usable_seconds": round(usable, 3),
            "flags": {k: sum(1 for s in segs if s["flags"][k]) for k in ("blurry", "dark", "shaky")},
            "subject_conf": subject["summary"]["subject_conf"],
            "face_ratio": subject["summary"]["face_ratio"],
            "silent_ratio": activity["silent_ratio"] if activity else None,
        },
    }
