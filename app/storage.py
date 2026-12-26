"""All job files live in data/jobs/<id>/ under fixed names; user file names never touch disk."""
import re
import shutil
from pathlib import Path

from . import config

ID_RE = re.compile(r"[0-9a-f]{32}")
FILES = {
    "png": ("art.png", "image/png"),
    "txt": ("art.txt", "text/plain; charset=utf-8"),
    "html": ("art.html", "text/html; charset=utf-8"),
    "mp4": ("art.mp4", "video/mp4"),
    "thumb": ("thumb.webp", "image/webp"),
}


def job_dir(job_id: str) -> Path:
    if not ID_RE.fullmatch(job_id):
        raise ValueError("invalid job id")
    return config.JOBS_DIR / job_id


def delete_files(job_id: str) -> None:
    shutil.rmtree(job_dir(job_id), ignore_errors=True)


def video_container(head: bytes) -> str | None:
    """Identify the real container from its first bytes. The file name proves nothing."""
    if len(head) >= 12 and head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "mov"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    return None
