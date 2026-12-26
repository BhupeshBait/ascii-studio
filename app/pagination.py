"""Keyset (cursor) pagination: stable while rows are added and fast on large tables."""
import base64
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import and_, or_


def encode(created_at: datetime, row_id: str) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{row_id}".encode()).decode()


def apply(query, model, cursor: str | None, limit: int):
    """Newest first. Fetches one extra row to learn whether there is a next page."""
    if cursor:
        try:
            stamp, row_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
            when = datetime.fromisoformat(stamp)
        except ValueError:
            raise HTTPException(400, "Invalid cursor")
        query = query.where(or_(model.created_at < when,
                                and_(model.created_at == when, model.id < row_id)))
    return query.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)


def page(rows: list, limit: int, key) -> tuple[list, str | None]:
    if len(rows) <= limit:
        return rows, None
    rows = rows[:limit]
    last = key(rows[-1])
    return rows, encode(last.created_at, last.id)
