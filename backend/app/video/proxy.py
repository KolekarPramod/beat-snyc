"""Proxy + thumbnail generation (one decode of the original produces both proxies)."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.core.ffmpeg import run_ffmpeg


def _short_side_scale(short: int) -> str:
    # scale so the *short* side equals ``short`` (portrait and landscape aware)
    return f"scale='if(gt(iw,ih),-2,{short})':'if(gt(iw,ih),{short},-2)':flags=bicubic"


def make_proxies(
    src: Path,
    out_360: Path,
    out_720: Path,
    *,
    duration: float,
    src_fps: float,
    has_audio: bool,
    progress: Callable[[float], None] | None = None,
    on_start: Callable[[int], None] | None = None,
) -> None:
    out_360.parent.mkdir(parents=True, exist_ok=True)
    fps = 30 if src_fps > 31 else max(1, round(src_fps)) if src_fps else 30
    fc = (
        f"[0:v]fps={fps},format=yuv420p,split=2[a][b];"
        f"[a]{_short_side_scale(360)}[v360];[b]{_short_side_scale(720)}[v720]"
    )
    venc = ["-c:v", "libx264", "-preset", "veryfast", "-g", "12", "-keyint_min", "12", "-sc_threshold", "0",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    aopt = ["-map", "0:a:0", "-c:a", "aac", "-b:a", "96k", "-ac", "2"] if has_audio else ["-an"]
    args = [
        "-i", str(src), "-filter_complex", fc,
        "-map", "[v360]", *venc, "-crf", "28", *aopt, str(out_360),
        "-map", "[v720]", *venc, "-crf", "24", *aopt, str(out_720),
    ]
    run_ffmpeg(args, timeout=max(120.0, duration * 20), duration=duration, progress=progress, on_start=on_start,
               check_paths=[src, out_360, out_720])


def make_thumbnail(src: Path, out: Path, at: float, width: int = 320) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    args = ["-ss", f"{max(0.0, at):.3f}", "-i", str(src), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out)]
    run_ffmpeg(args, timeout=60, check_paths=[src, out])
