"""Photos as clips: an uploaded image becomes a short still video.

A photo is uploaded like a video clip (``kind="video"``). ``media.process`` detects it *by
content* (ffprobe sees a single-image format), applies the EXIF orientation, and encodes
``still.mp4`` (``PHOTO_SECONDS`` long, at most 4K) next to the original. From then on the
photo is an ordinary clip: proxies, analysis, generator, timeline, preview and export all use
the still video; the media meta carries ``still: true`` so the editor can treat it as one shot
(it is never repeated while other footage is left, see ``app.editor.generator``).

The EXIF reader is a tiny dependency-free parser (JPEG APP1 / PNG ``eXIf``): orientation
and the capture time (used by duplicate detection like a video's ``creation_time``).
"""
from __future__ import annotations

import struct
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from app.core.ffmpeg import run_ffmpeg

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
IMAGE_CODECS = {"mjpeg", "png", "webp", "bmp", "tiff"}
IMAGE_FORMATS = {"image2", "jpeg_pipe", "png_pipe", "webp_pipe", "bmp_pipe", "tiff_pipe"}

PHOTO_SECONDS = 10.0  # length of the still video (longest preset shot is 8 s)
PHOTO_FPS = 30
MAX_SIDE = 3840  # still video fits in 3840×3840 (4K export in any orientation)
MAX_PIXELS = 100_000_000  # refuse larger images (decompression bombs)
MIN_SIDE = 16

# EXIF orientation -> ffmpeg filters that show the image upright
_ORIENT = {
    2: ["hflip"], 3: ["hflip", "vflip"], 4: ["vflip"],
    5: ["transpose=0"], 6: ["transpose=1"], 7: ["transpose=3"], 8: ["transpose=2"],
}


def is_image_probe(fmt: dict, stream: dict) -> bool:
    """True when ffprobe describes a single still image (not a video that happens to be MJPEG)."""
    names = set(str(fmt.get("format_name") or "").split(","))
    return bool(names & IMAGE_FORMATS) and stream.get("codec_name") in IMAGE_CODECS


# ------------------------------------------------------------------ EXIF
def _tiff_tags(data: bytes) -> dict[int, object]:
    """Orientation (0x0112), DateTime (0x0132) and DateTimeOriginal (0x9003) from a TIFF/EXIF blob."""
    if len(data) < 8 or data[:2] not in (b"II", b"MM"):
        return {}
    e = "<" if data[:2] == b"II" else ">"
    out: dict[int, object] = {}

    def ifd(off: int, want: set[int], depth: int = 0) -> None:
        if depth > 2 or off <= 0 or off + 2 > len(data):
            return
        (n,) = struct.unpack_from(e + "H", data, off)
        for i in range(min(n, 512)):
            p = off + 2 + 12 * i
            if p + 12 > len(data):
                return
            tag, typ, count = struct.unpack_from(e + "HHI", data, p)
            if tag == 0x8769:  # Exif sub-IFD
                (sub,) = struct.unpack_from(e + "I", data, p + 8)
                ifd(sub, {0x9003}, depth + 1)
            elif tag in want:
                if typ == 3 and count >= 1:  # SHORT
                    (out[tag],) = struct.unpack_from(e + "H", data, p + 8)
                elif typ == 2 and 0 < count < 64:  # ASCII
                    vo = p + 8 if count <= 4 else struct.unpack_from(e + "I", data, p + 8)[0]
                    if vo + count <= len(data):
                        out[tag] = data[vo : vo + count].split(b"\0", 1)[0].decode("ascii", "replace")

    try:
        (first,) = struct.unpack_from(e + "I", data, 4)
        ifd(first, {0x0112, 0x0132})
    except struct.error:
        pass
    return out


def _exif_blob(path: Path) -> bytes:
    with open(path, "rb") as fh:
        head = fh.read(512 * 1024)
    if head[:2] == b"\xff\xd8":  # JPEG: walk the markers up to the image data
        i = 2
        while i + 4 <= len(head) and head[i] == 0xFF:
            marker = head[i + 1]
            if marker in (0xD9, 0xDA):
                break
            (ln,) = struct.unpack_from(">H", head, i + 2)
            if marker == 0xE1 and head[i + 4 : i + 10] == b"Exif\0\0":
                return head[i + 10 : i + 2 + ln]
            i += 2 + ln
    elif head[:8] == b"\x89PNG\r\n\x1a\n":
        i = 8
        while i + 8 <= len(head):
            ln, typ = struct.unpack_from(">I4s", head, i)
            if typ == b"eXIf":
                return head[i + 8 : i + 8 + ln]
            if typ == b"IDAT":
                break
            i += 12 + ln
    elif head[:4] in (b"II*\0", b"MM\0*"):
        return head
    return b""


def read_exif(path: str | Path) -> tuple[int, str]:
    """(orientation 1–8, capture time as ISO text or "") – best effort, never raises."""
    try:
        tags = _tiff_tags(_exif_blob(Path(path)))
    except (OSError, struct.error, ValueError):
        return 1, ""
    orient = tags.get(0x0112)
    orient = int(orient) if isinstance(orient, int) and 1 <= orient <= 8 else 1
    created = ""
    raw = tags.get(0x9003) or tags.get(0x0132)
    if isinstance(raw, str):
        try:
            created = datetime.strptime(raw.strip(), "%Y:%m:%d %H:%M:%S").isoformat()
        except ValueError:
            created = ""
    return orient, created


# ------------------------------------------------------------------ still video
def upright_size(width: int, height: int, orientation: int) -> tuple[int, int]:
    return (height, width) if orientation in (5, 6, 7, 8) else (width, height)


def make_still_video(
    src: Path,
    out: Path,
    *,
    orientation: int = 1,
    seconds: float = PHOTO_SECONDS,
    on_start: Callable[[int], None] | None = None,
) -> None:
    """Encode an upright, even-sized (≤ ``MAX_SIDE``) constant still video of ``seconds``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = [
        *_ORIENT.get(orientation, []),
        f"scale='min({MAX_SIDE},iw)':'min({MAX_SIDE},ih)':force_original_aspect_ratio=decrease:flags=lanczos",
        "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "setsar=1",
        "format=yuv420p",
    ]
    args = [
        "-loop", "1", "-framerate", str(PHOTO_FPS), "-i", str(src), "-t", f"{seconds:.3f}",
        "-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "16",
        "-g", str(PHOTO_FPS), "-r", str(PHOTO_FPS), "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", str(out),
    ]
    run_ffmpeg(args, timeout=300, duration=seconds, on_start=on_start, check_paths=[src, out])
