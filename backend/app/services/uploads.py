"""Chunked, resumable uploads (quota checked; assembled server-side)."""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.jobs import queue
from app.models import AudioAnalysis, MediaFile, Project, UploadSession, User
from app.models.base import new_id, utcnow
from app.services import storage
from app.video.probe import AUDIO_EXTS, CLIP_EXTS, VIDEO_EXTS


class UploadError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


_usage_cache: dict[str, tuple[float, int]] = {}


def disk_usage_bytes(user_id: str, max_age: float = 20.0) -> int:
    """Bytes stored for a user (cached briefly). Never call inside a DB transaction – it walks the filesystem."""
    hit = _usage_cache.get(user_id)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    used = storage.dir_size(storage.user_dir(user_id))
    _usage_cache[user_id] = (time.time(), used)
    return used


def pending_upload_bytes(db: Session, user: User) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(UploadSession.size_bytes), 0)).where(
        UploadSession.user_id == user.id, UploadSession.status == "active")) or 0)


def init_upload(db: Session, user: User, project: Project, *, filename: str, size: int, kind: str, client_key: str = "",
                disk_used: int = 0, role: str = "clip") -> UploadSession:
    s = get_settings()
    filename = os.path.basename(filename or "").strip()[:200] or "upload"
    ext = storage.safe_ext(filename)
    if role not in ("clip", "source"):
        raise UploadError("role must be 'clip' or 'source'")
    if role == "source" and (kind != "video" or ext not in VIDEO_EXTS):
        raise UploadError(f"Clip extractor sources must be videos. Allowed: {', '.join(sorted(VIDEO_EXTS))}")
    if kind == "video" and ext not in CLIP_EXTS:
        raise UploadError(f"Unsupported video/photo file type '{ext}'. Allowed: {', '.join(sorted(CLIP_EXTS))}")
    if kind == "audio" and ext not in AUDIO_EXTS:
        raise UploadError(f"Unsupported music file type '{ext}'. Allowed: {', '.join(sorted(AUDIO_EXTS))}")
    if kind not in ("video", "audio"):
        raise UploadError("kind must be 'video' or 'audio'")
    if size <= 0:
        raise UploadError("File is empty")
    limit = s.max_source_upload_bytes if role == "source" else s.max_upload_bytes
    if size > limit:
        raise UploadError(f"File exceeds the {limit / 1024**3:.1f} GB limit", 413)
    if client_key:
        existing = db.scalars(select(UploadSession).where(
            UploadSession.user_id == user.id, UploadSession.project_id == project.id, UploadSession.client_key == client_key[:512],
            UploadSession.status == "active", UploadSession.size_bytes == size, UploadSession.role == role)).first()
        if existing:
            existing.expires_at = utcnow() + timedelta(hours=s.upload_expiry_hours)
            return existing
    if kind == "video":
        cap = s.max_sources_per_project if role == "source" else s.max_clips_per_project
        if role == "source":
            n = db.scalar(select(func.count()).select_from(MediaFile).where(
                MediaFile.project_id == project.id, MediaFile.kind == "video", MediaFile.role == role)) or 0
        else:  # clips exported by the extractor do not use up the upload allowance
            from app.services.projects import clip_count
            n = clip_count(db, project.id, extracted=False)
        pending = db.scalar(select(func.count()).select_from(UploadSession).where(
            UploadSession.project_id == project.id, UploadSession.kind == "video", UploadSession.role == role,
            UploadSession.status == "active")) or 0
        if n + pending >= cap:
            raise UploadError(f"A project can hold at most {cap} {'source videos' if role == 'source' else 'clips'}")
    if disk_used + pending_upload_bytes(db, user) + size > user.storage_quota_bytes:
        raise UploadError("Storage quota exceeded – delete old projects or ask the admin for more space", 413)
    chunk = s.chunk_size
    up = UploadSession(
        id=new_id(), user_id=user.id, project_id=project.id, kind=kind, filename=filename, size_bytes=size, chunk_size=chunk,
        total_chunks=max(1, math.ceil(size / chunk)), received=[], client_key=client_key[:512], status="active", role=role,
        expires_at=utcnow() + timedelta(hours=s.upload_expiry_hours),
    )
    db.add(up)
    db.flush()
    storage.upload_dir(up.id).mkdir(parents=True, exist_ok=True)
    return up


def expected_chunk_size(up: UploadSession, n: int) -> int:
    if n < up.total_chunks - 1:
        return up.chunk_size
    return up.size_bytes - up.chunk_size * (up.total_chunks - 1)


