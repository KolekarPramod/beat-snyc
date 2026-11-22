# BeatSync Editor

BeatSync Editor turns a pile of short clips and one music track into a video cut to the beat. It runs natively on one Ubuntu machine and serves several testers on the same Wi‑Fi/LAN, from laptops and phones.

Each tester:

- creates a project in any format: **16:9, 9:16, 1:1, 4:5, 4:3 or 21:9**, 720p–4K, 24–60 fps;
- uploads 30–100 clips and a song;
- gets three automatic edits (**Cinematic**, **Balanced**, **Energetic**) cut on the beat, with **AI editing** (scene selection, highlight detection, silence removal, smart clip ranking, beat-intensity matching);
- compares and rates them;
- refines one in a timeline editor, with **AI auto reframe** (subject tracking, smart crop, fit/fill, one-click aspect-ratio conversion);
- exports a validated MP4 at the project's size (up to 4K, H.264/H.265, NVIDIA NVENC when available).

The app needs no Docker, PostgreSQL, Redis or Celery. Everything runs on the host: FastAPI, SQLite, a SQLite‑backed job queue with worker processes, and FFmpeg.

---

## 1. Requirements

| Tool | Version | Notes |
|---|---|---|
| Ubuntu / Linux | 22.04+ | tested on 22.04 |
| Python | 3.10+ | with `python3-venv` |
| Node.js + npm | 18+ | only to build the frontend |
| FFmpeg / FFprobe | 4.4+ | with libx264 and libx265; NVENC is optional |
| NVIDIA driver | optional | used for NVENC encoding; the app falls back to CPU automatically |

```bash
sudo apt install ffmpeg python3-venv   # if missing
```

## 2. Install, initialize, start

```bash
scripts/setup.sh     # venv + pip install, npm install + production build, creates .env
scripts/init.sh      # SQLite schema (Alembic) + prompts for the first admin account
scripts/start.sh     # starts the API server + background worker, prints the access URLs
```

`start.sh` prints something like this:

```
BeatSync is running
  Local:  http://localhost:8000
  LAN:    http://10.0.0.216:8000   ← open this on laptops/phones on the same Wi-Fi
```

The other scripts:

| Script | Purpose |
|---|---|
| `scripts/stop.sh` | graceful shutdown; running jobs are re‑queued, and renders resume from checkpoints on the next start |
| `scripts/status.sh` | processes, URLs, queue depths, free disk |
| `scripts/dev.sh` | development: backend with auto‑reload + worker + Vite dev server on `:5173` (hot reload) |
| `scripts/start-backend.sh`, `start-worker.sh`, `start-frontend.sh` | run one component in the foreground |
| `scripts/create-admin.sh` | add another administrator |

To initialize without prompts: `BS_ADMIN_USER=admin BS_ADMIN_PASSWORD='…' scripts/init.sh`.

To reset a forgotten password: `cd backend && .venv/bin/python -m app.cli reset-password --username NAME`.

Configuration lives in `.env` (see `.env.example`): concurrency, quotas, disk and RAM thresholds, encoder preference, TLS.

## 3. Using it

1. The **admin** signs in, opens **Admin → Tester accounts**, and creates an account for each tester. The Resources tab shows the LAN URL and a QR code for phones.
2. Each **tester** signs in on their own device and creates a project with the **New project** wizard:
   - name and **aspect ratio** (16:9 YouTube, 9:16 Reels/TikTok/Shorts, 1:1, 4:5, 4:3, 21:9);
   - **resolution** (720p, 1080p, 1440p, 4K – the exact pixel size is shown, e.g. 1080×1920 for 9:16 1080p), **frame rate** (24–60);
   - **framing** for clips whose shape differs from the canvas: *AI auto reframe* (default), blurred background, letterbox or center crop;
   - which **AI editing** features to use (all on by default; changeable later).
3. **Media.** Drop the clips and one music file onto the page. Uploads are chunked (8 MB), with three files in parallel and automatic retries. If a tab closes or the network drops, select the same files again and only the missing chunks are sent.
4. **Analysis.** This runs automatically and shows:
   - the waveform with beat and downbeat markers;
   - coloured musical sections;
   - the energy graph;
   - BPM, with manual correction (exact value, ½ tempo or 2× tempo);
   - per‑clip scenes, motion, sharpness and exposure flags.
