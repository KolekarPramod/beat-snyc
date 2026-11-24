"""Timeline generation, retrieval, versioned saves, history/restore, and edit alternatives."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, owned, owned_project
from app.api.serializers import candidate_out, job_out, version_out
from app.core.db import get_db
from app.editor.styles import PRESETS
from app.editor.timeline_ops import TimelineValidationError, apply_op, validate_document
from app.jobs import queue
from app.models import EditCandidate, Job, Project, TimelineVersion, User
from app.services import projects as project_svc
from app.services import timelines as tl_svc

router = APIRouter(tags=["timeline"])


class GenerateIn(BaseModel):
    preset: str = "balanced"
    params: dict[str, Any] | None = None
    fps: int | None = None  # default: the project's frame rate
    preserve_locked: bool = True
    preserve_edited: bool = True
    seed: int = 0
    ai: dict[str, Any] | None = None  # AI editing switches (default: the project's saved AI options)
    edit: dict[str, Any] | None = None  # duration mode + duplicate detection (default: the project's saved options)


class CandidatesIn(BaseModel):
    params: dict[str, dict[str, Any]] | None = None  # per-variant overrides
    fps: int | None = None
    preserve_locked: bool = True
    preserve_edited: bool = True
    seed: int = 0
    ai: dict[str, Any] | None = None
    edit: dict[str, Any] | None = None


class SaveIn(BaseModel):
    document: dict[str, Any]
    base_revision: int
    autosave: bool = True
    label: str = Field(default="", max_length=200)


class OpsIn(BaseModel):
    ops: list[dict[str, Any]]
    base_revision: int


def _check_ready(db: Session, project: Project) -> None:
    try:
        tl_svc.generation_inputs(db, project)
    except tl_svc.GenerationInputError as e:
        raise HTTPException(409, str(e)) from e


def _check_fps(fps: int | None) -> None:
    if fps is not None and fps not in (24, 25, 30, 50, 60):
        raise HTTPException(422, "fps must be 24, 25, 30, 50 or 60")


def _check_ai(ai: dict[str, Any] | None) -> dict[str, Any] | None:
    if ai is None:
        return None
    from app.api.projects import _clean_ai

    return _clean_ai(ai)


def _check_edit(edit: dict[str, Any] | None) -> dict[str, Any] | None:
    if edit is None:
        return None
    from app.api.projects import _clean_edit

    return _clean_edit(edit)


@router.get("/presets")
def presets() -> dict:
    return {"presets": [p.to_dict() for p in PRESETS.values()]}


@router.post("/projects/{project_id}/timeline/generate", status_code=202)
def generate(body: GenerateIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    if body.preset not in PRESETS:
        raise HTTPException(422, f"Unknown preset '{body.preset}'")
    _check_fps(body.fps)
    _check_ready(db, project)
    payload = body.model_dump()
    payload["ai"] = _check_ai(body.ai)
    payload["edit"] = _check_edit(body.edit)
    job = queue.enqueue(db, queue="analysis", kind="editor.generate", user_id=project.user_id, project_id=project.id,
                        payload=payload, priority=20)
    db.commit()
    return {"job": job_out(job)}


@router.post("/projects/{project_id}/candidates/generate", status_code=202)
def generate_candidates(body: CandidatesIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    _check_fps(body.fps)
    _check_ready(db, project)
    payload = body.model_dump()
    payload["ai"] = _check_ai(body.ai)
    payload["edit"] = _check_edit(body.edit)
    job = queue.enqueue(db, queue="analysis", kind="editor.candidates", user_id=project.user_id, project_id=project.id,
                        payload=payload, priority=20)
    db.commit()
    return {"job": job_out(job)}


@router.get("/projects/{project_id}/edit/plan")
def edit_plan(duration_mode: str | None = Query(default=None), dedupe: bool | None = Query(default=None),
              project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Before generating: how the chosen duration mode / duplicate detection will cover the music.

    Query values override the project's saved options (so the UI can preview a choice).
    """
    from app.editor.coverage import plan
    from app.editor.generator import photo_shot_for
    from app.editor.styles import ai_params, resolve_preset

    st = project.settings or {}
    saved = st.get("edit") or {}
    edit = _check_edit({**saved, **({"duration_mode": duration_mode} if duration_mode is not None else {}),
                        **({"dedupe": dedupe} if dedupe is not None else {})}) or {}
    try:
        audio, _, _, clips = tl_svc.generation_inputs(db, project)
    except tl_svc.GenerationInputError as e:
        return {"ready": False, "message": str(e), "edit": edit, "plan": None}
    p = resolve_preset("balanced", ai_params(st.get("ai")))
    names = {c["media_id"]: c.get("name") or "" for c in clips}
    photo_shot = photo_shot_for(audio, p, int(st.get("fps") or 30)) if any(c.get("still") for c in clips) else None
    result = plan(audio, clips, mode=edit["duration_mode"], dedupe=edit["dedupe"], trim_silence=p.trim_silence,
                  scene_keep=p.scene_keep, excluded=set(st.get("excluded_scenes") or []), names=names,
                  **({"photo_shot": photo_shot} if photo_shot else {}))
    return {"ready": True, "message": "", "edit": edit, "plan": result}


