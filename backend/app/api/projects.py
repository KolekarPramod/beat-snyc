"""Project CRUD (scoped to the current user)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import NOT_FOUND, current_user, end_transaction, owned_project
from app.api.serializers import project_out
from app.core.db import get_db
from app.editor.canvas import CanvasError, build_format, catalog
from app.editor.coverage import clean_edit
from app.jobs import queue
from app.models import Job, MediaFile, Project, User
from app.services import projects as project_svc
from app.services import storage

router = APIRouter(tags=["projects"])


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # output format (New Project wizard); omitted -> 16:9 4K 30 fps (previous behaviour)
    aspect: str | None = None
    resolution: str | None = None
    canvas: list[int] | None = None
    fps: int | None = None
    fit: str | None = None
    ai: dict | None = None
    edit: dict | None = None  # {duration_mode: "audio" | "videos", dedupe: bool}


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    settings: dict | None = None


AI_KEYS = {"scene_selection", "scene_keep", "highlights", "ranking", "intensity", "remove_silence", "trim_music_silence"}


def _clean_ai(v: object) -> dict:
    if not isinstance(v, dict):
        raise HTTPException(422, "ai must be an object")
    out: dict = {}
    for k, val in v.items():
        if k not in AI_KEYS:
            continue
        if k == "scene_keep":
            try:
                f = float(val)
            except (TypeError, ValueError) as e:
                raise HTTPException(422, "ai.scene_keep must be a number") from e
            if not 0.2 <= f <= 1.0:
                raise HTTPException(422, "ai.scene_keep must be within 0.2–1")
            out[k] = round(f, 3)
        else:
            out[k] = bool(val)
    return out


def _clean_edit(v: object) -> dict:
    try:
        return clean_edit(v)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


def _clean_excluded(v: object) -> list[str]:
    if not isinstance(v, list) or len(v) > 5000 or not all(isinstance(x, str) and 0 < len(x) <= 80 and ":" in x for x in v):
        raise HTTPException(422, "excluded_scenes must be a list of 'media_id:scene_index' keys")
    return sorted(set(v))


def _clean_excluded_clips(v: object) -> list[str]:
    """Media ids switched off for auto edits ("Use in edit" unticked on the Analysis page)."""
    if not isinstance(v, list) or len(v) > 5000 or not all(isinstance(x, str) and 0 < len(x) <= 64 for x in v):
        raise HTTPException(422, "excluded_clips must be a list of media ids")
    return sorted(set(v))


@router.get("/formats")
def formats() -> dict:
    """Aspect ratios, resolutions, frame rates and fit modes for the New Project wizard."""
    return catalog()


@router.get("/projects")
def list_projects(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.updated_at.desc())).all()
    if any([project_svc.apply_source_format(db, p, with_timeline=False) for p in rows]):
        db.commit()
    return {"projects": [project_out(p, project_svc.summary(db, p)) for p in rows]}


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    try:
        fmt = build_format(body.aspect, body.resolution, body.fps or 30, body.fit or "smart", body.canvas)
    except CanvasError as e:
        raise HTTPException(422, str(e)) from e
    settings = {"fps": 30, "preset": "balanced", **fmt}
    if body.ai is not None:
        settings["ai"] = _clean_ai(body.ai)
    if body.edit is not None:
        settings["edit"] = _clean_edit(body.edit)
    p = Project(user_id=user.id, name=body.name.strip(), status="empty", settings=settings)
    db.add(p)
    db.commit()
    storage.project_dir(user.id, p.id).mkdir(parents=True, exist_ok=True)
    return {"project": project_out(p, project_svc.summary(db, p))}


@router.get("/projects/{project_id}")
def get_project(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    project_svc.recompute_status(db, project)
    project_svc.apply_source_format(db, project, with_timeline=False)
    db.commit()
    return {"project": project_out(project, project_svc.summary(db, project))}


@router.patch("/projects/{project_id}")
def update_project(body: ProjectPatch, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    if body.name is not None:
        project.name = body.name.strip()
    if body.settings is not None:
        st = body.settings
        allowed = {k: v for k, v in st.items() if k in ("preset", "codec", "notes")}
        cur = dict(project.settings or {})
        try:
            if "canvas" in st:
                allowed.update(build_format(None, st.get("resolution"), st.get("fps"), st.get("fit"), st["canvas"]))
            elif "aspect" in st or "resolution" in st:
                aspect = st.get("aspect") or ("original" if cur.get("match_source") else cur.get("aspect"))
                ratio = project_svc.project_footage_ratio(db, project) if aspect == "original" else None
                allowed.update(build_format(aspect, st.get("resolution") or cur.get("resolution"),
                                            st.get("fps"), st.get("fit"), source_ratio=ratio))
            elif "fps" in st or "fit" in st:
                # frame rate / fit only: leave the canvas (legacy projects keep the preset's)
                fmt = build_format(None, None, st.get("fps"), st.get("fit"), cur.get("canvas") or [3840, 2160])
                allowed.update({k: fmt[k] for k in ("fps", "fit") if k in fmt})
        except CanvasError as e:
            raise HTTPException(422, str(e)) from e
        if "ai" in st:
            allowed["ai"] = _clean_ai(st["ai"])
        if "edit" in st:
            allowed["edit"] = _clean_edit({**(cur.get("edit") or {}), **(st["edit"] or {})} if isinstance(st["edit"], dict) else st["edit"])
        if "excluded_scenes" in st:
            allowed["excluded_scenes"] = _clean_excluded(st["excluded_scenes"])
        if "excluded_clips" in st:
            allowed["excluded_clips"] = _clean_excluded_clips(st["excluded_clips"])
        project.settings = {**cur, **allowed}
    db.commit()
    return {"project": project_out(project, project_svc.summary(db, project))}


@router.delete("/projects/{project_id}")
def delete_project(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    for job in db.scalars(select(Job).where(Job.project_id == project.id, Job.status.in_(["queued", "running"]))).all():
        queue.cancel(db, job)
    db.commit()
    running = db.scalars(select(Job).where(Job.project_id == project.id, Job.status == "running")).first()
    if running:
        raise HTTPException(409, "A job is still stopping – try again in a few seconds")
    db.delete(db.merge(project))
    db.commit()
    project_svc.delete_project_files(project)  # filesystem work after the transaction
    return {"ok": True}


@router.get("/projects/{project_id}/thumb")
def project_thumb(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> FileResponse:
    m = db.get(MediaFile, project.thumb_media_id) if project.thumb_media_id else None
    if m is None or m.user_id != project.user_id or not m.thumb_path:
        raise NOT_FOUND
    path = storage.within(m.thumb_path, storage.user_dir(project.user_id))
    end_transaction(db)
    if not Path(path).exists():
        raise NOT_FOUND
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})
