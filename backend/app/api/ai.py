"""AI editing + auto reframe endpoints: insights, subject tracks, aspect conversion, silence removal."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import owned_project
from app.api.serializers import version_out
from app.core.db import get_db
from app.editor import ai
from app.editor.canvas import CanvasError, build_format
from app.editor.timeline_ops import TimelineValidationError, validate_document
from app.jobs import queue
from app.models import MediaFile, Project, VideoAnalysis
from app.services import projects as project_svc
from app.services import timelines as tl_svc

router = APIRouter(tags=["ai"])


class ConvertIn(BaseModel):
    aspect: str
    resolution: str | None = None
    reframe: bool = True  # switch the timeline to AI auto reframe (subject-tracking crop)
    base_revision: int


class SilenceIn(BaseModel):
    base_revision: int
    threshold: float = Field(default=0.25, ge=0.05, le=0.9)


def _analyzed_clips(db: Session, project: Project) -> tuple[list[dict], dict[str, str]]:
    media = {m.id: m for m in db.scalars(select(MediaFile).where(MediaFile.project_id == project.id, MediaFile.kind == "video",
                                                                  MediaFile.role != "source", MediaFile.status != "failed")).all()}
    off = set((project.settings or {}).get("excluded_clips") or [])
    media = {k: m for k, m in media.items() if k not in off}
    rows = db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project.id, VideoAnalysis.status == "done")).all()
    clips = [{"media_id": va.media_id, "duration": float((media[va.media_id].meta or {}).get("duration") or 0.0), "analysis": va.result}
             for va in rows if va.media_id in media]
    clips.sort(key=lambda c: (media[c["media_id"]].sort_index, media[c["media_id"]].created_at))
    return clips, {k: m.filename for k, m in media.items()}


def _current(db: Session, project: Project, base_revision: int):  # type: ignore[no-untyped-def]
    tl = tl_svc.get_timeline(db, project)
    cur = tl_svc.current_version(db, project)
    if tl is None or cur is None:
        raise HTTPException(404, "Generate or select an edit first")
    if base_revision != tl.revision:
        raise HTTPException(409, {"message": "Timeline was changed elsewhere – reload to continue", "revision": tl.revision})
    return tl, cur[1]


@router.get("/projects/{project_id}/ai/insights")
def insights(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Smart clip ranking, highlights, clip-audio silence, subject tracking coverage and music intensity."""
    clips, names = _analyzed_clips(db, project)
    music = tl_svc.current_music(db, project)
    aa = tl_svc.latest_audio_analysis(db, project, music) if music else None
    audio = aa.result if aa is not None and aa.status == "done" else None
    excluded = set((project.settings or {}).get("excluded_scenes") or [])
    return {"insights": ai.insights(clips, audio, names, excluded), "settings": {
        "ai": (project.settings or {}).get("ai") or {}, "excluded_scenes": sorted(excluded)}}


@router.get("/projects/{project_id}/ai/tracks")
def tracks(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Subject tracks for the browser preview's auto-reframe framing (same data the renderer uses)."""
    return {"tracks": tl_svc.subject_tracks(db, project.id)}


@router.post("/projects/{project_id}/ai/convert")
def convert_aspect(body: ConvertIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Automatic aspect-ratio conversion: new canvas for the project and its timeline, reframed by AI."""
    tl, cur = _current(db, project, body.base_revision)
    st = dict(project.settings or {})
    try:
        ratio = None
        if body.aspect == "original":
            ratio = project_svc.project_footage_ratio(db, project)
            if ratio is None:
                raise CanvasError("Upload clips first – the original aspect ratio comes from your footage")
        fmt = build_format(body.aspect, body.resolution or st.get("resolution"), None, "smart" if body.reframe else None,
                           source_ratio=ratio)
    except CanvasError as e:
        raise HTTPException(422, str(e)) from e
    doc = dict(cur.document)
    doc["canvas"] = fmt["canvas"]
    if body.reframe:
        doc["fit"] = "smart"
    vids, music = tl_svc.media_durations(db, project)
    try:
        doc = validate_document(tl_svc.with_current_music(doc, music), vids, music)
    except TimelineValidationError as e:
        raise HTTPException(409, f"Timeline cannot be converted: {e}") from e
    w, h = fmt["canvas"]
    v = tl_svc.add_version(db, project, doc, "manual", label=f"Converted to {body.aspect} ({w}×{h})")
    project.settings = {**st, **fmt, "fps": st.get("fps") or doc.get("fps", 30)}
    queue.add_event(db, project.user_id, project.id, {"type": "timeline", "status": "updated", "version": v.number})
    db.commit()
    return {"revision": tl.revision, "version": version_out(v, with_doc=True), "settings": project.settings}


@router.post("/projects/{project_id}/ai/remove-silence")
def remove_silence(body: SilenceIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Slide clips off silent clip audio without moving any cut (beat sync is preserved)."""
    tl, cur = _current(db, project, body.base_revision)
    clips, _ = _analyzed_clips(db, project)
    if not any((c["analysis"] or {}).get("audio_activity") for c in clips):
        raise HTTPException(409, "No clip audio analysis yet – re-run analysis to enable silence removal")
    doc, changed = ai.remove_silence(cur.document, clips, threshold=body.threshold)
    vids, music = tl_svc.media_durations(db, project)
    try:
        doc = validate_document(tl_svc.with_current_music(doc, music), vids, music)
    except TimelineValidationError as e:
        raise HTTPException(409, str(e)) from e
    if not changed:
        return {"changed": 0, "revision": tl.revision, "version": version_out(cur, with_doc=True)}
    v = tl_svc.add_version(db, project, doc, "manual", label=f"AI: removed silence from {changed} clip(s)")
    project_svc.recompute_status(db, project)
    queue.add_event(db, project.user_id, project.id, {"type": "timeline", "status": "updated", "version": v.number})
    db.commit()
    return {"changed": changed, "revision": tl.revision, "version": version_out(v, with_doc=True)}
