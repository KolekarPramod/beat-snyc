# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

BeatSync Editor: upload clips + one music track → three auto-generated beat-synced edits (Cinematic / Balanced / Energetic) → refine in a timeline editor → export a validated 4K MP4. Runs natively on one Ubuntu host for testers on a LAN. No Docker/Postgres/Redis/Celery: FastAPI + SQLite + a SQLite-backed job queue + FFmpeg. `README.md` is detailed and authoritative for user-facing behavior, security model and storage layout.

## Commands

```bash
scripts/setup.sh      # backend/.venv + pip install, npm install + frontend build, creates .env
scripts/init.sh       # Alembic schema + first admin (non-interactive: BS_ADMIN_USER=… BS_ADMIN_PASSWORD=… scripts/init.sh)
scripts/start.sh      # API (:8000, serves frontend/dist) + worker in background; stop.sh / status.sh
scripts/dev.sh        # backend --reload + worker + Vite dev server on :5173 (proxies /api and /ws to :8000)

# Backend tests (run from backend/; pytest.ini defaults to -m "not slow")
cd backend && .venv/bin/pytest
cd backend && .venv/bin/pytest tests/test_timeline_ops.py::test_name
cd backend && .venv/bin/pytest -m slow          # real 4K renders, ffprobe-validated

# Frontend
cd frontend && npm test                          # vitest (src/**/*.test.ts)
cd frontend && npx vitest run src/editor/ops.test.ts -t "name"
cd frontend && npm run build                     # tsc --noEmit + vite build (this is the typecheck/lint step)

# Live-server end-to-end / load tests
BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=… backend/.venv/bin/python scripts/smoke_e2e.py --url http://<ip>:8000 --clips beatsync --music beatsync.mpeg
```

Scripts source `scripts/_common.sh`, which loads `.env`, sets `BS_STORAGE_DIR` (default `./storage`) and puts `backend/` on `PYTHONPATH`. Python modules are run as `app.*` from `backend/` (e.g. `.venv/bin/python -m app.cli reset-password --username NAME`, `-m app.jobs.worker`). All config is `BS_*` env vars read by `backend/app/core/config.py` (`get_settings()` is cached; tests call `reset_settings()`).

## Architecture

Two processes share the SQLite DB (`storage/db/beatsync.db`, WAL, `BEGIN IMMEDIATE`):

1. **API** (`backend/app/main.py`, routers in `app/api/`): LAN guard → CSRF check (mutating requests need header `X-BeatSync: 1`) → routers. The WebSocket `/ws` is fed by an event hub (`services/events.py`) that tails the `job_events` table and forwards events only to the owning user.
2. **Worker supervisor** (`app/jobs/worker.py`): queues `media`, `analysis`, `render`, `preview`, `maintenance`, each with its own concurrency limit and a per-user cap. Jobs are claimed atomically, and each one runs as a child process group with heartbeats, RSS/time limits and RAM/disk admission control.

**Job flow.** API code calls `jobs.queue.enqueue(db, queue=…, kind=…, user_id=…, project_id=…, payload=…)`. The worker dispatches on `kind` via `HANDLERS` in `app/jobs/handlers.py`; optional `ON_FAILURE` hooks mark domain rows failed. Handlers report progress and events through `JobContext` (`app/jobs/context.py`) / `queue.emit`, which writes `job_events` and so reaches the browser over the WebSocket. To add a job type, write a handler, register its kind in `HANDLERS`, and enqueue it on an existing queue. When `BS_TEST_HANDLERS=1`, extra `test.*` kinds are registered.

**Pipeline / engines:**
- `app/video/`: probe (validated by content), 360p+720p proxies in a single decode, scenes (PySceneDetect), OpenCV metrics. After proxy creation, analysis and previews use proxies only. Originals are read only to make proxies and for the final export.
- `app/audio/`: librosa beats/BPM, downbeats, energy, sections, waveform peaks (madmom is deliberately not used).
- `app/editor/`: `cut_points.py` → `scoring.py` → beam search in `generator.py`, with presets in `styles.py`. Regeneration preserves clips that are locked or edited.
- `app/rendering/`: `planner.py` (frame-exact pieces) → `encoder.py`/`hwcaps.py` (NVENC probe, with CPU x264/x265 fallback that also kicks in mid-render) → concat without re-encode → music mux → `validate.py` (ffprobe). Pieces are checkpointed so renders resume after a crash or stop.

**Timeline document** (JSON, versioned in `timelines`/`timeline_versions`, managed by `services/timelines.py`) is the single source of truth. The main track is magnetic: no gaps, `start` is derived from order, and `duration = (src_out − src_in) / speed`. Saves use optimistic concurrency through `base_revision` (409 on conflict). Autosaves within 2 minutes coalesce into one version.

**Timeline ops are implemented twice**, in `backend/app/editor/timeline_ops.py` and `frontend/src/editor/ops.ts`, and must stay behaviorally identical. Both test suites check against `backend/tests/fixtures/timeline_ops_cases.json`. If you change op semantics, change both implementations, then regenerate the fixture with `cd backend && .venv/bin/python -m tests.make_ops_fixture`, then run both test suites.

**Frontend** (`frontend/src/`): React 18 + TS + Vite + Tailwind + Zustand stores (`store/`), API client and types (`services/api.ts`, `services/types.ts`), resumable chunked uploader (`services/uploader.ts`), canvas timeline and preview (`editor/`), and pages per step (Upload → Analysis → Compare → Editor, plus Admin).

## Invariants to preserve

- **Ownership:** look up every user-owned resource with `api/deps.py` `owned()` / `owned_project()`. A foreign or nonexistent id returns **404, never 403**. Admins cannot access testers' projects or media. Every user-owned table has `user_id`.
- `storage/` has no static mount. Files are served only through ownership-checked endpoints. Paths are derived server-side from ids (`services/storage.py`) and verified to stay inside the owner's directory. Error messages never expose server paths.
- FFmpeg is invoked through `app/core/ffmpeg.py` with argument lists, never a shell. Calls are subject to timeouts and the global `BS_MAX_FFMPEG_PROCS` cap.
- The schema is managed by Alembic (`backend/alembic/versions/`). Add a migration when you change `app/models/entities.py`.
- Tests: `backend/tests/conftest.py` gives each test session an isolated temp storage dir and DB, and generates synthetic media with ffmpeg/numpy. Don't add media binaries to the repo.
