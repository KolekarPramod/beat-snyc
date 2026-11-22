"""Authentication: username/password login with server-side cookie sessions."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import hash_password, hash_token, new_session_token, verify_password
from app.models import User, UserSession
from app.models.base import utcnow

router = APIRouter(prefix="/auth", tags=["auth"])

_fail_lock = threading.Lock()
_failures: dict[str, deque[float]] = defaultdict(deque)


def _limited(key: str) -> bool:
    s = get_settings()
    now = time.time()
    with _fail_lock:
        q = _failures[key]
        while q and now - q[0] > s.login_window_s:
            q.popleft()
        return len(q) >= s.login_max_failures


def _record_failure(*keys: str) -> None:
    with _fail_lock:
        for k in keys:
            _failures[k].append(time.time())


def reset_rate_limits() -> None:
    with _fail_lock:
        _failures.clear()


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=6, max_length=256)


def user_out(u: User) -> dict:
    return {
        "id": u.id, "username": u.username, "role": u.role, "is_active": u.is_active,
        "storage_quota_bytes": u.storage_quota_bytes, "storage_used_bytes": u.storage_used_bytes,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "last_login": u.last_login.isoformat() if u.last_login else None,
    }


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    ip = request.client.host if request.client else "?"
    uname = body.username.strip().lower()
    if _limited(f"ip:{ip}") or _limited(f"user:{uname}"):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many failed attempts – wait a minute and try again")
    user = db.query(User).filter(User.username == uname).first()
    if user is None or not verify_password(body.password, user.password_hash) or not user.is_active:
        _record_failure(f"ip:{ip}", f"user:{uname}")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    s = get_settings()
    token = new_session_token()
    db.add(UserSession(user_id=user.id, token_hash=hash_token(token), expires_at=utcnow() + timedelta(days=s.session_days),
                       ip=ip[:64], user_agent=(request.headers.get("user-agent") or "")[:256]))
    user.last_login = utcnow()
    db.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at < utcnow()))
    db.commit()
    response.set_cookie(
        s.cookie_name, token, max_age=s.session_days * 86400, httponly=True, samesite="lax",
        secure=bool(s.ssl_certfile), path="/",
    )
    return {"user": user_out(user)}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    s = get_settings()
    token = request.cookies.get(s.cookie_name)
    if token:
        db.execute(delete(UserSession).where(UserSession.token_hash == hash_token(token)))
        db.commit()
    response.delete_cookie(s.cookie_name, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)) -> dict:
    return {"user": user_out(user)}


@router.post("/password")
def change_password(body: PasswordIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    u = db.get(User, user.id)
    assert u is not None
    if not verify_password(body.current_password, u.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    u.password_hash = hash_password(body.new_password)
    # revoke other sessions
    token = request.cookies.get(get_settings().cookie_name) or ""
    db.execute(delete(UserSession).where(UserSession.user_id == u.id, UserSession.token_hash != hash_token(token)))
    db.commit()
    return {"ok": True}
