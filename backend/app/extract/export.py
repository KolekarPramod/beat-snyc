"""Export an extracted clip from the untouched original: frame-accurate, native resolution / fps.

Stream copy can only cut on keyframes (often seconds apart in camera files), so the clip is
re-encoded at high quality: NVENC when available (CQ 17), otherwise x264 CRF 16 – visually
lossless for editing. 10-bit sources stay 10-bit (HEVC Main10). The original file is only read.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from app.core.ffmpeg import run_ffmpeg

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_stem(filename: str) -> str:
    stem = Path(filename or "source").stem
    stem = _SAFE.sub("_", stem).strip("._-")[:60]
    return stem or "source"


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(int(t), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m:02d}m{s:02d}s"


def clip_filename(source_name: str, rank: int, start: float, end: float) -> str:
    return f"{safe_stem(source_name)}_clip{rank:03d}_{_ts(start)}-{_ts(end)}.mp4"


def codec_args(encoder: str, ten_bit: bool, fps: float) -> list[str]:
    gop = str(max(1, int(round(fps or 30))))
    if ten_bit:
        if encoder == "nvenc":
            return ["-c:v", "hevc_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "18", "-b:v", "0", "-profile:v", "main10",
                    "-pix_fmt", "p010le", "-tag:v", "hvc1", "-g", gop]
        return ["-c:v", "libx265", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1",
                "-x265-params", f"log-level=error:keyint={gop}"]
    if encoder == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "17", "-b:v", "0", "-maxrate", "150M",
                "-bufsize", "300M", "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop]


def export_clip(src: Path, out: Path, *, start: float, end: float, fps: float, pix_fmt: str, has_audio: bool,
                encoder: str, progress: Callable[[float], None] | None = None,
                on_start: Callable[[int], None] | None = None) -> None:
    """Cut [start, end) of ``src`` into ``out`` (``encoder``: "nvenc" | "cpu")."""
    dur = max(0.05, end - start)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    ten_bit = "10" in (pix_fmt or "") or "12" in (pix_fmt or "")
    vf = f"fps={fps:.6f}" if fps and fps > 0 else "null"  # pin the source frame rate (constant-frame-rate output)
    args = ["-ss", f"{start:.6f}", "-i", str(src), "-t", f"{dur:.6f}", "-map", "0:v:0"]
    if has_audio:
        args += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "256k"]
    else:
        args += ["-an"]
    args += ["-vf", vf, *codec_args(encoder, ten_bit, fps), "-map_metadata", "-1", "-movflags", "+faststart",
             "-avoid_negative_ts", "make_zero", str(tmp)]
    try:
        run_ffmpeg(args, timeout=max(120.0, dur * 30), duration=dur, progress=progress, on_start=on_start,
                   check_paths=[src, tmp])
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
