"""Persistent SQLite-backed job queue (replaces Redis/Celery).

Claiming is atomic across processes: one ``BEGIN IMMEDIATE`` transaction with
``UPDATE ... WHERE id = (SELECT ...) RETURNING``. A per-user fairness cap keeps
one tester from starving others.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import get_engine, session_scope
from app.models import Job, JobEvent
from app.models.base import new_id

log = logging.getLogger(__name__)

QUEUES = ("media", "analysis", "render", "preview", "maintenance")
TERMINAL = ("succeeded", "failed", "cancelled")


def enqueue(
    db: Session,
    *,
    queue: str,
    kind: str,
    user_id: str,
    project_id: str | None = None,
    payload: dict[str, Any] | None = None,
    priority: int = 100,
    max_attempts: int = 3,
    ref_id: str | None = None,
) -> Job:
    if queue not in QUEUES:
        raise ValueError(f"unknown queue {queue}")
    job = Job(
        id=new_id(), queue=queue, kind=kind, user_id=user_id, project_id=project_id, payload=payload or {},
        priority=priority, max_attempts=max_attempts, ref_id=ref_id, created_at=time.time(), run_after=0.0,
        status="queued", progress=0.0, message="Queued", checkpoint={}, pids=[], result={},
    )
    db.add(job)
    db.flush()
    add_event(db, user_id, project_id, {"type": "job", "job_id": job.id, "kind": kind, "status": "queued",
                                        "progress": 0.0, "message": "Queued", "ref_id": ref_id})
    return job


def add_event(db: Session, user_id: str, project_id: str | None, payload: dict[str, Any]) -> None:
    db.add(JobEvent(user_id=user_id, project_id=project_id, payload=payload, created_at=time.time()))


def emit(user_id: str, project_id: str | None, payload: dict[str, Any]) -> None:
    with session_scope() as db:
        add_event(db, user_id, project_id, payload)


_CLAIM_SQL = text(
    """
    UPDATE jobs SET status='running', worker_id=:wid, heartbeat_at=:now, started_at=:now,
           attempts=attempts+1, message='Starting', error=NULL
    WHERE id = (
        SELECT id FROM jobs
        WHERE queue=:queue AND status='queued' AND run_after<=:now
          AND user_id NOT IN (
              SELECT user_id FROM jobs WHERE status='running' GROUP BY user_id HAVING COUNT(*) >= :cap
          )
        ORDER BY priority, created_at
        LIMIT 1
    )
    RETURNING id, kind, user_id, project_id, attempts, max_attempts
    """
)


def claim(queue: str, worker_id: str, per_user_cap: int) -> dict[str, Any] | None:
    eng = get_engine()
    with eng.begin() as conn:
        row = conn.execute(_CLAIM_SQL, {"wid": worker_id, "now": time.time(), "queue": queue, "cap": per_user_cap}).mappings().first()
        return dict(row) if row else None


def heartbeat(job_ids: list[str], worker_id: str) -> None:
    if not job_ids:
        return
    with get_engine().begin() as conn:
        for jid in job_ids:
            conn.execute(text("UPDATE jobs SET heartbeat_at=:now WHERE id=:id AND worker_id=:wid AND status='running'"),
                         {"now": time.time(), "id": jid, "wid": worker_id})


def backoff_seconds(attempts: int) -> float:
    return min(300.0, 5.0 * (2 ** max(0, attempts - 1)))


def finish(job_id: str, *, status: str, error: str | None = None, result: dict | None = None, retryable: bool = False) -> str:
    """Mark a running job finished. Returns the final status (may be 'queued' when retried)."""
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return "missing"
        if job.status == "cancelled":
            final = "cancelled"
        elif status == "failed" and retryable and job.attempts < job.max_attempts:
            job.status = "queued"
            job.run_after = time.time() + backoff_seconds(job.attempts)
            job.message = f"Retrying after error: {error}"[:500]
            job.error = error
            job.worker_id = None
            final = "queued"
        else:
            job.status = status
            job.error = error
            job.finished_at = time.time()
            if status == "succeeded":
                job.progress = 1.0
                job.message = "Done"
            elif status == "failed":
                job.message = (error or "Failed")[:500]
            final = status
        if result is not None:
            job.result = result
        job.pids = []
        add_event(db, job.user_id, job.project_id, {
            "type": "job", "job_id": job.id, "kind": job.kind, "status": final, "progress": job.progress,
            "message": job.message, "error": job.error, "ref_id": job.ref_id,
        })
        return final


def cancel(db: Session, job: Job) -> None:
    if job.status in TERMINAL:
        return
    job.status = "cancelled"
    job.finished_at = time.time()
    job.message = "Cancelled"
    add_event(db, job.user_id, job.project_id, {"type": "job", "job_id": job.id, "kind": job.kind, "status": "cancelled",
                                                "progress": job.progress, "message": "Cancelled", "ref_id": job.ref_id})


def retry(db: Session, job: Job) -> None:
    if job.status not in ("failed", "cancelled"):
        raise ValueError("Only failed or cancelled jobs can be retried")
    job.status = "queued"
    job.attempts = 0
    job.run_after = 0.0
    job.error = None
    job.finished_at = None
    job.message = "Queued (manual retry)"
    add_event(db, job.user_id, job.project_id, {"type": "job", "job_id": job.id, "kind": job.kind, "status": "queued",
                                                "progress": 0.0, "message": job.message, "ref_id": job.ref_id})


def queue_depths() -> dict[str, dict[str, int]]:
    with get_engine().begin() as conn:
        rows = conn.execute(text("SELECT queue, status, COUNT(*) c FROM jobs WHERE status IN ('queued','running') GROUP BY queue, status")).all()
    out: dict[str, dict[str, int]] = {q: {"queued": 0, "running": 0} for q in QUEUES}
    for q, st, c in rows:
        out.setdefault(q, {})[st] = c
    return out
