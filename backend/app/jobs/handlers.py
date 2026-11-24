"""Job handlers: glue between the queue, the DB and the pure engines.

Heavy imports happen lazily inside handlers to keep child start-up fast.
Handlers never hold a DB transaction while doing heavy work.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import session_scope
from app.jobs import queue
from app.jobs.context import JobContext, PermanentJobError
from app.models import (
    AudioAnalysis,
    EditCandidate,
    ExtractedClip,
    ExtractionRun,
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
        is_source = m.role == "source"
    ctx.progress(0.02, "Probing media", force=True)
    from app.video.probe import MAX_SOURCE_DURATION, MAX_VIDEO_DURATION, MediaValidationError

    info = probe_media(original, expect=kind, max_duration=MAX_SOURCE_DURATION if is_source else MAX_VIDEO_DURATION)
    if is_source and info.kind == "image":
        raise MediaValidationError("Clip extractor sources must be videos, not photos")
    meta = info.to_dict()
    with session_scope() as db:  # provenance survives re-processing (clips exported by the clip extractor)
        keep = {k: v for k, v in (_media(db, ctx).meta or {}).items() if k in ("extracted_from", "imported_from")}
    source = original
    if info.kind == "image":  # a photo: from here on it is a still video clip
        from app.video import still

        orientation, created = still.read_exif(original)
        source = storage.still_path(mdir)
        ctx.progress(0.04, "Converting photo")
        still.make_still_video(original, source, orientation=orientation, on_start=ctx.add_pid)
        info = probe_media(source, expect="video")
        uw, uh = still.upright_size(int(meta["width"]), int(meta["height"]), orientation)
        meta = {**info.to_dict(), "still": True, "creation_time": created,
                "image": {"width": uw, "height": uh, "codec": meta["codec"], "orientation": orientation}}
    with session_scope() as db:
        m = _media(db, ctx)
        m.meta = {**meta, **keep}
    if kind == "video":
        p360, p720 = mdir / "proxy_360.mp4", mdir / "proxy_720.mp4"
        ctx.progress(0.05, "Creating proxies")
        make_proxies(source, p360, p720, duration=info.duration, src_fps=info.fps, has_audio=info.has_audio,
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
    return {"media_id": mid, "meta": meta}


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
    from app.extract.features import samples_path

    result = analyze_video(proxy, duration, scenes_dir, progress=lambda x: ctx.progress(x, "Analyzing scenes and motion"),
                           samples_path=samples_path(scenes_dir.parent))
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
        project_svc.apply_source_format(db, p)  # "original" aspect: canvas follows the footage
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
        project_svc.apply_source_format(db, p)  # "original" aspect: canvas follows the footage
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
            paths = {i: storage.render_source(media[i]) for i in clip_ids}
        else:
            paths = {i: Path((media[i].proxy_720_path if q > 360 else media[i].proxy_360_path) or storage.render_source(media[i])) for i in clip_ids}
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
        saved_as = None
        if (r.settings or {}).get("save_result"):  # "Export & save"
            from app.services import results
            try:
                saved_as = results.save_render(db, r, Path(res.output))
            except OSError as e:
                log.warning("render %s: could not save to the result folder: %s", r.id, e)
                r.message += " – could not save to the result folder"
        p = db.get(Project, r.project_id)
        if p:
            project_svc.recompute_status(db, p)
    cleanup_work_dir(work)
    ctx.emit({"type": "render", "render_id": rid, "status": "done", "kind": kind, "saved_as": saved_as})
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


# ------------------------------------------------------------------ clip extractor
def _run(db, ctx: JobContext) -> ExtractionRun:  # type: ignore[no-untyped-def]
    r = db.get(ExtractionRun, ctx.payload["run_id"])
    if r is None or r.user_id != ctx.user_id:
        raise PermanentJobError("Extraction run no longer exists")
    return r


def _save_thumbs(proxy: Path, items: list[tuple[str, float]], out_dir: Path) -> dict[str, Path]:
    """Grab one 480 px JPEG per (clip id, time) from the 720p proxy (sequential seeks)."""
    import cv2

    out_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(proxy))
    done: dict[str, Path] = {}
    try:
        for cid, t in sorted(items, key=lambda x: x[1]):
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            tw = 480
            small = cv2.resize(frame, (tw, max(2, int(h * tw / w))), interpolation=cv2.INTER_AREA)
            p = out_dir / f"{cid}.jpg"
            cv2.imwrite(str(p), small, [cv2.IMWRITE_JPEG_QUALITY, 85])
            done[cid] = p
    finally:
        cap.release()
    return done


def extract_run(ctx: JobContext) -> dict[str, Any]:
    """AI Smart Clip Extractor: score windows of the source videos and store the suggested clips."""
    from app.extract import engine, features
    from app.extract.objects import get_detector
    from app.jobs.context import JobCancelled

    with session_scope() as db:
        run = _run(db, ctx)
        run.status, run.message, run.error = "running", "Preparing", None
        rid, st = run.id, dict(run.settings or {})
        sources = []
        for mid in run.source_ids:
            m = db.get(MediaFile, mid)
            if m is None or m.user_id != ctx.user_id:
                raise PermanentJobError("A source video was deleted")
            va = db.scalars(select(VideoAnalysis).where(VideoAnalysis.media_id == mid)).first()
            if va is None or va.status != "done" or not m.proxy_360_path or not m.proxy_720_path:
                raise PermanentJobError(f"{m.filename} is not analyzed yet")
            sources.append({"id": m.id, "name": m.filename, "duration": float(m.meta.get("duration") or 0.0),
                            "fps": float(m.meta.get("fps") or 0.0), "p360": Path(m.proxy_360_path),
                            "p720": Path(m.proxy_720_path), "dir": storage.media_dir(m.user_id, m.project_id, m.id),
                            "scenes": list((va.result or {}).get("scenes") or [])})
    settings = engine.ExtractSettings(duration=float(st.get("duration", 5.0)), mode=st.get("mode", "balanced"),
                                      count=st.get("count"), min_quality=float(st.get("min_quality", 0.35)),
                                      dedupe=bool(st.get("dedupe", True)))
    detector = get_detector()
    n = max(1, len(sources))

    def prog(x: float, msg: str) -> None:
        ctx.progress(x, msg, extra={"run_id": rid})
        with session_scope() as db:
            r = db.get(ExtractionRun, rid)
            if r:
                r.progress, r.message = round(x, 4), msg

    inputs = []
    try:
        for i, src in enumerate(sources):
            base, span = 0.9 * i / n, 0.9 / n
            prog(base, f"Loading analysis of {src['name']}")
            samples = features.ensure_samples(src["dir"], src["p360"],
                                              progress=lambda x, b=base, s=span, nm=src["name"]: prog(b + 0.4 * s * x, f"Sampling frames of {nm}"))
            objects = None
            if detector is not None:
                objects = features.ensure_objects(
                    src["dir"], src["p720"], detector, src["duration"], cancelled=ctx.is_cancelled,
                    progress=lambda x, b=base, s=span, nm=src["name"]: prog(b + s * (0.4 + 0.6 * x), f"Detecting objects in {nm}"))
            ctx.raise_if_cancelled()
            inputs.append(engine.SourceInput(media_id=src["id"], name=src["name"], duration=src["duration"], fps=src["fps"],
                                             scenes=src["scenes"], samples=samples, objects=objects))
    except (InterruptedError, JobCancelled):
        with session_scope() as db:
            r = db.get(ExtractionRun, rid)
            if r:
                r.status, r.message = "cancelled", "Cancelled"
        ctx.emit({"type": "extract", "run_id": rid, "status": "cancelled"})
        raise JobCancelled("cancelled") from None
    prog(0.92, "Scoring, de-duplicating and selecting clips")
    res = engine.extract(inputs, settings)
    clip_ids = [new_id() for _ in res.clips]
    out_dir = storage.extract_run_dir(ctx.user_id, ctx.project_id, rid)
    thumbs: dict[str, Path] = {}
    for src in sources:
        items = [(cid, c["info"]["thumb_t"]) for cid, c in zip(clip_ids, res.clips) if c["media_id"] == src["id"]]
        if items:
            thumbs.update(_save_thumbs(src["p720"], items, out_dir))
    prog(0.98, "Saving clips")
    stale: list[Path] = []
    with session_scope() as db:
        run = _run(db, ctx)
        # a new run replaces earlier suggestions for the same sources; exported clips stay (they are in the library)
        for old in db.scalars(select(ExtractedClip).where(ExtractedClip.project_id == run.project_id,
                                                         ExtractedClip.source_media_id.in_(run.source_ids),
                                                         ExtractedClip.run_id != rid)).all():
            if old.export_status in ("done", "queued", "running"):
                continue
            if old.thumb_path:
                stale.append(Path(old.thumb_path))
            db.delete(old)
        for cid, c in zip(clip_ids, res.clips):
            db.add(ExtractedClip(
                id=cid, user_id=ctx.user_id, project_id=run.project_id, run_id=rid, source_media_id=c["media_id"],
                rank=c["rank"], start=c["start"], end=c["end"], auto_start=c["start"], auto_end=c["end"], score=c["score"],
                scores=c["scores"], tags=c["tags"], description=c["description"], info=c["info"],
                thumb_path=str(thumbs[cid]) if cid in thumbs else None))
        summary = {**res.summary, "object_detection": detector is not None}
        run.summary = summary
        run.status, run.progress = "done", 1.0
        run.message = f"Found {len(res.clips)} clip{'s' if len(res.clips) != 1 else ''}"
    for p in stale:
        p.unlink(missing_ok=True)
    ctx.emit({"type": "extract", "run_id": rid, "status": "done", "clips": len(res.clips)})
    return {"run_id": rid, "clips": len(res.clips), "summary": summary}


def extract_run_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        r = db.get(ExtractionRun, ctx.payload.get("run_id"))
        if r:
            r.status, r.error, r.message = "failed", error[:2000], "Failed"
    ctx.emit({"type": "extract", "run_id": ctx.payload.get("run_id"), "status": "failed", "error": error})


def _unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    for i in range(2, 1000):
        q = p.with_name(f"{p.stem}_{i}{p.suffix}")
        if not q.exists():
            return q
    raise PermanentJobError("Too many clips with the same name")


def extract_export(ctx: JobContext) -> dict[str, Any]:
    """Export extracted clips as independent files and add them to the project's clip library."""
    from app.core.ffmpeg import FFmpegError, NVENCError
    from app.extract.export import clip_filename, export_clip, safe_stem
    from app.rendering.hwcaps import choose_encoder

    s = get_settings()
    encoder = "nvenc" if choose_encoder("h264", s.encoder) == "h264_nvenc" else "cpu"
    ids = [str(x) for x in ctx.payload.get("clip_ids") or []]
    exported, failed = [], []
    for i, cid in enumerate(ids):
        ctx.raise_if_cancelled()
        with session_scope() as db:
            c = db.get(ExtractedClip, cid)
            if c is None or c.user_id != ctx.user_id:
                continue
            if c.export_status == "done" and c.export_media_id and db.get(MediaFile, c.export_media_id):
                continue  # already in the library – never duplicate
            src = db.get(MediaFile, c.source_media_id)
            if src is None:
                c.export_status, c.export_error = "failed", "The source video was deleted"
                failed.append(cid)
                continue
            if project_svc.clip_count(db, c.project_id, extracted=True) >= s.max_extracted_clips_per_project:
                c.export_status, c.export_error = "failed", (f"The project already holds {s.max_extracted_clips_per_project} "
                                                             "extracted clips – delete some from the Media tab")
                failed.append(cid)
                continue
            c.export_status, c.export_error = "running", None
            meta = dict(src.meta or {})
            src_path, src_name, src_id = storage.render_source(src), src.filename, src.id
            start, end, rank, run_id, pid = float(c.start), float(c.end), int(c.rank), c.run_id, c.project_id
            out = _unique_path(storage.extracted_clips_dir(ctx.user_id, pid, safe_stem(src_name))
                               / clip_filename(src_name, rank, start, end))
        ctx.progress(i / max(1, len(ids)), f"Exporting clip {i + 1} of {len(ids)}", force=True)
        ctx.emit({"type": "extract_clip", "clip_id": cid, "status": "running"})
        kw = dict(start=start, end=end, fps=float(meta.get("fps") or 0.0), pix_fmt=str(meta.get("pix_fmt") or ""),
                  has_audio=bool(meta.get("has_audio")), on_start=ctx.add_pid,
                  progress=lambda x, k=i: ctx.progress((k + x) / max(1, len(ids)), f"Exporting clip {k + 1} of {len(ids)}"))
        try:
            try:
                export_clip(src_path, out, encoder=encoder, **kw)  # type: ignore[arg-type]
            except NVENCError:
                encoder = "cpu"  # GPU busy / unavailable: CPU fallback for the rest of the batch
                export_clip(src_path, out, encoder=encoder, **kw)  # type: ignore[arg-type]
        except FFmpegError as e:
            with session_scope() as db:
                c = db.get(ExtractedClip, cid)
                if c:
                    c.export_status, c.export_error = "failed", str(e)[:1000]
            failed.append(cid)
            ctx.emit({"type": "extract_clip", "clip_id": cid, "status": "failed", "error": str(e)})
            continue
        with session_scope() as db:
            c = db.get(ExtractedClip, cid)
            if c is None:  # deleted while exporting
                out.unlink(missing_ok=True)
                continue
            sort_index = db.scalar(select(func.coalesce(func.max(MediaFile.sort_index), 0)).where(MediaFile.project_id == pid)) or 0
            m = MediaFile(user_id=ctx.user_id, project_id=pid, kind="video", role="clip", filename=out.name,
                          size_bytes=out.stat().st_size, original_path=str(out), status="uploaded", sort_index=sort_index + 1,
                          meta={"extracted_from": {"source_media_id": src_id, "source_name": src_name, "start": start,
                                                   "end": end, "clip_id": cid, "run_id": run_id}})
            db.add(m)
            db.flush()
            c.export_status, c.export_media_id, c.export_error = "done", m.id, None
            queue.enqueue(db, queue="media", kind="media.process", user_id=ctx.user_id, project_id=pid,
                          payload={"media_id": m.id}, ref_id=m.id)
            queue.add_event(db, ctx.user_id, pid, {"type": "media", "media_id": m.id, "status": "uploaded"})
            mid = m.id
        exported.append(cid)
        ctx.emit({"type": "extract_clip", "clip_id": cid, "status": "done", "media_id": mid})
    saved = _save_clip_copies(ctx, ids) if ctx.payload.get("save") else {}
    _touch_project(ctx)
    if failed and not exported and not saved.get("saved"):
        raise PermanentJobError(f"{len(failed)} clip(s) could not be exported")
    return {"exported": len(exported), "failed": len(failed), "encoder": encoder, **saved}


