"""Every setting comes from the environment or .env. Secrets never reach the browser."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int(name: str, default: int) -> int:
    return int(os.getenv(name) or default)


def _bool(name: str, default: bool) -> bool:
    return (os.getenv(name) or str(default)).strip().lower() in {"1", "true", "yes", "on"}


ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
IS_PRODUCTION = ENVIRONMENT == "production"

DATA_DIR = Path(os.getenv("DATA_DIR") or BASE_DIR / "data")
JOBS_DIR = DATA_DIR / "jobs"
STATIC_DIR = BASE_DIR / "app" / "static"
JOBS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)

DATABASE_URL = os.getenv("DATABASE_URL", "").strip() or f"sqlite:///{DATA_DIR / 'studio.db'}"
DB_TIMEOUT_SECONDS = _int("DB_TIMEOUT_SECONDS", 15)

# job queue
EMBEDDED_WORKER = _bool("EMBEDDED_WORKER", True)    # false: run `python -m app.worker` yourself
WORKER_COUNT = _int("WORKER_COUNT", 2)
JOB_TIMEOUT_SECONDS = _int("JOB_TIMEOUT_SECONDS", 1800)
STALE_AFTER_SECONDS = _int("STALE_AFTER_SECONDS", 180)
MAX_ATTEMPTS = 3
RETENTION_HOURS = _int("RETENTION_HOURS", 0)        # 0 = keep until the user deletes

# upload and processing limits
MAX_VIDEO_BYTES = _int("MAX_UPLOAD_MB", 200) * 1024 * 1024
MAX_IMAGE_BYTES = _int("MAX_IMAGE_MB", 10) * 1024 * 1024
MAX_IMAGE_PIXELS = _int("MAX_IMAGE_MEGAPIXELS", 25) * 1_000_000
MAX_JPEG_PIXELS = _int("MAX_JPEG_MEGAPIXELS", 100) * 1_000_000
MAX_DURATION_SECONDS = _int("MAX_DURATION_SECONDS", 600)
MAX_SOURCE_PIXELS = _int("MAX_SOURCE_PIXELS", 4096 * 2304)
MAX_ACTIVE_JOBS = _int("MAX_ACTIVE_JOBS_PER_USER", 3)
MAX_STORED_JOBS = _int("MAX_JOBS_PER_USER", 50)

# memory use of video encoding: lower both on small servers
MAX_OUTPUT_SIDE = _int("MAX_OUTPUT_SIDE", 1920)     # longest side of the result, in pixels
FFMPEG_THREADS = _int("FFMPEG_THREADS", 2)

# web security
ALLOW_REGISTRATION = _bool("ALLOW_REGISTRATION", True)
SESSION_HOURS = _int("SESSION_HOURS", 12)
REMEMBER_DAYS = _int("REMEMBER_DAYS", 30)
COOKIE_SECURE = _bool("COOKIE_SECURE", IS_PRODUCTION)
SESSION_COOKIE = "__Host-session" if COOKIE_SECURE else "session"
ALLOWED_HOSTS = [h.strip() for h in (
    os.getenv("ALLOWED_HOSTS")
    or ",".join(filter(None, ["localhost", "127.0.0.1", os.getenv("RENDER_EXTERNAL_HOSTNAME")]))
).split(",") if h.strip()]
ENABLE_DOCS = _bool("ENABLE_DOCS", False)

# limits and timeouts
API_RATE_PER_MINUTE = _int("API_RATE_PER_MINUTE", 600)
JOB_RATE_PER_MINUTE = _int("JOB_RATE_PER_MINUTE", 10)
REQUEST_TIMEOUT_SECONDS = _int("REQUEST_TIMEOUT_SECONDS", 30)
UPLOAD_TIMEOUT_SECONDS = _int("UPLOAD_TIMEOUT_SECONDS", 600)


def validate() -> None:
    """Refuse to start in production with unsafe settings."""
    if not IS_PRODUCTION:
        return
    problems = []
    if not COOKIE_SECURE:
        problems.append("COOKIE_SECURE must be true (serve the site over HTTPS).")
    if "*" in ALLOWED_HOSTS:
        problems.append("ALLOWED_HOSTS must list your domain, not *.")
    if problems:
        raise RuntimeError("Unsafe production settings:\n- " + "\n- ".join(problems))
