"""Security utilities for Deal Hunter web server.

Provides:
- Cloudflare / reverse-proxy aware validated client IP extraction
- Thread-safe bounded sliding-window rate limiter (OOM-safe)
- Thread-safe bounded TTL cache for CPU-heavy endpoints (/api/recommend-pc)
- Strict HTTP security headers + Content-Security-Policy (CSP)
- URL scheme & SSRF private-network validation
- CSRF Origin / Referer / Sec-Fetch-Site protection
- Signed expiring HMAC-SHA256 session tokens + scrypt secret hashing
- Structured security audit logging (log-injection safe)
"""

from __future__ import annotations

from collections import OrderedDict, deque
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import Request, Response

security_logger = logging.getLogger("deal_hunter.security")

MAX_JSON_BODY_BYTES = 64 * 1024  # 64 KB cap for POST/PUT/PATCH payloads

ALLOWED_PROXY_IMAGE_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/avif",
        "image/gif",
    }
)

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

CSP_HTML_HTTPS = CSP_HTML + " upgrade-insecure-requests;"

CSP_API = "default-src 'none'; frame-ancestors 'none';"

_SUSPICIOUS_PATH_FRAGMENTS = (
    "/.env",
    "/.git",
    "/.svn",
    "/.hg",
    "/.htaccess",
    "/.htpasswd",
    "/wp-admin",
    "/wp-login",
    "/wp-config",
    "/phpinfo",
    "/phpmyadmin",
    "/actuator",
    "/server-status",
    "/etc/passwd",
    "..",
    "%2e%2e",
)

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)


def _sanitize_log_value(value: str | None, max_len: int = 160) -> str:
    if not value:
        return ""
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    return cleaned[:max_len]


def log_security_event(
    event: str,
    request: Request,
    detail: str = "",
    level: int = logging.WARNING,
) -> None:
    """Emit a structured, log-injection-safe security audit log line."""
    client_ip = extract_client_ip(request)
    method = _sanitize_log_value(request.method, 16)
    path = _sanitize_log_value(request.url.path, 128)
    ua = _sanitize_log_value(request.headers.get("user-agent"), 100)
    info = _sanitize_log_value(detail, 160)
    security_logger.log(
        level,
        "SEC_EVENT event=%s ip=%s method=%s path=%s detail=%s ua=%s",
        event,
        client_ip,
        method,
        path,
        info or "-",
        ua or "-",
    )


def is_suspicious_path(path: str) -> bool:
    """Return True if a request path resembles common automated vulnerability probing."""
    low = (path or "").lower()
    return any(frag in low for frag in _SUSPICIOUS_PATH_FRAGMENTS)


def is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def _normalize_ip(candidate: str) -> str | None:
    raw = candidate.strip()
    if not raw:
        return None
    # Strip optional IPv6 brackets or port
    if raw.startswith("[") and "]" in raw:
        raw = raw[1 : raw.index("]")]
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def extract_client_ip(request: Request) -> str:
    """Extract validated client IP safely with strict trusted-proxy hop boundaries.

    - On direct Google Cloud Run (`K_SERVICE` set without `TRUST_CF_HEADER=1`), ignore
      client-spoofable `CF-Connecting-IP` headers and read the rightmost GFE-appended
      `X-Forwarded-For` hop (`TRUSTED_PROXY_HOPS`, default 1) so prepended spoofed IPs
      cannot bypass rate limiting.
    """
    on_cloud_run = bool(os.environ.get("K_SERVICE"))
    trust_cf = os.environ.get("TRUST_CF_HEADER", "").strip().lower() in {"1", "true", "yes"}
    if trust_cf or not on_cloud_run:
        cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf_ip:
            parsed = _normalize_ip(cf_ip)
            if parsed:
                return parsed

    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            try:
                hops = max(1, int(os.environ.get("TRUSTED_PROXY_HOPS", "1")))
            except ValueError:
                hops = 1
            idx = max(0, len(parts) - hops)
            parsed = _normalize_ip(parts[idx])
            if parsed:
                return parsed

    if request.client and request.client.host:
        parsed = _normalize_ip(str(request.client.host))
        if parsed:
            return parsed
        return _sanitize_log_value(str(request.client.host), 64) or "unknown"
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


def is_safe_public_url(url: str | None) -> bool:
    """Validate that a URL is http(s) and does not point to localhost or private/metadata IP ranges."""
    if not url:
        return False
    raw = url.strip()
    if not raw or not is_safe_http_url(raw):
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host in _BLOCKED_HOSTNAMES:
        return False
    if host.endswith(".local") or host.endswith(".internal") or host.endswith(".localhost"):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def hash_secret(secret: str, salt: bytes | None = None) -> str:
    """Hash a password/API key using memory-hard scrypt (Python stdlib)."""
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    dk = hashlib.scrypt(
        secret.encode("utf-8"),
        salt=salt_bytes,
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt_bytes.hex()}${dk.hex()}"


