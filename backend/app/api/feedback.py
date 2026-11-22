"""Tester feedback on automatic edits."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import owned_project
from app.api.serializers import feedback_out
from app.core.db import get_db
from app.models import EditCandidate, Feedback, Project, TimelineVersion
from app.services import timelines as tl_svc

router = APIRouter(tags=["feedback"])


class FeedbackIn(BaseModel):
    auto_quality: int = Field(ge=1, le=5)
    beat_sync: int = Field(ge=1, le=5)
    clip_selection: int = Field(ge=1, le=5)
    transitions: int = Field(ge=1, le=5)
    overall: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=4000)
    candidate_id: str | None = None
    timeline_version_id: str | None = None


@router.post("/projects/{project_id}/feedback", status_code=201)
def submit_feedback(body: FeedbackIn, project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    variant = None
    version_id = body.timeline_version_id
    if body.candidate_id:
        c = db.get(EditCandidate, body.candidate_id)
        if c is None or c.project_id != project.id:
            raise HTTPException(404, "Not found")
        variant = c.variant
    if version_id:
        v = db.get(TimelineVersion, version_id)
        if v is None or v.project_id != project.id:
            raise HTTPException(404, "Not found")
    elif not body.candidate_id:
        cur = tl_svc.current_version(db, project)
        version_id = cur[1].id if cur else None
        if cur and project.selected_candidate_id:
            sel = db.get(EditCandidate, project.selected_candidate_id)
            variant = sel.variant if sel else None
    f = Feedback(user_id=project.user_id, project_id=project.id, timeline_version_id=version_id, candidate_id=body.candidate_id,
                 candidate_variant=variant, auto_quality=body.auto_quality, beat_sync=body.beat_sync,
                 clip_selection=body.clip_selection, transitions=body.transitions, overall=body.overall,
                 comment=body.comment.strip())
    db.add(f)
    db.commit()
    return {"feedback": feedback_out(f)}


@router.get("/projects/{project_id}/feedback")
def list_feedback(project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(Feedback).where(Feedback.project_id == project.id).order_by(Feedback.created_at.desc())).all()
    return {"feedback": [feedback_out(f) for f in rows]}
