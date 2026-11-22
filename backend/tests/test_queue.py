"""SQLite job queue + worker supervisor: atomic claims, fairness, retries, recovery, cancellation, admission."""
from __future__ import annotations

import multiprocessing as mp
import os
import time

import psutil
import pytest

from app.core.config import get_settings
from app.core.db import session_scope
from app.jobs import queue
from app.jobs.worker import Supervisor
from app.models import Job
from tests.conftest import make_user


def _enqueue(n: int, user_id: str, kind: str = "noop", q: str = "maintenance") -> list[str]:
    ids = []
    with session_scope() as db:
        for _ in range(n):
            ids.append(queue.enqueue(db, queue=q, kind=kind, user_id=user_id).id)
    return ids


def _clear_jobs() -> None:
    with session_scope() as db:
        db.query(Job).delete()


def _claimer(n: int, out) -> None:  # type: ignore[no-untyped-def]
    from app.core.db import init_engine
    from app.jobs import queue as q

    init_engine()
    got = []
    for _ in range(n):
        row = q.claim("maintenance", f"w{os.getpid()}", per_user_cap=1000)
        if row:
            got.append(row["id"])
    out.put(got)


def test_concurrent_claims_are_exclusive():
    _clear_jobs()
    uid = make_user("q_user")
    ids = _enqueue(60, uid)
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_claimer, args=(30, out)) for _ in range(4)]
    for p in procs:
        p.start()
    results = [out.get(timeout=120) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    claimed = [j for r in results for j in r]
    assert len(claimed) == len(set(claimed)) == 60
    assert set(claimed) == set(ids)


def test_per_user_fairness_cap():
    _clear_jobs()
    a, b = make_user("fair_a"), make_user("fair_b")
    _enqueue(5, a)
    _enqueue(1, b)
    first = queue.claim("maintenance", "w", per_user_cap=2)
    second = queue.claim("maintenance", "w", per_user_cap=2)
    third = queue.claim("maintenance", "w", per_user_cap=2)
    assert [first["user_id"], second["user_id"]] == [a, a]
    assert third["user_id"] == b  # user A is capped, B is not starved
    assert queue.claim("maintenance", "w", per_user_cap=2) is None


def test_retry_with_backoff_then_fail():
    _clear_jobs()
    uid = make_user("retry_user")
    from app.jobs.runner import run

    with session_scope() as db:
        jid = queue.enqueue(db, queue="maintenance", kind="test.fail", user_id=uid, max_attempts=2).id
    row = queue.claim("maintenance", "w", 10)
    run(row["id"])
    with session_scope() as db:
        j = db.get(Job, jid)
        assert j.status == "queued" and j.run_after > time.time() and "simulated" in (j.error or "")
        j.run_after = 0
    row = queue.claim("maintenance", "w", 10)
    run(row["id"])
    with session_scope() as db:
        j = db.get(Job, jid)
        assert j.status == "failed" and j.attempts == 2


def test_stale_job_recovery_and_orphan_kill():
    _clear_jobs()
    uid = make_user("stale_user")
    # an orphan ffmpeg left by a "crashed" worker
    import subprocess

    out = get_settings().storage_dir / "tmp" / "orphan.mp4"
    proc = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-re", "-f", "lavfi", "-i", "color=black:s=32x32:r=5:d=60",
                             str(out)], stdin=subprocess.DEVNULL)
    with session_scope() as db:
        j = queue.enqueue(db, queue="maintenance", kind="noop", user_id=uid)
        j.status = "running"
        j.worker_id = "otherhost:999999:1"
        j.heartbeat_at = time.time() - 600
        j.pids = [proc.pid]
        jid = j.id
    sup = Supervisor()
    assert sup.recover_stale() == 1
    proc.wait(timeout=10)
    assert proc.returncode != 0  # killed
    with session_scope() as db:
        j = db.get(Job, jid)
        assert j.status == "queued" and j.pids == []


def test_supervisor_runs_and_cancels_jobs():
    _clear_jobs()
    uid = make_user("sup_user")
    with session_scope() as db:
        jid = queue.enqueue(db, queue="maintenance", kind="test.ffmpeg_sleep", user_id=uid).id
    sup = Supervisor()
    sup.limits = {"maintenance": 1, "media": 0, "analysis": 0, "render": 0, "preview": 0}
    sup.limits = {k: v for k, v in sup.limits.items() if v}
    sup.tick()
    assert jid in sup.running
    child = sup.running[jid].proc
    # wait until the child has started ffmpeg and recorded its pid
    deadline = time.time() + 60
    ff_pid = None
    while time.time() < deadline and ff_pid is None:
        with session_scope() as db:
            pids = db.get(Job, jid).pids
        ff_pid = pids[0] if pids else None
        time.sleep(0.2)
    assert ff_pid and psutil.pid_exists(ff_pid)
    with session_scope() as db:
        queue.cancel(db, db.get(Job, jid))
    sup.tick()
    assert jid not in sup.running
    assert child.poll() is not None
    time.sleep(0.5)
    assert not psutil.pid_exists(ff_pid) or psutil.Process(ff_pid).status() == psutil.STATUS_ZOMBIE
    with session_scope() as db:
        assert db.get(Job, jid).status == "cancelled"


def test_concurrency_limit_respected():
    _clear_jobs()
    uid = make_user("limit_user")
    _enqueue(3, uid, kind="test.ffmpeg_sleep")
    sup = Supervisor()
    sup.limits = {"maintenance": 2}
    sup.s = get_settings().model_copy(update={"max_active_jobs_per_user": 10})
    try:
        sup.tick()
        assert len(sup.running) == 2
        sup.tick()
        assert len(sup.running) == 2
    finally:
        sup.shutdown()
    with session_scope() as db:
        assert {j.status for j in db.query(Job).all()} == {"queued"}  # shutdown requeues without counting attempts


def test_admission_control_low_disk():
    sup = Supervisor()
    sup.s = get_settings().model_copy(update={"min_free_disk_gb": 10**9})
    ok, reason = sup.admission()
    assert not ok and "disk" in reason.lower()
    sup.s = get_settings().model_copy(update={"min_free_disk_gb": 0, "max_ram_percent": 0})
    ok, reason = sup.admission()
    assert not ok and "RAM" in reason


@pytest.fixture(autouse=True, scope="module")
def _cleanup():
    yield
    _clear_jobs()