5. **Auto edits.** Generate the three alternatives and compare them side by side:
   - live proxy playback;
   - metrics: cuts, average shot length, on‑beat %, sources used, reused footage, motion↔energy correlation;
   - an optional exact low‑res preview render;
   - a 5‑dimension rating form.
   Then choose **Use this edit**.
6. **Editor.** This is the Premiere/CapCut‑style layout: media library (left), preview (centre), properties (right), timeline (bottom).
   - Drag clips to reorder them.
   - Drag clip edges to trim; they snap to beats, downbeats or edges.
   - Split (`S`), duplicate (`Ctrl+D`), delete, or replace (drop a library clip onto the middle of a clip).
   - Insert by dropping onto a clip's edge.
   - Set speed (0.25–4×), transitions (cut, crossfade, fade through black, white flash), fit mode (blurred background, letterbox, crop), clip‑audio mix and an end fade.
   - **Framing** per clip (Properties panel): project default or a fit override; with AI reframe choose *Track* (follow the detected subject), *Center* or *Manual* (horizontal/vertical position) and a zoom of 1–3×.
   - **Convert** the whole edit to another aspect ratio (Properties → Project output). The timeline and project switch to the new canvas and are reframed by AI; the previous format stays in History.
   - **✨ AI**: switch AI editing features for the next regeneration, see the smart clip ranking (highlights, faces, silent audio), exclude individual scenes, and **Remove silent moments** – clips are slid off silent clip audio without moving any cut.
   - Undo/redo with `Ctrl+Z`/`Ctrl+Shift+Z`.
   - Changes **autosave** every 1.5 s. They survive a browser refresh; any unsaved draft is offered for restore.
   - **History** restores any earlier version.
   - **Lock** a clip, or simply edit it, and **Regenerate** with any preset. Locked and edited clips keep their exact position and footage.
   - Preview quality can be Auto, 360p or 720p. **Render preview** (360/540/720p) gives an exact low‑res render.
7. **Export.** Choose the project size or a 4K/1440p/1080p/720p version of it (same aspect ratio), 24–60 fps, H.264 or H.265, and Auto/NVENC/CPU. Progress is live. The finished MP4 is validated with ffprobe and can then be downloaded.
8. **Feedback.** Testers rate auto quality, beat sync, clip selection, transitions and overall. Admins see aggregates per style and per tester, and can export a CSV.

Keyboard shortcuts in the editor:

| Key | Action |
|---|---|
| `Space` | play/pause |
| `J` / `K` / `L` | back a beat / stop / play |
| `←` / `→` | step one frame |
| `↑` / `↓` | previous/next cut |
| `?` | show all shortcuts |

## 4. Architecture

```
            browser (laptop / phone on LAN)
                │  HTTP + cookie session        ▲ WebSocket /ws (job / analysis / render events)
                ▼                               │
  ┌────────────────────────── FastAPI (uvicorn, 0.0.0.0:8000) ───────────────────────────┐
  │ LAN guard → CSRF header check → routers (/api/*) → ownership checks (404 on foreign) │
  │ serves frontend/dist · event hub tails job_events → per-user sockets                 │
  └──────────────┬──────────────────────────────────────────────────────────────────────┘
                 │ SQLite (WAL, BEGIN IMMEDIATE)  storage/db/beatsync.db
  ┌──────────────┴───────────── worker supervisor (python -m app.jobs.worker) ────────────┐
  │ queues: media(3) analysis(4) render(1) preview(2) maintenance(1) · per-user cap       │
  │ atomic claim (UPDATE…RETURNING) · each job = child process group · heartbeats         │
  │ admission control (RAM/disk) · RSS + timeout limits · stale-job recovery · janitor    │
  └──────┬───────────────┬─────────────────┬─────────────────┬────────────────────────────┘
         ▼               ▼                 ▼                 ▼
   video engine     audio engine     editing engine     rendering engine
   probe/proxies    librosa beats    cut points +       planner → pieces (checkpointed)
   scenes/metrics   sections/energy  beam search        → FFmpeg (NVENC/CPU) → concat copy
   (OpenCV,                          timeline ops       → mux music → ffprobe validation
    PySceneDetect)
```

