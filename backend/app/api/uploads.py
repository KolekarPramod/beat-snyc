"""Chunked / resumable uploads."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, end_transaction, owned, owned_project
from app.api.serializers import iso, media_out
from app.core.db import SessionLocal, get_db
from app.models import Project, UploadSession, User
from app.services import storage
from app.services import uploads as up_svc

router = APIRouter(tags=["uploads"])


class UploadInit(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    kind: str = Field(pattern="^(video|audio)$")
    client_key: str = Field(default="", max_length=512)
    role: str = Field(default="clip", pattern="^(clip|source)$")  # source: long video for the clip extractor


def upload_out(up: UploadSession) -> dict:
    return {"id": up.id, "project_id": up.project_id, "kind": up.kind, "role": up.role, "filename": up.filename, "size": up.size_bytes,
            "chunk_size": up.chunk_size, "total_chunks": up.total_chunks, "received": up.received or [],
            "status": up.status, "media_id": up.media_id, "client_key": up.client_key, "expires_at": iso(up.expires_at)}


def _err(e: up_svc.UploadError) -> HTTPException:
    return HTTPException(e.status, str(e))


@router.post("/projects/{project_id}/uploads", status_code=201)
def init_upload(body: UploadInit, user: User = Depends(current_user), project: Project = Depends(owned_project),
                db: Session = Depends(get_db)) -> dict:
    end_transaction(db)
    used = up_svc.disk_usage_bytes(user.id)  # filesystem walk outside any transaction
    try:
        up = up_svc.init_upload(db, user, project, filename=body.filename, size=body.size, kind=body.kind,
                                client_key=body.client_key, disk_used=used, role=body.role)
    except up_svc.UploadError as e:
        raise _err(e) from e
    db.commit()
    return {"upload": upload_out(up)}


@router.get("/projects/{project_id}/uploads")
def list_uploads(status: str = "active", project: Project = Depends(owned_project), db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(UploadSession).where(UploadSession.project_id == project.id,
                                                  UploadSession.status == ("active" if status == "incomplete" else status))).all()
    return {"uploads": [upload_out(u) for u in rows]}


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    return {"upload": upload_out(owned(db, UploadSession, upload_id, user))}


def _active_upload(upload_id: str, user_id: str) -> UploadSession:
    db = SessionLocal()
    try:
        up = db.get(UploadSession, upload_id) if len(upload_id) <= 64 else None
        if up is None or up.user_id != user_id:
            raise HTTPException(404, "Not found")
        if up.status != "active":
            raise HTTPException(409, "Upload session is not active")
        db.expunge(up)
        db.commit()
        return up
    finally:
        db.close()


def _mark(upload_id: str, user_id: str, n: int) -> dict:
    db = SessionLocal()
    try:
        up = db.get(UploadSession, upload_id)
        if up is None or up.user_id != user_id:
            raise HTTPException(404, "Not found")
        up_svc.mark_received(db, up, n)
        db.commit()
        return {"received": len(up.received), "total_chunks": up.total_chunks}
    finally:
        db.close()


@router.put("/uploads/{upload_id}/chunks/{n}")
async def put_chunk(upload_id: str, n: int, request: Request, user: User = Depends(current_user)) -> dict:
    # DB work runs in the threadpool so a busy database never blocks the event loop
    up = await run_in_threadpool(_active_upload, upload_id, user.id)
    try:
        await up_svc.write_chunk(up, n, request.stream())
    except up_svc.UploadError as e:
        raise _err(e) from e
    return await run_in_threadpool(_mark, upload_id, user.id, n)


@router.post("/uploads/{upload_id}/complete")
def complete_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    up = owned(db, UploadSession, upload_id, user)
    try:
        res = up_svc.begin_complete(db, up)
    except up_svc.UploadError as e:
        db.rollback()
        raise _err(e) from e
    if not isinstance(res, up_svc.CompletionPlan):
        return {"media": media_out(res), "upload": upload_out(up)}
    db.commit()  # status=assembling is now visible; assemble without holding the DB lock
    try:
        total = up_svc.assemble(res)
    except (up_svc.UploadError, OSError) as e:
        up = owned(db, UploadSession, upload_id, user)
        up.status = "active"
        db.commit()
        if isinstance(e, up_svc.UploadError):
            raise _err(e) from e
        raise HTTPException(500, "Could not assemble the upload – please retry") from e
    up = owned(db, UploadSession, upload_id, user)
    media, to_remove = up_svc.finish_complete(db, up, res, total)
    db.commit()
    for path in to_remove:
        storage.remove_tree(path)
    return {"media": media_out(media), "upload": upload_out(up)}


@router.delete("/uploads/{upload_id}")
def abort_upload(upload_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    up = owned(db, UploadSession, upload_id, user)
    was_active = up.status == "active"
    if was_active:
        up.status = "failed"
    db.commit()
    if was_active:
        storage.remove_tree(storage.upload_dir(up.id))
    return {"ok": True}
