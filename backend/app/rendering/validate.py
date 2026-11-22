"""Output validation with ffprobe."""
from __future__ import annotations

from pathlib import Path

from app.core.ffmpeg import ffprobe_json


class RenderValidationError(RuntimeError):
    pass


def _fps(rate: str) -> float:
    n, _, d = rate.partition("/")
    return float(n) / float(d or 1) if float(d or 1) else 0.0


def validate_output(path: Path, *, width: int, height: int, fps: int, codec: str, frames: int, expect_audio: bool) -> dict:
    if not path.exists() or path.stat().st_size == 0:
        raise RenderValidationError("Render produced no output file")
    data = ffprobe_json(path)
    vs = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    aus = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not vs:
        raise RenderValidationError("Output has no video stream")
    v = vs[0]
    want_codec = "hevc" if codec == "h265" else "h264"
    problems = []
    if (int(v.get("width", 0)), int(v.get("height", 0))) != (width, height):
        problems.append(f"resolution {v.get('width')}x{v.get('height')} != {width}x{height}")
    if v.get("codec_name") != want_codec:
        problems.append(f"codec {v.get('codec_name')} != {want_codec}")
    got_fps = _fps(v.get("r_frame_rate") or "0/1")
    avg_fps = _fps(v.get("avg_frame_rate") or "0/1")
    if abs(got_fps - fps) > 0.01 or (avg_fps and abs(avg_fps - fps) > 0.05):
        problems.append(f"fps {got_fps:.3f} (avg {avg_fps:.3f}) != {fps}")
    nb = int(v.get("nb_frames") or 0)
    if nb and abs(nb - frames) > 1:
        problems.append(f"frame count {nb} != {frames}")
    if expect_audio and not aus:
        problems.append("missing audio stream")
    dur = float(data.get("format", {}).get("duration") or 0.0)
    if abs(dur - frames / fps) > max(2.0 / fps, 0.1):
        problems.append(f"duration {dur:.3f}s != {frames / fps:.3f}s")
    if problems:
        raise RenderValidationError("Output validation failed: " + "; ".join(problems))
    return {
        "width": int(v["width"]), "height": int(v["height"]), "codec": v.get("codec_name"), "fps": round(got_fps, 3),
        "frames": nb, "duration": round(dur, 4), "has_audio": bool(aus), "bit_rate": int(data.get("format", {}).get("bit_rate") or 0),
        "pix_fmt": v.get("pix_fmt"), "size_bytes": path.stat().st_size,
    }
