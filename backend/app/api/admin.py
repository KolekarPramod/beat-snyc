"""Administrator endpoints: tester accounts, failed jobs, system resources, storage, feedback.

Admins manage accounts and infrastructure but do NOT get access to testers'
media, timelines or renders (no file endpoints here).
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.api.auth import user_out
from app.api.deps import require_admin
from app.api.serializers import feedback_out, job_out
from app.core.config import get_settings
from app.core.db import get_db
from app.core.lan import access_urls
from app.core.security import hash_password
from app.jobs import queue
from app.models import Feedback, Job, Project, User, UserSession
from app.rendering import hwcaps
from app.services import monitor, storage

router = APIRouter(prefix="/admin", tags=["admin"])

USERNAME_RE = r"^[a-z0-9][a-z0-9_.-]{1,31}$"


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_RE)
    password: str = Field(min_length=6, max_length=256)
    role: str = Field(default="tester", pattern="^(tester|admin)$")
    storage_quota_gb: float | None = Field(default=None, gt=0, le=10000)


class UserPatch(BaseModel):
    password: str | None = Field(default=None, min_length=6, max_length=256)
    is_active: bool | None = None
    role: str | None = Field(default=None, pattern="^(tester|admin)$")
    storage_quota_gb: float | None = Field(default=None, gt=0, le=10000)


@router.get("/users")
def list_users(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    users = db.scalars(select(User).order_by(User.created_at)).all()
    counts = dict(db.execute(select(Project.user_id, func.count()).group_by(Project.user_id)).all())
    return {"users": [{**user_out(u), "projects": int(counts.get(u.id, 0))} for u in users]}


@router.post("/users", status_code=201)
def create_user(body: UserCreate, _: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    uname = body.username.lower()
    if db.scalars(select(User).where(User.username == uname)).first():
        raise HTTPException(409, "Username already exists")
    quota = int((body.storage_quota_gb or get_settings().default_quota_gb) * 1024**3)
    u = User(username=uname, password_hash=hash_password(body.password), role=body.role, storage_quota_bytes=quota)
    db.add(u)
    db.commit()
    storage.user_dir(u.id).mkdir(parents=True, exist_ok=True)
    return {"user": user_out(u)}


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "Not found")
    if u.id == admin.id and (body.is_active is False or body.role == "tester"):
        raise HTTPException(409, "You cannot disable or demote your own account")
    if body.password:
        u.password_hash = hash_password(body.password)
        db.execute(delete(UserSession).where(UserSession.user_id == u.id))
    if body.is_active is not None:
        u.is_active = body.is_active
        if not body.is_active:
            db.execute(delete(UserSession).where(UserSession.user_id == u.id))
            for job in db.scalars(select(Job).where(Job.user_id == u.id, Job.status.in_(["queued", "running"]))).all():
                queue.cancel(db, job)
    if body.role:
        u.role = body.role
    if body.storage_quota_gb:
        u.storage_quota_bytes = int(body.storage_quota_gb * 1024**3)
    db.commit()
    return {"user": user_out(u)}


@router.delete("/users/{user_id}")
def delete_user(user_id: str, confirm: str = "", admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "Not found")
    if u.id == admin.id:
        raise HTTPException(409, "You cannot delete your own account")
    if confirm != u.username:
        raise HTTPException(400, "Pass ?confirm=<username> to delete the account and all its data")
    for job in db.scalars(select(Job).where(Job.user_id == u.id, Job.status.in_(["queued", "running"]))).all():
        queue.cancel(db, job)
    db.commit()
    storage.remove_tree(storage.user_dir(u.id))
    db.delete(u)
    db.commit()
    return {"ok": True}


@router.get("/jobs")
def admin_jobs(status: str = "failed", limit: int = 200, _: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    q = select(Job)
    if status != "all":
        q = q.where(Job.status.in_(status.split(",")))
    rows = db.scalars(q.order_by(Job.created_at.desc()).limit(max(1, min(limit, 1000)))).all()
    names = {u.id: u.username for u in db.scalars(select(User)).all()}
    return {"jobs": [{**job_out(j), "username": names.get(j.user_id)} for j in rows], "queues": queue.queue_depths()}


@router.post("/jobs/{job_id}/retry")
def admin_retry(job_id: str, _: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Not found")
    try:
        queue.retry(db, job)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    db.commit()
    return {"job": job_out(job)}


@router.post("/jobs/{job_id}/cancel")
def admin_cancel(job_id: str, _: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Not found")
    queue.cancel(db, job)
    db.commit()
    return {"job": job_out(job)}


@router.get("/system")
def admin_system(hours: float = 6, _: User = Depends(require_admin)) -> dict:
    s = get_settings()
    return {
        "current": monitor.snapshot(),
        "samples": monitor.recent_samples(hours=hours),
        "encoders": hwcaps.detect(),
        "access_urls": access_urls(),
        "queues": queue.queue_depths(),
        "limits": {"media": s.media_concurrency, "analysis": s.analysis_concurrency, "render": s.render_concurrency,
                   "preview": s.preview_concurrency, "max_active_jobs_per_user": s.max_active_jobs_per_user,
                   "min_free_disk_gb": s.min_free_disk_gb, "max_ram_percent": s.max_ram_percent,
                   "job_memory_limit_mb": s.job_memory_limit_mb},
    }


@router.get("/storage")
def admin_storage(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    users = [(u.id, u.username, u.storage_quota_bytes) for u in db.scalars(select(User).order_by(User.username)).all()]
    db.commit()  # walk the filesystem outside the transaction
    out = [{"user_id": uid, "username": name, "used_bytes": storage.dir_size(storage.user_dir(uid)), "quota_bytes": q}
           for uid, name, q in users]
    for row in out:
        u = db.get(User, row["user_id"])
        if u:
            u.storage_used_bytes = row["used_bytes"]
    db.commit()
    tmp = storage.dir_size(storage.root() / "tmp")
    uploads = storage.dir_size(storage.root() / "uploads")
    return {"users": out, "tmp_bytes": tmp, "uploads_bytes": uploads, "disk_free_gb": round(storage.disk_free_gb(), 2)}


@router.post("/janitor")
def run_janitor_now(admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    job = queue.enqueue(db, queue="maintenance", kind="maintenance.janitor", user_id=admin.id, priority=10, max_attempts=1)
    db.commit()
    return {"job": job_out(job)}


DIMENSIONS = ("auto_quality", "beat_sync", "clip_selection", "transitions", "overall")


@router.get("/feedback")
def admin_feedback(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Feedback).order_by(Feedback.created_at.desc())).all()
    names = {u.id: u.username for u in db.scalars(select(User)).all()}
    projects = {p.id: p.name for p in db.scalars(select(Project)).all()}

    def agg(items: list[Feedback]) -> dict:
        if not items:
            return {"count": 0, **{d: None for d in DIMENSIONS}}
        return {"count": len(items), **{d: round(sum(getattr(f, d) for f in items) / len(items), 2) for d in DIMENSIONS}}

    by_variant: dict[str, list[Feedback]] = defaultdict(list)
    by_user: dict[str, list[Feedback]] = defaultdict(list)
    for f in rows:
        by_variant[f.candidate_variant or "unspecified"].append(f)
        by_user[names.get(f.user_id, "?")].append(f)
    return {
        "overall": agg(list(rows)),
        "by_variant": {k: agg(v) for k, v in by_variant.items()},
        "by_tester": {k: agg(v) for k, v in by_user.items()},
        "items": [{**feedback_out(f, names.get(f.user_id)), "project_name": projects.get(f.project_id)} for f in rows[:500]],
    }


@router.get("/feedback.csv")
def admin_feedback_csv(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> StreamingResponse:
    rows = db.scalars(select(Feedback).order_by(Feedback.created_at)).all()
    names = {u.id: u.username for u in db.scalars(select(User)).all()}
    projects = {p.id: p.name for p in db.scalars(select(Project)).all()}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["created_at", "tester", "project", "variant", "timeline_version_id", *DIMENSIONS, "comment"])
    for f in rows:
        w.writerow([f.created_at.isoformat(), names.get(f.user_id, ""), projects.get(f.project_id, ""), f.candidate_variant or "",
                    f.timeline_version_id or "", *[getattr(f, d) for d in DIMENSIONS], f.comment])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="beatsync_feedback.csv"'})