async def write_chunk(up: UploadSession, n: int, body: AsyncIterator[bytes]) -> int:
    """Stream a chunk body to disk (no DB transaction held). Returns bytes written."""
    if not 0 <= n < up.total_chunks:
        raise UploadError("Chunk index out of range")
    expected = expected_chunk_size(up, n)
    d = storage.upload_dir(up.id)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{n}.tmp"
    written = 0
    with open(tmp, "wb") as fh:
        async for part in body:
            written += len(part)
            if written > expected:
                fh.close()
                tmp.unlink(missing_ok=True)
                raise UploadError("Chunk larger than expected")
            fh.write(part)
    if written != expected:
        tmp.unlink(missing_ok=True)
        raise UploadError(f"Incomplete chunk ({written} of {expected} bytes) – retry it")
    tmp.replace(d / f"{n}.part")
    return written


def mark_received(db: Session, up: UploadSession, n: int) -> None:
    got = set(up.received or [])
    got.add(n)
    up.received = sorted(got)
    up.expires_at = utcnow() + timedelta(hours=get_settings().upload_expiry_hours)


@dataclass
class CompletionPlan:
    upload_id: str
    media_id: str
    dest: Path
    parts: list[Path]
    size: int


def begin_complete(db: Session, up: UploadSession) -> MediaFile | CompletionPlan:
    """Validate and reserve the session (status 'assembling'). Caller commits, then assembles outside the transaction."""
    if up.status == "complete" and up.media_id:
        m = db.get(MediaFile, up.media_id)
        if m:
            return m
    if up.status == "assembling":
        if up.updated_at and utcnow() - up.updated_at < timedelta(minutes=10):
            raise UploadError("Upload is already being finalized", 409)
        up.status = "active"  # a previous finalize crashed – allow a retry
    if up.status != "active":
        raise UploadError("Upload session is no longer active", 409)
    d = storage.upload_dir(up.id)
    missing = [i for i in range(up.total_chunks) if i not in set(up.received or []) or not (d / f"{i}.part").exists()]
    if missing:
        raise UploadError(f"Missing {len(missing)} chunk(s): {missing[:10]}", 409)
    mid = new_id()
    dest = storage.media_dir(up.user_id, up.project_id, mid) / f"original{storage.safe_ext(up.filename)}"
    up.status = "assembling"
    return CompletionPlan(up.id, mid, dest, [d / f"{i}.part" for i in range(up.total_chunks)], up.size_bytes)


def assemble(plan: CompletionPlan) -> int:
    """Concatenate chunk files into the final original (no DB access – may take a while for big files)."""
    plan.dest.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with open(plan.dest, "wb") as out:
        for part in plan.parts:
            with open(part, "rb") as fh:
                while True:
                    buf = fh.read(4 * 1024 * 1024)
                    if not buf:
                        break
                    out.write(buf)
                    total += len(buf)
    if total != plan.size:
        plan.dest.unlink(missing_ok=True)
        raise UploadError("Assembled file size mismatch – please re-upload", 409)
    return total


def remove_music(db: Session, project: Project, keep_id: str | None = None) -> list[Path]:
    """One music track per project: delete the current one(s). Returns folders to delete after commit."""
    out = []
    for old in db.scalars(select(MediaFile).where(MediaFile.project_id == project.id, MediaFile.kind == "audio")).all():
        if old.id == keep_id:
            continue
        db.query(AudioAnalysis).filter(AudioAnalysis.media_id == old.id).delete()
        out.append(storage.media_dir(old.user_id, old.project_id, old.id))
        db.delete(old)
    return out


def finish_complete(db: Session, up: UploadSession, plan: CompletionPlan, total: int) -> tuple[MediaFile, list[Path]]:
    """Register the media + enqueue processing. Returns paths to delete after commit."""
    project = db.get(Project, up.project_id)
    assert project is not None
    to_remove = [storage.upload_dir(up.id)]
    if up.kind == "audio":
        to_remove += remove_music(db, project)
    sort_index = db.scalar(select(func.coalesce(func.max(MediaFile.sort_index), 0)).where(MediaFile.project_id == project.id)) or 0
    media = MediaFile(id=plan.media_id, user_id=up.user_id, project_id=up.project_id, kind=up.kind, role=up.role or "clip",
                      filename=up.filename, size_bytes=total, original_path=str(plan.dest), status="uploaded", meta={}, sort_index=sort_index + 1)
    db.add(media)
    up.status = "complete"
    up.media_id = plan.media_id
    db.flush()
    queue.enqueue(db, queue="media", kind="media.process", user_id=up.user_id, project_id=up.project_id,
                  payload={"media_id": plan.media_id}, ref_id=plan.media_id, priority=50 if up.kind == "audio" else 100)
    if up.kind == "audio":
        from app.services.timelines import switch_music
        switch_music(db, project, plan.media_id)
    queue.add_event(db, up.user_id, up.project_id, {"type": "media", "media_id": plan.media_id, "status": "uploaded"})
    return media, to_remove


def path_for_chunk(up: UploadSession, n: int) -> Path:
    return storage.upload_dir(up.id) / f"{n}.part"
