"""Storage layout. All paths are derived server-side from DB ids (never from client input).

storage/
  db/beatsync.db
  users/<uid>/projects/<pid>/media/<mid>/{original.<ext>, still.mp4 (photos), proxy_360.mp4, proxy_720.mp4, thumb.jpg, scenes/, waveform.json}
  users/<uid>/projects/<pid>/media/<mid>/extract/{samples.npz, objects_<model>.json}   (clip extractor caches)
  users/<uid>/projects/<pid>/renders/<render_id>.mp4
  users/<uid>/projects/<pid>/extract/<run_id>/<clip_id>.jpg                         (clip extractor thumbnails)
  users/<uid>/projects/<pid>/extracted_clips/<source name>/<clip>.mp4               (exported clips = their media original)
  uploads/<upload_id>/<n>.part
  tmp/<job_id>/
  logs/  run/
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from app.core.config import get_settings

_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def _check_id(x: str) -> str:
    if not _ID_RE.match(x or ""):
        raise ValueError("invalid id")
    return x


def root() -> Path:
    return get_settings().storage_dir.resolve()


def ensure_dirs() -> None:
    for sub in ("db", "users", "uploads", "tmp", "logs", "run"):
        (root() / sub).mkdir(parents=True, exist_ok=True)


def user_dir(uid: str) -> Path:
    return root() / "users" / _check_id(uid)


def project_dir(uid: str, pid: str) -> Path:
    return user_dir(uid) / "projects" / _check_id(pid)


def media_dir(uid: str, pid: str, mid: str) -> Path:
    return project_dir(uid, pid) / "media" / _check_id(mid)


def still_path(media_dir_: Path) -> Path:
    """Still video made from an uploaded photo (``app.video.still``)."""
    return media_dir_ / "still.mp4"


def render_source(m) -> Path:  # type: ignore[no-untyped-def]
    """Full-quality file a clip is exported from: the original, or the still video of a photo."""
    if (m.meta or {}).get("still"):
        return still_path(media_dir(m.user_id, m.project_id, m.id))
    return Path(m.original_path)


def renders_dir(uid: str, pid: str) -> Path:
    return project_dir(uid, pid) / "renders"


def extract_run_dir(uid: str, pid: str, run_id: str) -> Path:
    return project_dir(uid, pid) / "extract" / _check_id(run_id)


def extracted_clips_dir(uid: str, pid: str, source_stem: str) -> Path:
    """Folder of exported clips of one source video (``source_stem`` is sanitized by ``extract.export.safe_stem``)."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", source_stem or "") or source_stem.startswith("."):
        raise ValueError("invalid folder name")
    return project_dir(uid, pid) / "extracted_clips" / source_stem


def extract_save_root() -> Path | None:
    """Server folder for the clip extractor's "Save all" (BS_EXTRACT_SAVE_DIR; default <repo>/data/extracted_clips)."""
    v = (get_settings().extract_save_dir or "").strip()
    if v.lower() == "off":
        return None
    return Path(v).expanduser().resolve() if v else Path(__file__).resolve().parents[3] / "data" / "extracted_clips"


def extract_save_dir(source_stem: str) -> Path:
    """<save root>/<source stem>/ (stem sanitized like extracted_clips_dir)."""
    base = extract_save_root()
    if base is None:
        raise ValueError("saving is disabled")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", source_stem or "") or source_stem.startswith("."):
        raise ValueError("invalid folder name")
    return base / source_stem


def result_root() -> Path | None:
    """Folder that keeps a timestamped copy of every downloaded export (BS_RESULT_DIR; default <repo>/result)."""
    v = (get_settings().result_dir or "").strip()
    if v.lower() == "off":
        return None
    return Path(v).expanduser().resolve() if v else Path(__file__).resolve().parents[3] / "result"


def link_or_copy(src: Path, dest: Path) -> None:
    """Hard link (same disk: instant, no extra space), else copy via a temp file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except OSError:
        tmp = dest.with_name(dest.name + ".part")
        shutil.copyfile(src, tmp)
        tmp.replace(dest)


def save_display(p: Path) -> str:
    """Folder name shown in the UI: relative to the repo for the default location, else the configured folder's name."""
    repo = Path(__file__).resolve().parents[3]
    try:
        return str(p.relative_to(repo))
    except ValueError:
        return p.name


def upload_dir(upload_id: str) -> Path:
    return root() / "uploads" / _check_id(upload_id)


def tmp_dir(job_id: str) -> Path:
    return root() / "tmp" / _check_id(job_id)


def safe_ext(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,6}", ext) else ".bin"


def within(path: str | Path, base: Path) -> Path:
    """Resolve ``path`` and ensure it is inside ``base`` (defence in depth for file serving)."""
    p = Path(path).resolve()
    b = base.resolve()
    if p != b and b not in p.parents:
        raise PermissionError("path escapes its owner directory")
    return p


def dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for dp, _dn, fns in os.walk(path):
        for f in fns:
            try:
                total += (Path(dp) / f).stat().st_size
            except OSError:
                pass
    return total


def remove_tree(path: Path) -> None:
    within(path, root())
    shutil.rmtree(path, ignore_errors=True)


def disk_free_gb() -> float:
    return shutil.disk_usage(root()).free / 1024**3
