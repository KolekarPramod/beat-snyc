"""Worker supervisor: ``python -m app.jobs.worker``.

* fixed concurrency per queue (from settings) – never unlimited
* each job runs in a child process in its own process group (killable as a unit)
* heartbeats, cancellation, memory (RSS) and wall-clock limits
* admission control: no new jobs when RAM is high or disk is low
* stale-job recovery on startup and periodically (requeue + kill orphan ffmpeg)
* periodic system monitoring samples and janitor scheduling
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import psutil
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import init_engine, session_scope
from app.core.logging import setup_logging
from app.jobs import queue
from app.models import Job
from app.services import monitor, storage

log = logging.getLogger("beatsync.worker")
BACKEND_DIR = Path(__file__).resolve().parents[2]


@dataclass
class Running:
    job_id: str
    queue: str
    proc: subprocess.Popen
    started: float
    user_id: str


def _pid_alive(pid: int) -> bool:
    try:
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def kill_job_pids(pids: list[int]) -> int:
    """Kill orphaned ffmpeg processes recorded for a job (only if they really are our ffmpeg)."""
    root = str(storage.root())
    killed = 0
    for pid in pids or []:
        try:
            p = psutil.Process(pid)
            cmd = " ".join(p.cmdline())
        except psutil.Error:
            continue
        if "ffmpeg" in (p.name() or "") and root in cmd:
            try:
                p.kill()
                killed += 1
            except psutil.Error:
                pass
    return killed


def _kill_group(proc: subprocess.Popen, grace: float = 5.0) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.time() + grace
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _tree_rss_mb(pid: int) -> float:
    try:
        p = psutil.Process(pid)
        procs = [p, *p.children(recursive=True)]
    except psutil.Error:
        return 0.0
    total = 0
    for q in procs:
        try:
            total += q.memory_info().rss
        except psutil.Error:
            pass
    return total / 1024**2


class Supervisor:
    def __init__(self) -> None:
        self.s = get_settings()
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{int(time.time())}"
        self.running: dict[str, Running] = {}
        self.stopping = False
        self.limits = {
            "media": self.s.media_concurrency,
            "analysis": self.s.analysis_concurrency,
            "render": self.s.render_concurrency,
            "preview": self.s.preview_concurrency,
            "maintenance": self.s.maintenance_concurrency,
        }
        self._t_hb = self._t_recover = self._t_monitor = self._t_resources_msg = 0.0
        self._t_janitor = 0.0
        self._t_prune = time.time()
        self.log_dir = storage.root() / "logs" / "jobs"
        self.log_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- lifecycle
    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)
        log.info("worker %s starting (limits %s)", self.worker_id, self.limits)
        from app.rendering import hwcaps

        try:
            caps = hwcaps.detect(force=True)
            log.info("encoder capabilities: %s", caps)
        except Exception as e:  # noqa: BLE001
            log.warning("hwcaps detection failed: %s", e)
        self.recover_stale(startup=True)
        while not self.stopping:
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - keep the supervisor alive
                log.exception("supervisor tick failed")
                time.sleep(2)
            time.sleep(0.5)
        self.shutdown()

    def _on_signal(self, signum, _frame) -> None:  # type: ignore[no-untyped-def]
        log.info("signal %s received – shutting down", signum)
        self.stopping = True

    def shutdown(self) -> None:
        for r in list(self.running.values()):
            log.info("stopping job %s", r.job_id)
            _kill_group(r.proc)
            with session_scope() as db:
                job = db.get(Job, r.job_id)
                if job and job.status == "running":
                    job.status = "queued"
                    job.attempts = max(0, job.attempts - 1)  # interruption by shutdown does not count
                    job.worker_id = None
                    job.message = "Interrupted by shutdown – will resume"
                    queue.add_event(db, job.user_id, job.project_id, {"type": "job", "job_id": job.id, "kind": job.kind,
                                                                      "status": "queued", "progress": job.progress,
                                                                      "message": job.message, "ref_id": job.ref_id})
        self.running.clear()
        log.info("worker stopped")

    # ------------------------------------------------------------- main tick
    def tick(self) -> None:
        now = time.time()
        self.reap()
        self.enforce_limits()
        if now - self._t_hb >= 5:
            queue.heartbeat(list(self.running), self.worker_id)
            self._t_hb = now
        if now - self._t_recover >= 30:
            self.recover_stale()
            self._t_recover = now
        if now - self._t_monitor >= 5:
            try:
                monitor.record_sample(worker_pid=os.getpid())
            except Exception:  # noqa: BLE001
                log.exception("monitor sample failed")
            self._t_monitor = now
        if now - self._t_janitor >= 15 * 60:
            self.schedule_janitor()
            self._t_janitor = now
        if now - self._t_prune >= 3600:
            monitor.prune()
            self._t_prune = now
        ok, reason = self.admission()
        if not ok:
            if now - self._t_resources_msg > 60:
                self._mark_waiting(reason)
                self._t_resources_msg = now
            return
        for q, limit in self.limits.items():
            while sum(1 for r in self.running.values() if r.queue == q) < max(1, limit) and not self.stopping:
                if q == "render" and not self.render_disk_ok():
                    break
                row = queue.claim(q, self.worker_id, self.s.max_active_jobs_per_user)
                if not row:
                    break
                self.spawn(row, q)

    def admission(self) -> tuple[bool, str]:
        ram = psutil.virtual_memory().percent
        if ram > self.s.max_ram_percent:
            return False, f"RAM usage {ram:.0f}% above {self.s.max_ram_percent:.0f}%"
        free = storage.disk_free_gb()
        if free < self.s.min_free_disk_gb:
            return False, f"Free disk {free:.1f} GB below {self.s.min_free_disk_gb:.0f} GB"
        return True, ""

    def render_disk_ok(self) -> bool:
        # 4K renders need room for pieces + output; require extra headroom
        return storage.disk_free_gb() >= self.s.min_free_disk_gb + 10

    def _mark_waiting(self, reason: str) -> None:
        log.warning("admission paused: %s", reason)
        with session_scope() as db:
            for job in db.scalars(select(Job).where(Job.status == "queued")).all():
                job.message = f"Waiting for resources: {reason}"

    def spawn(self, row: dict, q: str) -> None:
        jid = row["id"]
        logf = open(self.log_dir / f"{jid}.log", "ab")  # noqa: SIM115
        env = dict(os.environ)
        env["PYTHONPATH"] = str(BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.jobs.runner", jid], cwd=str(BACKEND_DIR), stdout=logf, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        logf.close()
        self.running[jid] = Running(jid, q, proc, time.time(), row["user_id"])
        log.info("spawned job %s (%s/%s) pid=%s", jid, q, row["kind"], proc.pid)

    def reap(self) -> None:
        for jid, r in list(self.running.items()):
            rc = r.proc.poll()
            if rc is None:
                continue
            del self.running[jid]
            with session_scope() as db:
                job = db.get(Job, jid)
                still_running = job is not None and job.status == "running"
            if still_running:
                log.warning("job %s child exited with %s while running", jid, rc)
                queue.finish(jid, status="failed", error=f"Worker process crashed (exit code {rc})", retryable=True)

    def enforce_limits(self) -> None:
        if not self.running:
            return
        with session_scope() as db:
            statuses = {j.id: j.status for j in db.scalars(select(Job).where(Job.id.in_(list(self.running)))).all()}
        for jid, r in list(self.running.items()):
            if statuses.get(jid) == "cancelled":
                log.info("cancelling job %s", jid)
                _kill_group(r.proc, grace=2)
                del self.running[jid]
                queue.finish(jid, status="cancelled")
                continue
            rss = _tree_rss_mb(r.proc.pid)
            if rss > self.s.job_memory_limit_mb:
                log.error("job %s exceeded memory limit (%.0f MB)", jid, rss)
                _kill_group(r.proc, grace=1)
                del self.running[jid]
                queue.finish(jid, status="failed", error=f"Exceeded memory limit ({rss:.0f} MB > {self.s.job_memory_limit_mb} MB)")
                continue
            if time.time() - r.started > self.s.job_timeout_s:
                log.error("job %s exceeded timeout", jid)
                _kill_group(r.proc, grace=2)
                del self.running[jid]
                queue.finish(jid, status="failed", error="Job exceeded maximum run time", retryable=True)

    def recover_stale(self, startup: bool = False) -> int:
        now = time.time()
        recovered = 0
        with session_scope() as db:
            jobs = db.scalars(select(Job).where(Job.status == "running")).all()
            for job in jobs:
                if job.id in self.running:
                    continue
                owner_alive = False
                if job.worker_id and job.worker_id != self.worker_id:
                    parts = job.worker_id.split(":")
                    if len(parts) >= 2 and parts[0] == socket.gethostname() and parts[1].isdigit():
                        owner_alive = _pid_alive(int(parts[1])) and not startup
                stale = (job.heartbeat_at or 0) < now - self.s.heartbeat_stale_s
                if (startup and job.worker_id != self.worker_id) or (stale and not owner_alive):
                    killed = kill_job_pids(list(job.pids or []))
                    if job.attempts < job.max_attempts:
                        job.status = "queued"
                        job.run_after = now
                        job.message = "Recovered after worker interruption – resuming"
                    else:
                        job.status = "failed"
                        job.error = "Worker lost too many times"
                        job.finished_at = now
                        job.message = job.error
                    job.worker_id = None
                    job.pids = []
                    queue.add_event(db, job.user_id, job.project_id, {"type": "job", "job_id": job.id, "kind": job.kind,
                                                                      "status": job.status, "progress": job.progress,
                                                                      "message": job.message, "ref_id": job.ref_id})
                    log.warning("recovered stale job %s (%s), killed %d orphan ffmpeg", job.id, job.status, killed)
                    recovered += 1
        return recovered

    def schedule_janitor(self) -> None:
        with session_scope() as db:
            pending = db.scalars(select(Job).where(Job.kind == "maintenance.janitor", Job.status.in_(["queued", "running"]))).first()
            if pending:
                return
            from app.models import User

            admin = db.scalars(select(User).where(User.role == "admin")).first()
            if admin is None:
                return
            queue.enqueue(db, queue="maintenance", kind="maintenance.janitor", user_id=admin.id, priority=500, max_attempts=1)


def main() -> None:
    setup_logging("beatsync.worker")
    init_engine()
    storage.ensure_dirs()
    Supervisor().run_forever()


if __name__ == "__main__":
    main()