def verify_secret(candidate: str, stored: str) -> bool:
    """Verify candidate secret against either a scrypt$... hash or a plaintext secret (constant-time)."""
    if not stored:
        return False
    if stored.startswith("scrypt$"):
        parts = stored.split("$")
        if len(parts) != 3:
            return False
        try:
            salt_bytes = bytes.fromhex(parts[1])
            expected_dk = bytes.fromhex(parts[2])
        except ValueError:
            return False
        actual_dk = hashlib.scrypt(
            candidate.encode("utf-8"),
            salt=salt_bytes,
            n=16384,
            r=8,
            p=1,
            dklen=len(expected_dk),
        )
        return hmac.compare_digest(actual_dk, expected_dk)
    return hmac.compare_digest(candidate, stored)


def create_signed_token(secret: str, purpose: str, ttl_seconds: int) -> str:
    """Create a signed, expiring stateless session token (v2.<exp>.<nonce>.<sig>)."""
    exp = int(time.time()) + max(60, int(ttl_seconds))
    nonce = secrets.token_hex(12)
    payload = f"v2.{exp}.{nonce}"
    key = hashlib.sha256(f"{purpose}:{secret}".encode("utf-8")).digest()
    sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_signed_token(token: str, secret: str, purpose: str, now: float | None = None) -> bool:
    """Verify a signed expiring session token with constant-time signature check."""
    if not token or not secret:
        return False
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != "v2":
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    current_ts = time.time() if now is None else now
    if current_ts >= exp:
        return False
    payload = f"{parts[0]}.{parts[1]}.{parts[2]}"
    key = hashlib.sha256(f"{purpose}:{secret}".encode("utf-8")).digest()
    expected_sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(parts[3], expected_sig)


def parse_allowed_origins(raw: str | None = None) -> set[str]:
    """Parse comma-separated ALLOWED_ORIGINS env var into normalized origin strings."""
    src = raw if raw is not None else os.environ.get("ALLOWED_ORIGINS", "")
    origins: set[str] = set()
    for part in src.split(","):
        cleaned = part.strip().rstrip("/").lower()
        if cleaned.startswith(("http://", "https://")):
            origins.add(cleaned)
    return origins


def validate_csrf_origin(request: Request, allowed_origins: set[str] | None = None) -> bool:
    """Validate Origin / Referer / Sec-Fetch-Site on state-changing requests to block CSRF."""
    if request.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return True

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        return False

    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    if not origin and not referer:
        # Non-browser clients (curl, API clients with X-Admin-Key, TestClient) omit Origin/Referer
        return True

    if origin.lower() == "null":
        return False

    expected_hosts: set[str] = set()
    host_hdrs = (
        ("x-forwarded-host", "host")
        if os.environ.get("TRUST_FORWARDED_HOST", "").strip().lower() in {"1", "true", "yes"}
        else ("host",)
    )
    for hdr in host_hdrs:
        val = (request.headers.get(hdr) or "").split(",")[0].strip().lower()
        if val:
            expected_hosts.add(val)

    allowed = allowed_origins or set()

    if origin:
        norm_origin = origin.rstrip("/").lower()
        if norm_origin in allowed:
            return True
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        origin_host = (parsed.netloc or "").lower()
        return bool(origin_host) and origin_host in expected_hosts

    if referer:
        try:
            parsed_ref = urlparse(referer)
        except ValueError:
            return False
        ref_origin = f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
        if ref_origin in allowed:
            return True
        ref_host = (parsed_ref.netloc or "").lower()
        return bool(ref_host) and ref_host in expected_hosts

    return True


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
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")

    https = is_https_request(request)
    if https:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains; preload",
        )

    path = request.url.path
    if path.startswith("/api/auth/") or path.startswith("/api/admin/"):
        response.headers["Cache-Control"] = "no-store"

    if path.startswith("/api/"):
        response.headers.setdefault("Content-Security-Policy", CSP_API)
    elif (
        path in {"/", "/admin", "/gizlilik", "/kullanim-kosullari"}
        or path.endswith(".html")
        or response.headers.get("content-type", "").startswith("text/html")
    ):
        response.headers.setdefault("Content-Security-Policy", CSP_HTML_HTTPS if https else CSP_HTML)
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
