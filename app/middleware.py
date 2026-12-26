"""Pure ASGI middleware: request log, timeout, security checks, Brotli compression."""
import asyncio
import gzip
import logging
import time
import uuid
from urllib.parse import urlsplit

import brotli
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import config, logs
from .auth import find_session
from .db import SessionLocal
from .security import RateLimiter

log = logging.getLogger("http")
api_limiter = RateLimiter(config.API_RATE_PER_MINUTE, 60)

CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
RESULT_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"   # generated art.html
COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg+xml")


class RequestLogMiddleware:
    """Request id plus one structured line per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = uuid.uuid4().hex[:16]
        token = logs.request_id.set(rid)
        started, status = time.perf_counter(), 500
        scope.setdefault("state", {})

        async def wrapped(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = rid
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        except Exception:
            log.exception("unhandled error")
            if status == 500:
                await JSONResponse({"detail": "Something went wrong on the server."}, 500,
                                   headers={"X-Request-ID": rid})(scope, receive, send)
        finally:
            log.info("request", extra={
                "method": scope["method"], "path": scope["path"], "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "user_id": scope["state"].get("user_id")})
            logs.request_id.reset(token)


class TimeoutMiddleware:
    """Answer 504 if no response has started in time. Downloads in progress are not cut."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        upload = scope["method"] == "POST" and scope["path"] == "/api/jobs"
        limit = config.UPLOAD_TIMEOUT_SECONDS if upload else config.REQUEST_TIMEOUT_SECONDS
        started, expired = asyncio.Event(), False

        async def guarded(message):
            if expired:
                return
            if message["type"] == "http.response.start":
                started.set()
            await send(message)

        work = asyncio.ensure_future(self.app(scope, receive, guarded))
        waiter = asyncio.ensure_future(started.wait())
        done, _ = await asyncio.wait({work, waiter}, timeout=limit,
                                     return_when=asyncio.FIRST_COMPLETED)
        if done:
            waiter.cancel()
            return await work
        expired = True
        waiter.cancel()
        work.cancel()
        work.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        log.warning("request timed out", extra={"path": scope["path"]})
        await JSONResponse({"detail": "The request took too long."}, 504)(scope, receive, send)


class SecurityMiddleware:
    """Headers, rate limit, same-origin check and body limits, before the body is read."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers, path, method = Headers(scope=scope), scope["path"], scope["method"]

        async def send_secure(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["X-Content-Type-Options"] = "nosniff"
                h["X-Frame-Options"] = "DENY"
                h["Referrer-Policy"] = "no-referrer"
                h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                h["Cross-Origin-Opener-Policy"] = "same-origin"
                h["Cross-Origin-Resource-Policy"] = "same-origin"
                if not path.startswith(("/docs", "/redoc")):
                    h["Content-Security-Policy"] = RESULT_CSP if path.endswith("/file/html") else CSP
                if path.startswith("/api/"):
                    h.setdefault("Cache-Control", "no-store")
                else:
                    h.setdefault("Cache-Control", "no-cache")     # revalidate, uses ETag
                if config.COOKIE_SECURE:
                    h["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        def reject(status, detail, extra=None):
            return JSONResponse({"detail": detail}, status, headers=extra)(scope, receive, send_secure)

        if path.startswith("/api/"):
            ip = scope["client"][0] if scope.get("client") else "unknown"
            if wait := api_limiter.hit(ip):
                return await reject(429, "Too many requests. Please slow down.",
                                    {"Retry-After": str(wait)})
        if method in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send_secure)

        origin = headers.get("origin")
        if origin and urlsplit(origin).netloc != headers.get("host"):
            return await reject(403, "Cross-site request blocked")

        upload = method == "POST" and path == "/api/jobs"
        if upload:                                  # no large bodies from strangers
            with SessionLocal() as db:
                if not find_session(db, Request(scope).cookies.get(config.SESSION_COOKIE)):
                    return await reject(401, "Please sign in")
        limit = max(config.MAX_VIDEO_BYTES, config.MAX_IMAGE_BYTES) + 64 * 1024 if upload else 16 * 1024
        length = headers.get("content-length", "")
        if length.isdigit() and int(length) > limit:
            return await reject(413, "Request too large")
        seen = 0

        async def limited_receive():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                from fastapi import HTTPException
                raise HTTPException(413, "Request too large")
            return message

        await self.app(scope, limited_receive, send_secure)


class CompressionMiddleware:
    """Brotli (gzip for clients without it) for text, JSON, JS, CSS and SVG."""

    MIN_BYTES, MAX_BYTES = 500, 4 * 1024 * 1024

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "HEAD":
            return await self.app(scope, receive, send)
        accepted = {p.split(";")[0].strip() for p in
                    Headers(scope=scope).get("accept-encoding", "").split(",")}
        coding = "br" if "br" in accepted else "gzip" if "gzip" in accepted else None
        # responses that carry the CSRF token are left uncompressed (BREACH precaution)
        if not coding or scope["path"].startswith("/api/auth/"):
            return await self.app(scope, receive, send)
        start, chunks = None, []

        async def compressing(message):
            nonlocal start
            if message["type"] == "http.response.start":
                h = Headers(raw=message["headers"])
                length = int(h.get("content-length") or 0)
                if (message["status"] == 200 and h.get("content-type", "").startswith(COMPRESSIBLE)
                        and "content-encoding" not in h and self.MIN_BYTES <= length <= self.MAX_BYTES):
                    start = message
                    return
                return await send(message)
            if start is None:
                return await send(message)
            if message["type"] == "http.response.pathsend":     # server-side file sending
                with open(message["path"], "rb") as f:
                    chunks.append(f.read())
            else:
                chunks.append(message.get("body", b""))
                if message.get("more_body"):
                    return
            body = b"".join(chunks)
            body = (brotli.compress(body, quality=5) if coding == "br"
                    else gzip.compress(body, compresslevel=6))
            h = MutableHeaders(raw=list(start["headers"]))
            h["Content-Encoding"] = coding
            h["Content-Length"] = str(len(body))
            h.add_vary_header("Accept-Encoding")
            if "accept-ranges" in h:
                del h["accept-ranges"]
            await send({**start, "headers": h.raw})
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, compressing)
