"""AI Smart Clip Extractor: runs, suggested clips (review / trim / select) and export to the clip library."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import NOT_FOUND, current_user, end_transaction, owned, owned_project
from app.api.serializers import extracted_clip_out, extraction_run_out, job_out
from app.core.config import get_settings
from app.core.db import get_db
from app.extract.engine import MODES
from app.jobs import queue
from app.models import ExtractedClip, ExtractionRun, Job, MediaFile, Project, User, VideoAnalysis
from app.services import projects as project_svc
from app.services import storage
from app.services import uploads as up_svc

router = APIRouter(tags=["extract"])

MAX_CLIP_S = 120.0  # fixed clip durations
MAX_TRIM_S = 1800.0  # any clip after trimming (full-scene clips can be long single takes)
MIN_CLIP_S = 0.5


class RunIn(BaseModel):
    source_ids: list[str] = Field(min_length=1, max_length=20)
    # seconds per clip, or 0 = "original": every clip is one whole scene, cut at the scene changes
    duration: float = Field(default=5.0, ge=0.0, le=MAX_CLIP_S)
    mode: str = Field(default="balanced", pattern="^(cinematic|action|balanced|scene)$")
    count: int | None = Field(default=20, ge=1, le=1000)  # null = all
    min_quality: float = Field(default=0.35, ge=0.0, le=1.0)
    dedupe: bool = True


class ClipPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(candidate|selected|rejected)$")
    start: float | None = Field(default=None, ge=0.0)
    end: float | None = Field(default=None, gt=0.0)
    reset: bool = False  # back to the AI's suggested range


class BulkStatus(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=1000)
    status: str = Field(pattern="^(candidate|selected|rejected)$")


class ExportIn(BaseModel):
    clip_ids: list[str] = Field(min_length=1, max_length=200)


def _active_run(db: Session, project_id: str) -> ExtractionRun | None:
    return db.scalars(select(ExtractionRun).where(ExtractionRun.project_id == project_id,
                                                  ExtractionRun.status.in_(["queued", "running"]))
                      .order_by(ExtractionRun.created_at.desc())).first()


def _project_clips(db: Session, project_id: str, user: User, ids: list[str]) -> list[ExtractedClip]:
    out = []
    for cid in dict.fromkeys(ids):
        c = owned(db, ExtractedClip, cid, user)
        if c.project_id != project_id:
            raise NOT_FOUND
        out.append(c)
    return out


@router.get("/projects/{project_id}/extract")
def extract_state(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    from app.extract.objects import model_path
    from app.rendering.hwcaps import detect

    runs = db.scalars(select(ExtractionRun).where(ExtractionRun.project_id == project.id)
                      .order_by(ExtractionRun.created_at.desc()).limit(10)).all()
    clips = db.scalars(select(ExtractedClip).where(ExtractedClip.project_id == project.id)
                       .order_by(ExtractedClip.rank, ExtractedClip.start)).all()
    end_transaction(db)
    caps = detect()
    return {"runs": [extraction_run_out(r) for r in runs], "clips": [extracted_clip_out(c) for c in clips],
            "capabilities": {"object_detection": model_path().exists(), "gpu_export": bool(caps.get("h264_nvenc")),
                             "save_folder": (lambda r: storage.save_display(r) if r else None)(storage.extract_save_root())},
            "modes": list(MODES)}


@router.post("/projects/{project_id}/extract/runs", status_code=201)
def start_run(body: RunIn, user: User = Depends(current_user), project: Project = Depends(owned_project),
              db: Session = Depends(get_db)) -> dict:
    if _active_run(db, project.id):
        raise HTTPException(409, "An extraction is already running for this project")
    pending = []
    for mid in dict.fromkeys(body.source_ids):
        m = owned(db, MediaFile, mid, user)
        if m.project_id != project.id or m.kind != "video":
            raise NOT_FOUND
        if (m.meta or {}).get("still"):
            raise HTTPException(400, f"{m.filename} is a photo – choose video files")
        if m.status == "failed":
            raise HTTPException(400, f"{m.filename} could not be processed: {m.error or 'unreadable'}")
        va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == m.id)).first()
        if va is None or va.status != "done":
            pending.append(m.filename)
    if pending:
        raise HTTPException(409, f"Still processing / analyzing: {', '.join(pending[:5])}. Try again when it is done.")
    settings = body.model_dump(exclude={"source_ids"})
    run = ExtractionRun(user_id=user.id, project_id=project.id, source_ids=list(dict.fromkeys(body.source_ids)),
                        settings=settings, status="queued", message="Queued")
    db.add(run)
    db.flush()
    job = queue.enqueue(db, queue="analysis", kind="extract.run", user_id=user.id, project_id=project.id,
                        payload={"run_id": run.id}, ref_id=run.id, max_attempts=2)
    run.job_id = job.id
    db.commit()
    return {"run": extraction_run_out(run), "job": job_out(job)}


@router.get("/extract/runs/{run_id}")
def get_run(run_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"run": extraction_run_out(owned(db, ExtractionRun, run_id, user))}


@router.post("/extract/runs/{run_id}/cancel")
def cancel_run(run_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    r = owned(db, ExtractionRun, run_id, user)
    if r.status in ("queued", "running"):
        job = db.get(Job, r.job_id) if r.job_id else None
        if job:
            queue.cancel(db, job)
        r.status, r.message = "cancelled", "Cancelled"
    db.commit()
    return {"run": extraction_run_out(r)}


@router.patch("/extract/clips/{clip_id}")
def update_clip(clip_id: str, body: ClipPatch, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    c = owned(db, ExtractedClip, clip_id, user)
    if body.status:
        c.status = body.status
    if body.reset or body.start is not None or body.end is not None:
        src = db.get(MediaFile, c.source_media_id)
        dur = float(((src.meta if src else None) or {}).get("duration") or c.end)
        start = c.auto_start if body.reset else (body.start if body.start is not None else c.start)
        end = c.auto_end if body.reset else (body.end if body.end is not None else c.end)
        end = min(end, dur)
        if not 0 <= start < end:
            raise HTTPException(400, "The clip must start before it ends")
        if end - start < MIN_CLIP_S or end - start > MAX_TRIM_S:
            raise HTTPException(400, f"A clip must be {MIN_CLIP_S:g} seconds to {MAX_TRIM_S / 60:g} minutes long")
        if (round(start, 4), round(end, 4)) != (round(c.start, 4), round(c.end, 4)):
            c.start, c.end = round(start, 4), round(end, 4)
            if c.export_status == "done":  # the library keeps the old export; a new export makes a new clip
                c.export_status, c.export_media_id = "none", None
    db.commit()
    return {"clip": extracted_clip_out(c)}


@router.post("/projects/{project_id}/extract/clips/status")
def bulk_status(body: BulkStatus, user: User = Depends(current_user), project: Project = Depends(owned_project),
                db: Session = Depends(get_db)) -> dict:
    clips = _project_clips(db, project.id, user, body.clip_ids)
    for c in clips:
        c.status = body.status
    db.commit()
    return {"updated": len(clips)}


@router.delete("/extract/clips/{clip_id}")
def delete_clip(clip_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    c = owned(db, ExtractedClip, clip_id, user)
    if c.export_status in ("queued", "running"):
        raise HTTPException(409, "This clip is being exported")
    thumb = c.thumb_path
    db.delete(c)
    db.commit()
    if thumb:
        Path(storage.within(thumb, storage.user_dir(user.id))).unlink(missing_ok=True)
    return {"ok": True}


@router.post("/projects/{project_id}/extract/export")
def export_clips(body: ExportIn, user: User = Depends(current_user), project: Project = Depends(owned_project),
                 db: Session = Depends(get_db)) -> dict:
    s = get_settings()
    clips = [c for c in _project_clips(db, project.id, user, body.clip_ids)
             if c.export_status not in ("queued", "running") and not (c.export_status == "done" and c.export_media_id)]
    if not clips:
        raise HTTPException(409, "These clips are already exported or being exported")
    room = s.max_extracted_clips_per_project - project_svc.clip_count(db, project.id, extracted=True)
    if len(clips) > room:
        raise HTTPException(409, f"Only {max(0, room)} more extracted clips fit in this project (limit "
                                 f"{s.max_extracted_clips_per_project}) – reject some clips or delete exported ones first")
    est = 0
    for c in clips:
        src = db.get(MediaFile, c.source_media_id)
        br = int(((src.meta if src else None) or {}).get("bit_rate") or 50_000_000)
        est += int(br / 8 * (c.end - c.start))
    end_transaction(db)
    used = up_svc.disk_usage_bytes(user.id)
    if used + est > user.storage_quota_bytes:
        raise HTTPException(413, "Storage quota exceeded – delete old projects or ask the admin for more space")
    if storage.disk_free_gb() - est / 1024**3 < s.min_free_disk_gb:
        raise HTTPException(507, "The server is low on disk space – try again later")
    clips = _project_clips(db, project.id, user, [c.id for c in clips])
    for c in clips:
        c.export_status, c.export_error = "queued", None
        if c.status == "candidate":
            c.status = "selected"
    job = queue.enqueue(db, queue="media", kind="extract.export", user_id=user.id, project_id=project.id,
                        payload={"clip_ids": [c.id for c in clips]}, ref_id=project.id, max_attempts=2)
    db.commit()
    return {"job": job_out(job), "queued": len(clips)}


class SaveAllIn(BaseModel):
    clip_ids: list[str] | None = Field(default=None, max_length=1000)  # default: every clip that is not rejected


@router.post("/projects/{project_id}/extract/save-all")
def save_all(body: SaveAllIn, user: User = Depends(current_user), project: Project = Depends(owned_project),
             db: Session = Depends(get_db)) -> dict:
    """One click: export every (non-rejected) clip and save the files into data/extracted_clips/<source name>/."""
    s = get_settings()
    root = storage.extract_save_root()
    if root is None:
        raise HTTPException(409, "Saving to a server folder is disabled on this server")
    if body.clip_ids is not None:
        clips = _project_clips(db, project.id, user, body.clip_ids)
    else:
        clips = list(db.scalars(select(ExtractedClip).where(ExtractedClip.project_id == project.id,
                                                            ExtractedClip.user_id == user.id,
                                                            ExtractedClip.status != "rejected")
                                .order_by(ExtractedClip.source_media_id, ExtractedClip.start)).all())
    clips = [c for c in clips if c.export_status not in ("queued", "running")]
    if not clips:
        raise HTTPException(409, "No clips to save – extract clips first (rejected clips are left out)")
    todo = [c for c in clips if not (c.export_status == "done" and c.export_media_id)]
    room = s.max_extracted_clips_per_project - project_svc.clip_count(db, project.id, extracted=True)
    if len(todo) > room:
        raise HTTPException(409, f"Only {max(0, room)} more extracted clips fit in this project (limit "
                                 f"{s.max_extracted_clips_per_project}) – reject some clips or delete exported ones first")
    if len(clips) > 1000:
        raise HTTPException(400, "Too many clips at once (max 1000)")
    est = 0
    for c in todo:
        src = db.get(MediaFile, c.source_media_id)
        br = int(((src.meta if src else None) or {}).get("bit_rate") or 50_000_000)
        est += int(br / 8 * (c.end - c.start))
    ids = [c.id for c in clips]
    end_transaction(db)
    if todo and up_svc.disk_usage_bytes(user.id) + est > user.storage_quota_bytes:
        raise HTTPException(413, "Storage quota exceeded – delete old projects or ask the admin for more space")
    if storage.disk_free_gb() - est / 1024**3 < s.min_free_disk_gb:
        raise HTTPException(507, "The server is low on disk space – try again later")
    clips = _project_clips(db, project.id, user, ids)
    for c in clips:
        if not (c.export_status == "done" and c.export_media_id):
            c.export_status, c.export_error = "queued", None
        if c.status == "candidate":
            c.status = "selected"
    job = queue.enqueue(db, queue="media", kind="extract.export", user_id=user.id, project_id=project.id,
                        payload={"clip_ids": ids, "save": True}, ref_id=project.id, max_attempts=2)
    db.commit()
    return {"job": job_out(job), "queued": len(ids), "to_export": len(todo), "folder": storage.save_display(root)}


@router.get("/extract/clips/{clip_id}/thumb")
def clip_thumb(clip_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    c = owned(db, ExtractedClip, clip_id, user)
    if not c.thumb_path:
        raise NOT_FOUND
    p = storage.within(c.thumb_path, storage.user_dir(user.id))
    end_transaction(db)
    if not p.exists():
        raise NOT_FOUND
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/extract/clips/{clip_id}/download")
def clip_download(clip_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    c = owned(db, ExtractedClip, clip_id, user)
    m = db.get(MediaFile, c.export_media_id) if c.export_media_id else None
    if m is None or m.user_id != user.id:
        raise NOT_FOUND
    p = storage.within(m.original_path, storage.user_dir(user.id))
    name = m.filename
    end_transaction(db)
    if not p.exists():
        raise NOT_FOUND
    return FileResponse(p, media_type="video/mp4", filename=name, content_disposition_type="attachment")
