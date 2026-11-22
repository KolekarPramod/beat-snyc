"""Shared API dependencies: DB session, authentication, ownership checks.

Ownership rule: every user-owned resource is looked up *together with* the
current user's id. Anything that is missing or belongs to someone else
yields the same 404 so ids cannot be probed.
"""
from __future__ import annotations

from typing import TypeVar

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import hash_token
from app.models import Project, User, UserSession
from app.models.base import utcnow

T = TypeVar("T")

NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "Not found")


def session_user(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    sess = db.query(UserSession).filter(UserSession.token_hash == hash_token(token)).first()
    if sess is None or sess.expires_at < utcnow():
        return None
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        return None
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = session_user(db, request.cookies.get(get_settings().cookie_name))
    # end the (IMMEDIATE) transaction right away: objects stay loaded (expire_on_commit=False)
    db.commit()
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator only")
    return user


def owned(db: Session, model: type[T], obj_id: str, user: User) -> T:
    obj = db.get(model, obj_id) if obj_id and len(obj_id) <= 64 else None
    if obj is None or getattr(obj, "user_id", None) != user.id:
        raise NOT_FOUND
    return obj


def owned_project(project_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> Project:
    p = owned(db, Project, project_id, user)
    db.commit()  # keep transactions short; the object stays loaded
    return p


def end_transaction(db: Session) -> None:
    """Release the SQLite lock before slow I/O (file streaming, request bodies)."""
    db.commit()
