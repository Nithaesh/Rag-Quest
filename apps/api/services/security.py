"""Security middleware, structured request logging, rate limiting, and upload validation."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

_REQUEST_ID_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".doc",
    ".txt",
    ".md",
    ".csv",
    ".db",
    ".sqlite",
    ".duckdb",
    ".parquet",
    ".json",
    ".jsonl",
    ".log",
    ".eml",
    ".mbox",
}

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def get_current_request_id() -> str:
    """Return the active request ID for structured logging and error payloads."""
    return _REQUEST_ID_CTX.get("-")


class JsonLogFormatter(logging.Formatter):
    """Emit structured JSON log lines including the current request_id."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, datefmt="%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "request_id": get_current_request_id(),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID and security headers to every HTTP response."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        raw_id = request.headers.get("X-Request-ID", "").strip()
        req_id = raw_id[:64] if raw_id and re.match(r"^[A-Za-z0-9_.-]+$", raw_id) else f"req-{uuid4().hex[:12]}"
        request.state.request_id = req_id
        token = _REQUEST_ID_CTX.set(req_id)
        try:
            response = await call_next(request)
        finally:
            _REQUEST_ID_CTX.reset(token)

        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com data:; "
            "img-src 'self' data: blob:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'"
        )
        return response


class SlidingWindowRateLimiter:
    """Simple per-IP sliding-window rate limiter for mutation/expensive routes."""

    def __init__(self, max_requests: int = 30, window_seconds: int = 60) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[client_ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - bucket[0])))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)


def sanitize_upload_filename(raw_name: str | None) -> str:
    """Validate and sanitize an uploaded filename against path traversal and bad types."""
    if not raw_name or "\x00" in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )
    base = Path(raw_name).name.strip()
    if not base or base in {".", ".."} or base.startswith("."):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hidden or empty filenames are not allowed.",
        )
    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext or 'unknown'}'.",
        )
    cleaned = _SAFE_FILENAME_RE.sub("_", base)
    return cleaned[:180]
