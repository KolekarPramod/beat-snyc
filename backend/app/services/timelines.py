"""Timeline versioning and generation-input gathering."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import AudioAnalysis, MediaFile, Project, Timeline, TimelineVersion, VideoAnalysis
from app.models.base import utcnow

MAX_VERSIONS = 200
COALESCE_SECONDS = 120


class GenerationInputError(ValueError):
    pass


def generation_options(project: Project, payload: dict) -> dict:
    """Generator keyword arguments from the project format, AI / edit options and scene exclusions."""
    from app.editor.canvas import resolve_format
    from app.editor.coverage import clean_edit
    from app.editor.styles import ai_params

    settings = project.settings or {}
    fmt = resolve_format(settings)
    explicit = fmt["explicit"]  # legacy projects keep the preset's canvas (e.g. vertical "reels")
    ai_opts = payload.get("ai") if payload.get("ai") is not None else settings.get("ai")
    edit = clean_edit(payload.get("edit") if payload.get("edit") is not None else settings.get("edit"))
    return {
        "duration_mode": edit["duration_mode"],
        "dedupe": edit["dedupe"],
        "fps": int(payload.get("fps") or fmt["fps"]),
        "canvas": fmt["canvas"] if explicit else None,
        "fit": fmt["fit"] if explicit else None,
        "excluded_scenes": set(settings.get("excluded_scenes") or []),
        "common_params": ai_params(ai_opts),
    }


def subject_tracks(db: Session, project_id: str, media_ids: set[str] | None = None) -> dict[str, dict]:
    """media_id -> AI reframe subject track {t, x, y} for analyzed clips."""
    rows = db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project_id, VideoAnalysis.status == "done")).all()
    out = {}
    for va in rows:
        if media_ids is not None and va.media_id not in media_ids:
            continue
        sub = (va.result or {}).get("subject") or {}
        if sub.get("t"):
            out[va.media_id] = {"t": sub["t"], "x": sub["x"], "y": sub["y"]}
    return out


def get_timeline(db: Session, project: Project) -> Timeline | None:
    return db.scalars(select(Timeline).where(Timeline.project_id == project.id)).first()


def current_version(db: Session, project: Project) -> tuple[Timeline, TimelineVersion] | None:
    tl = get_timeline(db, project)
    if not tl or not tl.current_version_id:
        return None
    v = db.get(TimelineVersion, tl.current_version_id)
    return (tl, v) if v else None


def add_version(db: Session, project: Project, doc: dict, source: str, label: str = "", coalesce: bool = False) -> TimelineVersion:
    tl = get_timeline(db, project)
    if tl is None:
        tl = Timeline(user_id=project.user_id, project_id=project.id, current_number=0)
        db.add(tl)
        db.flush()
    tl.revision = (tl.revision or 0) + 1
    if coalesce and tl.current_version_id:
        cur = db.get(TimelineVersion, tl.current_version_id)
        if cur and cur.source == "manual" and cur.created_at and utcnow() - cur.created_at < timedelta(seconds=COALESCE_SECONDS):
            cur.document = doc
            cur.label = label or cur.label
            tl.updated_at = utcnow()
            return cur
    tl.current_number += 1
    v = TimelineVersion(user_id=project.user_id, project_id=project.id, timeline_id=tl.id, number=tl.current_number,
                        document=doc, source=source, label=label)
    db.add(v)
    db.flush()
    tl.current_version_id = v.id
    tl.updated_at = utcnow()
    # retention: keep the newest MAX_VERSIONS
    old = db.scalars(select(TimelineVersion.id).where(TimelineVersion.timeline_id == tl.id)
                     .order_by(TimelineVersion.number.desc()).offset(MAX_VERSIONS)).all()
    if old:
        db.execute(delete(TimelineVersion).where(TimelineVersion.id.in_(old)))
    return v


def media_durations(db: Session, project: Project) -> tuple[dict[str, float], set[str]]:
    media = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id)).all()
    vids = {m.id: float((m.meta or {}).get("duration") or 0.0) for m in media if m.kind == "video" and m.status != "failed"}
    music = {m.id for m in media if m.kind == "audio"}
    return vids, music


def with_current_music(doc: dict, music: set[str]) -> dict:
    """An edit whose music track was replaced (one track per project) follows the project's current track."""
    audio = doc.get("audio") or {}
    if audio.get("media_id") and audio["media_id"] not in music and len(music) == 1:
        return {**doc, "audio": {**audio, "media_id": next(iter(music))}}
    return doc


def switch_music(db: Session, project: Project, music_id: str) -> bool:
    """After the music is replaced: point the current edit at the new track (a new version, so History keeps the old)."""
    cur = current_version(db, project)
    if cur is None:
        return False
    doc = cur[1].document or {}
    audio = doc.get("audio") or {}
    if not audio.get("media_id") or audio["media_id"] == music_id:
        return False
    v = add_version(db, project, {**doc, "audio": {**audio, "media_id": music_id}}, "manual",
                    label="Music replaced – regenerate to cut on the new beats")
    from app.jobs import queue

    queue.add_event(db, project.user_id, project.id, {"type": "timeline", "status": "updated", "version": v.number,
                                                      "reason": "music"})
    return True


def current_music(db: Session, project: Project) -> MediaFile | None:
    return db.scalars(select(MediaFile).where(MediaFile.project_id == project.id, MediaFile.kind == "audio",
                                              MediaFile.status != "failed").order_by(MediaFile.created_at.desc())).first()


def latest_audio_analysis(db: Session, project: Project, music: MediaFile | None = None) -> AudioAnalysis | None:
    music = music or current_music(db, project)
    if not music:
        return None
    return db.scalars(select(AudioAnalysis).where(AudioAnalysis.media_id == music.id)
                      .order_by(AudioAnalysis.created_at.desc())).first()


def generation_inputs(db: Session, project: Project) -> tuple[dict, str, MediaFile, list[dict]]:
    music = current_music(db, project)
    if music is None:
        raise GenerationInputError("Upload a music track first")
    aa = latest_audio_analysis(db, project, music)
    if aa is None or aa.status != "done":
        raise GenerationInputError("Music analysis is not finished yet")
    videos = db.scalars(select(MediaFile).where(MediaFile.project_id == project.id, MediaFile.kind == "video",
                                                MediaFile.role != "source",  # clip-extractor sources never enter an edit
                                                MediaFile.status != "failed").order_by(MediaFile.sort_index, MediaFile.created_at)).all()
    if not videos:
        raise GenerationInputError("Upload video clips or photos first")
    off = set((project.settings or {}).get("excluded_clips") or [])  # "Use in edit" unticked
    videos = [v for v in videos if v.id not in off]
    if not videos:
        raise GenerationInputError("All clips are switched off – tick “Use in edit” for at least one clip")
    analyses = {a.media_id: a for a in db.scalars(select(VideoAnalysis).where(VideoAnalysis.project_id == project.id)).all()}
    pending = [v.filename for v in videos if v.id not in analyses or analyses[v.id].status != "done"]
    if pending:
        raise GenerationInputError(f"{len(pending)} clip(s) are still being analyzed")
    clips = [{"media_id": v.id, "duration": float(v.meta.get("duration") or 0.0), "analysis": analyses[v.id].result,
              "name": v.filename, "still": bool((v.meta or {}).get("still")),
              "meta": {"creation_time": (v.meta or {}).get("creation_time") or ""}} for v in videos]
    return dict(aa.result), aa.id, music, clips