| Module | Path | Role |
|---|---|---|
| Audio analysis engine | `backend/app/audio/` | BPM (least‑squares beat grid), beats, downbeats (4/4 phase), energy (RMS + flux), sections (Foote novelty snapped to downbeats), waveform peaks |
| Video analysis engine | `backend/app/video/` | ffprobe validation (by content, not extension), 360p + 720p proxies in one decode, PySceneDetect scenes, OpenCV motion/sharpness/exposure/shake/histograms, scene thumbnails, clip-audio loudness + silent ranges (`activity.py`) |
| AI auto reframe | `backend/app/video/reframe.py` + `frontend/src/editor/reframe.ts` | subject detection in the analysis decode pass (faces → people → independent motion → saliency, one-off detections ignored), per-scene zero-phase smoothed camera path with speed limit and static-shot lock; renderer turns the path into FFmpeg `crop` expressions of `t`, the browser preview applies the same window |
| Project formats | `backend/app/editor/canvas.py` | aspect ratios × resolution tiers → canvas, canvas validation (even, ≤4K, ≤4096 px a side, 1:3–3:1), export/preview sizes (`/api/formats`) |
| AI editing engine | `backend/app/editor/ai.py` | scene scoring + selection, smart clip ranking, highlight detection (motion peaks + loud clip audio + subject), silence (clip audio, song lead/tail), per-beat intensity; plugs into the generator's scoring and window placement |
| Beat‑sync engine + timeline generator | `backend/app/editor/` | energy‑adaptive beat‑grid cut points; scoring (quality, motion↔energy, accent alignment, repetition, visual‑cluster variety, continuity); beam search; preserved clips; presets |
| Manual editing engine | `backend/app/editor/timeline_ops.py` + `frontend/src/editor/ops.ts` | pure validated ops, checked against a shared golden fixture |
| Rendering engine | `backend/app/rendering/` | frame‑exact planner, per‑piece FFmpeg encodes from **originals** (proxies for previews), NVENC detection and CPU fallback, concat without re‑encode, audio mux, ffprobe validation |
| Job manager | `backend/app/jobs/` | SQLite queue, supervisor, runner, handlers |
| API layer | `backend/app/api/` | REST + WebSocket; OpenAPI docs at **`/api/docs`** |
| Services | `backend/app/services/` | storage layout, uploads, timelines/versioning, monitoring, janitor, event hub |
| Frontend | `frontend/src/` | React + TypeScript + Vite + Tailwind + Zustand + wavesurfer.js + canvas timeline |

### Timeline document

The timeline is a versioned JSON document and is the single source of truth.

```json
{ "schema": 1, "fps": 30, "canvas": [1080, 1920], "fit": "smart", "preset": "balanced", "duration": 34.8, "outro_fade": 1.0,
  "audio": {"media_id": "…", "offset": 0, "gain": 1, "source_audio_mix": 0},
  "tracks": [{"id": "v1", "kind": "video", "clips": [
    {"id": "c1", "media_id": "…", "src_in": 3.2, "src_out": 4.6, "start": 0.0, "duration": 1.4, "speed": 1.0,
     "locked": false, "edited": false, "transition_in": {"type": "cut|crossfade|fade_black|flash", "duration": 0.25},
     "fit": "smart|blur|pad|crop (optional override)", "reframe": {"mode": "auto|center|manual", "x": 0.5, "y": 0.5, "zoom": 1.0}}]}] }
```

- `canvas` is any valid size (see *Project formats*); `fit: "smart"` is AI auto reframe. Old documents (`blur`/`pad`/`crop`, 3840×2160) render exactly as before.
- `audio.offset` > 0 means the edit starts that far into the song (AI "trim song silence"); beats in the editor are shifted accordingly.

