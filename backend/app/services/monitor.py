"""System resource monitoring (CPU, RAM, GPU, disk, ffmpeg processes)."""
from __future__ import annotations

import shutil
import subprocess
import time

import psutil
from sqlalchemy import delete, select

from app.core.db import session_scope
from app.models import JobEvent, SystemSample
from app.services import storage

_GPU_FIELDS = "utilization.gpu,utilization.encoder,memory.used,memory.total,temperature.gpu,name"


def gpu_stats() -> dict | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", f"--query-gpu={_GPU_FIELDS}", "--format=csv,noheader,nounits"],
                             capture_output=True, timeout=5, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    parts = [p.strip() for p in out.stdout.decode().splitlines()[0].split(",")]

    def f(x: str) -> float | None:
        try:
            return float(x)
        except ValueError:
            return None

    return {"util": f(parts[0]), "enc_util": f(parts[1]), "mem_used_mb": f(parts[2]), "mem_total_mb": f(parts[3]),
            "temp_c": f(parts[4]), "name": parts[5] if len(parts) > 5 else ""}


def ffmpeg_processes() -> list[dict]:
    out = []
    for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent", "create_time"]):
        if (p.info.get("name") or "") == "ffmpeg":
            mi = p.info.get("memory_info")
            out.append({"pid": p.info["pid"], "rss_mb": round(mi.rss / 1024**2, 1) if mi else 0.0,
                        "age_s": round(time.time() - (p.info.get("create_time") or time.time()), 1)})
    return out


def snapshot(worker_pid: int | None = None) -> dict:
    vm = psutil.virtual_memory()
    du = shutil.disk_usage(storage.root())
    rss = 0.0
    if worker_pid:
        try:
            p = psutil.Process(worker_pid)
            rss = sum(q.memory_info().rss for q in [p, *p.children(recursive=True)]) / 1024**2
        except psutil.Error:
            pass
    return {
        "ts": time.time(),
        "cpu": psutil.cpu_percent(interval=None),
        "cpu_count": psutil.cpu_count(),
        "load_avg": list(psutil.getloadavg()),
        "ram": vm.percent,
        "ram_used_gb": round(vm.used / 1024**3, 2),
        "ram_total_gb": round(vm.total / 1024**3, 2),
        "disk_free_gb": round(du.free / 1024**3, 2),
        "disk_total_gb": round(du.total / 1024**3, 2),
        "gpu": gpu_stats(),
        "ffmpeg": ffmpeg_processes(),
        "worker_rss_mb": round(rss, 1),
    }


def record_sample(worker_pid: int | None = None) -> dict:
    snap = snapshot(worker_pid)
    gpu = snap["gpu"] or {}
    with session_scope() as db:
        db.add(SystemSample(ts=snap["ts"], cpu=snap["cpu"], ram=snap["ram"], disk_free_gb=snap["disk_free_gb"],
                            gpu_util=gpu.get("util"), gpu_mem_used_mb=gpu.get("mem_used_mb"), gpu_enc_util=gpu.get("enc_util"),
                            ffmpeg_procs=len(snap["ffmpeg"]), worker_rss_mb=snap["worker_rss_mb"]))
    return snap


def recent_samples(hours: float = 24, max_points: int = 600) -> list[dict]:
    since = time.time() - hours * 3600
    with session_scope() as db:
        rows = db.scalars(select(SystemSample).where(SystemSample.ts >= since).order_by(SystemSample.ts)).all()
        step = max(1, len(rows) // max_points)
        return [{"ts": r.ts, "cpu": r.cpu, "ram": r.ram, "disk_free_gb": r.disk_free_gb, "gpu_util": r.gpu_util,
                 "gpu_enc_util": r.gpu_enc_util, "gpu_mem_used_mb": r.gpu_mem_used_mb, "ffmpeg_procs": r.ffmpeg_procs,
                 "worker_rss_mb": r.worker_rss_mb} for r in rows[::step]]


def prune(keep_hours: float = 24, event_hours: float = 6) -> None:
    now = time.time()
    with session_scope() as db:
        db.execute(delete(SystemSample).where(SystemSample.ts < now - keep_hours * 3600))
        db.execute(delete(JobEvent).where(JobEvent.created_at < now - event_hours * 3600))
