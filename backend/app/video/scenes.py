"""Scene boundary detection with PySceneDetect (run on the 360p proxy)."""
from __future__ import annotations

from pathlib import Path


def detect_scenes(path: str | Path, duration: float, threshold: float = 27.0, min_scene_len_s: float = 0.4) -> list[tuple[float, float]]:
    from scenedetect import ContentDetector, open_video
    from scenedetect.scene_manager import SceneManager

    video = open_video(str(path), backend="opencv")
    fps = float(video.frame_rate or 30.0)
    sm = SceneManager()
    sm.add_detector(ContentDetector(threshold=threshold, min_scene_len=max(2, int(min_scene_len_s * fps))))
    sm.auto_downscale = True
    sm.detect_scenes(video=video, show_progress=False)
    scenes = [(s.get_seconds(), e.get_seconds()) for s, e in sm.get_scene_list(start_in_scene=True)]
    if not scenes:
        return [(0.0, round(duration, 4))]
    out = [(round(float(a), 4), round(float(b), 4)) for a, b in scenes if b - a > 0.05]
    if out:
        out[-1] = (out[-1][0], round(max(out[-1][1], duration), 4)) if duration - out[-1][1] < 0.5 else out[-1]
    return out or [(0.0, round(duration, 4))]
