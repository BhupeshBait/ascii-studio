import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import admin, auth, config, jobs, logs, worker
from .db import engine, init_db
from .middleware import (CompressionMiddleware, RequestLogMiddleware, SecurityMiddleware,
                         TimeoutMiddleware)

logs.setup()
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logs.setup()
    config.validate()
    init_db()
    running = worker.start(config.WORKER_COUNT) if config.EMBEDDED_WORKER else None
    log.info("application started")
    yield
    if running:
        worker.shutdown(*running)


app = FastAPI(title="ASCII Studio", lifespan=lifespan,
              docs_url="/docs" if config.ENABLE_DOCS else None, redoc_url=None,
              openapi_url="/openapi.json" if config.ENABLE_DOCS else None)
app.include_router(auth.router)
app.include_router(jobs.router)
app.include_router(admin.router)


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
def ready():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "database unavailable"}, 503)
    return {"status": "ready"}


app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="static")

# The last one added runs first.
app.add_middleware(SecurityMiddleware)
app.add_middleware(TimeoutMiddleware)
app.add_middleware(CompressionMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.ALLOWED_HOSTS)
app.add_middleware(RequestLogMiddleware)
