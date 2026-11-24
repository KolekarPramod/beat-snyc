"""Music import from YouTube with yt-dlp (audio stream only, no re-encode).

yt-dlp runs as a child process (``python -m yt_dlp``, argument list, never a shell) with a time
limit, a size limit and a duration filter. Only YouTube links are accepted; playlists are never
expanded. The downloaded file is then validated and analysed like an uploaded music track.
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.core.config import get_settings

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PROGRESS = re.compile(r"^\[download\]\s+([\d.]+)%")


class YouTubeError(Exception):
    """User-facing error (never contains server paths)."""


@dataclass
class Download:
    path: Path
    title: str
    duration: float
    video_id: str


def video_id(url: str) -> str:
    """The 11-character video id of a YouTube watch / share / shorts / music link (raises YouTubeError)."""
    u = (url or "").strip()
    if len(u) > 500:
        raise YouTubeError("The link is too long")
    if "://" not in u:
        u = "https://" + u
    p = urlparse(u)
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or host not in HOSTS:
        raise YouTubeError("Paste a YouTube link (youtube.com or youtu.be)")
    vid = ""
    if host.endswith("youtu.be"):
        vid = p.path.strip("/").split("/")[0]
    elif p.path == "/watch":
        vid = (parse_qs(p.query).get("v") or [""])[0]
    else:
        m = re.match(r"^/(shorts|live|embed|v)/([^/?#]+)", p.path)
        vid = m.group(2) if m else ""
    if not _ID.match(vid):
        raise YouTubeError("This is not a link to a single YouTube video")
    return vid


def canonical_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def js_runtime() -> str | None:
    """--js-runtimes value: BS_YTDLP_JS_RUNTIME, else deno / node on PATH, else the newest nvm node."""
    v = (get_settings().ytdlp_js_runtime or "").strip()
    if v.lower() == "none":
        return None
    if v:
        return v
    for name in ("deno", "node"):
        p = shutil.which(name)
        if p:
            return f"{name}:{p}"
    nvm = sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/node")))
    return f"node:{nvm[-1]}" if nvm else None


def available() -> bool:
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        return False
    return get_settings().youtube_import


def _error_message(lines: list[str]) -> str:
    text = "\n".join(lines)
    low = text.lower()
    if "private video" in low or "sign in to confirm your age" in low or "age-restricted" in low:
        return "This video is private or age-restricted and cannot be imported"
    if "unavailable" in low or "not available" in low or "has been removed" in low or "does not exist" in low:
        return "This video is unavailable"
    if "sign in to confirm" in low or "429" in low or "too many requests" in low:
        return "YouTube is blocking downloads from this server right now – try again later or upload the song as a file"
    if "is live" in low or "live event" in low:
        return "Live streams cannot be imported"
    if "max-filesize" in low or "larger than max-filesize" in low:
        return "The audio is too large"
    if "unable to download" in low or "getaddrinfo" in low or "timed out" in low or "network" in low:
        return "Could not reach YouTube from the server – check its internet connection"
    err = [ln for ln in lines if ln.startswith("ERROR:")]
    if err:  # yt-dlp's own message, without anything path-like
        msg = re.sub(r"(/[^\s]+)+", "…", err[-1][6:].strip())
        return f"YouTube import failed: {msg[:300]}"
    return "YouTube import failed"


def download_audio(url: str, out_dir: Path, *, progress: Callable[[float, str], None] | None = None,
                   on_start: Callable[[int], None] | None = None, cancelled: Callable[[], bool] | None = None) -> Download:
    """Download the best audio-only stream of one YouTube video into ``out_dir/original.<ext>``."""
    s = get_settings()
    vid = video_id(url)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("original.*"):
        old.unlink(missing_ok=True)
    max_s = int(s.youtube_max_minutes * 60)
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings", "--newline", "--progress",
           "--no-simulate", "--no-mtime", "--no-cache-dir",
           "-f", "bestaudio[ext=m4a]/bestaudio[acodec=opus]/bestaudio",
           "--match-filter", f"duration <= {max_s} & !is_live",
           "--max-filesize", f"{int(s.youtube_max_mb)}M",
           "--socket-timeout", "30", "--retries", "3",
           "-o", str(out_dir / "original.%(ext)s"),
           "--print", "before_dl:BSMETA\t%(id)s\t%(duration)s\t%(title)s",
           "--print", "after_move:BSFILE\t%(filepath)s"]
    rt = js_runtime()
    if rt:
        cmd += ["--js-runtimes", rt]
    cmd += ["--", canonical_url(vid)]
    env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, errors="replace", start_new_session=True, env=env)
    if on_start:
        on_start(proc.pid)
    t0 = time.monotonic()
    lines: list[str] = []
    title, duration, path = "", 0.0, None
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            lines = (lines + [line])[-40:]
            if line.startswith("BSMETA\t"):
                parts = line.split("\t", 3)
                try:
                    duration = float(parts[2])
                except (ValueError, IndexError):
                    duration = 0.0
                title = parts[3] if len(parts) > 3 else ""
            elif line.startswith("BSFILE\t"):
                path = Path(line.split("\t", 1)[1])
            else:
                m = _PROGRESS.match(line)
                if m and progress:
                    progress(min(1.0, float(m.group(1)) / 100), "Downloading audio")
            if (cancelled and cancelled()) or time.monotonic() - t0 > s.youtube_timeout_s:
                _kill(proc)
                if cancelled and cancelled():
                    raise InterruptedError("cancelled")
                raise YouTubeError("The download took too long")
        rc = proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            _kill(proc)
    if rc != 0:
        raise YouTubeError(_error_message(lines))
    if path is None:
        if any("does not pass filter" in ln for ln in lines):
            if any("is_live" in ln and "live" in ln.lower() for ln in lines) and duration <= max_s:
                raise YouTubeError("Live streams cannot be imported")
            raise YouTubeError(f"The video is longer than {s.youtube_max_minutes} minutes")
        if any("max-filesize" in ln or "File is larger" in ln for ln in lines):
            raise YouTubeError("The audio is too large")
        raise YouTubeError(_error_message(lines))
    path = path.resolve()
    if path.parent != out_dir.resolve() or not path.exists():
        raise YouTubeError("YouTube import failed")
    return Download(path=path, title=title.strip() or vid, duration=duration, video_id=vid)


def _kill(proc: subprocess.Popen) -> None:  # type: ignore[type-arg]
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def display_name(title: str, ext: str) -> str:
    """File name shown in the app (title, no path characters)."""
    t = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", title)).strip(" .") or "YouTube audio"
    return f"{t[:150]}{ext}"
