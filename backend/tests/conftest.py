"""Shared fixtures. Every test session uses an isolated storage dir + SQLite DB.

Synthetic media is generated with ffmpeg / numpy (no binaries in the repo).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

# children spawned by tests (multiprocessing) inherit the same test root via the environment
_TMP = Path(os.environ.setdefault("BS_TEST_ROOT", tempfile.mkdtemp(prefix="beatsync-test-")))
os.environ["BS_STORAGE_DIR"] = str(_TMP / "storage")
os.environ["BS_DATABASE_URL"] = f"sqlite:///{_TMP / 'storage' / 'db' / 'test.db'}"
os.environ["BS_TEST_HANDLERS"] = "1"
os.environ["BS_MIN_FREE_DISK_GB"] = "1"
os.environ["BS_FRONTEND_DIST"] = str(_TMP / "nodist")
# server-side copy folders ("Save all" of the clip extractor, downloaded exports) never point into the repo in tests
os.environ["BS_EXTRACT_SAVE_DIR"] = str(_TMP / "saved_clips")
os.environ["BS_RESULT_DIR"] = str(_TMP / "result")
os.environ.setdefault("BS_LOG_LEVEL", "WARNING")

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.config import reset_settings  # noqa: E402

reset_settings()

from app.core.db import create_all, init_engine, session_scope  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models import User  # noqa: E402
from app.services import storage  # noqa: E402

init_engine()
storage.ensure_dirs()
create_all()

FIX = storage.root() / "fixtures"
FIX.mkdir(parents=True, exist_ok=True)


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


# ------------------------------------------------------------------ media factories
def click_track(path: Path, bpm: float, seconds: float, sr: int = 22050, loud_after: float | None = None, offset: float = 0.25) -> list[float]:
    """Write a click track; downbeats (every 4th beat) are louder with a bass thump. Returns beat times."""
    import soundfile as sf

    y = np.zeros(int(seconds * sr), dtype=np.float32)
    period = 60.0 / bpm
    beats = list(np.arange(offset, seconds - 0.05, period))
    t = np.arange(int(0.08 * sr)) / sr
    for i, b in enumerate(beats):
        amp = 0.9 if i % 4 == 0 else 0.45
        if loud_after is not None:
            amp *= 1.0 if b >= loud_after else 0.25
        click = np.sin(2 * np.pi * 1600 * t) * np.exp(-t * 60) * amp
        if i % 4 == 0:
            click += np.sin(2 * np.pi * 60 * t) * np.exp(-t * 18) * amp
        s = int(b * sr)
        e = min(len(y), s + len(click))
        y[s:e] += click[: e - s]
    if loud_after is not None:
        # sustained pad in the loud half to raise energy
        tt = np.arange(len(y)) / sr
        y += (0.15 * np.sin(2 * np.pi * 220 * tt) * (tt >= loud_after)).astype(np.float32)
    sf.write(str(path), np.clip(y, -1, 1), sr)
    return [float(b) for b in beats]


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIX


@pytest.fixture(scope="session")
def music_120(fixtures_dir: Path) -> tuple[Path, list[float]]:
    p = fixtures_dir / "click120.wav"
    beats = click_track(p, 120, 20.0)
    return p, beats


@pytest.fixture(scope="session")
def music_mp3(fixtures_dir: Path) -> Path:
    wav = fixtures_dir / "song.wav"
    click_track(wav, 124, 16.0, loud_after=8.0)
    mp3 = fixtures_dir / "song.mpeg"  # mp3 payload in a .mpeg container name (like real uploads)
    ffmpeg("-i", str(wav), "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", str(mp3))
    return mp3


def make_clip(path: Path, kind: str = "testsrc", seconds: float = 3.0, size: str = "320x240", rate: int = 30, extra_vf: str = "",
              audio: bool = True, rotate: int | None = None) -> Path:
    src = {
        "testsrc": f"testsrc=size={size}:rate={rate}",
        "mandel": f"mandelbrot=size={size}:rate={rate}",
        "red": f"color=c=red:size={size}:rate={rate}",
        "blue": f"color=c=blue:size={size}:rate={rate}",
        "noise": f"cellauto=s={size}:rate={rate}",
    }[kind]
    args = ["-f", "lavfi", "-t", str(seconds), "-i", src]
    if audio:
        args += ["-f", "lavfi", "-t", str(seconds), "-i", "sine=frequency=440:sample_rate=48000"]
    if extra_vf:
        args += ["-vf", extra_vf]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    if rotate is None:
        ffmpeg(*args, str(path))
        return path
    tmp = path.with_suffix(".norot.mp4")
    ffmpeg(*args, str(tmp))
    # ffmpeg 4.4 only writes the rotate tag on stream copy
    ffmpeg("-i", str(tmp), "-c", "copy", "-metadata:s:v:0", f"rotate={rotate}", str(path))
    tmp.unlink()
    return path


@pytest.fixture(scope="session")
def clip_set(fixtures_dir: Path) -> list[Path]:
    kinds = ["testsrc", "mandel", "red", "noise", "blue", "testsrc"]
    out = []
    for i, k in enumerate(kinds):
        p = fixtures_dir / f"clip{i}.mp4"
        if not p.exists():
            make_clip(p, k, seconds=3.0 + i * 0.5)
        out.append(p)
    return out


# ------------------------------------------------------------------ users / API clients
def make_user(username: str, password: str = "secret123", role: str = "tester") -> str:
    with session_scope() as db:
        u = db.query(User).filter(User.username == username).first()
        if u is None:
            u = User(username=username, password_hash=hash_password(password), role=role, storage_quota_bytes=5 * 1024**3)
            db.add(u)
            db.flush()
        return u.id


@pytest.fixture(scope="session")
def app():  # type: ignore[no-untyped-def]
    from app.main import app as fastapi_app

    return fastapi_app


def login_client(app, username: str, password: str = "secret123"):  # type: ignore[no-untyped-def]
    from fastapi.testclient import TestClient

    from app.api.auth import reset_rate_limits

    reset_rate_limits()
    c = TestClient(app, headers={"X-BeatSync": "1"})
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def client_factory(app):  # type: ignore[no-untyped-def]
    clients = []

    def make(username: str, role: str = "tester"):  # type: ignore[no-untyped-def]
        make_user(username, role=role)
        c = login_client(app, username)
        c.__enter__()
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


# ------------------------------------------------------------------ job helpers
def run_jobs(max_rounds: int = 50, queues: tuple[str, ...] = ("media", "analysis", "render", "preview", "maintenance")) -> int:
    """Run all queued jobs in-process (synchronously) until the queue is drained."""
    from app.jobs import queue
    from app.jobs.runner import run

    n = 0
    for _ in range(max_rounds):
        progressed = False
        for q in queues:
            while True:
                row = queue.claim(q, "test-worker:0:0", per_user_cap=100)
                if not row:
                    break
                run(row["id"])
                n += 1
                progressed = True
        if not progressed:
            break
    return n


def upload_file(client, project_id: str, path: Path, kind: str, chunk_size: int | None = None) -> dict:  # type: ignore[no-untyped-def]
    data = path.read_bytes()
    r = client.post(f"/api/projects/{project_id}/uploads", json={"filename": path.name, "size": len(data), "kind": kind,
                                                                  "client_key": f"{path.name}:{len(data)}"})
    assert r.status_code == 201, r.text
    up = r.json()["upload"]
    cs = up["chunk_size"]
    for i in range(up["total_chunks"]):
        r = client.put(f"/api/uploads/{up['id']}/chunks/{i}", content=data[i * cs:(i + 1) * cs])
        assert r.status_code == 200, r.text
    r = client.post(f"/api/uploads/{up['id']}/complete")
    assert r.status_code == 200, r.text
    return r.json()["media"]
