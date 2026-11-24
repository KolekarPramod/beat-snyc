"""Small HTTP client for BeatSync used by smoke_e2e.py and load_test.py (uses httpx from backend/.venv)."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import httpx

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".3gp", ".mpg", ".wmv"}


class Client:
    def __init__(self, base: str, username: str, password: str, timeout: float = 120):
        self.base = base.rstrip("/")
        self.username = username
        self.http = httpx.Client(base_url=self.base, headers={"X-BeatSync": "1"}, timeout=timeout, verify=False)
        r = self.http.post("/api/auth/login", json={"username": username, "password": password})
        r.raise_for_status()
        self.user = r.json()["user"]

    # -- basic verbs
    def get(self, url: str, **kw):  # type: ignore[no-untyped-def]
        return self.http.get(url, **kw)

    def post(self, url: str, body: dict | None = None):  # type: ignore[no-untyped-def]
        return self.http.post(url, json=body or {})

    def ok(self, r: httpx.Response) -> dict:
        if r.status_code >= 400:
            raise RuntimeError(f"{r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:400]}")
        return r.json()

    # -- workflow helpers
    def create_project(self, name: str) -> str:
        return self.ok(self.post("/api/projects", {"name": name}))["project"]["id"]

    def upload(self, pid: str, path: Path, kind: str, interrupt_after: int | None = None, role: str = "clip",
               progress=None) -> dict:  # type: ignore[no-untyped-def]
        size = path.stat().st_size
        key = f"{path.name}:{size}:{int(path.stat().st_mtime)}"
        up = self.ok(self.post(f"/api/projects/{pid}/uploads", {"filename": path.name, "size": size, "kind": kind,
                                                                 "client_key": key, "role": role}))["upload"]
        cs = up["chunk_size"]
        with open(path, "rb") as fh:
            for n in range(up["total_chunks"]):
                if n in up["received"]:
                    continue
                if interrupt_after is not None and n >= interrupt_after:
                    # simulate a dropped connection, then "refresh" and resume with the same client key
                    again = self.ok(self.post(f"/api/projects/{pid}/uploads", {"filename": path.name, "size": size, "kind": kind, "client_key": key}))["upload"]
                    assert again["id"] == up["id"], "resume returned a different session"
                    return self.upload(pid, path, kind, interrupt_after=None) | {"resumed_from": len(again["received"])}
                fh.seek(n * cs)
                data = fh.read(cs)
                for attempt in range(4):
                    r = self.http.put(f"/api/uploads/{up['id']}/chunks/{n}", content=data,
                                      headers={"Content-Type": "application/octet-stream"})
                    if r.status_code == 200:
                        break
                    time.sleep(1 + attempt)
                else:
                    raise RuntimeError(f"chunk {n} failed: {r.status_code} {r.text}")
                if progress:
                    progress(n + 1, up["total_chunks"])
        return self.ok(self.post(f"/api/uploads/{up['id']}/complete"))["media"]

    def wait_jobs(self, pid: str, timeout: float = 3600, label: str = "", poll: float = 2.0) -> None:
        t0 = time.time()
        last = ""
        while time.time() - t0 < timeout:
            jobs = self.ok(self.get(f"/api/projects/{pid}/jobs?active=true"))["jobs"]
            if not jobs:
                return
            msg = f"{label}{len(jobs)} active: " + ", ".join(f"{j['kind']}({int(j['progress'] * 100)}%)" for j in jobs[:4])
            if msg != last:
                print("   ", msg, flush=True)
                last = msg
            time.sleep(poll)
        raise TimeoutError(f"jobs did not finish in {timeout}s")

    def failed_jobs(self, pid: str) -> list[dict]:
        return [j for j in self.ok(self.get(f"/api/projects/{pid}/jobs"))["jobs"] if j["status"] == "failed"]


def find_clips(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTS and p.is_file())


def ffprobe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
                         capture_output=True, check=True)
    return json.loads(out.stdout)


def admin_client(base: str) -> Client:
    user = os.environ.get("BS_ADMIN_USER", "admin")
    pw = os.environ.get("BS_ADMIN_PASSWORD")
    if not pw:
        raise SystemExit("Set BS_ADMIN_USER and BS_ADMIN_PASSWORD for the admin account")
    return Client(base, user, pw)
