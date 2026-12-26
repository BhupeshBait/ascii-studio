from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATABASE_URL, DB_TIMEOUT_SECONDS


def _url():
    raw = DATABASE_URL
    for prefix, driver in (("postgres://", "postgresql+psycopg://"),
                           ("postgresql://", "postgresql+psycopg://"),
                           ("mysql://", "mysql+pymysql://")):
        if raw.startswith(prefix):
            raw = driver + raw[len(prefix):]
    return make_url(raw)


URL = _url()
BACKEND = URL.get_backend_name()
_kwargs: dict = {"pool_pre_ping": True, "pool_recycle": 1800}
if BACKEND == "sqlite":
    _kwargs = {"connect_args": {"check_same_thread": False, "timeout": DB_TIMEOUT_SECONDS}}
elif BACKEND == "mysql":
    _kwargs["connect_args"] = {"connect_timeout": DB_TIMEOUT_SECONDS,
                               "read_timeout": DB_TIMEOUT_SECONDS,
                               "write_timeout": DB_TIMEOUT_SECONDS}
elif BACKEND == "postgresql":
    _kwargs["connect_args"] = {"connect_timeout": DB_TIMEOUT_SECONDS,
                               "options": f"-c statement_timeout={DB_TIMEOUT_SECONDS * 1000}"}
engine = create_engine(URL, **_kwargs)

if BACKEND == "sqlite":
    @event.listens_for(engine, "connect")
    def _pragmas(conn, _record):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def init_db() -> None:
    from . import models  # noqa: F401  (registers the tables)
    Base.metadata.create_all(engine)
    # A users table from the old ASCII Studio on MySQL has a two-value ENUM for role.
    if BACKEND == "mysql":
        role = next(c for c in inspect(engine).get_columns("users") if c["name"] == "role")
        if "ENUM" in str(role["type"]).upper():
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users MODIFY role VARCHAR(16) NOT NULL"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
