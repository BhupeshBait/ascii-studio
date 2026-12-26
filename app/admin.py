"""User management (needs users:manage)."""
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import pagination, storage
from .auth import public_user, require
from .db import get_db
from .models import AuthSession, Job, User

log = logging.getLogger("admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])
manager = require("users:manage")


class UserPatch(BaseModel):
    role: Literal["viewer", "user", "admin"] | None = None
    is_active: bool | None = None


def _target(db: Session, user_id: str, admin: User) -> User:
    if user_id == admin.id:                 # also means at least one admin always remains
        raise HTTPException(400, "You cannot change your own account here")
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "User not found")
    return user


@router.get("/users")
def list_users(cursor: str | None = Query(None, max_length=200), limit: int = Query(20, ge=1, le=100),
               admin: User = Depends(manager), db: Session = Depends(get_db)):
    rows = list(db.scalars(pagination.apply(select(User), User, cursor, limit)))
    users, next_cursor = pagination.page(rows, limit, lambda u: u)
    counts = dict(db.execute(select(Job.user_id, func.count())     # one grouped query
                             .where(Job.user_id.in_([u.id for u in users]))
                             .group_by(Job.user_id)).all())
    return {"items": [{**public_user(u), "jobs": counts.get(u.id, 0)} for u in users],
            "next_cursor": next_cursor}


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserPatch, admin: User = Depends(manager),
                db: Session = Depends(get_db)):
    user = _target(db, user_id, admin)
    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        user.is_active = body.is_active
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.commit()
    log.info("user updated", extra={"user_id": admin.id})
    return public_user(user)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: str, admin: User = Depends(manager), db: Session = Depends(get_db)):
    user = _target(db, user_id, admin)
    ids = list(db.scalars(select(Job.id).where(Job.user_id == user.id)))
    db.execute(delete(Job).where(Job.user_id == user.id))          # bulk, not one per job
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.delete(user)
    db.commit()
    for job_id in ids:
        storage.delete_files(job_id)
    log.info("user deleted", extra={"user_id": admin.id})
