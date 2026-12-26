"""Worker processes do all the heavy work, so the API stays responsive.

Run inside the web app (EMBEDDED_WORKER=true) or on its own: python -m app.worker
"""
import logging
import multiprocessing as mp
import os
import signal
import threading
import time

from . import config, logs, queue, storage
from .db import SessionLocal, engine, init_db
from .models import Job, utcnow
from .schemas import Options

log = logging.getLogger("worker")


class Cancelled(Exception):
    pass


def process(job: Job, worker_id: str) -> None:
    from .convert.common import ConversionError
    from .convert.image import convert_image
    from .convert.text import convert_text
    from .convert.video import convert_video

    extra = {"job_id": job.id, "kind": f"{job.source}>{job.output}", "attempt": job.attempts}
    started, deadline = time.monotonic(), time.monotonic() + config.JOB_TIMEOUT_SECONDS
    stop_beat = threading.Event()

    def beat():                      # still alive, even while ffmpeg is busy
        while not stop_beat.wait(15):
            with SessionLocal() as db:
                queue.update_owned(db, job.id, worker_id, heartbeat=utcnow())

    def progress(value: float):
        if time.monotonic() > deadline:
            raise ConversionError("Conversion took too long and was stopped")
        with SessionLocal() as db:
            if not queue.update_owned(db, job.id, worker_id, progress=round(value, 1),
                                      heartbeat=utcnow()):
                raise Cancelled

    threading.Thread(target=beat, daemon=True).start()
    out = storage.job_dir(job.id)
    try:
        opts = Options(**job.options)
        out.mkdir(parents=True, exist_ok=True)
        if job.source == "image":
            w, h = convert_image(out / "input", out, opts)
        elif job.source == "video":
            w, h = convert_video(out / "input", out, opts, progress,
                                 config.MAX_DURATION_SECONDS, config.MAX_SOURCE_PIXELS)
        else:
            w, h = convert_text(out, opts, job.output, progress)
        result = dict(status="done", progress=100.0, width=w, height=h)
    except Cancelled:
        storage.delete_files(job.id)
        return
    except ConversionError as e:
        result = dict(status="failed", error=str(e))
    except Exception:
        log.exception("job failed", extra=extra)
        if job.attempts < config.MAX_ATTEMPTS:
            result = dict(status="queued")
        else:
            result = dict(status="failed", error="Conversion failed. The file may be damaged.")
    finally:
        stop_beat.set()

    if result["status"] != "queued":
        (out / "input").unlink(missing_ok=True)          # the original is no longer needed
        result["finished_at"] = utcnow()
    with SessionLocal() as db:
        if not queue.update_owned(db, job.id, worker_id, **result):
            storage.delete_files(job.id)
            return
    log.info("job %s", result["status"], extra=extra | {
        "duration_ms": round((time.monotonic() - started) * 1000)})


def run_one(worker_id: str) -> bool:
    with SessionLocal() as db:
        job = queue.claim(db, worker_id)
    if job is None:
        return False
    process(job, worker_id)
    return True


def loop(number: int, stop) -> None:
    import cv2
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    logs.setup()
    cv2.setNumThreads(1)
    engine.dispose()
    worker_id = f"w{number}-{os.getpid()}"
    parent = mp.parent_process()
    last_maintenance = 0.0
    while not stop.is_set() and (parent is None or parent.is_alive()):
        try:
            if time.monotonic() - last_maintenance > 60:
                with SessionLocal() as db:
                    queue.requeue_stale(db)
                    queue.delete_expired(db)
                last_maintenance = time.monotonic()
            if not run_one(worker_id):
                stop.wait(0.5)
        except Exception:
            log.exception("worker error; retrying shortly")
            stop.wait(5)


def start(count: int):
    ctx = mp.get_context("spawn")
    stop = ctx.Event()
    procs = [ctx.Process(target=loop, args=(i + 1, stop)) for i in range(count)]
    for p in procs:
        p.start()
    return procs, stop


def shutdown(procs, stop, timeout: float = 20) -> None:
    stop.set()
    for p in procs:
        p.join(timeout)
        if p.is_alive():
            p.terminate()


def main() -> None:
    logs.setup()
    init_db()
    procs, stop = start(config.WORKER_COUNT)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log.info("started %s worker(s)", len(procs))
    try:
        while any(p.is_alive() for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        shutdown(procs, stop)


if __name__ == "__main__":
    main()
