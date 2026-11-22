"""Media listing, deletion and authorized file serving (proxies, thumbnails, waveforms)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import NOT_FOUND, current_user, end_transaction, owned, owned_project
from app.api.serializers import media_out, video_analysis_out
from app.core.db import get_db
from app.jobs import queue
from app.models import Job, MediaFile, Project, User, VideoAnalysis
from app.services import projects as project_svc
from app.services import storage

router = APIRouter(tags=["media"])


def _serve(db: Session, m: MediaFile, path: str | None, media_type: str, cache: str = "private, max-age=3600") -> FileResponse:
    if not path:
        raise NOT_FOUND
    p = storage.within(path, storage.user_dir(m.user_id))
    end_transaction(db)
    if not Path(p).exists():
        raise NOT_FOUND
    return FileResponse(p, media_type=media_type, headers={"Cache-Control": cache})


@router.get("/projects/{project_id}/media")
def list_media(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    media = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id).order_by(MediaFile.sort_index, MediaFile.created_at)).all()
    analyses = {a.media_id: a for a in db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project.id)).all()}
    return {"media": [media_out(m, analyses.get(m.id)) for m in media]}


@router.get("/media/{media_id}")
def get_media(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    m = owned(db, MediaFile, media_id, user)
    va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == m.id)).first()
    return {"media": media_out(m, va)}


@router.delete("/media/{media_id}")
def delete_media(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    m = owned(db, MediaFile, media_id, user)
    for job in db.scalars(select(Job).where(Job.ref_id == m.id, Job.status.in_(["queued", "running"]))).all():
        queue.cancel(db, job)
    project = db.get(Project, m.project_id)
    mdir = storage.media_dir(m.user_id, m.project_id, m.id)
    db.delete(m)
    db.flush()
    if project:
        if project.thumb_media_id == media_id:
            project.thumb_media_id = None
        project_svc.recompute_status(db, project)
        queue.add_event(db, user.id, project.id, {"type": "media", "media_id": media_id, "status": "deleted"})
    db.commit()
    storage.remove_tree(mdir)  # after the transaction
    return {"ok": True}


@router.get("/media/{media_id}/proxy")
def media_proxy(media_id: str, q: int = Query(720), user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    m = owned(db, MediaFile, media_id, user)
    if m.kind != "video":
        raise NOT_FOUND
    return _serve(db, m, m.proxy_360_path if q <= 360 else m.proxy_720_path, "video/mp4")


@router.get("/media/{media_id}/audio")
def media_audio(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    """Music for in-browser preview playback (AAC preview made at upload time)."""
    m = owned(db, MediaFile, media_id, user)
    if m.kind != "audio":
        raise NOT_FOUND
    preview = storage.media_dir(m.user_id, m.project_id, m.id) / "audio_preview.m4a"
    return _serve(db, m, str(preview), "audio/mp4")


@router.get("/media/{media_id}/thumb")
def media_thumb(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    m = owned(db, MediaFile, media_id, user)
    return _serve(db, m, m.thumb_path, "image/jpeg")


@router.get("/media/{media_id}/scenes/{n}/thumb")
def scene_thumb(media_id: str, n: int, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    m = owned(db, MediaFile, media_id, user)
    if not 0 <= n < 10000:
        raise NOT_FOUND
    p = storage.media_dir(m.user_id, m.project_id, m.id) / "scenes" / f"scene_{n:03d}.jpg"
    return _serve(db, m, str(p), "image/jpeg")


@router.get("/media/{media_id}/waveform")
def media_waveform(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> FileResponse:
    m = owned(db, MediaFile, media_id, user)
    return _serve(db, m, m.waveform_path, "application/json")


@router.get("/media/{media_id}/analysis")
def media_analysis(media_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    m = owned(db, MediaFile, media_id, user)
    va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == m.id)).first()
    if va is None:
        raise HTTPException(404, "No analysis yet")
    return {"analysis": video_analysis_out(va)}
