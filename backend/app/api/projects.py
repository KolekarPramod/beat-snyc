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
from app.jobs import queue
from app.models import Job, MediaFile, Project, User
from app.services import projects as project_svc
from app.services import storage

router = APIRouter(tags=["projects"])


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    settings: dict | None = None


@router.get("/projects")
def list_projects(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.updated_at.desc())).all()
    return {"projects": [project_out(p, project_svc.summary(db, p)) for p in rows]}


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    p = Project(user_id=user.id, name=body.name.strip(), status="empty", settings={"fps": 30, "preset": "balanced"})
    db.add(p)
    db.commit()
    storage.project_dir(user.id, p.id).mkdir(parents=True, exist_ok=True)
    return {"project": project_out(p, project_svc.summary(db, p))}


@router.get("/projects/{project_id}")
def get_project(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    project_svc.recompute_status(db, project)
    db.commit()
    return {"project": project_out(project, project_svc.summary(db, project))}


@router.patch("/projects/{project_id}")
def update_project(body: ProjectPatch, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    if body.name is not None:
        project.name = body.name.strip()
    if body.settings is not None:
        allowed = {k: v for k, v in body.settings.items() if k in ("fps", "preset", "codec", "fit", "notes")}
        project.settings = {**(project.settings or {}), **allowed}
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
