"""FFmpeg command construction for render pieces, source audio and final mux."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.rendering.planner import Piece, Source


@dataclass(frozen=True)
class EncodeSettings:
    width: int
    height: int
    fps: int
    codec: str  # h264 | h265
    encoder: str  # libx264 | libx265 | h264_nvenc | hevc_nvenc
    fit: str = "blur"
    quality: str = "final"  # final | preview
    threads: int = 8

    def signature(self) -> str:
        return f"{self.width}x{self.height}@{self.fps}:{self.codec}:{self.encoder}:{self.fit}:{self.quality}"


def video_codec_args(s: EncodeSettings) -> list[str]:
    gop = str(s.fps * 2)
    color = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    final = s.quality == "final"
    if s.encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "medium" if final else "veryfast", "-crf", "18" if final else "26",
                "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop, "-threads", str(s.threads), *color]
    if s.encoder == "libx265":
        return ["-c:v", "libx265", "-preset", "medium" if final else "veryfast", "-crf", "20" if final else "28",
                "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-x265-params", f"log-level=error:keyint={gop}:pools={s.threads}", *color]
    if s.encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5" if final else "p2", "-rc", "vbr", "-cq", "19" if final else "27",
                "-b:v", "0", "-maxrate", "120M" if final else "8M", "-bufsize", "240M" if final else "16M",
                "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop, *color]
    if s.encoder == "hevc_nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p5" if final else "p2", "-rc", "vbr", "-cq", "21" if final else "29",
                "-b:v", "0", "-maxrate", "100M" if final else "8M", "-bufsize", "200M" if final else "16M",
                "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-g", gop, *color]
    raise ValueError(f"unknown encoder {s.encoder}")


def _fit_chain(inp: str, out: str, s: EncodeSettings, tag: str, src: Source | None = None) -> str:
    W, H = s.width, s.height
    fit = (src.fit if src is not None and src.fit else s.fit) or "blur"
    if fit == "smart":
        from app.video.reframe import crop_filter

        path = (src.path if src is not None and src.path else [[0.0, 0.5, 0.5]])
        zoom = src.zoom if src is not None else 1.0
        return f"[{inp}]{crop_filter(path, W, H, zoom)},scale={W}:{H}:flags=lanczos:out_range=tv,setsar=1[{out}]"
    if fit == "crop":
        return (f"[{inp}]scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos:out_range=tv,"
                f"crop={W}:{H},setsar=1[{out}]")
    if fit == "pad":
        return (f"[{inp}]scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos:out_range=tv,"
                f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[{out}]")
    bw, bh = max(2, W // 8 // 2 * 2), max(2, H // 8 // 2 * 2)
    return (
        f"[{inp}]split=2[{tag}bg][{tag}fg];"
        f"[{tag}bg]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=10:2,"
        f"scale={W}:{H}:flags=bilinear:out_range=tv,setsar=1[{tag}bgs];"
        f"[{tag}fg]scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos:out_range=tv,setsar=1[{tag}fgs];"
        f"[{tag}bgs][{tag}fgs]overlay=(W-w)/2:(H-h)/2[{out}]"
    )


def _source_chain(input_idx: int, src: Source, frames: int, s: EncodeSettings, tag: str) -> str:
    hold = frames / s.fps + 1.0
    pre = (f"[{input_idx}:v]setpts=(PTS-STARTPTS)/{src.speed:.6f},fps={s.fps},"
           f"tpad=stop_mode=clone:stop_duration={hold:.3f}[{tag}raw]")
    return pre + ";" + _fit_chain(f"{tag}raw", f"{tag}fit", s, tag, src)


def _input_args(path: Path, src: Source, frames: int, fps: int) -> list[str]:
    span = frames / fps * src.speed + 0.5
    return ["-ss", f"{max(0.0, src.src_in):.6f}", "-t", f"{span:.6f}", "-i", str(path)]


def piece_command(piece: Piece, paths: dict[str, Path], s: EncodeSettings, out: Path) -> list[str]:
    args: list[str] = []
    if piece.kind == "xfade":
        assert piece.b is not None
        args += _input_args(paths[piece.a.media_id], piece.a, piece.frames, s.fps)
        args += _input_args(paths[piece.b.media_id], piece.b, piece.frames, s.fps)
        d = piece.frames / s.fps
        fc = ";".join([
            _source_chain(0, piece.a, piece.frames, s, "a"),
            _source_chain(1, piece.b, piece.frames, s, "b"),
            f"[afit]format=yuv420p,settb=AVTB[ax];[bfit]format=yuv420p,settb=AVTB[bx];"
            f"[ax][bx]xfade=transition=fade:duration={d:.6f}:offset=0,format=yuv420p[v]",
        ])
    else:
        args += _input_args(paths[piece.a.media_id], piece.a, piece.frames, s.fps)
        fades = []
        if piece.fade_in:
            color, n = piece.fade_in
            fades.append(f"fade=t=in:s=0:n={n}:color={color}")
        if piece.fade_out:
            color, n = piece.fade_out
            fades.append(f"fade=t=out:s={max(0, piece.frames - n)}:n={n}:color={color}")
        tail = ("," + ",".join(fades)) if fades else ""
        fc = _source_chain(0, piece.a, piece.frames, s, "a") + f";[afit]format=yuv420p{tail}[v]"
    args += ["-filter_complex", fc, "-map", "[v]", "-an", "-frames:v", str(piece.frames), "-r", str(s.fps),
             *video_codec_args(s), "-video_track_timescale", str(s.fps * 1000), str(out)]
    return args


def atempo_chain(speed: float) -> str:
    parts = []
    s = speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.6f}")
    return ",".join(parts)


def source_audio_command(path: Path | None, src_in: float, speed: float, seconds: float, out: Path) -> list[str]:
    if path is None:
        return ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{seconds:.6f}", "-c:a", "pcm_s16le", str(out)]
    span = seconds * speed + 0.3
    af = f"{atempo_chain(speed)},aresample=48000,apad,atrim=0:{seconds:.6f},asetpts=N/SR/TB"
    return ["-ss", f"{src_in:.6f}", "-t", f"{span:.6f}", "-i", str(path), "-vn", "-af", af,
            "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(out)]


def mux_command(video_list: Path, music: Path | None, source_audio: Path | None, out: Path, *, duration: float,
                music_offset: float, gain: float, mix: float, outro_fade: float, loop: bool = False) -> list[str]:
    """``loop``: repeat the whole song under a longer edit; ``music_offset`` then only skips the
    start of the first pass (timeline t plays song position (t + offset) mod song length)."""
    args = ["-f", "concat", "-safe", "0", "-i", str(video_list)]
    filters = []
    n = 1
    music_idx = src_idx = None
    music_pre = ""
    if music is not None:
        if loop:
            args += ["-stream_loop", "-1"]
            if music_offset > 0:
                music_pre = f"atrim=start={music_offset:.6f},asetpts=PTS-STARTPTS,"
        elif music_offset > 0:
            args += ["-ss", f"{music_offset:.6f}"]
        args += ["-i", str(music)]
        music_idx = n
        n += 1
    if source_audio is not None and mix > 0:
        args += ["-i", str(source_audio)]
        src_idx = n
        n += 1
    fade = f",afade=t=out:st={max(0.0, duration - outro_fade):.6f}:d={outro_fade:.6f}" if outro_fade > 0 else ""
    if music_idx is not None and src_idx is not None:
        filters.append(f"[{music_idx}:a]{music_pre}aresample=48000,volume={gain * (1 - mix):.4f},apad[m]")
        filters.append(f"[{src_idx}:a]aresample=48000,volume={mix:.4f},apad[s]")
        filters.append(f"[m][s]amix=inputs=2:duration=first:dropout_transition=0,volume=2,atrim=0:{duration:.6f}{fade}[aout]")
    elif music_idx is not None:
        filters.append(f"[{music_idx}:a]{music_pre}aresample=48000,volume={gain:.4f},apad,atrim=0:{duration:.6f}{fade}[aout]")
    elif src_idx is not None:
        filters.append(f"[{src_idx}:a]aresample=48000,apad,atrim=0:{duration:.6f}{fade}[aout]")
    if filters:
        args += ["-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[aout]", "-c:a", "aac", "-b:a", "320k", "-ac", "2"]
    else:
        args += ["-map", "0:v"]
    args += ["-c:v", "copy", "-t", f"{duration:.6f}", "-movflags", "+faststart", str(out)]
    return args