- The main track is **magnetic**: clips form an ordered sequence with no gaps, and `start` is derived from the order.
- `duration = (src_out − src_in) / speed`.
- Every save creates a new version, except that autosaves within 2 minutes coalesce into one version. An optimistic `base_revision` check returns **409** when another tab or device saved first.

Transition semantics:

| Transition | Effect |
|---|---|
| `crossfade` (duration d) | The first d seconds of a clip blend the continuation of the previous clip into it. The cut stays on the beat. |
| `fade_black` | The previous clip fades out over d/2 and this clip fades in over d/2. |
| `flash` | Fades in from white. |

### Database (SQLite, JSON columns)

Tables:

- `users`, `sessions`
- `projects`, `media_files`, `upload_sessions`
- `audio_analyses`, `video_analyses`
- `timelines`, `timeline_versions`, `edit_candidates`
- `jobs`, `job_events`
- `render_jobs`, `render_outputs`
- `feedback`, `system_samples`

Every user‑owned row carries `user_id`. The schema is managed by Alembic (`backend/alembic/`).

### Storage layout

```
storage/db/beatsync.db
storage/users/<uid>/projects/<pid>/media/<mid>/{original.*, proxy_360.mp4, proxy_720.mp4, thumb.jpg, scenes/, waveform.json, audio_preview.m4a}
storage/users/<uid>/projects/<pid>/renders/<render_id>.mp4
storage/uploads/<upload_id>/   storage/tmp/<job_id>/   storage/logs/   storage/run/
```

## 5. Security and isolation (LAN deployment)

**Binding and network access**

- The API and frontend are served on one port bound to `0.0.0.0`.
- A **private‑network guard** rejects any client outside loopback, RFC1918, link‑local, CGNAT and IPv6 ULA. That covers HTTP and WebSocket.
- Do not port‑forward the port on your router. To lock it down further: `sudo ufw allow from 10.0.0.0/8 to any port 8000`.
- `BS_ALLOW_NETWORKS` adds extra networks, for example a VPN range.

**Accounts and sessions**

- Local username/password accounts, with passwords hashed by bcrypt.
- Server‑side sessions use **httpOnly SameSite=Lax cookies**.
- Logins are rate‑limited.
- Mutating requests need the `X-BeatSync: 1` header (CSRF defence).

**Ownership**

- Every resource is looked up together with the current user's id. Another tester's (or a guessed) id returns **404**, never 403.
- Media, proxies, thumbnails, waveforms, renders and downloads are served only through these checks. There is no static mount of `storage/`.
- The WebSocket only accepts subscriptions to the user's own projects, and only forwards that user's events.
- Admins manage accounts and infrastructure but **cannot open testers' projects or media**.

**File and process safety**

- File paths are derived server‑side from ids and verified to stay inside the owner's directory.
- FFmpeg is called only with argument lists, never through a shell, and only on files inside `storage/`.
- FFmpeg runs under timeouts and a cross‑process concurrency cap.
- Error messages never include server paths.

**HTTPS**

- The default is plain HTTP on a trusted LAN.
- For HTTPS, set `BS_SSL_CERTFILE`/`BS_SSL_KEYFILE` (a self‑signed certificate works). The session cookie then becomes `Secure`.

## 6. Reliability and performance

**Processing and encoding**

- Proxies are used for editing, analysis and previews. Originals are used only for proxy creation and the final export.
- Analysis never decodes 4K again.
- NVENC is probed at worker start. `auto` uses it when available. If an NVENC session fails during a render, the job switches to x264/x265 and continues.

**Concurrency limits** (all set in `.env`)

- Per‑queue concurrency: 4K renders run **one at a time**, and preview renders have their own queue so they never wait behind an export.
- A per‑user active‑job cap keeps one tester from starving the others.
- A global FFmpeg process cap.

**Resource protection**

- Admission control: no new jobs start while RAM is above 85% or free disk is below 20 GB.
- Each job runs in its own process group. The supervisor enforces an RSS limit and a wall‑clock limit, and cancellation kills the whole group, FFmpeg included.

**Recovery**

