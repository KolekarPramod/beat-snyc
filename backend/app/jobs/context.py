"""Execution context handed to job handlers (runs inside the job child process)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from app.core.db import session_scope
from app.jobs.queue import add_event
from app.models import Job
from app.services import storage


class PermanentJobError(RuntimeError):
    """Error that must not be retried (bad input, validation)."""


class RetryableJobError(RuntimeError):
    """Transient error – retried with backoff up to max_attempts."""


class JobCancelled(RuntimeError):
    pass


class JobContext:
    def __init__(self, job_id: str):
        self.job_id = job_id
        with session_scope() as db:
            job = db.get(Job, job_id)
            if job is None:
                raise PermanentJobError(f"job {job_id} not found")
            self.kind = job.kind
            self.user_id = job.user_id
            self.project_id = job.project_id
            self.payload: dict[str, Any] = dict(job.payload or {})
            self.ref_id = job.ref_id
            self.attempts = job.attempts
            self._checkpoint: dict[str, Any] = dict(job.checkpoint or {})
        self._last_progress = 0.0
        self._last_cancel_check = 0.0
        self._cancelled = False

    # ---- progress / events
    def progress(self, value: float, message: str = "", force: bool = False, extra: dict | None = None) -> None:
        now = time.monotonic()
        if not force and now - self._last_progress < 0.5 and value < 1.0:
            return
        self._last_progress = now
        value = float(max(0.0, min(1.0, value)))
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job is None:
                return
            job.progress = value
            if message:
                job.message = message[:500]
            if job.status == "cancelled":
                self._cancelled = True
            add_event(db, self.user_id, self.project_id, {
                "type": "job", "job_id": self.job_id, "kind": self.kind, "status": "running", "progress": round(value, 4),
                "message": job.message, "ref_id": self.ref_id, **(extra or {}),
            })

    def emit(self, payload: dict[str, Any]) -> None:
        with session_scope() as db:
            add_event(db, self.user_id, self.project_id, payload)

    # ---- checkpoint (render resume)
    @property
    def checkpoint(self) -> dict[str, Any]:
        return dict(self._checkpoint)

    def save_checkpoint(self, data: dict[str, Any]) -> None:
        self._checkpoint = dict(data)
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job is not None:
                job.checkpoint = dict(data)

    # ---- process tracking / cancellation
    def add_pid(self, pid: int) -> None:
        with session_scope() as db:
            job = db.get(Job, self.job_id)
            if job is not None:
                job.pids = [*list(job.pids or [])[-20:], pid]

    def is_cancelled(self) -> bool:
        if self._cancelled:
            return True
        now = time.monotonic()
        if now - self._last_cancel_check > 1.0:
            self._last_cancel_check = now
            with session_scope() as db:
                job = db.get(Job, self.job_id)
                self._cancelled = job is None or job.status == "cancelled"
        return self._cancelled

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled():
            raise JobCancelled("Job cancelled")

    @property
    def tmp_dir(self) -> Path:
        d = storage.tmp_dir(self.job_id)
        d.mkdir(parents=True, exist_ok=True)
        return d
