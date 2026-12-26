"""Conversion API."""
import json
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import config, pagination, rbac, storage
from .auth import require, too_many
from .convert.common import ConversionError
from .convert.image import validate_image
from .convert.text import check_glyphs
from .db import get_db
from .models import Job, User, new_id
from .schemas import Options
from .security import RateLimiter

router = APIRouter(prefix="/api", tags=["jobs"])
create_limiter = RateLimiter(config.JOB_RATE_PER_MINUTE, 60)
_quota_lock = threading.Lock()
ACTIVE = ("queued", "processing")


def serialize(j: Job, owner: str | None = None) -> dict:
    files, thumb = [], None
    if j.status == "done":
        files = ["mp4"] if j.output == "video" else ["png", "txt", "html"]
        thumb = f"/api/jobs/{j.id}/file/thumb"
    o = j.options
    return {"id": j.id, "source": j.source, "output": j.output, "title": j.title,
            "status": j.status, "progress": j.progress, "width": j.width, "height": j.height,
            "error": j.error, "owner": owner, "created_at": j.created_at.isoformat() + "Z",
            "options": {k: o.get(k) for k in ("cols", "palette", "filter", "format", "background")},
            "files": files, "thumb": thumb}


def get_owned(db: Session, job_id: str, user: User, any_permission: str) -> Job:
    """Yours, or your role allows any. Others get 404 so ids cannot be probed."""
    job = db.get(Job, job_id)
    if not job or (job.user_id != user.id and not rbac.can(user.role, any_permission)):
        raise HTTPException(404, "Not found")
    return job


def clean_title(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    return "".join(c for c in name if c.isprintable()).strip()[:200] or "untitled"


def save_upload(file: UploadFile, dest: Path, max_bytes: int) -> None:
    size = 0
    with dest.open("wb") as f:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise HTTPException(413, f"File is larger than {max_bytes // (1024 * 1024)} MB")
            f.write(chunk)
    if size == 0:
        raise HTTPException(400, "The file is empty")


@router.get("/limits")
def limits():
    return {"max_video_mb": config.MAX_VIDEO_BYTES // (1024 * 1024),
            "max_image_mb": config.MAX_IMAGE_BYTES // (1024 * 1024),
            "retention_hours": config.RETENTION_HOURS}


@router.post("/jobs", status_code=202)
def create_job(source: Literal["image", "video", "text"] = Form(...),
               output: Literal["image", "video"] = Form("image"),
               options: str = Form("{}", max_length=4000),
               file: UploadFile | None = File(None),
               user: User = Depends(require("jobs:create")), db: Session = Depends(get_db)):
    if wait := create_limiter.hit(user.id):
        raise too_many(wait, f"Slow down a little. Try again in {wait} seconds.")
    try:
        opts = Options(**json.loads(options))
    except ValidationError as e:
        err = e.errors()[0]
        raise HTTPException(400, f"{'.'.join(map(str, err['loc']))}: {err['msg']}")
    except (ValueError, TypeError):
        raise HTTPException(400, "Invalid options")
    if source != "text":
        output = source
        if file is None:
            raise HTTPException(400, f"Choose a {source} first")
    elif not opts.text:
        raise HTTPException(400, "Type some words first")
    try:
        check_glyphs(opts.text + opts.charset)
    except ConversionError as e:
        raise HTTPException(400, str(e))

    job_id = new_id()
    folder = storage.job_dir(job_id)
    folder.mkdir(parents=True)
    saved = False
    try:
        title = " ".join(opts.text.split())[:80] if source == "text" else clean_title(file.filename or source)
        if source != "text":
            dest = folder / "input"
            save_upload(file, dest, config.MAX_IMAGE_BYTES if source == "image" else config.MAX_VIDEO_BYTES)
            if source == "image":
                try:
                    validate_image(dest, config.MAX_IMAGE_PIXELS, config.MAX_JPEG_PIXELS)
                except ConversionError as e:
                    raise HTTPException(400, str(e))
            else:
                with dest.open("rb") as f:
                    if not storage.video_container(f.read(16)):
                        raise HTTPException(400, "This file is not a real MP4, MOV, MKV, WebM or AVI video")
        with _quota_lock:
            active, stored = db.execute(select(
                func.count().filter(Job.status.in_(ACTIVE)) if db.bind.dialect.name != "mysql"
                else func.sum(Job.status.in_(ACTIVE)), func.count()
            ).where(Job.user_id == user.id)).one()
            if (active or 0) >= config.MAX_ACTIVE_JOBS:
                raise HTTPException(429, f"You already have {config.MAX_ACTIVE_JOBS} conversions running")
            if stored >= config.MAX_STORED_JOBS:
                raise HTTPException(429, f"Library full ({config.MAX_STORED_JOBS}). Delete something first.")
            job = Job(id=job_id, user_id=user.id, source=source, output=output, title=title,
                      options=opts.model_dump())
            db.add(job)
            db.commit()
        saved = True
    finally:
        if not saved:
            storage.delete_files(job_id)
    return serialize(job)


@router.get("/jobs")
def list_jobs(everyone: bool = False, cursor: str | None = Query(None, max_length=200),
              limit: int = Query(12, ge=1, le=50),
              user: User = Depends(require("jobs:read")), db: Session = Depends(get_db)):
    query = select(Job, User.username).outerjoin(User, User.id == Job.user_id)   # one query
    if everyone:
        if not rbac.can(user.role, "jobs:read_any"):
            raise HTTPException(403, "Your role does not allow this")
    else:
        query = query.where(Job.user_id == user.id)
    rows = db.execute(pagination.apply(query, Job, cursor, limit)).all()
    rows, next_cursor = pagination.page(rows, limit, lambda r: r[0])
    return {"items": [serialize(j, owner) for j, owner in rows], "next_cursor": next_cursor}


@router.get("/jobs/status")
def job_status(ids: str = Query(..., max_length=1700),
               user: User = Depends(require("jobs:read")), db: Session = Depends(get_db)):
    """Poll many jobs with one request and one query."""
    wanted = ids.split(",")[:50]
    query = select(Job, User.username).outerjoin(User, User.id == Job.user_id).where(Job.id.in_(wanted))
    if not rbac.can(user.role, "jobs:read_any"):
        query = query.where(Job.user_id == user.id)
    return [serialize(j, owner) for j, owner in db.execute(query).all()]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, user: User = Depends(require("jobs:read")), db: Session = Depends(get_db)):
    return serialize(get_owned(db, job_id, user, "jobs:read_any"))


@router.get("/jobs/{job_id}/file/{kind}")
def get_file(job_id: str, kind: Literal["png", "txt", "html", "mp4", "thumb"],
             download: bool = False,
             user: User = Depends(require("jobs:read")), db: Session = Depends(get_db)):
    job = get_owned(db, job_id, user, "jobs:read_any")
    name, media_type = storage.FILES[kind]
    path = storage.job_dir(job.id) / name
    if job.status != "done" or not path.is_file():
        raise HTTPException(404, "Not ready")
    headers = {"Cache-Control": "private, max-age=86400"} if kind == "thumb" else None
    return FileResponse(path, media_type=media_type, filename=f"ascii-{job.id[:8]}.{name.split('.')[-1]}",
                        headers=headers,
                        content_disposition_type="attachment" if download else "inline")


@router.delete("/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, user: User = Depends(require("jobs:delete")), db: Session = Depends(get_db)):
    job = get_owned(db, job_id, user, "jobs:delete_any")
    db.execute(delete(Job).where(Job.id == job.id))
    db.commit()
    storage.delete_files(job.id)          # a running worker notices and stops
