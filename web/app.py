"""FastAPI web server for Deal Hunter Search Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from web.engine import SearchEngine
from web.security import (
    MAX_JSON_BODY_BYTES,
    SlidingWindowRateLimiter,
    TTLCache,
    apply_security_headers,
    extract_client_ip,
    is_https_request,
    is_safe_http_url,
)
from web.site_config import ALLOWED_ASSET_NAMES, MAX_LOGO_BYTES, SiteConfigStore

logger = logging.getLogger("deal_hunter.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
ICONS_DIR = STATIC_DIR / "icons"
ALLOWED_ICON_EXTS = {".png", ".webp", ".svg"}
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
AUTH_COOKIE_NAME = "dh_session"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 days
ADMIN_COOKIE_NAME = "dh_admin"
ADMIN_COOKIE_MAX_AGE = 7 * 24 * 3600  # 7 days

ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /api/\n"
    "Disallow: /admin\n"
    "\n"
    "User-agent: GPTBot\n"
    "Disallow: /\n"
    "\n"
    "User-agent: ClaudeBot\n"
    "Disallow: /\n"
    "\n"
    "User-agent: anthropic-ai\n"
    "Disallow: /\n"
    "\n"
    "User-agent: CCBot\n"
    "Disallow: /\n"
    "\n"
    "User-agent: Bytespider\n"
    "Disallow: /\n"
    "\n"
    "User-agent: Google-Extended\n"
    "Disallow: /\n"
)

SECURITY_TXT = (
    "Contact: https://github.com/lV97-l/deal-hunter/security/advisories/new\n"
    "Preferred-Languages: tr, en\n"
)


def _make_auth_token(password: str) -> str:
    return hmac.new(
        password.encode("utf-8"),
        b"deal-hunter-session-v1",
        hashlib.sha256,
    ).hexdigest()


def _make_admin_token(admin_key: str) -> str:
    return hmac.new(
        admin_key.encode("utf-8"),
        b"deal-hunter-admin-v1",
        hashlib.sha256,
    ).hexdigest()


def _is_authenticated(request: Request, expected_token: str | None) -> bool:
    if not expected_token:
        return True
    cookie = request.cookies.get(AUTH_COOKIE_NAME, "")
    return bool(cookie) and hmac.compare_digest(cookie, expected_token)


def _is_admin_request(
    request: Request,
    raw_admin_key: str,
    admin_token: str | None,
    is_cloud: bool,
) -> bool:
    if not is_cloud and not raw_admin_key:
        return True
    if not raw_admin_key or not admin_token:
        return False
    hdr = (request.headers.get("x-admin-key") or "").strip()
    if hdr and hmac.compare_digest(hdr, raw_admin_key):
        return True
    cookie = request.cookies.get(ADMIN_COOKIE_NAME, "")
    return bool(cookie) and hmac.compare_digest(cookie, admin_token)


def _is_cloud_mode() -> bool:
    return os.environ.get("CLOUD_MODE", "").strip().lower() in {"1", "true", "yes"}


def _rate_limit_rule(path: str) -> tuple[str, int, float] | None:
    """Return (bucket_name, max_requests, window_seconds) for an API path."""
    if path in {"/api/auth/login", "/api/admin/login"}:
        return ("auth_login", 5, 60.0)
    if path == "/api/sync":
        return ("sync", 5, 60.0)
    if path == "/api/admin/logo":
        return ("admin_logo", 10, 60.0)
    if path.startswith("/api/admin/site-config"):
        return ("admin_cfg", 20, 60.0)
    if path == "/api/recommend-pc":
        return ("recommend_pc", 15, 60.0)
    if path == "/api/img-proxy":
        return ("img_proxy", 300, 60.0)
    if path in {
        "/api/search",
        "/api/pc-parts",
        "/api/product/history",
        "/api/watchlist/lookup",
    }:
        return ("api_read", 90, 60.0)
    return None


class SiteConfigPayload(BaseModel):
    site_name: str | None = Field(default=None, max_length=40)
    site_subtitle: str | None = Field(default=None, max_length=80)
    default_theme: str | None = Field(default=None, max_length=16)
    bg_color: str | None = Field(default=None, max_length=16)
    surface_color: str | None = Field(default=None, max_length=16)
    accent_color: str | None = Field(default=None, max_length=16)
    text_color: str | None = Field(default=None, max_length=16)
    muted_color: str | None = Field(default=None, max_length=16)
    dark_bg_color: str | None = Field(default=None, max_length=16)
    dark_surface_color: str | None = Field(default=None, max_length=16)
    dark_accent_color: str | None = Field(default=None, max_length=16)
    dark_text_color: str | None = Field(default=None, max_length=16)
    dark_muted_color: str | None = Field(default=None, max_length=16)
    card_radius: int | None = Field(default=None, ge=4, le=24)
    logo_size: int | None = Field(default=None, ge=28, le=80)
    logo_zoom: int | None = Field(default=None, ge=100, le=200)
    pwa_logo_scale: int | None = Field(default=None, ge=55, le=200)


class LoginPayload(BaseModel):
    password: str = Field(default="", max_length=256)


class WatchlistLookupEntry(BaseModel):
    product_key: str | None = Field(default=None, max_length=256)
    site: str = Field(..., max_length=64)
    external_id: str = Field(..., max_length=128)
    title: str = Field(default="", max_length=512)
    url: str = Field(default="", max_length=2048)
    image_url: str | None = Field(default=None, max_length=2048)
    target_price: float | None = Field(default=None, ge=0)
    added_at: str = Field(default="", max_length=64)

    @field_validator("url", "image_url")
    @classmethod
    def _validate_urls(cls, v: str | None) -> str | None:
        if v and not is_safe_http_url(v):
            raise ValueError("Geçersiz URL şeması")
        return v


class WatchlistLookupPayload(BaseModel):
    items: list[WatchlistLookupEntry] = Field(default_factory=list, max_length=100)


def _discover_icons() -> dict[str, str]:
    """Return {slug: '/static/icons/<file>?v=<mtime>'} for installed custom icons."""
    if not ICONS_DIR.exists():
        return {}
    found: dict[str, str] = {}
    for path in sorted(ICONS_DIR.iterdir()):
        if path.is_file() and path.suffix.lower() in ALLOWED_ICON_EXTS:
            slug = path.stem.lower()
            version = int(path.stat().st_mtime)
            found[slug] = f"/static/icons/{path.name}?v={version}"
    return found


class WatchlistPayload(BaseModel):
    site: str = Field(..., max_length=64)
    external_id: str = Field(..., max_length=128)
    title: str = Field(..., max_length=512)
    url: str = Field(..., max_length=2048)
    image_url: str | None = Field(default=None, max_length=2048)
    target_price: float | None = Field(default=None, ge=0)

    @field_validator("url", "image_url")
    @classmethod
    def _validate_urls(cls, v: str | None) -> str | None:
        if v and not is_safe_http_url(v):
            raise ValueError("Geçersiz URL şeması")
        return v


def create_app(
    engine: SearchEngine | None = None,
    enable_background_sync: bool = True,
    app_password: str | None = None,
    cloud_mode: bool | None = None,
    admin_api_key: str | None = None,
    enable_rate_limit: bool = True,
    site_config_store: SiteConfigStore | None = None,
) -> FastAPI:
    eng = engine or SearchEngine()
    cfg_store = site_config_store or SiteConfigStore()
    raw_pw = (
        app_password
        if app_password is not None
        else os.environ.get("APP_PASSWORD", "")
    ).strip()
    expected_token = _make_auth_token(raw_pw) if raw_pw else None
    is_cloud = _is_cloud_mode() if cloud_mode is None else bool(cloud_mode)
    raw_admin_key = (
        admin_api_key
        if admin_api_key is not None
        else os.environ.get("ADMIN_API_KEY", "")
    ).strip()
    admin_token = _make_admin_token(raw_admin_key) if raw_admin_key else None

    rate_limiter = SlidingWindowRateLimiter(max_keys=10_000)
    recommend_cache = TTLCache(max_entries=256, ttl_sec=45.0)
    read_cache = TTLCache(max_entries=512, ttl_sec=60.0)
    img_proxy_cache = TTLCache(max_entries=1024, ttl_sec=21600.0)
    img_http_client = None
    try:
        import httpx as _httpx

        img_http_client = _httpx.Client(
            follow_redirects=True,
            limits=_httpx.Limits(
                max_connections=8,
                max_keepalive_connections=8,
                keepalive_expiry=60.0,
            ),
            timeout=_httpx.Timeout(connect=3.0, read=5.0, write=3.0, pool=10.0),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
    except Exception:
        img_http_client = None

    def _cached_json_response(
        request: Request,
        cache_key: Any,
        compute_fn,
        max_age: int = 20,
        swr: int = 60,
    ) -> Response:
        cached = read_cache.get(cache_key)
        if cached is None:
            payload = compute_fn()
            if payload is None:
                raise HTTPException(status_code=404, detail="Ürün bulunamadı")
            raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            etag = f'W/"{hashlib.sha256(raw_bytes).hexdigest()[:16]}"'
            cached = (raw_bytes, etag)
            read_cache.set(cache_key, cached)
        raw_bytes, etag = cached
        cc = (
            f"private, max-age={max_age}"
            if expected_token
            else f"public, max-age={max_age}, stale-while-revalidate={swr}"
        )
        headers = {"ETag": etag, "Cache-Control": cc, "Vary": "Accept-Encoding"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(content=raw_bytes, media_type="application/json", headers=headers)

    import threading as _threading
    import time as _time

    prewarm_stop = _threading.Event()

    def _prewarm_gaminggen_loop() -> None:
        """Gently pre-warm gaming.gen.tr thumbnails into img_proxy_cache (~3 req/s, zero throttling)."""
        if img_http_client is None:
            return
        # Wait briefly for initial DB load/sync on startup
        if prewarm_stop.wait(8.0):
            return
        while not prewarm_stop.is_set():
            try:
                with eng._index_lock:
                    urls = [
                        p.image_url
                        for p in eng._products
                        if p.image_url and "gaming.gen.tr" in p.image_url.lower()
                    ]
                # Deduplicate while preserving order
                seen: set[str] = set()
                unique_urls: list[str] = []
                for u in urls:
                    if u not in seen:
                        seen.add(u)
                        unique_urls.append(u)
                warmed = 0
                for u in unique_urls:
                    if prewarm_stop.is_set():
                        return
                    if img_proxy_cache.get(u) is not None:
                        continue
                    try:
                        resp = img_http_client.get(u)
                        if resp.status_code == 200:
                            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                            data = resp.content
                            if ctype.startswith("image/") and 0 < len(data) <= 2 * 1024 * 1024:
                                img_proxy_cache.set(u, (data, ctype))
                                warmed += 1
                    except Exception:
                        pass
                    # Gentle pace (~3-4 req/s) so GamingGen never rate-throttles
                    if prewarm_stop.wait(0.28):
                        return
                if warmed:
                    logger.info("Pre-warmed %d gaming.gen.tr images into RAM cache", warmed)
            except Exception:
                logger.debug("GamingGen image prewarm iteration failed", exc_info=True)
            # Re-check for new products every 30 minutes
            if prewarm_stop.wait(1800.0):
                return

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_background_sync:
            eng.start_background_sync()
            _threading.Thread(
                target=_prewarm_gaminggen_loop,
                name="gaminggen-img-prewarm",
                daemon=True,
            ).start()
        try:
            yield
        finally:
            prewarm_stop.set()
            eng.stop_background_sync()
            if img_http_client is not None:
                try:
                    img_http_client.close()
                except Exception:
                    pass

    app = FastAPI(
        title="Deal Hunter Arama Motoru",
        lifespan=lifespan,
        docs_url=None if is_cloud else "/docs",
        redoc_url=None if is_cloud else "/redoc",
        openapi_url=None if is_cloud else "/openapi.json",
    )
    app.state.engine = eng
    app.state.rate_limiter = rate_limiter
    app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        resp = JSONResponse(
            status_code=500,
            content={"detail": "Sunucu hatası oluştu. Lütfen daha sonra tekrar deneyin."},
        )
        return apply_security_headers(request, resp)

    # Note: FastAPI executes @app.middleware("http") in LIFO order.
    # Inner -> Outer: auth_middleware -> rate_limit_and_size_middleware -> security_headers_middleware

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if expected_token:
            path = request.url.path
            if (
                path.startswith("/api/")
                and not path.startswith("/api/auth/")
                and not path.startswith("/api/admin/")
                and path not in {"/api/health", "/api/site-config"}
            ):
                if not _is_authenticated(request, expected_token):
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Giriş gerekli", "auth_required": True},
                    )
        return await call_next(request)

    @app.middleware("http")
    async def rate_limit_and_size_middleware(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"}:
            max_bytes = (
                MAX_LOGO_BYTES + 4096
                if request.url.path == "/api/admin/logo"
                else MAX_JSON_BODY_BYTES
            )
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > max_bytes:
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "İstek boyutu çok büyük."},
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Geçersiz Content-Length başlığı."},
                    )

        if enable_rate_limit:
            rule = _rate_limit_rule(request.url.path)
            if rule is not None:
                bucket, limit, window = rule
                client_ip = extract_client_ip(request)
                allowed, remaining, retry_after = rate_limiter.check(
                    bucket=bucket,
                    client_ip=client_ip,
                    limit=limit,
                    window_sec=window,
                )
                if not allowed:
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": "Çok fazla istek gönderildi. Lütfen kısa bir süre bekleyin."
                        },
                        headers={"Retry-After": str(retry_after)},
                    )
                response = await call_next(request)
                response.headers["X-RateLimit-Limit"] = str(limit)
                response.headers["X-RateLimit-Remaining"] = str(remaining)
                return response

        return await call_next(request)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        return apply_security_headers(request, response)

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots_txt():
        return PlainTextResponse(
            ROBOTS_TXT,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/.well-known/security.txt", response_class=PlainTextResponse)
    def security_txt():
        return PlainTextResponse(
            SECURITY_TXT,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/api/auth/status")
    def api_auth_status(request: Request) -> dict[str, Any]:
        return {
            "auth_required": bool(expected_token),
            "authenticated": _is_authenticated(request, expected_token),
        }

    @app.post("/api/auth/login")
    def api_auth_login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
        if not expected_token:
            return {"ok": True, "authenticated": True}
        if not hmac.compare_digest(payload.password.strip(), raw_pw):
            raise HTTPException(status_code=401, detail="Şifre hatalı")
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=expected_token,
            max_age=AUTH_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            path="/",
        )
        return {"ok": True, "authenticated": True}

    @app.post("/api/auth/logout")
    def api_auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index():
        html_path = STATIC_DIR / "index.html"
        if not html_path.exists():
            raise HTTPException(status_code=404, detail="index.html bulunamadı")
        cfg = cfg_store.get_config()
        v = int(cfg.get("logo_version") or 1)
        default_theme = cfg.get("default_theme") if cfg.get("default_theme") in ("light", "dark") else "light"
        bg = cfg.get("bg_color") or "#f8f7f4"
        surface = cfg.get("surface_color") or "#ffffff"
        accent = cfg.get("accent_color") or "#141413"
        text_color = cfg.get("text_color") or "#141413"
        muted_color = cfg.get("muted_color") or "#6b6a65"
        dark_bg = cfg.get("dark_bg_color") or "#111110"
        dark_surface = cfg.get("dark_surface_color") or "#1a1917"
        dark_accent = cfg.get("dark_accent_color") or "#f5f4f0"
        dark_text = cfg.get("dark_text_color") or "#f5f4f0"
        dark_muted = cfg.get("dark_muted_color") or "#9c9990"
        radius = int(cfg.get("card_radius") or 12)
        logo_size = int(cfg.get("logo_size") or 42)
        logo_zoom = round((int(cfg.get("logo_zoom") or 100)) / 100.0, 4)
        name = (cfg.get("site_name") or "Deal Hunter").replace('"', "&quot;").replace("<", "&lt;")
        html = html_path.read_text(encoding="utf-8")
        html = html.replace(
            'href="/apple-touch-icon.png"',
            f'href="/static/pwa/apple-touch-icon-{v}.png"',
        )
        html = html.replace(
            'href="/manifest.json"',
            f'href="/manifest.json?v={v}"',
        )
        html = html.replace(
            'href="/static/pwa/icon-192.png"',
            f'href="/static/pwa/icon-192.png?v={v}"',
        )
        html = html.replace(
            'id="metaThemeColor" content="#ffffff"',
            f'id="metaThemeColor" content="{dark_bg if default_theme == "dark" else surface}"',
        )
        html = html.replace(
            'id="metaAppTitle" content="Deal Hunter"',
            f'id="metaAppTitle" content="{name}"',
        )
        html = html.replace(
            '<div class="brand-title">Deal Hunter</div>',
            f'<div class="brand-title">{name}</div>',
        )
        ssr_vars = (
            f'<style id="ssrSiteVars">'
            f':root{{'
            f'--bg:{bg};--surface:{surface};--primary:{accent};'
            f'--text:{text_color};--muted:{muted_color};--muted-2:{muted_color};'
            f'--radius:{radius}px;--logo-size:{logo_size}px;--logo-zoom:{logo_zoom};'
            f'}}'
            f':root[data-theme="dark"]{{'
            f'--bg:{dark_bg};--surface:{dark_surface};--primary:{dark_accent};'
            f'--text:{dark_text};--muted:{dark_muted};--muted-2:{dark_muted};'
            f'}}'
            f'</style>\n'
            f'<script>(function(){{try{{var t=localStorage.getItem("dh_theme");'
            f'var active=(t==="dark"||t==="light")?t:"{default_theme}";'
            f'if(active==="dark"){{document.documentElement.setAttribute("data-theme","dark");}}'
            f'}}catch(e){{}}}})();</script>\n</head>'
        )
        html = html.replace("</head>", ssr_vars, 1)
        logo_url = (
            f"/static/pwa/logo.png?v={v}"
            if cfg.get("has_custom_logo")
            else ("/static/icons/logo.png" if (ICONS_DIR / "logo.png").exists() else "")
        )
        if logo_url:
            start_tag = "<!--SSR_BRAND_ICON-->"
            end_tag = "<!--/SSR_BRAND_ICON-->"
            s_idx = html.find(start_tag)
            e_idx = html.find(end_tag)
            if s_idx != -1 and e_idx != -1:
                ssr_icon = (
                    f'<div class="brand-icon has-img" id="brandIconSlot">'
                    f'<img class="custom-icon ico-brand" src="{logo_url}" alt="{name}" />'
                    f'</div>'
                )
                html = html[:s_idx] + ssr_icon + html[e_idx + len(end_tag):]
        return HTMLResponse(content=html, headers={"Cache-Control": "no-cache"})

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page():
        html_path = STATIC_DIR / "admin.html"
        if not html_path.exists():
            raise HTTPException(status_code=404, detail="admin.html bulunamadı")
        return FileResponse(
            html_path,
            headers={
                "Cache-Control": "no-store",
                "X-Robots-Tag": "noindex, nofollow",
            },
        )

    @app.get("/manifest.json")
    def pwa_manifest() -> JSONResponse:
        cfg = cfg_store.get_config()
        v = cfg.get("logo_version", 1)
        name = cfg.get("site_name") or "Deal Hunter"
        bg = cfg.get("bg_color") or "#09090b"
        manifest = {
            "name": f"{name} — Fiyat & Fırsat İndeksi",
            "short_name": name[:16],
            "description": "Gerçek indirim, fiyat geçmişi ve bütçeye göre PC Bulucu",
            "start_url": "/",
            "display": "standalone",
            "background_color": bg,
            "theme_color": bg,
            "icons": [
                {
                    "src": f"/static/pwa/icon-192.png?v={v}",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
                {
                    "src": f"/static/pwa/icon-512.png?v={v}",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
            ],
        }
        return JSONResponse(
            content=manifest,
            headers={"Cache-Control": "public, max-age=300"},
            media_type="application/manifest+json",
        )

    def _serve_pwa_asset(filename: str, immutable: bool = False) -> Response:
        if filename not in ALLOWED_ASSET_NAMES:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı")
        cc = "public, max-age=31536000, immutable" if immutable else "no-cache"
        custom_bytes = cfg_store.get_asset(filename)
        if custom_bytes is not None:
            return Response(
                content=custom_bytes,
                media_type="image/png",
                headers={"Cache-Control": cc},
            )
        fallback = ICONS_DIR / filename
        if not fallback.is_file():
            fallback = ICONS_DIR / "logo.png"
        if not fallback.is_file():
            raise HTTPException(status_code=404, detail="İkon bulunamadı")
        return FileResponse(fallback, headers={"Cache-Control": cc if immutable else "public, max-age=3600"})

    @app.get("/apple-touch-icon.png")
    def apple_touch_icon():
        return _serve_pwa_asset("apple-touch-icon.png", immutable=False)

    @app.get("/static/pwa/apple-touch-icon-{ver}.png")
    def apple_touch_icon_versioned(ver: str):
        return _serve_pwa_asset("apple-touch-icon.png", immutable=True)

    @app.get("/static/pwa/{filename}")
    def serve_pwa_icon(filename: str, v: str | None = Query(default=None, max_length=32)):
        return _serve_pwa_asset(filename, immutable=bool(v))

    @app.get("/api/site-config")
    def api_site_config() -> dict[str, Any]:
        return cfg_store.get_config()

    @app.get("/api/admin/status")
    def api_admin_status(request: Request) -> dict[str, Any]:
        return {
            "admin_configured": bool(raw_admin_key) or (not is_cloud),
            "authenticated": _is_admin_request(request, raw_admin_key, admin_token, is_cloud),
        }

    @app.post("/api/admin/login")
    def api_admin_login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
        if not is_cloud and not raw_admin_key:
            return {"ok": True, "authenticated": True}
        if not raw_admin_key or not admin_token:
            raise HTTPException(status_code=403, detail="Yönetici anahtarı tanımlı değil.")
        if not hmac.compare_digest(payload.password.strip(), raw_admin_key):
            raise HTTPException(status_code=401, detail="Yönetici şifresi hatalı.")
        response.set_cookie(
            key=ADMIN_COOKIE_NAME,
            value=admin_token,
            max_age=ADMIN_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            path="/",
        )
        return {"ok": True, "authenticated": True}

    @app.post("/api/admin/logout")
    def api_admin_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=ADMIN_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.post("/api/admin/site-config")
    def api_admin_update_config(payload: SiteConfigPayload, request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, admin_token, is_cloud):
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        updates = {k: v for k, v in payload.model_dump().items() if v is not None}
        return {"ok": True, "config": cfg_store.update_config(updates)}

    @app.post("/api/admin/site-config/reset")
    def api_admin_reset_config(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, admin_token, is_cloud):
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        return {"ok": True, "config": cfg_store.reset_all()}

    @app.post("/api/admin/logo")
    async def api_admin_upload_logo(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, admin_token, is_cloud):
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        raw = await request.body()
        if len(raw) > MAX_LOGO_BYTES:
            raise HTTPException(status_code=413, detail="Logo dosyası en fazla 15 MB olabilir.")
        try:
            cfg = cfg_store.save_logo(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "config": cfg}

    @app.delete("/api/admin/logo")
    def api_admin_delete_logo(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, admin_token, is_cloud):
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        return {"ok": True, "config": cfg_store.delete_logo()}

    @app.get("/static/icons/{filename}")
    def serve_icon(filename: str):
        safe_name = Path(filename).name
        if safe_name != filename or Path(safe_name).suffix.lower() not in ALLOWED_ICON_EXTS:
            raise HTTPException(status_code=404, detail="İkon bulunamadı")
        icon_path = ICONS_DIR / safe_name
        if not icon_path.is_file():
            raise HTTPException(status_code=404, detail="İkon bulunamadı")
        return FileResponse(
            icon_path,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/api/img-proxy")
    def api_img_proxy(url: str = Query(..., max_length=2048)) -> Response:
        import urllib.request

        target = url.strip()
        if not is_safe_http_url(target) or not eng.has_image_url(target):
            raise HTTPException(status_code=403, detail="İzin verilmeyen görsel adresi.")

        cached = img_proxy_cache.get(target)
        if cached is not None:
            data, ctype = cached
            return Response(
                content=data,
                media_type=ctype,
                headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
            )

        last_exc: Exception | None = None
        data: bytes = b""
        ctype = ""
        for attempt in range(2):
            try:
                if img_http_client is not None:
                    resp = img_http_client.get(target)
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if not ctype.startswith("image/"):
                        raise HTTPException(status_code=502, detail="Görsel alınamadı.")
                    data = resp.content
                else:
                    req = urllib.request.Request(
                        target,
                        headers={
                            "User-Agent": (
                                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                            ),
                            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                        },
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                        if not ctype.startswith("image/"):
                            raise HTTPException(status_code=502, detail="Görsel alınamadı.")
                        data = resp.read(2 * 1024 * 1024 + 1)
                if not data or len(data) > 2 * 1024 * 1024:
                    raise HTTPException(status_code=502, detail="Görsel boyutu geçersiz.")
                last_exc = None
                break
            except HTTPException:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    continue
        if last_exc is not None:
            raise HTTPException(status_code=502, detail="Görsel sunucusuna ulaşılamadı.") from last_exc

        img_proxy_cache.set(target, (data, ctype))
        return Response(
            content=data,
            media_type=ctype,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/api/meta")
    def api_meta(request: Request = None):  # type: ignore[assignment]
        eng.reload_if_changed()
        cfg = cfg_store.get_config()
        cfg_sig = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        sync_status = getattr(eng, "last_sync_status", None) or {}
        sync_in_prog = bool(sync_status.get("in_progress")) if isinstance(sync_status, dict) else False
        cache_key = ("meta", round(float(getattr(eng, "_last_reload_at", 0.0)), 3), cfg_sig, sync_in_prog)

        def _compute():
            meta = eng.get_meta()
            meta["icons"] = _discover_icons()
            meta["watchlist_mode"] = "localstorage" if is_cloud else "server"
            meta["auth_required"] = bool(expected_token)
            meta["can_sync"] = not is_cloud
            meta["site_config"] = cfg
            return meta

        if request is None:
            return _compute()
        return _cached_json_response(request, cache_key, _compute, max_age=15, swr=45)

    @app.get("/api/recommend-pc")
    def api_recommend_pc(
        budget: float = Query(default=60000, ge=5000, le=2_000_000),
        profile: str = Query(default="balanced", max_length=32),
        flex_pct: float = Query(default=0.0, ge=0.0, le=10.0),
        top_n: int = Query(default=3, ge=1, le=5),
        cpu_brand: str = Query(default="any", max_length=16),
        gpu_brand: str = Query(default="any", max_length=16),
        locked: str = Query(default="", max_length=1000),
    ) -> dict[str, Any]:
        from web.pc_recommender import recommend_pcs

        eng.reload_if_changed()
        locked_keys = [k.strip() for k in locked.split(",") if k.strip()][:10] if locked else []
        cache_key = (
            round(float(getattr(eng, "_last_reload_at", 0.0)), 3),
            round(float(budget), 2),
            profile.strip().lower(),
            round(float(flex_pct), 2),
            int(top_n),
            cpu_brand.strip().lower(),
            gpu_brand.strip().lower(),
            tuple(sorted(locked_keys)),
        )
        cached = recommend_cache.get(cache_key)
        if cached is not None:
            return cached

        with eng._index_lock:
            snapshot = list(eng._products)
        result = recommend_pcs(
            products=snapshot,
            budget=budget,
            profile=profile,
            flex_pct=flex_pct,
            top_n=top_n,
            cpu_brand=cpu_brand,
            gpu_brand=gpu_brand,
            locked_keys=locked_keys,
        )
        recommend_cache.set(cache_key, result)
        return result

    @app.get("/api/pc-parts")
    def api_pc_parts(
        q: str = Query(default="", max_length=120),
        category: str = Query(default="", max_length=64),
        limit: int = Query(default=16, ge=1, le=50),
    ) -> dict[str, Any]:
        from web.pc_recommender import search_pc_parts

        eng.reload_if_changed()
        with eng._index_lock:
            snapshot = list(eng._products)
        return {"items": search_pc_parts(snapshot, q=q, category=category, limit=limit)}

    @app.get("/api/search")
    def api_search(
        request: Request,
        q: str = Query(default="", max_length=200),
        domain: str = Query(default="all", max_length=32),
        site: str = Query(default="", max_length=200),
        category: str = Query(default="", max_length=200),
        gender: str = Query(default="all", max_length=32),
        min_price: float | None = Query(default=None, ge=0),
        max_price: float | None = Query(default=None, ge=0),
        in_stock_only: bool = Query(default=True),
        deals_only: bool = Query(default=False),
        hide_fake_deals: bool = Query(default=False),
        atl_only: bool = Query(default=False),
        genuine_only: bool = Query(default=False),
        sort: str = Query(default="price_asc", max_length=32),
        page: int = Query(default=1, ge=1, le=500),
        page_size: int = Query(default=48, ge=1, le=200),
        product_type: str = Query(default="", max_length=200),
        vram: str = Query(default="", max_length=200),
        gpu_model: str = Query(default="", max_length=200),
        gpu_brand: str = Query(default="", max_length=200),
        ram: str = Query(default="", max_length=200),
        cpu_family: str = Query(default="", max_length=200),
        ssd: str = Query(default="", max_length=200),
        ddr: str = Query(default="", max_length=200),
        socket: str = Query(default="", max_length=200),
        psu_watt: str = Query(default="", max_length=200),
        case_form: str = Query(default="", max_length=200),
        brand: str = Query(default="", max_length=200),
        refresh_rate: str = Query(default="", max_length=200),
    ) -> Response:
        eng.reload_if_changed()
        raw_specs = {
            "product_type": product_type,
            "vram": vram,
            "gpu_model": gpu_model,
            "gpu_brand": gpu_brand,
            "ram": ram,
            "cpu_family": cpu_family,
            "ssd": ssd,
            "ddr": ddr,
            "socket": socket,
            "psu_watt": psu_watt,
            "case_form": case_form,
            "brand": brand,
            "refresh_rate": refresh_rate,
        }
        spec_filters = {
            k: [v.strip() for v in raw.split(",") if v.strip()][:20]
            for k, raw in raw_specs.items()
            if raw.strip()
        }
        cache_key = (
            "search",
            round(float(getattr(eng, "_last_reload_at", 0.0)), 3),
            q, domain, site, category, gender, min_price, max_price,
            in_stock_only, deals_only, hide_fake_deals, atl_only, genuine_only,
            sort, page, page_size,
            tuple((k, tuple(v)) for k, v in sorted(spec_filters.items())),
        )
        return _cached_json_response(
            request,
            cache_key,
            lambda: eng.search(
                q=q,
                domain=domain,
                site=site,
                category=category,
                gender=gender,
                min_price=min_price,
                max_price=max_price,
                in_stock_only=in_stock_only,
                deals_only=deals_only,
                hide_fake_deals=hide_fake_deals,
                atl_only=atl_only,
                genuine_only=genuine_only,
                sort=sort,
                page=page,
                page_size=page_size,
                spec_filters=spec_filters,
            ),
            max_age=20,
            swr=60,
        )

    @app.get("/api/product/history")
    def api_product_history(
        request: Request,
        site: str = Query(..., max_length=64),
        external_id: str = Query(..., max_length=128),
    ) -> Response:
        eng.reload_if_changed()
        cache_key = ("history", round(float(getattr(eng, "_last_reload_at", 0.0)), 3), site, external_id)
        return _cached_json_response(
            request,
            cache_key,
            lambda: eng.get_price_history(site=site, external_id=external_id),
            max_age=30,
            swr=90,
        )

    @app.get("/api/watchlist")
    def api_watchlist_list() -> dict[str, Any]:
        if is_cloud:
            raise HTTPException(
                status_code=403,
                detail="Bulut modunda izleme listesi tarayıcıda saklanır.",
            )
        items = eng.get_watchlist_enriched()
        return {"items": items, "total": len(items)}

    @app.post("/api/watchlist/lookup")
    def api_watchlist_lookup(payload: WatchlistLookupPayload) -> dict[str, Any]:
        raw_entries = [entry.model_dump() for entry in payload.items]
        items = eng.enrich_watchlist_entries(raw_entries)
        return {"items": items, "total": len(items)}

    @app.post("/api/watchlist")
    def api_watchlist_upsert(payload: WatchlistPayload) -> dict[str, Any]:
        if is_cloud:
            raise HTTPException(
                status_code=403,
                detail="Bulut modunda izleme listesi tarayıcıda saklanır.",
            )
        pkey = f"{payload.site.lower()}::{payload.external_id}"
        saved = eng.watchlist.upsert(
            product_key=pkey,
            site=payload.site.lower(),
            external_id=payload.external_id,
            title=payload.title,
            url=payload.url,
            image_url=payload.image_url,
            target_price=payload.target_price,
        )
        return {"ok": True, "item": saved}

    @app.delete("/api/watchlist")
    def api_watchlist_delete(
        site: str = Query(..., max_length=64),
        external_id: str = Query(..., max_length=128),
    ) -> dict[str, Any]:
        if is_cloud:
            raise HTTPException(
                status_code=403,
                detail="Bulut modunda izleme listesi tarayıcıda saklanır.",
            )
        pkey = f"{site.lower()}::{external_id}"
        removed = eng.watchlist.remove(pkey)
        return {"ok": removed, "product_key": pkey}

    @app.post("/api/sync")
    def api_sync(request: Request) -> dict[str, Any]:
        if is_cloud and not _is_admin_request(request, raw_admin_key, admin_token, is_cloud):
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        return eng.sync_github_db()

    return app


def run_server(host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    bind_host = host or os.environ.get("HOST") or DEFAULT_HOST
    bind_port = int(port or os.environ.get("PORT") or DEFAULT_PORT)
    app = create_app(enable_background_sync=True)
    uvicorn.run(
        app,
        host=bind_host,
        port=bind_port,
        log_config=None,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    run_server()