@router.get("/projects/{project_id}/candidates")
def list_candidates(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(EditCandidate).where(EditCandidate.project_id == project.id).order_by(EditCandidate.created_at)).all()
    order = {"cinematic": 0, "balanced": 1, "energetic": 2}
    rows = sorted(rows, key=lambda c: order.get(c.variant, 9))
    pending = db.scalars(select(Job).where(Job.project_id == project.id, Job.kind == "editor.candidates",
                                           Job.status.in_(["queued", "running"]))).first()
    return {"candidates": [candidate_out(c) for c in rows], "selected_candidate_id": project.selected_candidate_id,
            "pending_job": job_out(pending) if pending else None}


@router.post("/candidates/{candidate_id}/select")
def select_candidate(candidate_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    c = owned(db, EditCandidate, candidate_id, user)
    project = owned(db, Project, c.project_id, user)
    doc = tl_svc.with_current_music(dict(c.document), tl_svc.media_durations(db, project)[1])
    doc["metrics"] = c.metrics
    v = tl_svc.add_version(db, project, doc, "candidate_select", label=f"Selected {c.variant} edit")
    project.selected_candidate_id = c.id
    project_svc.recompute_status(db, project)
    queue.add_event(db, user.id, project.id, {"type": "timeline", "status": "updated", "version": v.number})
    db.commit()
    tl = tl_svc.get_timeline(db, project)
    return {"version": version_out(v, with_doc=True), "revision": tl.revision if tl else 0}


@router.get("/projects/{project_id}/timeline")
def get_timeline(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    cur = tl_svc.current_version(db, project)
    if cur is None:
        return {"timeline": None}
    tl, v = cur
    return {"timeline": {"id": tl.id, "revision": tl.revision, "version": version_out(v), "document": v.document}}


@router.put("/projects/{project_id}/timeline")
def save_timeline(body: SaveIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    tl = tl_svc.get_timeline(db, project)
    if tl is None:
        raise HTTPException(404, "Generate or select an edit first")
    if body.base_revision != tl.revision:
        cur = tl_svc.current_version(db, project)
        raise HTTPException(409, {"message": "Timeline was changed elsewhere (another tab or device) – reload to continue",
                                  "revision": tl.revision, "version": cur[1].number if cur else None})
    vids, music = tl_svc.media_durations(db, project)
    try:
        doc = validate_document(tl_svc.with_current_music(body.document, music), vids, music)
    except TimelineValidationError as e:
        raise HTTPException(422, str(e)) from e
    v = tl_svc.add_version(db, project, doc, "manual", label=body.label or "Manual edit", coalesce=body.autosave)
    project_svc.sync_format(project, doc)
    project_svc.recompute_status(db, project)
    db.commit()
    return {"revision": tl.revision, "version": version_out(v), "document": doc}


@router.post("/projects/{project_id}/timeline/ops")
def apply_ops(body: OpsIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    """Server-side application of editing ops (same engine the frontend mirrors)."""
    tl = tl_svc.get_timeline(db, project)
    cur = tl_svc.current_version(db, project)
    if tl is None or cur is None:
        raise HTTPException(404, "Generate or select an edit first")
    if body.base_revision != tl.revision:
        raise HTTPException(409, {"message": "Timeline changed – reload", "revision": tl.revision})
    vids, music = tl_svc.media_durations(db, project)
    doc = cur[1].document
    try:
        for op in body.ops:
            doc = apply_op(doc, op, vids)
        doc = validate_document(tl_svc.with_current_music(doc, music), vids, music)
    except (TimelineValidationError, KeyError) as e:
        raise HTTPException(422, f"Invalid operation: {e}") from e
    v = tl_svc.add_version(db, project, doc, "manual", label="Edit", coalesce=True)
    project_svc.sync_format(project, doc)
    db.commit()
    return {"revision": tl.revision, "version": version_out(v), "document": doc}


@router.get("/projects/{project_id}/timeline/versions")
def list_versions(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    tl = tl_svc.get_timeline(db, project)
    if tl is None:
        return {"versions": [], "current_version_id": None}
    rows = db.scalars(select(TimelineVersion).where(TimelineVersion.timeline_id == tl.id).order_by(TimelineVersion.number.desc())).all()
    return {"versions": [version_out(v) for v in rows], "current_version_id": tl.current_version_id}


@router.get("/projects/{project_id}/timeline/versions/{number}")
def get_version(number: int, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    tl = tl_svc.get_timeline(db, project)
    v = db.scalars(select(TimelineVersion).where(TimelineVersion.timeline_id == (tl.id if tl else ""),
                                                 TimelineVersion.number == number)).first() if tl else None
    if v is None:
        raise HTTPException(404, "Not found")
    return {"version": version_out(v, with_doc=True)}


@router.post("/projects/{project_id}/timeline/versions/{number}/restore")
def restore_version(number: int, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    tl = tl_svc.get_timeline(db, project)
    v = db.scalars(select(TimelineVersion).where(TimelineVersion.timeline_id == (tl.id if tl else ""),
                                                 TimelineVersion.number == number)).first() if tl else None
    if v is None or tl is None:
        raise HTTPException(404, "Not found")
    vids, music = tl_svc.media_durations(db, project)
    try:
        doc = validate_document(tl_svc.with_current_music(v.document, music), vids, music)
    except TimelineValidationError as e:
        raise HTTPException(409, f"Version {number} references media that no longer exists: {e}") from e
    nv = tl_svc.add_version(db, project, doc, "restore", label=f"Restored v{number}")
    queue.add_event(db, project.user_id, project.id, {"type": "timeline", "status": "updated", "version": nv.number})
    db.commit()
    return {"revision": tl.revision, "version": version_out(nv, with_doc=True)}
