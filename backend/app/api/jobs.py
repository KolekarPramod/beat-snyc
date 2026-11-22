"""Job listing / retry / cancel for the current user's projects."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, owned, owned_project
from app.api.serializers import job_out
from app.core.db import get_db
from app.jobs import queue
from app.models import Job, Project, User

router = APIRouter(tags=["jobs"])


@router.get("/projects/{project_id}/jobs")
def list_jobs(active: bool = False, limit: int = 100, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    q = select(Job).where(Job.project_id == project.id)
    if active:
        q = q.where(Job.status.in_(["queued", "running"]))
    rows = db.scalars(q.order_by(Job.created_at.desc()).limit(max(1, min(limit, 500)))).all()
    return {"jobs": [job_out(j) for j in rows]}


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    job = owned(db, Job, job_id, user)
    try:
        queue.retry(db, job)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    db.commit()
    return {"job": job_out(job)}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    job = owned(db, Job, job_id, user)
    queue.cancel(db, job)
    db.commit()
    return {"job": job_out(job)}
