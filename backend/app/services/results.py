"""Finished exports kept in the result folder on the server (<repo>/result by default, BS_RESULT_DIR)."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import Project, RenderJob
from app.services import storage


def base_name(project: Project | None) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", project.name if project else "beatsync").strip("_") or "beatsync"


def save_render(db: Session, r: RenderJob, path: Path) -> str | None:
    """Store an export as <project>_<YYYY-MM-DD_HH-MM-SS>.mp4 in the result folder, once per render.

    Hard link when on the same disk (no extra space). Records the name in ``r.settings["saved_as"]``;
    the caller commits. Returns the file name, or None for previews / when saving is disabled.
    """
    root = storage.result_root()
    if root is None or r.kind != "final":
        return None
    saved = (r.settings or {}).get("saved_as")
    if saved and (root / saved).exists():
        return str(saved)
    name = f"{base_name(db.get(Project, r.project_id))}_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
    dest = root / name
    i = 2
    while dest.exists():
        dest = root / f"{Path(name).stem}_{i}.mp4"
        i += 1
    storage.link_or_copy(path, dest)
    r.settings = {**(r.settings or {}), "saved_as": dest.name}
    return dest.name
