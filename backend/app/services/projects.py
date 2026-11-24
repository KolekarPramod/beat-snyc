"""Project-level domain helpers (status, deletion, summaries)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AudioAnalysis, Job, MediaFile, Project, RenderJob, Timeline, VideoAnalysis
from app.services import storage


def recompute_status(db: Session, project: Project) -> str:
    media = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id)).all()
    videos = [m for m in media if m.kind == "video" and m.status != "failed" and m.role != "source"]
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
        # a different shape chosen in the editor ends "keep original"
        st.update(canvas=canvas, aspect=aspect_of(*canvas), resolution=tier_of(*canvas), match_source=False)
        changed = True
    for k in ("fit", "fps"):
        if doc.get(k) is not None and st.get(k) != doc[k]:
            st[k] = doc[k]
            changed = True
    if changed:
        project.settings = st


def project_footage_ratio(db: Session, project: Project) -> float | None:
    """Dominant aspect ratio of the project's edit clips (upright; photos use their upright size)."""
    from app.editor.canvas import footage_ratio

    rows = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id, MediaFile.kind == "video",
                                              MediaFile.role != "source", MediaFile.status != "failed")).all()
    off = set((project.settings or {}).get("excluded_clips") or [])
    rows = [m for m in rows if m.id not in off]
    sizes = []
    for m in rows:
        meta = m.meta or {}
        img = meta.get("image") or {}
        w, h = int(img.get("width") or meta.get("width") or 0), int(img.get("height") or meta.get("height") or 0)
        sizes.append((w, h, 1.0 if meta.get("still") else float(meta.get("duration") or 0.0)))
    return footage_ratio(sizes)


def apply_source_format(db: Session, project: Project, *, with_timeline: bool = True) -> bool:
    """For "original" aspect projects: size the canvas from the footage. Returns True if it changed.

    ``with_timeline=False`` leaves projects that already have a timeline alone (their canvas only
    changes when an edit is (re)generated, so the editor never switches shape under the user).
    """
    from app.editor.canvas import build_format

    st = dict(project.settings or {})
    if not st.get("match_source"):
        return False
    if not with_timeline and db.scalars(select(Timeline.id).where(Timeline.project_id == project.id)).first():
        return False
    ratio = project_footage_ratio(db, project)
    if ratio is None:
        return False
    fmt = build_format("original", st.get("resolution"), None, None, source_ratio=ratio)
    if st.get("canvas") == fmt["canvas"]:
        return False
    st.update(fmt)
    project.settings = st
    return True


def clip_count(db: Session, project_id: str, *, extracted: bool) -> int:
    """Edit clips of a project: uploaded by hand (extracted=False) or exported by the clip extractor (True)."""
    q = select(func.count()).select_from(MediaFile).where(MediaFile.project_id == project_id, MediaFile.kind == "video",
                                                          MediaFile.role == "clip")
    marker = func.json_extract(MediaFile.meta, "$.extracted_from")
    q = q.where(marker.is_not(None) if extracted else marker.is_(None))
    return int(db.scalar(q) or 0)
