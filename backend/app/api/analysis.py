"""Audio/video analysis triggers and results."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import owned_project
from app.api.serializers import audio_analysis_out, video_analysis_out
from app.core.db import get_db
from app.jobs import queue
from app.models import AudioAnalysis, Job, MediaFile, Project, VideoAnalysis
from app.services import timelines as tl_svc

router = APIRouter(tags=["analysis"])


class AnalyzeIn(BaseModel):
    force: bool = False


class BpmIn(BaseModel):
    bpm: float | None = Field(default=None, ge=40, le=240)


def _active(db: Session, kind: str, media_id: str) -> bool:
    return db.scalars(select(Job).where(Job.kind == kind, Job.ref_id == media_id, Job.status.in_(["queued", "running"]))).first() is not None


@router.post("/projects/{project_id}/analyze")
def analyze(body: AnalyzeIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """(Re)queue analysis for clips/music that are ready but not analyzed (or all with ``force``)."""
    media = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id)).all()
    analyses = {a.media_id: a for a in db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project.id)).all()}
    queued = 0
    for m in media:
        if m.status in ("uploaded", "processing") or not m.meta:
            continue
        if m.kind == "video":
            if not m.proxy_360_path or _active(db, "analysis.video", m.id):
                continue
            va = analyses.get(m.id)
            if body.force or va is None or va.status != "done":
                queue.enqueue(db, queue="analysis", kind="analysis.video", user_id=project.user_id, project_id=project.id,
                              payload={"media_id": m.id}, ref_id=m.id)
                m.status = "analyzing"
                queued += 1
        else:
            aa = tl_svc.latest_audio_analysis(db, project, m)
            if _active(db, "analysis.audio", m.id):
                continue
            if body.force or aa is None or aa.status != "done":
                new = AudioAnalysis(user_id=project.user_id, project_id=project.id, media_id=m.id, status="pending",
                                    bpm_override=aa.bpm_override if aa else None)
                db.add(new)
                db.flush()
                queue.enqueue(db, queue="analysis", kind="analysis.audio", user_id=project.user_id, project_id=project.id,
                              payload={"media_id": m.id, "analysis_id": new.id, "bpm_override": new.bpm_override}, ref_id=m.id, priority=50)
                m.status = "analyzing"
                queued += 1
    db.commit()
    return {"queued": queued}


@router.get("/projects/{project_id}/audio-analysis")
def get_audio_analysis(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    music = tl_svc.current_music(db, project)
    if music is None:
        raise HTTPException(404, "No music uploaded")
    aa = tl_svc.latest_audio_analysis(db, project, music)
    return {"music_media_id": music.id, "analysis": audio_analysis_out(aa) if aa else None}


@router.patch("/projects/{project_id}/audio-analysis")
def correct_bpm(body: BpmIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Manual BPM correction (null clears the override) – re-runs beat tracking with the given tempo."""
    music = tl_svc.current_music(db, project)
    if music is None:
        raise HTTPException(404, "No music uploaded")
    if music.status in ("uploaded", "processing"):
        raise HTTPException(409, "Music is still processing")
    aa = AudioAnalysis(user_id=project.user_id, project_id=project.id, media_id=music.id, status="pending", bpm_override=body.bpm)
    db.add(aa)
    db.flush()
    job = queue.enqueue(db, queue="analysis", kind="analysis.audio", user_id=project.user_id, project_id=project.id,
                        payload={"media_id": music.id, "analysis_id": aa.id, "bpm_override": body.bpm}, ref_id=music.id, priority=40)
    music.status = "analyzing"
    db.commit()
    return {"analysis": audio_analysis_out(aa), "job_id": job.id}


@router.get("/projects/{project_id}/video-analyses")
def list_video_analyses(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project.id)).all()
    return {"analyses": [video_analysis_out(v) for v in rows]}
