"""Housekeeping: temp dirs, expired uploads, orphaned files, storage accounting.

Only ever deletes inside the storage root, and only things that are provably
unreferenced (finished jobs, expired sessions, ids missing from the DB) and old.
Filesystem work is never done inside a DB transaction (keeps the SQLite lock short).
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from sqlalchemy import select

from app.core.db import session_scope
from app.models import ExtractionRun, Job, MediaFile, Project, UploadSession, User
from app.models.base import utcnow
from app.services import storage

log = logging.getLogger(__name__)
TERMINAL = ("succeeded", "failed", "cancelled")


def _age(p: Path, now: float) -> float:
    try:
        return now - p.stat().st_mtime
    except OSError:
        return 0.0


def run_janitor(orphan_age_s: float = 24 * 3600, tmp_age_s: float = 600) -> dict:
    stats = {"tmp_removed": 0, "uploads_expired": 0, "orphans_removed": 0}
    now = time.time()
    root = storage.root()

    # 1) temp dirs of finished (or unknown) jobs
    tmp_root = root / "tmp"
    dirs = [d for d in tmp_root.iterdir() if d.is_dir()] if tmp_root.exists() else []
    with session_scope() as db:
        status = {j.id: j.status for j in db.scalars(select(Job).where(Job.id.in_([d.name for d in dirs]))).all()} if dirs else {}
    for d in dirs:
        st = status.get(d.name)
        if (st is None or st in TERMINAL) and _age(d, now) > tmp_age_s:
            storage.remove_tree(d)
            stats["tmp_removed"] += 1

    # 2) expired upload sessions (mark in DB first, delete chunks afterwards)
    with session_scope() as db:
        expired = db.scalars(select(UploadSession).where(UploadSession.status == "active", UploadSession.expires_at < utcnow())).all()
        expired_ids = [u.id for u in expired]
        for up in expired:
            up.status = "expired"
        known_uploads = set(db.scalars(select(UploadSession.id).where(UploadSession.status.in_(["active", "assembling"]))).all())
    for uid in expired_ids:
        storage.remove_tree(storage.upload_dir(uid))
        stats["uploads_expired"] += 1
    up_root = root / "uploads"
    if up_root.exists():
        for d in up_root.iterdir():
            if d.is_dir() and d.name not in known_uploads and _age(d, now) > orphan_age_s:
                storage.remove_tree(d)
                stats["orphans_removed"] += 1

    # 3) orphaned user / project / media directories (ids not present in DB)
    with session_scope() as db:
        project_ids = set(db.scalars(select(Project.id)).all())
        media_ids = set(db.scalars(select(MediaFile.id)).all())
        user_ids = set(db.scalars(select(User.id)).all())
        run_ids = set(db.scalars(select(ExtractionRun.id)).all())
    users_root = root / "users"
    if users_root.exists():
        for ud in users_root.iterdir():
            if not ud.is_dir():
                continue
            if ud.name not in user_ids:
                if _age(ud, now) > orphan_age_s:
                    storage.remove_tree(ud)
                    stats["orphans_removed"] += 1
                continue
            for pd in (ud / "projects").glob("*") if (ud / "projects").exists() else []:
                if pd.name not in project_ids:
                    if _age(pd, now) > orphan_age_s:
                        storage.remove_tree(pd)
                        stats["orphans_removed"] += 1
                    continue
                for md in (pd / "media").glob("*") if (pd / "media").exists() else []:
                    if md.name not in media_ids and _age(md, now) > orphan_age_s:
                        storage.remove_tree(md)
                        stats["orphans_removed"] += 1
                for rd in (pd / "extract").glob("*") if (pd / "extract").exists() else []:  # clip extractor thumbnails
                    if rd.is_dir() and rd.name not in run_ids and _age(rd, now) > orphan_age_s:
                        storage.remove_tree(rd)
                        stats["orphans_removed"] += 1

    # 4) storage accounting (sizes computed first, then one short write)
    sizes = {uid: storage.dir_size(storage.user_dir(uid)) for uid in user_ids}
    with session_scope() as db:
        for u in db.scalars(select(User)).all():
            if u.id in sizes:
                u.storage_used_bytes = sizes[u.id]
    log.info("janitor: %s", stats)
    return stats
