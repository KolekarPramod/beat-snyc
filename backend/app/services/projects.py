"""Project-level domain helpers (status, deletion, summaries)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AudioAnalysis, Job, MediaFile, Project, RenderJob, Timeline, VideoAnalysis
from app.services import storage


def recompute_status(db: Session, project: Project) -> str:
    media = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id)).all()
    videos = [m for m in media if m.kind == "video" and m.status != "failed"]
    music = [m for m in media if m.kind == "audio" and m.status != "failed"]
    renders = db.scalars(select(RenderJob).where(RenderJob.project_id == project.id, RenderJob.kind == "final")).all()
    timeline = db.scalars(select(Timeline).where(Timeline.project_id == project.id)).first()
    if any(r.status in ("queued", "running") for r in renders):
        status = "rendering"
    elif not media:
        status = "empty"
    elif any(m.status in ("uploaded", "processing", "ready", "analyzing") for m in media):
        status = "processing"
    elif not videos or not music:
        status = "needs_media"
    elif any(r.status == "done" for r in renders):
        status = "rendered"
    elif timeline and timeline.current_version_id:
        status = "editing"
    else:
        status = "analyzed"
    if project.status != status:
        project.status = status
    if not project.thumb_media_id and videos:
        withthumb = [m for m in videos if m.thumb_path]
        if withthumb:
            project.thumb_media_id = withthumb[0].id
    return status


def summary(db: Session, project: Project) -> dict:
    counts = dict(db.execute(select(MediaFile.kind, func.count()).where(MediaFile.project_id == project.id).group_by(MediaFile.kind)).all())
    analyzed = db.scalar(select(func.count()).select_from(VideoAnalysis).where(VideoAnalysis.project_id == project.id, VideoAnalysis.status == "done")) or 0
    audio = db.scalars(select(AudioAnalysis).where(AudioAnalysis.project_id == project.id, AudioAnalysis.status == "done")
                       .order_by(AudioAnalysis.created_at.desc())).first()
    active_jobs = db.scalar(select(func.count()).select_from(Job).where(Job.project_id == project.id, Job.status.in_(["queued", "running"]))) or 0
    return {
        "videos": int(counts.get("video", 0)),
        "music": int(counts.get("audio", 0)),
        "videos_analyzed": int(analyzed),
        "bpm": audio.bpm if audio else None,
        "active_jobs": int(active_jobs),
    }


def delete_project_files(project: Project) -> None:
    storage.remove_tree(storage.project_dir(project.user_id, project.id))


def sync_format(project: Project, doc: dict) -> None:
    """Keep the project's output format in step with its timeline (after e.g. an aspect change).

    Only for projects with an explicit format (created by the wizard or converted);
    legacy projects keep using their preset's canvas.
    """
    from app.editor.canvas import aspect_of, tier_of

    st = dict(project.settings or {})
    if not st.get("canvas") or not doc.get("canvas"):
        return
    canvas = [int(doc["canvas"][0]), int(doc["canvas"][1])]
    changed = False
    if st.get("canvas") != canvas:
        st.update(canvas=canvas, aspect=aspect_of(*canvas), resolution=tier_of(*canvas))
        changed = True
    for k in ("fit", "fps"):
        if doc.get(k) is not None and st.get(k) != doc[k]:
            st[k] = doc[k]
            changed = True
    if changed:
        project.settings = st
