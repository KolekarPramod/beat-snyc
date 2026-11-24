"""Media listing, deletion and authorized file serving (proxies, thumbnails, waveforms)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import NOT_FOUND, current_user, end_transaction, owned, owned_project
from app.api.serializers import job_out, media_out, video_analysis_out
from app.core.db import get_db
from app.jobs import queue
from app.models import ExtractedClip, Job, MediaFile, Project, User, VideoAnalysis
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
    extra: list[Path] = []
    original = Path(m.original_path)
    if mdir.resolve() not in original.resolve().parents:  # an exported extractor clip lives in extracted_clips/
        extra.append(original)
    # clip extractor: suggestions of a deleted source go with it (FK cascade) – drop their thumbnails;
    # a deleted exported clip simply becomes "not exported" again
    for c in db.scalars(select(ExtractedClip).where(ExtractedClip.source_media_id == m.id)).all():
        if c.thumb_path:
            extra.append(Path(c.thumb_path))
    for c in db.scalars(select(ExtractedClip).where(ExtractedClip.export_media_id == m.id)).all():
        c.export_status, c.export_media_id = "none", None
    db.delete(m)
    db.flush()
    if project:
        if project.thumb_media_id == media_id:
            project.thumb_media_id = None
        project_svc.recompute_status(db, project)
        queue.add_event(db, user.id, project.id, {"type": "media", "media_id": media_id, "status": "deleted"})
    db.commit()
    storage.remove_tree(mdir)  # after the transaction
    for p in extra:
        storage.within(p, storage.user_dir(user.id)).unlink(missing_ok=True)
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


# ------------------------------------------------------------------ music from YouTube
class YouTubeIn(BaseModel):
    url: str = Field(min_length=5, max_length=500)


@router.get("/music/youtube")
def youtube_info(user: User = Depends(current_user)) -> dict:
    """Whether the server can import music from YouTube (yt-dlp installed and enabled)."""
    from app.audio import youtube
    from app.core.config import get_settings

    return {"available": youtube.available(), "max_minutes": get_settings().youtube_max_minutes}


@router.post("/projects/{project_id}/music/youtube", status_code=202)
def import_youtube(body: YouTubeIn, user: User = Depends(current_user), project: Project = Depends(owned_project),
                   db: Session = Depends(get_db)) -> dict:
    """Download a song's audio from YouTube on the server; it replaces the project's music track."""
    from app.audio import youtube
    from app.core.config import get_settings
    from app.services import uploads as up_svc

    s = get_settings()
    if not youtube.available():
        raise HTTPException(409, "Importing from YouTube is not available on this server")
    try:
        vid = youtube.video_id(body.url)
    except youtube.YouTubeError as e:
        raise HTTPException(422, str(e)) from e
    busy = db.scalars(select(Job).where(Job.project_id == project.id, Job.kind == "music.youtube",
                                        Job.status.in_(["queued", "running"]))).first()
    if busy:
        raise HTTPException(409, "A YouTube import is already running for this project")
    end_transaction(db)
    if up_svc.disk_usage_bytes(user.id) + s.youtube_max_mb * 1024**2 > user.storage_quota_bytes:
        raise HTTPException(413, "Storage quota exceeded – delete old projects or ask the admin for more space")
    if storage.disk_free_gb() - s.youtube_max_mb / 1024 < s.min_free_disk_gb:
        raise HTTPException(507, "The server is low on disk space – try again later")
    job = queue.enqueue(db, queue="media", kind="music.youtube", user_id=user.id, project_id=project.id,
                        payload={"url": youtube.canonical_url(vid)}, ref_id=project.id, max_attempts=1, priority=50)
    db.commit()
    return {"job": job_out(job), "video_id": vid}