def _save_clip_copies(ctx: JobContext, ids: list[str]) -> dict[str, Any]:
    """"Save all": put every exported clip into <save dir>/<source name>/ (hard link when possible, else a copy).

    A clip already saved there is not copied again (its file name is kept in ``info["saved_as"]``).
    """
    import shutil

    from app.extract.export import safe_stem

    saved = skipped = 0
    folders: set[str] = set()
    for i, cid in enumerate(ids):
        ctx.raise_if_cancelled()
        with session_scope() as db:
            c = db.get(ExtractedClip, cid)
            if c is None or c.user_id != ctx.user_id or c.export_status != "done" or not c.export_media_id:
                continue
            m = db.get(MediaFile, c.export_media_id)
            if m is None:
                continue
            src = Path(m.original_path)
            name = (c.info or {}).get("source_name") or (m.meta or {}).get("extracted_from", {}).get("source_name") or "source"
            dest_dir = storage.extract_save_dir(safe_stem(name))
            prev = (c.info or {}).get("saved_as")
            folders.add(storage.save_display(dest_dir))
            if prev and (dest_dir / prev).exists():
                skipped += 1
                continue
        ctx.progress(i / max(1, len(ids)), f"Saving clip {i + 1} of {len(ids)} to {storage.save_display(dest_dir)}", force=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = _unique_path(dest_dir / src.name)
        try:
            os.link(src, dest)  # same disk: no second copy of the video data
        except OSError:
            tmp = dest.with_name(dest.name + ".part")
            shutil.copyfile(src, tmp)
            tmp.replace(dest)
        with session_scope() as db:
            c = db.get(ExtractedClip, cid)
            if c is not None:
                c.info = {**(c.info or {}), "saved_as": dest.name}
        saved += 1
    ctx.emit({"type": "extract_saved", "saved": saved, "already": skipped, "folders": sorted(folders)})
    return {"saved": saved, "already_saved": skipped, "folders": sorted(folders)}


def extract_export_failed(ctx: JobContext, error: str) -> None:
    with session_scope() as db:
        for cid in ctx.payload.get("clip_ids") or []:
            c = db.get(ExtractedClip, cid)
            if c and c.export_status in ("queued", "running"):
                c.export_status, c.export_error = "failed", error[:1000]
    ctx.emit({"type": "extract_clip", "status": "failed", "error": error})


# ------------------------------------------------------------------ music from YouTube
def music_youtube(ctx: JobContext) -> dict[str, Any]:
    """Download a song's audio from YouTube (yt-dlp) and make it the project's music track."""
    from app.audio import youtube
    from app.jobs.context import JobCancelled
    from app.services.uploads import remove_music

    url = str(ctx.payload.get("url") or "")
    mid = new_id()
    with session_scope() as db:
        _project(db, ctx)
    out_dir = storage.media_dir(ctx.user_id, ctx.project_id, mid)
    ctx.progress(0.01, "Contacting YouTube", force=True)
    try:
        dl = youtube.download_audio(url, out_dir, progress=lambda x, msg: ctx.progress(0.05 + 0.9 * x, msg),
                                    on_start=ctx.add_pid, cancelled=ctx.is_cancelled)
    except youtube.YouTubeError as e:
        storage.remove_tree(out_dir)
        raise PermanentJobError(str(e)) from e
    except (InterruptedError, JobCancelled):
        storage.remove_tree(out_dir)
        raise JobCancelled("cancelled") from None
    ctx.progress(0.97, "Adding the song to the project", force=True)
    with session_scope() as db:
        project = _project(db, ctx)
        stale = remove_music(db, project)
        sort_index = db.scalar(select(func.coalesce(func.max(MediaFile.sort_index), 0)).where(MediaFile.project_id == project.id)) or 0
        m = MediaFile(id=mid, user_id=ctx.user_id, project_id=project.id, kind="audio", role="clip",
                      filename=youtube.display_name(dl.title, dl.path.suffix), size_bytes=dl.path.stat().st_size,
                      original_path=str(dl.path), status="uploaded", sort_index=sort_index + 1,
                      meta={"imported_from": {"source": "youtube", "video_id": dl.video_id,
                                              "url": youtube.canonical_url(dl.video_id), "title": dl.title}})
        db.add(m)
        db.flush()
        queue.enqueue(db, queue="media", kind="media.process", user_id=ctx.user_id, project_id=project.id,
                      payload={"media_id": mid}, ref_id=mid, priority=50)
        queue.add_event(db, ctx.user_id, project.id, {"type": "media", "media_id": mid, "status": "uploaded"})
        tl_svc.switch_music(db, project, mid)
        project_svc.recompute_status(db, project)
    for d in stale:
        storage.remove_tree(d)
    ctx.emit({"type": "music_import", "status": "done", "media_id": mid, "title": dl.title})
    return {"media_id": mid, "title": dl.title, "duration": dl.duration}


def music_youtube_failed(ctx: JobContext, error: str) -> None:
    ctx.emit({"type": "music_import", "status": "failed", "error": error})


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
    "extract.run": extract_run,
    "extract.export": extract_export,
    "music.youtube": music_youtube,
    "maintenance.janitor": maintenance_janitor,
}

ON_FAILURE: dict[str, Callable[[JobContext, str], None]] = {
    "media.process": media_failed,
    "analysis.video": analysis_video_failed,
    "analysis.audio": analysis_audio_failed,
    "render.final": render_failed,
    "render.preview": render_failed,
    "extract.run": extract_run_failed,
    "extract.export": extract_export_failed,
    "music.youtube": music_youtube_failed,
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
