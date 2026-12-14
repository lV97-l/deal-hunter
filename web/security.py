"""Security utilities for Deal Hunter web server.

Provides:
- Cloudflare / reverse-proxy aware client IP extraction
- Thread-safe bounded sliding-window rate limiter (OOM-safe)
- Thread-safe bounded TTL cache for CPU-heavy endpoints (/api/recommend-pc)
- Strict HTTP security headers + Content-Security-Policy (CSP)
- URL scheme validation (blocks javascript:, data:, vbscript:)
"""

from __future__ import annotations

from collections import OrderedDict, deque
import threading
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import Request, Response

MAX_JSON_BODY_BYTES = 64 * 1024  # 64 KB cap for POST/PUT/PATCH payloads

CSP_HTML = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' https: data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none';"
)

CSP_API = "default-src 'none'; frame-ancestors 'none';"


def is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def extract_client_ip(request: Request) -> str:
    """Extract client IP safely across Cloudflare, Render proxy, and direct local connections."""
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip[:64]
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip:
            return first_ip[:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "unknown"


def is_safe_http_url(url: str | None) -> bool:
    if not url:
        return True
    raw = url.strip()
    if not raw:
        return True
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def apply_security_headers(request: Request, response: Response) -> Response:
    """Attach OWASP-recommended security headers to every HTTP response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    )
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")

    if is_https_request(request):
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )

    path = request.url.path
    if path.startswith("/api/"):
        response.headers.setdefault("Content-Security-Policy", CSP_API)
    elif path in {"/", "/admin"} or path.endswith(".html"):
        response.headers.setdefault("Content-Security-Policy", CSP_HTML)
    else:
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none';")

    return response


class SlidingWindowRateLimiter:
    """Thread-safe, memory-bounded sliding-window rate limiter."""

    def __init__(self, max_keys: int = 10_000) -> None:
        self._max_keys = max(100, int(max_keys))
        self._lock = threading.Lock()
        self._buckets: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()

    def check(
        self,
        bucket: str,
        client_ip: str,
        limit: int,
        window_sec: float = 60.0,
    ) -> tuple[bool, int, int]:
        """Return (allowed, remaining, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_sec
        key = (bucket, client_ip)

        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                if len(self._buckets) >= self._max_keys:
                    # Evict oldest least-recently-used IP bucket to cap memory
                    self._buckets.popitem(last=False)
                dq = deque()
                self._buckets[key] = dq
            else:
                self._buckets.move_to_end(key)

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int(window_sec - (now - dq[0])) + 1)
                return False, 0, retry_after

            dq.append(now)
            remaining = max(0, limit - len(dq))
            return True, remaining, 0


class TTLCache:
    """Thread-safe bounded LRU+TTL cache for expensive read-only computations."""

    def __init__(self, max_entries: int = 256, ttl_sec: float = 45.0) -> None:
        self._max_entries = max(16, int(max_entries))
        self._ttl_sec = max(1.0, float(ttl_sec))
        self._lock = threading.Lock()
        self._store: OrderedDict[Any, tuple[float, Any]] = OrderedDict()

    def get(self, key: Any) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, val = entry
            if now >= expires_at:
                self._store.pop(key, None)
                return None
            self._store.move_to_end(key)
            return val

    def set(self, key: Any, value: Any) -> None:
        expires_at = time.monotonic() + self._ttl_sec
        with self._lock:
            self._store[key] = (expires_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)
