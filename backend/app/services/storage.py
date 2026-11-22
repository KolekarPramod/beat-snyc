"""Storage layout. All paths are derived server-side from DB ids (never from client input).

storage/
  db/beatsync.db
  users/<uid>/projects/<pid>/media/<mid>/{original.<ext>, proxy_360.mp4, proxy_720.mp4, thumb.jpg, scenes/, waveform.json}
  users/<uid>/projects/<pid>/renders/<render_id>.mp4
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


def renders_dir(uid: str, pid: str) -> Path:
    return project_dir(uid, pid) / "renders"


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
