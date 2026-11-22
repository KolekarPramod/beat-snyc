"""WebSocket endpoint for live job / analysis / render progress."""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.api.deps import session_user
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.lan import allowed_origins
from app.models import Project
from app.services.events import hub

router = APIRouter()


def _origin_ok(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if not origin:
        return True  # non-browser clients (scripts); cookie auth still required
    host = ws.headers.get("host", "")
    if urlparse(origin).netloc == host:
        return True
    return origin in allowed_origins()


def _auth(token: str | None) -> str | None:
    db = SessionLocal()
    try:
        u = session_user(db, token)
        return u.id if u else None
    finally:
        db.close()


def _owns(user_id: str, project_id: str) -> bool:
    db = SessionLocal()
    try:
        p = db.get(Project, project_id) if project_id and len(project_id) <= 64 else None
        return p is not None and p.user_id == user_id
    finally:
        db.close()


@router.websocket("/ws")
async def events_ws(ws: WebSocket) -> None:
    if not _origin_ok(ws):
        await ws.close(code=1008)
        return
    user_id = await run_in_threadpool(_auth, ws.cookies.get(get_settings().cookie_name))
    if user_id is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    client = hub.register(ws, user_id)
    try:
        await ws.send_json({"type": "hello"})
        while True:
            msg = await ws.receive_json()
            action = msg.get("action")
            pid = str(msg.get("project_id") or "")
            if action == "subscribe":
                if await run_in_threadpool(_owns, user_id, pid):
                    client.projects.add(pid)
                    await ws.send_json({"type": "subscribed", "project_id": pid})
                else:
                    await ws.send_json({"type": "error", "message": "Not found", "project_id": pid})
            elif action == "unsubscribe":
                client.projects.discard(pid)
            elif action == "ping":
                await ws.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        hub.unregister(ws)
