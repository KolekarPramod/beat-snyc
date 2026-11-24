"""Render jobs (final 4K export and low-res previews), status, cancel, download."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import NOT_FOUND, current_user, end_transaction, owned, owned_project
from app.api.serializers import render_out
from app.core.db import get_db
from app.editor.canvas import DEFAULT_CANVAS, scale_short, scale_to_tier
from app.editor.timeline_ops import TimelineValidationError, validate_document
from app.jobs import queue
from app.models import EditCandidate, Job, Project, RenderJob, RenderOutput, User
from app.rendering import hwcaps
from app.services import projects as project_svc
from app.services import results
from app.services import storage
from app.services import timelines as tl_svc

router = APIRouter(tags=["renders"])


class RenderIn(BaseModel):
    kind: str = Field(default="final", pattern="^(final|preview)$")
    resolution: str = Field(default="2160p", pattern="^(2160p|1440p|1080p|720p|project)$")
    fps: int = 30
    codec: str = Field(default="h264", pattern="^(h264|h265)$")
    encoder: str = Field(default="auto", pattern="^(auto|nvenc|cpu)$")
    preview_quality: int = 540
    save_result: bool = False  # "Export & save": the worker puts the finished MP4 into the result folder
    source_audio_mix: float | None = Field(default=None, ge=0, le=1)


class PreviewIn(BaseModel):
    preview_quality: int = 360


def _dims(canvas: list[int], kind: str, resolution: str, preview_q: int) -> tuple[int, int]:
    """Output size for the timeline canvas: previews by short side, exports fitted into a resolution tier."""
    if kind == "preview":
        return scale_short(canvas, preview_q)
    return scale_to_tier(canvas, resolution)


def _output(db: Session, r: RenderJob) -> dict | None:
    o = db.scalars(select(RenderOutput).where(RenderOutput.render_id == r.id)).first()
    return {"id": o.id, "size_bytes": o.size_bytes, "probe": o.probe} if o else None


def _create(db: Session, project: Project, doc: dict, body: RenderIn, *, version_id: str | None, candidate_id: str | None) -> RenderJob:
    if body.fps not in (24, 25, 30, 50, 60):
        raise HTTPException(422, "fps must be 24, 25, 30, 50 or 60")
    if body.preview_quality not in (360, 540, 720):
        raise HTTPException(422, "preview_quality must be 360, 540 or 720")
    vids, music = tl_svc.media_durations(db, project)
    try:
        doc = validate_document(tl_svc.with_current_music(doc, music), vids, music)
    except TimelineValidationError as e:
        raise HTTPException(409, f"Timeline cannot be rendered: {e}") from e
    if body.source_audio_mix is not None:
        doc["audio"]["source_audio_mix"] = body.source_audio_mix
    if body.kind == "final":
        active = db.scalars(select(RenderJob).where(RenderJob.project_id == project.id, RenderJob.kind == "final",
                                                    RenderJob.status.in_(["queued", "running"]))).first()
        if active:
            raise HTTPException(409, "A final render for this project is already in progress")
    w, h = _dims(doc.get("canvas") or list(DEFAULT_CANVAS), body.kind, body.resolution, body.preview_quality)
    settings = {"width": w, "height": h, "fps": body.fps, "codec": body.codec, "encoder": body.encoder,
                "preview_quality": body.preview_quality, "resolution": body.resolution}
    if body.kind == "final" and body.save_result:
        settings["save_result"] = True
    r = RenderJob(user_id=project.user_id, project_id=project.id, kind=body.kind, timeline_version_id=version_id,
                  candidate_id=candidate_id, settings=settings, document=doc, status="queued", message="Queued")
    db.add(r)
    db.flush()
    job = queue.enqueue(db, queue="render" if body.kind == "final" else "preview", kind=f"render.{body.kind}",
                        user_id=project.user_id, project_id=project.id, payload={"render_id": r.id}, ref_id=r.id,
                        priority=100 if body.kind == "final" else 30)
    r.job_id = job.id
    project_svc.recompute_status(db, project)
    return r


@router.get("/system/encoders")
def encoders(user: User = Depends(current_user)) -> dict:
    return {"capabilities": hwcaps.detect()}


@router.post("/projects/{project_id}/renders", status_code=202)
def create_render(body: RenderIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    cur = tl_svc.current_version(db, project)
    if cur is None:
        raise HTTPException(409, "Generate or select an edit before rendering")
    r = _create(db, project, cur[1].document, body, version_id=cur[1].id, candidate_id=None)
    db.commit()
    return {"render": render_out(r)}


@router.post("/candidates/{candidate_id}/preview-render", status_code=202)
def candidate_preview(candidate_id: str, body: PreviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    c = owned(db, EditCandidate, candidate_id, user)
    project = owned(db, Project, c.project_id, user)
    r = _create(db, project, c.document, RenderIn(kind="preview", preview_quality=body.preview_quality), version_id=None, candidate_id=c.id)
    c.preview_render_id = r.id
    db.commit()
    return {"render": render_out(r)}


@router.get("/projects/{project_id}/renders")
def list_renders(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(RenderJob).where(RenderJob.project_id == project.id).order_by(RenderJob.created_at.desc())).all()
    return {"renders": [render_out(r, _output(db, r)) for r in rows]}


@router.get("/renders/{render_id}")
def get_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    r = owned(db, RenderJob, render_id, user)
    return {"render": render_out(r, _output(db, r))}


@router.post("/renders/{render_id}/cancel")
def cancel_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    r = owned(db, RenderJob, render_id, user)
    if r.status in ("done", "failed", "cancelled"):
        return {"render": render_out(r)}
    job = db.get(Job, r.job_id) if r.job_id else None
    if job:
        queue.cancel(db, job)
    r.status = "cancelled"
    r.message = "Cancelled"
    project = db.get(Project, r.project_id)
    if project:
        project_svc.recompute_status(db, project)
    db.commit()
    return {"render": render_out(r)}


@router.delete("/renders/{render_id}")
def delete_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    r = owned(db, RenderJob, render_id, user)
    if r.status in ("queued", "running"):
        raise HTTPException(409, "Cancel the render first")
    for o in db.scalars(select(RenderOutput).where(RenderOutput.render_id == r.id)).all():
        try:
            Path(storage.within(o.path, storage.user_dir(user.id))).unlink(missing_ok=True)
        except PermissionError:
            pass
        db.delete(o)
    db.delete(r)
    db.commit()
    return {"ok": True}


def _file(render_id: str, user: User, db: Session, download: bool) -> FileResponse:
    r = owned(db, RenderJob, render_id, user)
    o = db.scalars(select(RenderOutput).where(RenderOutput.render_id == r.id)).first()
    if o is None:
        raise HTTPException(404, "Render has no output yet")
    path = storage.within(o.path, storage.user_dir(user.id))
    project = db.get(Project, r.project_id)
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", project.name if project else "beatsync").strip("_") or "beatsync"
    fname = f"{base}_{r.settings.get('height')}p{r.settings.get('fps')}_{r.kind}.mp4"
    if not Path(path).exists():
        end_transaction(db)
        raise NOT_FOUND
    if download and (r.settings or {}).get("saved_as"):
        fname = str(r.settings["saved_as"])  # same name as the copy in the result folder
    end_transaction(db)
    return FileResponse(path, media_type="video/mp4", filename=fname if download else None,
                        content_disposition_type="attachment" if download else "inline")


@router.post("/renders/{render_id}/save")
def save_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    """Save an export into the result folder on the server (<project>_<timestamp>.mp4) – no browser download."""
    r = owned(db, RenderJob, render_id, user)
    if r.kind != "final":
        raise HTTPException(409, "Only exports can be saved – previews are temporary")
    if storage.result_root() is None:
        raise HTTPException(409, "Saving to the result folder is disabled on this server")
    o = db.scalars(select(RenderOutput).where(RenderOutput.render_id == r.id)).first()
    if o is None:
        raise HTTPException(404, "Render has no output yet")
    path = Path(storage.within(o.path, storage.user_dir(user.id)))
    if not path.exists():
        raise NOT_FOUND
    already = bool((r.settings or {}).get("saved_as")) and (storage.result_root() / r.settings["saved_as"]).exists()
    try:
        name = results.save_render(db, r, path)
        db.commit()
    except OSError as e:
        db.rollback()
        raise HTTPException(500, "Could not write to the result folder") from e
    return {"saved_as": name, "folder": storage.save_display(storage.result_root()), "already": already,
            "render": render_out(r, _output(db, r))}


@router.get("/renders/{render_id}/download")
def download_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    return _file(render_id, user, db, True)


@router.get("/renders/{render_id}/file")
def stream_render(render_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    return _file(render_id, user, db, False)
