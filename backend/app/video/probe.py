"""FFprobe metadata extraction and media validation."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from app.core.ffmpeg import FFmpegError, ffprobe_json
from app.video.still import IMAGE_EXTS, MAX_PIXELS, MIN_SIDE, is_image_probe

VIDEO_CODECS = {
    "h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mpeg2video", "mpeg1video", "prores", "mjpeg", "dnxhd", "theora", "wmv3", "vc1", "h263",
}
AUDIO_CODECS = {
    "mp3", "mp2", "aac", "flac", "vorbis", "opus", "alac", "ac3", "eac3", "wmav2",
    "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_s16be", "pcm_u8",
}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".3gp", ".mpeg", ".mpg", ".wmv", ".ts"}
CLIP_EXTS = VIDEO_EXTS | IMAGE_EXTS  # a "video" upload may also be a photo (becomes a still clip)
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".mpeg", ".mpga", ".mp2", ".wma", ".aif", ".aiff"}

MAX_VIDEO_DURATION = 30 * 60
MAX_SOURCE_DURATION = 4 * 3600  # long source videos imported for the clip extractor
MAX_AUDIO_DURATION = 20 * 60


class MediaValidationError(ValueError):
    pass


@dataclass
class MediaInfo:
    kind: str
    duration: float
    width: int = 0
    height: int = 0
    fps: float = 0.0
    codec: str = ""
    pix_fmt: str = ""
    rotation: int = 0
    has_audio: bool = False
    audio_codec: str = ""
    sample_rate: int = 0
    channels: int = 0
    bit_rate: int = 0
    format_name: str = ""
    creation_time: str = ""  # recording timestamp from container/stream tags (duplicate detection)

    def to_dict(self) -> dict:
        return asdict(self)


def _fps(rate: str | None) -> float:
    if not rate or rate in ("0/0", "0"):
        return 0.0
    if "/" in rate:
        n, d = rate.split("/", 1)
        return float(n) / float(d) if float(d) else 0.0
    return float(rate)


def _rotation(stream: dict) -> int:
    rot = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rot = int(float(tags["rotate"]))
        except ValueError:
            rot = 0
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    return rot % 360


def probe_media(path: str | Path, expect: str, max_duration: float = MAX_VIDEO_DURATION) -> MediaInfo:
    """Probe and validate a media file. ``expect`` is ``"video"`` or ``"audio"``.

    The decision is made from the actual streams, not the extension
    (e.g. an MP3 named ``.mpeg`` is accepted as music). For ``"video"`` a still image is
    accepted too and returned with ``kind="image"`` (see ``app.video.still``).
    """
    try:
        data = ffprobe_json(path)
    except FFmpegError as e:
        raise MediaValidationError(f"Not a readable video/audio file – it may be corrupt or an unsupported format ({e})") from e
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    vids = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    try:
        duration = float(fmt.get("duration") or 0.0)
    except ValueError:
        duration = 0.0

    if expect == "video":
        if not vids:
            raise MediaValidationError("File has no video stream")
        v = vids[0]
        codec = v.get("codec_name", "")
        if is_image_probe(fmt, v):
            w, h = int(v.get("width") or 0), int(v.get("height") or 0)
            if w < MIN_SIDE or h < MIN_SIDE:
                raise MediaValidationError("Photo is too small")
            if w * h > MAX_PIXELS:
                raise MediaValidationError("Photo is too large (over 100 megapixels)")
            return MediaInfo(kind="image", duration=0.0, width=w, height=h, codec=codec, pix_fmt=v.get("pix_fmt", ""),
                             format_name=fmt.get("format_name", ""))
        if codec not in VIDEO_CODECS:
            raise MediaValidationError(f"Unsupported video codec: {codec or 'unknown'}")
        if duration <= 0:
            duration = float(v.get("duration") or 0.0)
        if duration <= 0.2:
            raise MediaValidationError("Video is empty or too short (< 0.2 s)")
        if duration > max_duration:
            raise MediaValidationError(f"Video longer than {max_duration / 60:.0f} minutes")
        rot = _rotation(v)
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        if w <= 0 or h <= 0:
            raise MediaValidationError("Video has invalid dimensions")
        if rot in (90, 270):
            w, h = h, w
        fps = _fps(v.get("avg_frame_rate")) or _fps(v.get("r_frame_rate"))
        if fps <= 0 or fps > 300:
            fps = _fps(v.get("r_frame_rate")) or 30.0
        a = auds[0] if auds else {}
        return MediaInfo(
            kind="video", duration=round(duration, 4), width=w, height=h, fps=round(fps, 3), codec=codec,
            pix_fmt=v.get("pix_fmt", ""), rotation=rot, has_audio=bool(auds), audio_codec=a.get("codec_name", ""),
            sample_rate=int(a.get("sample_rate") or 0), channels=int(a.get("channels") or 0),
            bit_rate=int(fmt.get("bit_rate") or 0), format_name=fmt.get("format_name", ""),
            creation_time=str((fmt.get("tags") or {}).get("creation_time") or (v.get("tags") or {}).get("creation_time") or "")[:40],
        )

    if expect == "audio":
        if not auds:
            raise MediaValidationError("File has no audio stream")
        a = auds[0]
        codec = a.get("codec_name", "")
        if codec not in AUDIO_CODECS:
            raise MediaValidationError(f"Unsupported audio codec: {codec or 'unknown'}")
        if duration <= 0:
            duration = float(a.get("duration") or 0.0)
        if duration < 2.0:
            raise MediaValidationError("Music track is too short (< 2 s)")
        if duration > MAX_AUDIO_DURATION:
            raise MediaValidationError("Music track longer than 20 minutes")
        return MediaInfo(
            kind="audio", duration=round(duration, 4), codec=codec, has_audio=True, audio_codec=codec,
            sample_rate=int(a.get("sample_rate") or 0), channels=int(a.get("channels") or 0),
            bit_rate=int(fmt.get("bit_rate") or 0), format_name=fmt.get("format_name", ""),
        )
    raise ValueError(f"unknown expect={expect}")
