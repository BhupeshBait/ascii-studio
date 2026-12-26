"""Database-backed job queue. Safe with several workers on SQLite, MySQL and PostgreSQL."""
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import config, storage
from .models import Job, utcnow


def claim(db: Session, worker_id: str) -> Job | None:
    """Take the oldest queued job. The guarded UPDATE means only one worker can win."""
    for _ in range(5):
        job_id = db.scalar(select(Job.id).where(Job.status == "queued")
                           .order_by(Job.created_at, Job.id).limit(1))
        if job_id is None:
            db.rollback()
            return None
        won = db.execute(
            update(Job).where(Job.id == job_id, Job.status == "queued")
            .values(status="processing", worker_id=worker_id, heartbeat=utcnow(),
                    attempts=Job.attempts + 1, progress=0.0, error=None)).rowcount
        db.commit()
        if won:
            return db.get(Job, job_id, populate_existing=True)
    return None


def update_owned(db: Session, job_id: str, worker_id: str, **values) -> bool:
    """False if the job was deleted or taken over meanwhile."""
    n = db.execute(update(Job).where(Job.id == job_id, Job.worker_id == worker_id)
                   .values(**values)).rowcount
    db.commit()
    return n > 0


def requeue_stale(db: Session) -> None:
    """Recover jobs whose worker died, with two bulk statements."""
    stale = (Job.status == "processing",
             Job.heartbeat < utcnow() - timedelta(seconds=config.STALE_AFTER_SECONDS))
    db.execute(update(Job).where(*stale, Job.attempts < config.MAX_ATTEMPTS)
               .values(status="queued", worker_id=None))
    db.execute(update(Job).where(*stale, Job.attempts >= config.MAX_ATTEMPTS)
               .values(status="failed", worker_id=None, finished_at=utcnow(),
                       error="The worker stopped unexpectedly too many times."))
    db.commit()


def delete_expired(db: Session) -> None:
    if config.RETENTION_HOURS <= 0:
        return
    cutoff = utcnow() - timedelta(hours=config.RETENTION_HOURS)
    ids = list(db.scalars(select(Job.id).where(Job.status.in_(("done", "failed")),
                                               Job.created_at < cutoff).limit(500)))
    if ids:
        db.execute(delete(Job).where(Job.id.in_(ids)))
        db.commit()
        for job_id in ids:
            storage.delete_files(job_id)