- Jobs are **persistent**. Recoverable errors are retried with backoff.
- Stale or crashed jobs are re‑queued. Orphaned FFmpeg processes from a dead worker are killed, but only after verifying they are our FFmpeg working inside `storage/`.
- 4K renders **resume from checkpointed pieces** after a crash or `stop.sh`.
- Uploads resume chunk by chunk.

**Janitor** (every 15 min, or "Run cleanup now" in Admin → Storage)

- removes temp dirs of finished jobs;
- removes expired partial uploads (after 48 h);
- removes orphaned files older than 24 h;
- refreshes per‑user storage accounting.

**Monitoring**

- CPU, RAM, GPU/NVENC, disk and FFmpeg processes are sampled every 5 s and charted in Admin → Resources.

## 7. Tests

```bash
cd backend && .venv/bin/pytest            # 131 tests: audio, video, generator, ops, queue, render, formats, reframe, AI editing, API/isolation/security/uploads
cd backend && .venv/bin/pytest -m slow    # real 4K renders: H.264 30/60 fps, H.265, NVENC H.264/HEVC – ffprobe-validated
cd frontend && npm test                   # 49 tests: TS ops + canvas sizes vs. shared fixtures, reframe math, undo/redo/autosave/draft recovery, upload resume
cd frontend && npm run build              # tsc --noEmit + vite build
```

End‑to‑end and load tests run against a live server:

```bash
# two testers in parallel, interrupted upload resume, analysis, alternatives, edits, preserved regeneration,
# feedback, 4K export with a full app restart mid-render, download + ffprobe, cross-user 404 checks
BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=… backend/.venv/bin/python scripts/smoke_e2e.py \
    --url http://<LAN-IP>:8000 --clips beatsync --music beatsync.mpeg --restart-during-render

# 30–100 real clips (or --synthetic 100): timings + peak CPU/RAM/GPU
BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=… backend/.venv/bin/python scripts/load_test.py --clips /path/to/clips --music song.mp3 --render
```

### Manual LAN acceptance checklist (needs your devices)

- [ ] On a **second laptop** on the same Wi‑Fi, open the printed LAN URL and sign in as tester A.
- [ ] On a **phone**, scan the QR code (Admin → Resources, or the dashboard) and sign in as tester B.
- [ ] Upload clips from the phone's camera roll. Close the tab during an upload, reopen it, re‑select the files, and confirm only the missing parts are sent.
- [ ] Watch analysis progress update live on both devices, without refreshing.
- [ ] Compare the three alternatives on the phone (Auto quality picks 360p) and submit ratings.
- [ ] In the editor on the laptop, split, trim, reorder and lock clips, then **refresh the browser**. The edits must still be there.
- [ ] Regenerate. Locked and edited clips stay in place.
- [ ] Export 4K and download the MP4 on the laptop. Check it with `ffprobe` or a video player: 3840×2160.
- [ ] Tester B pastes one of tester A's URLs (project or download) and gets "Not found".
- [ ] From a device that is **not** on the LAN (for example a phone on mobile data via a public IP), the app is unreachable, or the guard answers 403.

## 8. Known limits

- SQLite plus a single worker supervisor suits a small team of testers on one host. It is not built for many concurrent heavy users.
- The browser preview plays proxies and approximates transitions (a crossfade shows the previous clip's last frame). **Render preview** gives an exact low‑res check.
- AI auto reframe uses OpenCV only (Haar faces, HOG people, optical flow, spectral saliency – no model downloads). It prefers faces and people; visible bystanders (e.g. visitors behind a glass case) are treated as subjects. Switch such a clip to *Center* or *Manual* framing.
- Clips analyzed before the AI features existed have no subject track or clip-audio data: they use centered framing until re-analyzed (✨ AI → *Re-analyze*).
- Scene selection never drops footage the song needs: when the footage is short, all of it is kept.
- Madmom is not installed: on Python 3.10 its build is fragile, and librosa beat tracking with downbeat phase estimation is used instead.
- When the total footage is shorter than the song, some footage must be reused. The generator does this only as a last resort and reports it ("Reused bits").
- 4K export time depends heavily on the encoder. NVENC is several times faster than x264/x265 `medium`.
