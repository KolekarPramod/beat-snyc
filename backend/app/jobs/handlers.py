"""Job handlers: glue between the queue, the DB and the pure engines.

Heavy imports happen lazily inside handlers to keep child start-up fast.
Handlers never hold a DB transaction while doing heavy work.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import session_scope
from app.jobs import queue
from app.jobs.context import JobContext, PermanentJobError
from app.models import (
    AudioAnalysis,
    EditCandidate,
    MediaFile,
    Project,
    RenderJob,
    RenderOutput,
    VideoAnalysis,
)
from app.models.base import new_id
from app.services import projects as project_svc
from app.services import storage
from app.services import timelines as tl_svc

log = logging.getLogger(__name__)


def _media(db, ctx: JobContext) -> MediaFile:  # type: ignore[no-untyped-def]
    m = db.get(MediaFile, ctx.payload["media_id"])
    if m is None or m.user_id != ctx.user_id:
        raise PermanentJobError("Media no longer exists")
    return m


def _touch_project(ctx: JobContext) -> None:
    with session_scope() as db:
        p = db.get(Project, ctx.project_id)
        if p:
            project_svc.recompute_status(db, p)
            queue.add_event(db, ctx.user_id, ctx.project_id, {"type": "project", "project_id": p.id, "status": p.status})


# ------------------------------------------------------------------ media
def media_process(ctx: JobContext) -> dict[str, Any]:
    from app.video.probe import probe_media
    from app.video.proxy import make_proxies, make_thumbnail

    with session_scope() as db:
        m = _media(db, ctx)
        m.status = "processing"
        m.error = None
        kind, original, mid = m.kind, Path(m.original_path), m.id
        mdir = storage.media_dir(m.user_id, m.project_id, m.id)
    ctx.progress(0.02, "Probing media", force=True)
    info = probe_media(original, expect=kind)
    with session_scope() as db:
        m = _media(db, ctx)
        m.meta = info.to_dict()
    if kind == "video":
        p360, p720 = mdir / "proxy_360.mp4", mdir / "proxy_720.mp4"
        ctx.progress(0.05, "Creating proxies")
        make_proxies(original, p360, p720, duration=info.duration, src_fps=info.fps, has_audio=info.has_audio,
                     progress=lambda x: ctx.progress(0.05 + 0.85 * x, "Creating proxies"), on_start=ctx.add_pid)
        thumb = mdir / "thumb.jpg"
        make_thumbnail(p360, thumb, at=min(info.duration * 0.3, max(0.0, info.duration - 0.1)))
        with session_scope() as db:
            m = _media(db, ctx)
            m.proxy_360_path, m.proxy_720_path, m.thumb_path = str(p360), str(p720), str(thumb)
            m.status = "ready"
            queue.enqueue(db, queue="analysis", kind="analysis.video", user_id=ctx.user_id, project_id=ctx.project_id,
                          payload={"media_id": mid}, ref_id=mid)
    else:
        from app.core.ffmpeg import run_ffmpeg

        preview = mdir / "audio_preview.m4a"
        ctx.progress(0.3, "Preparing audio preview")
        run_ffmpeg(["-i", str(original), "-vn", "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                    "-movflags", "+faststart", str(preview)], timeout=max(120.0, info.duration * 4),
                   on_start=ctx.add_pid, check_paths=[original, preview])
        with session_scope() as db:
            m = _media(db, ctx)
            m.status = "ready"
            aa = AudioAnalysis(user_id=ctx.user_id, project_id=ctx.project_id, media_id=mid, status="pending")
            db.add(aa)
            db.flush()
            queue.enqueue(db, queue="analysis", kind="analysis.audio", user_id=ctx.user_id, project_id=ctx.project_id,
                          payload={"media_id": mid, "analysis_id": aa.id}, ref_id=mid, priority=50)
    ctx.emit({"type": "media", "media_id": mid, "status": "ready"})
    _touch_project(ctx)
    return {"media_id": mid, "meta": info.to_dict()}


def media_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        m = db.get(MediaFile, ctx.payload.get("media_id"))
        if m:
            m.status = "failed"
            m.error = error[:1000]
    ctx.emit({"type": "media", "media_id": ctx.payload.get("media_id"), "status": "failed", "error": error})
    _touch_project(ctx)


# ------------------------------------------------------------------ analysis
def analysis_video(ctx: JobContext) -> dict[str, Any]:
    from app.video.analyzer import analyze_video

    with session_scope() as db:
        m = _media(db, ctx)
        if not m.proxy_360_path:
            raise PermanentJobError("Proxy missing – reprocess the clip")
        m.status = "analyzing"
        proxy, duration, mid = Path(m.proxy_360_path), float(m.meta.get("duration") or 0.0), m.id
        scenes_dir = storage.media_dir(m.user_id, m.project_id, m.id) / "scenes"
        va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == mid)).first()
        if va is None:
            va = VideoAnalysis(user_id=ctx.user_id, project_id=ctx.project_id, media_id=mid)
            db.add(va)
        va.status = "running"
    ctx.progress(0.01, "Analyzing scenes and motion", force=True)
    result = analyze_video(proxy, duration, scenes_dir, progress=lambda x: ctx.progress(x, "Analyzing scenes and motion"))
    with session_scope() as db:
        va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == mid)).first()
        m = _media(db, ctx)
        if va is None:
            va = VideoAnalysis(user_id=ctx.user_id, project_id=ctx.project_id, media_id=mid)
            db.add(va)
        va.result = result
        va.status = "done"
        va.error = None
        m.status = "analyzed"
    ctx.emit({"type": "analysis", "media_id": mid, "kind": "video", "status": "done"})
    _touch_project(ctx)
    return result["summary"]


def analysis_video_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == ctx.payload.get("media_id"))).first()
        if va:
            va.status = "failed"
            va.error = error[:1000]
        m = db.get(MediaFile, ctx.payload.get("media_id"))
        if m:
            m.status = "failed"
            m.error = f"Analysis failed: {error}"[:1000]
    ctx.emit({"type": "analysis", "media_id": ctx.payload.get("media_id"), "kind": "video", "status": "failed", "error": error})
    _touch_project(ctx)


def analysis_audio(ctx: JobContext) -> dict[str, Any]:
    from app.audio.analyzer import analyze_audio

    bpm_override = ctx.payload.get("bpm_override")
    with session_scope() as db:
        m = _media(db, ctx)
        m.status = "analyzing"
        original, mid = Path(m.original_path), m.id
        wf_path = storage.media_dir(m.user_id, m.project_id, m.id) / "waveform.json"
        aa = db.get(AudioAnalysis, ctx.payload.get("analysis_id")) if ctx.payload.get("analysis_id") else None
        if aa is None:
            aa = AudioAnalysis(user_id=ctx.user_id, project_id=ctx.project_id, media_id=mid)
            db.add(aa)
            db.flush()
        aa.status = "running"
        aa.bpm_override = bpm_override
        aid = aa.id
    ctx.progress(0.05, "Detecting tempo, beats and sections", force=True)
    res = analyze_audio(original, bpm_override=bpm_override)
    data = res.to_dict()
    peaks = data.pop("peaks")
    wf_path.write_text(json.dumps({"duration": data["duration"], "peaks": peaks}))
    with session_scope() as db:
        aa = db.get(AudioAnalysis, aid)
        m = _media(db, ctx)
        assert aa is not None
        aa.result = data
        aa.bpm = data["bpm"]
        aa.status = "done"
        aa.error = None
        m.waveform_path = str(wf_path)
        m.status = "analyzed"
    ctx.emit({"type": "analysis", "media_id": mid, "kind": "audio", "status": "done", "bpm": data["bpm"]})
    _touch_project(ctx)
    return {"bpm": data["bpm"], "beats": len(data["beats"]), "sections": len(data["sections"])}


def analysis_audio_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        aid = ctx.payload.get("analysis_id")
        aa = db.get(AudioAnalysis, aid) if aid else None
        if aa:
            aa.status = "failed"
            aa.error = error[:1000]
        m = db.get(MediaFile, ctx.payload.get("media_id"))
        if m:
            m.status = "failed"
            m.error = f"Analysis failed: {error}"[:1000]
    ctx.emit({"type": "analysis", "media_id": ctx.payload.get("media_id"), "kind": "audio", "status": "failed", "error": error})
    _touch_project(ctx)


# ------------------------------------------------------------------ editing
def _project(db, ctx: JobContext) -> Project:  # type: ignore[no-untyped-def]
    p = db.get(Project, ctx.project_id)
    if p is None or p.user_id != ctx.user_id:
        raise PermanentJobError("Project no longer exists")
    return p


def editor_candidates(ctx: JobContext) -> dict[str, Any]:
    from app.editor.generator import generate_alternatives

    pl = ctx.payload
    with session_scope() as db:
        p = _project(db, ctx)
        try:
            audio, aid, music, clips = tl_svc.generation_inputs(db, p)
        except tl_svc.GenerationInputError as e:
            raise PermanentJobError(str(e)) from e
        cur = tl_svc.current_version(db, p)
        existing = cur[1].document if cur else None
        music_id = music.id
        opts = tl_svc.generation_options(p, pl)
    ctx.progress(0.1, "Generating Cinematic, Balanced and Energetic edits", force=True)
    alts = generate_alternatives(
        audio, clips, music_media_id=music_id, existing=existing,
        preserve_locked=bool(pl.get("preserve_locked", True)), preserve_edited=bool(pl.get("preserve_edited", True)),
        seed=int(pl.get("seed", 0)), analysis_id=aid, params=pl.get("params") or {}, **opts,
    )
    gen_id = new_id()
    with session_scope() as db:
        p = _project(db, ctx)
        for old in db.scalars(select(EditCandidate).where(EditCandidate.project_id == p.id)).all():
            db.delete(old)
        ids = {}
        for variant, doc, metrics in alts:
            c = EditCandidate(user_id=ctx.user_id, project_id=p.id, generation_id=gen_id, variant=variant, document=doc, metrics=metrics)
            db.add(c)
            db.flush()
            ids[variant] = c.id
    ctx.emit({"type": "candidates", "status": "ready", "generation_id": gen_id})
    return {"generation_id": gen_id, "candidates": ids}


def editor_generate(ctx: JobContext) -> dict[str, Any]:
    from app.editor.generator import generate_timeline

    pl = ctx.payload
    with session_scope() as db:
        p = _project(db, ctx)
        try:
            audio, aid, music, clips = tl_svc.generation_inputs(db, p)
        except tl_svc.GenerationInputError as e:
            raise PermanentJobError(str(e)) from e
        cur = tl_svc.current_version(db, p)
        existing = cur[1].document if cur else None
        music_id = music.id
        opts = tl_svc.generation_options(p, pl)
    common = opts.pop("common_params")
    params = {**common, **(pl.get("params") or {})} or None
    ctx.progress(0.1, f"Generating {pl.get('preset', 'balanced')} edit", force=True)
    doc, metrics = generate_timeline(
        audio, clips, preset_name=pl.get("preset", "balanced"), params=params,
        music_media_id=music_id, existing=existing, preserve_locked=bool(pl.get("preserve_locked", True)),
        preserve_edited=bool(pl.get("preserve_edited", True)), seed=int(pl.get("seed", 0)), analysis_id=aid, **opts,
    )
    doc["metrics"] = metrics
    with session_scope() as db:
        p = _project(db, ctx)
        v = tl_svc.add_version(db, p, doc, "auto", label=f"Auto: {pl.get('preset', 'balanced')}")
        project_svc.recompute_status(db, p)
        number = v.number
    ctx.emit({"type": "timeline", "status": "updated", "version": number})
    return {"version": number, "metrics": metrics}


# ------------------------------------------------------------------ rendering
def _render_job(db, ctx: JobContext) -> RenderJob:  # type: ignore[no-untyped-def]
    r = db.get(RenderJob, ctx.payload["render_id"])
    if r is None or r.user_id != ctx.user_id:
        raise PermanentJobError("Render no longer exists")
    return r


def render_run(ctx: JobContext) -> dict[str, Any]:
    from app.rendering.encoder import EncodeSettings
    from app.rendering.hwcaps import choose_encoder
    from app.rendering.renderer import RenderCancelled, RenderInputs, cleanup_work_dir, render_timeline

    s = get_settings()
    with session_scope() as db:
        r = _render_job(db, ctx)
        r.status = "running"
        r.message = "Preparing"
        rs = dict(r.settings)
        doc = dict(r.document)
        kind = r.kind
        rid = r.id
        media = {m.id: m for m in db.scalars(select(MediaFile).where(MediaFile.project_id == r.project_id)).all()}
        out_path = storage.renders_dir(r.user_id, r.project_id) / f"{rid}.mp4"
        clip_ids = {c["media_id"] for c in doc["tracks"][0]["clips"]}
        missing = [i for i in clip_ids if i not in media]
        if missing:
            raise PermanentJobError("Timeline references deleted clips – regenerate or edit the timeline")
        q = int(rs.get("preview_quality", 540))
        if kind == "final":
            paths = {i: Path(media[i].original_path) for i in clip_ids}
        else:
            paths = {i: Path((media[i].proxy_720_path if q > 360 else media[i].proxy_360_path) or media[i].original_path) for i in clip_ids}
        durations = {i: float(media[i].meta.get("duration") or 0.0) for i in clip_ids}
        has_audio = {i: bool(media[i].meta.get("has_audio")) for i in clip_ids}
        music_id = (doc.get("audio") or {}).get("media_id")
        music_path = Path(media[music_id].original_path) if music_id and music_id in media else None
        framing = tl_svc.subject_tracks(db, r.project_id, clip_ids)
    encoder = choose_encoder(rs["codec"], rs.get("encoder", s.encoder))
    settings = EncodeSettings(
        width=int(rs["width"]), height=int(rs["height"]), fps=int(rs["fps"]), codec=rs["codec"], encoder=encoder,
        fit=doc.get("fit", "blur"), quality="final" if kind == "final" else "preview", threads=s.render_threads,
    )
    work = ctx.tmp_dir / "render"

    def prog(p: float, msg: str) -> None:
        ctx.progress(p, msg, extra={"render_id": rid})
        with session_scope() as db:
            r = db.get(RenderJob, rid)
            if r:
                r.progress, r.message = p, msg

    try:
        res = render_timeline(
            RenderInputs(doc, paths, has_audio, durations, music_path, settings, framing=framing), work, out_path,
            checkpoint=ctx.checkpoint, save_checkpoint=ctx.save_checkpoint, progress=prog, on_pid=ctx.add_pid,
            cancelled=ctx.is_cancelled, parallel=s.render_piece_parallel if kind == "final" else 3,
        )
    except RenderCancelled:
        from app.jobs.context import JobCancelled

        with session_scope() as db:
            r = db.get(RenderJob, rid)
            if r:
                r.status, r.message = "cancelled", "Cancelled"
        raise JobCancelled("cancelled") from None
    with session_scope() as db:
        r = _render_job(db, ctx)
        r.status = "done"
        r.progress = 1.0
        r.message = f"Done ({res.probe['width']}x{res.probe['height']} {res.probe['codec']} @ {res.probe['fps']} fps)"
        r.encoder_used = res.encoder
        db.add(RenderOutput(user_id=ctx.user_id, project_id=r.project_id, render_id=r.id, path=str(res.output),
                            size_bytes=res.output.stat().st_size, probe=res.probe))
        p = db.get(Project, r.project_id)
        if p:
            project_svc.recompute_status(db, p)
    cleanup_work_dir(work)
    ctx.emit({"type": "render", "render_id": rid, "status": "done", "kind": kind})
    return {"render_id": rid, "probe": res.probe, "encoder": res.encoder, "reused_pieces": res.reused_pieces}


def render_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        r = db.get(RenderJob, ctx.payload.get("render_id"))
        if r:
            r.status = "failed"
            r.error = error[:2000]
            r.message = "Failed"
            p = db.get(Project, r.project_id)
            if p:
                project_svc.recompute_status(db, p)
    ctx.emit({"type": "render", "render_id": ctx.payload.get("render_id"), "status": "failed", "error": error})


# ------------------------------------------------------------------ maintenance
def maintenance_janitor(ctx: JobContext) -> dict[str, Any]:
    from app.services.janitor import run_janitor

    return run_janitor()


HANDLERS: dict[str, Callable[[JobContext], dict[str, Any] | None]] = {
    "media.process": media_process,
    "analysis.video": analysis_video,
    "analysis.audio": analysis_audio,
    "editor.candidates": editor_candidates,
    "editor.generate": editor_generate,
    "render.final": render_run,
    "render.preview": render_run,
    "maintenance.janitor": maintenance_janitor,
}

ON_FAILURE: dict[str, Callable[[JobContext, str], None]] = {
    "media.process": media_failed,
    "analysis.video": analysis_video_failed,
    "analysis.audio": analysis_audio_failed,
    "render.final": render_failed,
    "render.preview": render_failed,
}


# ------------------------------------------------------------------ test-only handlers
def _test_ffmpeg_sleep(ctx: JobContext) -> dict[str, Any]:
    """Runs a long ffmpeg process (used by tests for cancellation / orphan cleanup)."""
    from app.core.ffmpeg import run_ffmpeg

    out = ctx.tmp_dir / "sleep.mp4"
    run_ffmpeg(["-re", "-f", "lavfi", "-i", "color=black:s=64x64:r=5:d=120", "-c:v", "libx264", str(out)],
               timeout=300, on_start=ctx.add_pid, check_paths=[out])
    return {}


def _test_fail(ctx: JobContext) -> dict[str, Any]:
    from app.jobs.context import RetryableJobError

    raise RetryableJobError("simulated transient failure")


if __import__("os").environ.get("BS_TEST_HANDLERS") == "1":
    HANDLERS["test.ffmpeg_sleep"] = _test_ffmpeg_sleep
    HANDLERS["test.fail"] = _test_fail
