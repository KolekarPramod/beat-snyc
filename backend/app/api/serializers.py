"""Response serializers (never expose filesystem paths to clients)."""
from __future__ import annotations

from app.models import AudioAnalysis, EditCandidate, ExtractedClip, ExtractionRun, Feedback, Job, MediaFile, Project, RenderJob, TimelineVersion, VideoAnalysis


def iso(dt) -> str | None:  # type: ignore[no-untyped-def]
    return dt.isoformat() + "Z" if dt else None


def project_out(p: Project, summary: dict | None = None) -> dict:
    return {
        "id": p.id, "name": p.name, "status": p.status, "settings": p.settings or {},
        "selected_candidate_id": p.selected_candidate_id, "has_thumb": bool(p.thumb_media_id),
        "created_at": iso(p.created_at), "updated_at": iso(p.updated_at), "summary": summary,
    }


def media_out(m: MediaFile, va: VideoAnalysis | None = None) -> dict:
    meta = m.meta or {}
    out = {
        "id": m.id, "project_id": m.project_id, "kind": m.kind, "role": m.role or "clip", "filename": m.filename, "size_bytes": m.size_bytes,
        "status": m.status, "error": m.error, "duration": meta.get("duration"), "width": meta.get("width"),
        "height": meta.get("height"), "fps": meta.get("fps"), "codec": meta.get("codec"), "rotation": meta.get("rotation"),
        "has_audio": meta.get("has_audio"), "still": bool(meta.get("still")), "has_proxy": bool(m.proxy_360_path), "has_thumb": bool(m.thumb_path),
        "has_waveform": bool(m.waveform_path), "sort_index": m.sort_index, "created_at": iso(m.created_at),
    }
    if meta.get("extracted_from"):
        out["extracted_from"] = meta["extracted_from"]
    if meta.get("imported_from"):
        out["imported_from"] = meta["imported_from"]
    if va is not None:
        out["analysis"] = {"status": va.status, "error": va.error, "summary": (va.result or {}).get("summary")}
    return out


def video_analysis_out(va: VideoAnalysis) -> dict:
    res = dict(va.result or {})
    scenes = []
    for s in res.get("scenes", []):
        s = dict(s)
        s.pop("hist", None)
        scenes.append(s)
    res["scenes"] = scenes
    return {"id": va.id, "media_id": va.media_id, "status": va.status, "error": va.error, "result": res,
            "updated_at": iso(va.updated_at)}


def audio_analysis_out(aa: AudioAnalysis) -> dict:
    return {"id": aa.id, "media_id": aa.media_id, "status": aa.status, "error": aa.error, "bpm": aa.bpm,
            "bpm_override": aa.bpm_override, "result": aa.result or {}, "updated_at": iso(aa.updated_at)}


def version_out(v: TimelineVersion, with_doc: bool = False) -> dict:
    out = {"id": v.id, "number": v.number, "source": v.source, "label": v.label, "created_at": iso(v.created_at),
           "clips": len(((v.document or {}).get("tracks") or [{}])[0].get("clips", [])),
           "duration": (v.document or {}).get("duration")}
    if with_doc:
        out["document"] = v.document
    return out


def candidate_out(c: EditCandidate, with_doc: bool = True) -> dict:
    out = {"id": c.id, "generation_id": c.generation_id, "variant": c.variant, "metrics": c.metrics,
           "preview_render_id": c.preview_render_id, "created_at": iso(c.created_at)}
    if with_doc:
        out["document"] = c.document
    return out


def job_out(j: Job) -> dict:
    return {"id": j.id, "project_id": j.project_id, "queue": j.queue, "kind": j.kind, "status": j.status,
            "progress": j.progress, "message": j.message, "error": j.error, "attempts": j.attempts,
            "max_attempts": j.max_attempts, "ref_id": j.ref_id, "created_at": j.created_at, "started_at": j.started_at,
            "finished_at": j.finished_at}


def render_out(r: RenderJob, output: dict | None = None) -> dict:
    return {"id": r.id, "project_id": r.project_id, "kind": r.kind, "candidate_id": r.candidate_id,
            "timeline_version_id": r.timeline_version_id, "settings": r.settings, "status": r.status,
            "progress": r.progress, "message": r.message, "error": r.error, "job_id": r.job_id,
            "encoder_used": r.encoder_used, "created_at": iso(r.created_at), "output": output}


def feedback_out(f: Feedback, username: str | None = None) -> dict:
    out = {"id": f.id, "project_id": f.project_id, "timeline_version_id": f.timeline_version_id,
           "candidate_id": f.candidate_id, "candidate_variant": f.candidate_variant,
           "ratings": {"auto_quality": f.auto_quality, "beat_sync": f.beat_sync, "clip_selection": f.clip_selection,
                       "transitions": f.transitions, "overall": f.overall},
           "comment": f.comment, "created_at": iso(f.created_at)}
    if username is not None:
        out["username"] = username
    return out


def extraction_run_out(r: ExtractionRun) -> dict:
    return {"id": r.id, "project_id": r.project_id, "source_ids": r.source_ids or [], "settings": r.settings or {},
            "status": r.status, "progress": r.progress, "message": r.message, "error": r.error, "job_id": r.job_id,
            "summary": r.summary or {}, "created_at": iso(r.created_at), "updated_at": iso(r.updated_at)}


def extracted_clip_out(c: ExtractedClip) -> dict:
    return {"id": c.id, "run_id": c.run_id, "source_media_id": c.source_media_id, "rank": c.rank, "start": c.start,
            "end": c.end, "duration": round(c.end - c.start, 4), "auto_start": c.auto_start, "auto_end": c.auto_end,
            "score": c.score, "scores": c.scores or {}, "tags": c.tags or [], "description": c.description,
            "info": c.info or {}, "status": c.status, "has_thumb": bool(c.thumb_path), "export_status": c.export_status,
            "export_media_id": c.export_media_id, "export_error": c.export_error, "created_at": iso(c.created_at)}
