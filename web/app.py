"""FastAPI web server for Deal Hunter Search Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
import hashlib
import hmac
import html as _html
import json
import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

from web.engine import SearchEngine
from web.security import (
    ALLOWED_PROXY_IMAGE_TYPES,
    MAX_JSON_BODY_BYTES,
    SlidingWindowRateLimiter,
    TTLCache,
    apply_security_headers,
    create_signed_token,
    extract_client_ip,
    is_https_request,
    is_safe_http_url,
    is_safe_public_url,
    is_suspicious_path,
    log_security_event,
    parse_allowed_origins,
    validate_csrf_origin,
    verify_secret,
    verify_signed_token,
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

DEFAULT_PUBLIC_BASE_URL = "https://deal-hunter-444296039462.europe-west3.run.app"


def _public_base_url() -> str:
    raw = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        return raw
    return DEFAULT_PUBLIC_BASE_URL


def _compute_build_id() -> str:
    h = hashlib.sha256()
    for p in (Path(__file__), STATIC_DIR / "index.html"):
        try:
            h.update(p.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:12]


BUILD_ID = _compute_build_id()


def _google_verification_meta() -> str:
    token = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()
    if token:
        safe = _html.escape(token, quote=True)
        return f'<meta name="google-site-verification" content="{safe}" />'
    return "<!-- Set GOOGLE_SITE_VERIFICATION env var to enable Google Search Console verification -->"


def _build_home_jsonld(base_url: str, site_name: str) -> str:
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": f"{base_url}/#organization",
                "name": site_name,
                "url": f"{base_url}/",
                "logo": f"{base_url}/static/pwa/icon-512.png",
            },
            {
                "@type": "WebSite",
                "@id": f"{base_url}/#website",
                "url": f"{base_url}/",
                "name": site_name,
                "inLanguage": "tr-TR",
                "publisher": {"@id": f"{base_url}/#organization"},
                "potentialAction": {
                    "@type": "SearchAction",
                    "target": f"{base_url}/?q={{search_term_string}}",
                    "query-input": "required name=search_term_string",
                },
            },
            {
                "@type": "FAQPage",
                "@id": f"{base_url}/#faq",
                "inLanguage": "tr-TR",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "Deal Hunter nedir ve nasıl çalışır?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Deal Hunter, 27 farklı e-ticaret mağazasındaki kamuya açık ürün fiyatlarını ve stok durumlarını düzenli olarak tarar. Her ürün için fiyat geçmişi grafiği oluşturarak gerçek düşüşleri ve mağazalar arası en düşük fiyatları tek ekranda sunar.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "\"Gerçek Fırsat\" ve \"Sahte İndirim\" nasıl ayırt edilir?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Bir ürünün güncel fiyatı, geçmiş 30 günlük/tüm zamanlar kayıtları ve benzer özellikteki emsal ürünlerin piyasa medyanıyla karşılaştırılır. Yapay olarak şişirilmiş etiketlerden yapılan sözde indirimler işaretlenir ve istenirse \"Sahte Gizle\" filtresiyle elenir.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Hangi mağazalar ve kategoriler takip ediliyor?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Ekran kartı, işlemci, anakart, RAM, NVMe/SATA SSD, PSU, kasa, hazır sistem ve laptop gibi bilgisayar kategorilerinin yanı sıra 12 giyim mağazasındaki kadın ve erkek giyim ürünleri düzenli olarak indekslenir.",
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "Üyelik veya ücret gerekiyor mu?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": "Hayır. Deal Hunter tamamen ücretsizdir ve üyelik gerektirmez. Tema tercihiniz ile İzleme Listeniz yalnızca kendi tarayıcınızda (localStorage) saklanır; hiçbir kişisel veri toplanmaz.",
                        },
                    },
                ],
            },
        ],
    }
    return f'<script type="application/ld+json">{json.dumps(graph, ensure_ascii=False)}</script>'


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


AUTH_TOKEN_PURPOSE = "deal-hunter-session-v2"
ADMIN_TOKEN_PURPOSE = "deal-hunter-admin-v2"


def _is_authenticated(request: Request, auth_secret: str) -> bool:
    if not auth_secret:
        return True
    cookie = request.cookies.get(AUTH_COOKIE_NAME, "")
    return verify_signed_token(cookie, auth_secret, AUTH_TOKEN_PURPOSE)


def _is_admin_request(
    request: Request,
    raw_admin_key: str,
    is_cloud: bool,
) -> bool:
    if not is_cloud and not raw_admin_key:
        return True
    if not raw_admin_key:
        return False
    hdr = (request.headers.get("x-admin-key") or "").strip()
    if hdr and verify_secret(hdr, raw_admin_key):
        return True
    cookie = request.cookies.get(ADMIN_COOKIE_NAME, "")
    return verify_signed_token(cookie, raw_admin_key, ADMIN_TOKEN_PURPOSE)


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
        return ("recommend_pc", 45, 60.0)
    if path == "/api/watchlist":
        return ("watchlist_write", 30, 60.0)
    if path == "/api/img-proxy":
        return ("img_proxy", 300, 60.0)
    if path in {
        "/api/search",
        "/api/pc-parts",
        "/api/product/history",
        "/api/watchlist/lookup",
    }:
        return ("api_read", 90, 60.0)
    if path in {"/api/meta", "/api/site-config", "/api/auth/status", "/api/admin/status"}:
        return ("api_status", 120, 60.0)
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
        else os.environ.get("APP_PASSWORD_HASH") or os.environ.get("APP_PASSWORD", "")
    ).strip()
    auth_required = bool(raw_pw)
    is_cloud = _is_cloud_mode() if cloud_mode is None else bool(cloud_mode)
    raw_admin_key = (
        admin_api_key
        if admin_api_key is not None
        else os.environ.get("ADMIN_API_KEY_HASH") or os.environ.get("ADMIN_API_KEY", "")
    ).strip()
    allowed_origins = parse_allowed_origins()
    force_https = is_cloud or os.environ.get("FORCE_HTTPS", "").strip().lower() in {"1", "true", "yes"}

    rate_limiter = SlidingWindowRateLimiter(max_keys=10_000)
    recommend_cache = TTLCache(max_entries=256, ttl_sec=45.0)
    read_cache = TTLCache(max_entries=512, ttl_sec=60.0)
    img_proxy_cache = TTLCache(max_entries=1024, ttl_sec=21600.0)
    img_http_client = None
    try:
        import httpx as _httpx

        img_http_client = _httpx.Client(
            follow_redirects=False,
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
            if auth_required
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
        """Paused while gaming.gen.tr gates image assets behind a JS PoW challenge."""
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
                            if ctype in ALLOWED_PROXY_IMAGE_TYPES and 0 < len(data) <= 2 * 1024 * 1024:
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
            if is_cloud:
                # On Cloud Run (cpu-throttling enabled), background threads are throttled
                # between HTTP requests. Run initial sync synchronously during startup
                # while startup-cpu-boost provides full CPU; periodic refreshes come from
                # Cloud Scheduler -> POST /api/sync.
                try:
                    eng.sync_github_db()
                except Exception:
                    logger.exception("Initial cloud DB sync failed during startup")
            else:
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
    if allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=sorted(allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "X-Admin-Key"],
        )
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
        if auth_required:
            path = request.url.path
            if (
                path.startswith("/api/")
                and not path.startswith("/api/auth/")
                and not path.startswith("/api/admin/")
                and path not in {"/api/health", "/api/site-config"}
            ):
                if not _is_authenticated(request, raw_pw):
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Giriş gerekli", "auth_required": True},
                    )
        return await call_next(request)

    @app.middleware("http")
    async def rate_limit_and_size_middleware(request: Request, call_next):
        path = request.url.path

        # 1. Suspicious path probing detection (log & return 404 immediately)
        if is_suspicious_path(path):
            log_security_event("suspicious_path", request, detail=path)
            return JSONResponse(status_code=404, content={"detail": "Bulunamadı."})

        # 2. Enforce HTTPS behind reverse proxy when cloud/force_https is enabled
        if force_https and path != "/api/health":
            xfp = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
            if xfp == "http":
                https_url = str(request.url.replace(scheme="https"))
                return RedirectResponse(url=https_url, status_code=308)

        # 3. CSRF Origin / Referer / Sec-Fetch-Site validation on state-changing requests
        if not validate_csrf_origin(request, allowed_origins=allowed_origins):
            log_security_event(
                "csrf_blocked",
                request,
                detail=f"origin={request.headers.get('origin') or '-'} sfs={request.headers.get('sec-fetch-site') or '-'}",
            )
            return JSONResponse(
                status_code=403,
                content={"detail": "Geçersiz istek kaynağı (CSRF koruması)."},
            )

        # 4. Request payload size cap (both Content-Length and chunked bodies)
        if request.method in {"POST", "PUT", "PATCH"}:
            max_bytes = (
                MAX_LOGO_BYTES + 4096
                if path == "/api/admin/logo"
                else MAX_JSON_BODY_BYTES
            )
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > max_bytes:
                        log_security_event("payload_too_large", request, detail=f"cl={cl}")
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "İstek boyutu çok büyük."},
                        )
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"detail": "Geçersiz Content-Length başlığı."},
                    )
            elif path != "/api/admin/logo":
                raw_body = await request.body()
                if len(raw_body) > max_bytes:
                    log_security_event("payload_too_large", request, detail=f"chunked={len(raw_body)}")
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "İstek boyutu çok büyük."},
                    )

        # 5. Sliding-window per-IP rate limiting
        if enable_rate_limit:
            rule = _rate_limit_rule(path)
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
                    log_security_event("rate_limited", request, detail=f"bucket={bucket}")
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

    LEGAL_PAGES_DATA: dict[str, dict[str, Any]] = {
        "/gizlilik": {
            "path": "/gizlilik",
            "eyebrow": "GİZLİLİK & VERİ GÜVENLİĞİ",
            "title": "Gizlilik & Çerez Politikası",
            "subtitle": "Kişisel verileriniz ve tarayıcı depolama kullanımı hakkında şeffaf bilgilendirme.",
            "meta_title": "Gizlilik ve Çerez Politikası — Deal Hunter Fiyat İndeksi",
            "meta_description": "Deal Hunter gizlilik ve çerez politikası: üçüncü parti takip çerezi kullanılmaz, yalnızca tema ve izleme listeniz tarayıcınızda güvenle saklanır.",
            "sections": [
                (
                    "1. Toplanan Veriler",
                    "Deal Hunter herkese açık, üyelik gerektirmeyen bir fiyat karşılaştırma ve fırsat dizinidir. Ziyaretçilerden ad, e-posta, telefon veya ödeme bilgisi talep edilmez ve saklanmaz.",
                ),
                (
                    "2. Çerezler ve Yerel Depolama (localStorage)",
                    "Sitede üçüncü parti reklam, profilleme veya takip (analytics) çerezi kullanılmaz. Yalnızca tema tercihiniz (Açık/Koyu Mod) ve İzleme Listeniz tarayıcınızın yerel depolama alanında (localStorage) cihazınızda saklanır; dilediğiniz zaman tarayıcı ayarlarından silebilirsiniz. Yönetim paneli yalnızca yetkili oturumlar için zorunlu HttpOnly güvenlik çerezi kullanır.",
                ),
                (
                    "3. Üçüncü Parti Mağaza Bağlantıları",
                    "Ürün kartlarındaki 'Ürüne Git' bağlantıları sizi doğrudan ilgili e-ticaret mağazasına yönlendirir. Bu mağazaların kendi gizlilik ve çerez politikaları geçerlidir.",
                ),
                (
                    "4. Güvenlik Kayıtları",
                    "Hizmet sürekliliği ve kötüye kullanım (DDoS / aşırı istek) önleme amacıyla sunucu katmanında standart erişim ve güvenlik günlükleri kısa süreli tutulabilir.",
                ),
            ],
        },
        "/kullanim-kosullari": {
            "path": "/kullanim-kosullari",
            "eyebrow": "HİZMET KOŞULLARI",
            "title": "Kullanım Koşulları & Sorumluluk Reddi",
            "subtitle": "Fiyat dizini, gerçek indirim analizi ve mağaza yönlendirmeleri hakkında bilgilendirme.",
            "meta_title": "Kullanım Koşulları ve Yasal Bilgi — Deal Hunter Türkiye",
            "meta_description": "Deal Hunter kullanım koşulları, bağımsız fiyat karşılaştırma hizmetinin kapsamı, stok doğruluğu ve gerçek indirim analizi sorumluluk reddi bilgileri.",
            "sections": [
                (
                    "1. Hizmetin Niteliği",
                    "Deal Hunter bir e-ticaret mağazası değildir; doğrudan ürün satışı, kargo, garanti veya iade işlemi yürütmez. 27 farklı mağazanın kamuya açık fiyat ve stok verilerini periyodik olarak derleyen bağımsız bir fiyat takip aracıdır.",
                ),
                (
                    "2. Fiyat ve Stok Doğruluğu",
                    "Fiyatlar ve stok durumları mağazalarda anlık değişebilir. Satın alma öncesinde nihai fiyat, kargo, taksit ve iade koşullarını ilgili mağazanın ürün sayfasından doğrulamanız gerekir.",
                ),
                (
                    "3. İndirim ve Piyasa Analizi",
                    "Sitedeki 'Gerçek Fırsat', 'En Düşük' veya 'Sahte İndirim' etiketleri geçmiş fiyat kayıtları ve emsal piyasa medyanına dayalı otomatik istatistiksel göstergelerdir; kesin yatırım veya ticari taahhüt niteliği taşımaz.",
                ),
                (
                    "4. Marka ve Görsel Hakları",
                    "Listelenen tüm marka adları, logolar ve ürün görselleri ilgili hak sahiplerine ve mağazalara aittir; yalnızca bilgilendirme ve fiyat karşılaştırma amacıyla kaynak linkiyle birlikte sunulur.",
                ),
            ],
        },
    }

    def _split_legal_heading(heading: str, idx: int) -> tuple[str, str]:
        parts = heading.split(". ", 1)
        if len(parts) == 2 and parts[0].isdigit():
            return f"{int(parts[0]):02d}", parts[1]
        return f"{idx:02d}", heading

    def _render_legal_page(
        title: str,
        subtitle: str,
        sections: list[tuple[str, str]],
        *,
        path: str = "/",
        meta_title: str | None = None,
        meta_description: str | None = None,
    ) -> HTMLResponse:
        cfg = cfg_store.get_config()
        raw_site_name = cfg.get("site_name") or "Deal Hunter"
        site_name = _html.escape(raw_site_name, quote=True)
        v = int(cfg.get("logo_version") or 1)
        default_theme = cfg.get("default_theme") if cfg.get("default_theme") in ("light", "dark") else "light"
        bg = cfg.get("bg_color") or "#f8f7f4"
        surface = cfg.get("surface_color") or "#ffffff"
        accent = cfg.get("accent_color") or "#141413"
        text_color = cfg.get("text_color") or "#141413"
        muted_color = cfg.get("muted_color") or "#575651"
        dark_bg = cfg.get("dark_bg_color") or "#111110"
        dark_surface = cfg.get("dark_surface_color") or "#1a1917"
        dark_accent = cfg.get("dark_accent_color") or "#f5f4f0"
        dark_text = cfg.get("dark_text_color") or "#f5f4f0"
        dark_muted = cfg.get("dark_muted_color") or "#b5b2a8"
        radius = int(cfg.get("card_radius") or 12)
        logo_size = min(38, max(28, int(cfg.get("logo_size") or 36)))
        logo_zoom = round((int(cfg.get("logo_zoom") or 100)) / 100.0, 4)
        logo_url = (
            f"/static/pwa/logo.png?v={v}"
            if cfg.get("has_custom_logo")
            else ("/static/icons/logo.png" if (ICONS_DIR / "logo.png").exists() else "")
        )
        if logo_url:
            brand_icon_html = (
                f'<div class="brand-icon has-img">'
                f'<img class="ico-brand" src="{logo_url}" alt="{site_name}" />'
                f'</div>'
            )
        else:
            brand_icon_html = (
                '<div class="brand-icon">'
                '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                '<path d="M4 7h6v5h5v5h5"/><path d="M4 17l6-6 4 4 6-7"/>'
                '</svg></div>'
            )

        base_url = _public_base_url()
        canonical = f"{base_url}{path}"
        doc_title = _html.escape(meta_title or f"{title} — {raw_site_name}", quote=True)
        doc_desc = _html.escape(meta_description or f"{raw_site_name} — {subtitle}", quote=True)
        gsc_meta = _google_verification_meta()
        initial_tc = dark_surface if default_theme == "dark" else surface
        jsonld = json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "WebPage",
                "name": meta_title or f"{title} — {raw_site_name}",
                "description": meta_description or subtitle,
                "url": canonical,
                "inLanguage": "tr-TR",
                "isPartOf": {"@type": "WebSite", "name": raw_site_name, "url": f"{base_url}/"},
            },
            ensure_ascii=False,
        )
        def _split_num(heading: str, idx: int) -> tuple[str, str]:
            parts = heading.split(". ", 1)
            if len(parts) == 2 and parts[0].isdigit():
                return f"{int(parts[0]):02d}", parts[1]
            return f"{idx:02d}", heading

        body_html = "".join(
            (
                f'<section class="legal-card">'
                f'<div class="legal-card-head">'
                f'<span class="legal-num">{num}</span>'
                f'<h2>{clean_h}</h2>'
                f'</div>'
                f'<p>{p}</p>'
                f'</section>'
            )
            for idx, (h, p) in enumerate(sections, start=1)
            for num, clean_h in [_split_num(h, idx)]
        )
        priv_active = "active" if path == "/gizlilik" else ""
        terms_active = "active" if path == "/kullanim-kosullari" else ""
        priv_aria = ' aria-current="page"' if path == "/gizlilik" else ""
        terms_aria = ' aria-current="page"' if path == "/kullanim-kosullari" else ""
        eyebrow = "GİZLİLİK & VERİ GÜVENLİĞİ" if path == "/gizlilik" else "HİZMET KOŞULLARI"

        page_html = f"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover" />
  <meta name="theme-color" id="metaThemeColor" content="{initial_tc}" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black" />
  <meta name="apple-mobile-web-app-title" content="{site_name}" />
  <title>{doc_title}</title>
  <meta name="description" content="{doc_desc}" />
  <meta name="robots" content="index, follow" />
  <link rel="canonical" href="{canonical}" />
  <link rel="manifest" href="/manifest.json?v={v}" />
  <link rel="apple-touch-icon" sizes="180x180" href="/static/pwa/apple-touch-icon-{v}.png" />
  <link rel="icon" type="image/png" href="/static/pwa/icon-192.png?v={v}" />
  {gsc_meta}
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="{site_name}" />
  <meta property="og:locale" content="tr_TR" />
  <meta property="og:url" content="{canonical}" />
  <meta property="og:title" content="{doc_title}" />
  <meta property="og:description" content="{doc_desc}" />
  <meta property="og:image" content="{base_url}/static/pwa/icon-512.png" />
  <meta name="twitter:card" content="summary" />
  <meta name="twitter:title" content="{doc_title}" />
  <meta name="twitter:description" content="{doc_desc}" />
  <script type="application/ld+json">{jsonld}</script>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;600&display=swap" rel="stylesheet" />
  <style>
    :root {{
      color-scheme: light;
      --bg: {bg};
      --surface: {surface};
      --surface-2: #f2f0eb;
      --border: rgba(20, 20, 19, 0.08);
      --border-strong: rgba(20, 20, 19, 0.14);
      --border-hover: rgba(20, 20, 19, 0.28);
      --primary: {accent};
      --primary-ink: #ffffff;
      --text: {text_color};
      --text-2: #3f3e3a;
      --muted: {muted_color};
      --shadow-card: 0 1px 2px rgba(20, 20, 19, 0.04), 0 4px 14px rgba(20, 20, 19, 0.03);
      --shadow-topbar: 0 1px 0 rgba(20, 20, 19, 0.06);
      --radius: {radius}px;
      --logo-size: {logo_size}px;
      --logo-zoom: {logo_zoom};
      --font-sans: "Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    :root[data-theme="dark"] {{
      color-scheme: dark;
      --bg: {dark_bg};
      --surface: {dark_surface};
      --surface-2: #23221f;
      --border: rgba(245, 244, 240, 0.08);
      --border-strong: rgba(245, 244, 240, 0.15);
      --border-hover: rgba(245, 244, 240, 0.30);
      --primary: {dark_accent};
      --primary-ink: #111110;
      --text: {dark_text};
      --text-2: #d6d3cb;
      --muted: {dark_muted};
      --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.28), 0 4px 16px rgba(0, 0, 0, 0.18);
      --shadow-topbar: 0 1px 0 rgba(245, 244, 240, 0.08);
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html {{
      background-color: var(--surface);
      overscroll-behavior-y: none;
      -webkit-text-size-adjust: 100%;
    }}
    #iosTopSampler {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      height: 2px;
      z-index: 9999;
      pointer-events: none;
      background-color: var(--surface);
    }}
    ::view-transition {{
      background: var(--surface);
    }}
    ::view-transition-old(root),
    ::view-transition-new(root) {{
      animation: none;
      mix-blend-mode: normal;
    }}
    ::view-transition-old(root) {{ z-index: 1; }}
    ::view-transition-new(root) {{ z-index: 9999; }}
    html.vt-snap,
    html.vt-snap *,
    html.vt-snap *::before,
    html.vt-snap *::after {{
      transition: none !important;
    }}
    body {{
      font-family: var(--font-sans);
      background-color: var(--bg);
      color: var(--text);
      min-height: 100svh;
      overflow-x: clip;
      overscroll-behavior-y: none;
      line-height: 1.65;
      -webkit-font-smoothing: antialiased;
      -moz-osx-font-smoothing: grayscale;
    }}
    html.theme-fade,
    html.theme-fade #iosTopSampler,
    html.theme-fade body,
    html.theme-fade .topbar,
    html.theme-fade .legal-hero,
    html.theme-fade .legal-card,
    html.theme-fade .legal-tabs {{
      transition: background-color 220ms ease, color 220ms ease, border-color 220ms ease;
    }}
    a {{ color: inherit; text-decoration: none; }}
    button {{ font-family: inherit; }}

    /* Opaque Sticky Topbar (zero blur, zero subpixel white seam on iOS Safari / standalone PWA) */
    .topbar {{
      position: sticky;
      top: 0;
      z-index: 50;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      margin-top: -1px;
      padding-top: calc(env(safe-area-inset-top, 0px) + 1px);
      padding-left: env(safe-area-inset-left, 0px);
      padding-right: env(safe-area-inset-right, 0px);
    }}
    .topbar-inner {{
      max-width: 820px;
      margin: 0 auto;
      padding: 10px 18px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }}
    .brand {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
      -webkit-tap-highlight-color: transparent;
    }}
    .brand-icon {{
      width: 36px;
      height: 36px;
      border-radius: 8px;
      background: var(--surface-2);
      border: 1px solid var(--border-strong);
      display: grid;
      place-items: center;
      color: var(--text);
      overflow: hidden;
      flex-shrink: 0;
    }}
    .brand-icon.has-img {{
      border: 0;
      border-radius: 0;
      background: transparent;
      display: flex;
      align-items: center;
      justify-content: center;
      width: auto;
      min-width: var(--logo-size);
      height: var(--logo-size);
    }}
    :root[data-theme="dark"] .brand-icon.has-img {{
      background: #f2f0eb;
      border-radius: 9px;
      padding: 3px 6px;
      box-shadow: 0 2px 10px rgba(0, 0, 0, 0.34);
    }}
    .ico-brand {{
      height: 100%;
      width: auto;
      max-width: calc(var(--logo-size) * 2.6);
      object-fit: contain;
      transform: scale(var(--logo-zoom));
      transform-origin: center;
      display: block;
    }}
    .brand-text {{ min-width: 0; }}
    .brand-title {{
      font-size: 0.96rem;
      font-weight: 700;
      letter-spacing: -0.025em;
      line-height: 1.2;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .brand-sub {{
      display: block;
      font-family: var(--font-mono);
      font-size: 0.7rem;
      color: var(--muted);
      margin-top: 1px;
    }}
    .top-actions {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      flex-shrink: 0;
    }}
    .icon-btn {{
      position: relative;
      width: 32px;
      height: 32px;
      border-radius: 8px;
      border: 1px solid var(--border-strong);
      background: var(--surface);
      color: var(--muted-2, var(--muted));
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      overflow: hidden;
      -webkit-tap-highlight-color: transparent;
      transition: transform 160ms cubic-bezier(0.22, 1, 0.36, 1), background-color 180ms ease, border-color 180ms ease, color 180ms ease;
    }}
    .icon-btn::after {{
      content: "";
      position: absolute;
      inset: -7px;
      border-radius: inherit;
    }}
    .icon-btn .theme-ico-slot {{
      position: absolute;
      inset: 0;
      display: grid;
      place-items: center;
      transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1), opacity 220ms ease;
    }}
    .icon-btn .theme-ico-slot svg {{ width: 15px; height: 15px; display: block; }}
    .icon-btn .theme-ico-moon {{ opacity: 1; transform: rotate(0deg) scale(1); }}
    .icon-btn .theme-ico-sun  {{ opacity: 0; transform: rotate(-90deg) scale(0.5); }}
    :root[data-theme="dark"] .icon-btn .theme-ico-moon {{ opacity: 0; transform: rotate(90deg) scale(0.5); }}
    :root[data-theme="dark"] .icon-btn .theme-ico-sun  {{ opacity: 1; transform: rotate(0deg) scale(1); }}

    .back-pill {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      height: 32px;
      padding: 0 12px;
      border-radius: 8px;
      border: 1px solid var(--border-strong);
      background: var(--surface);
      color: var(--text-2);
      font-size: 0.78rem;
      font-weight: 600;
      white-space: nowrap;
      -webkit-tap-highlight-color: transparent;
      transition: transform 160ms cubic-bezier(0.22, 1, 0.36, 1), background-color 160ms ease, border-color 160ms ease, color 160ms ease;
    }}
    @media (hover: hover) and (pointer: fine) {{
      .icon-btn:hover, .back-pill:hover {{
        border-color: var(--border-hover);
        background: var(--surface-2);
        color: var(--text);
      }}
    }}
    @keyframes legalPageIn {{
      from {{ opacity: 0; transform: translate3d(0, 14px, 0) scale(0.99); }}
      to   {{ opacity: 1; transform: translate3d(0, 0, 0) scale(1); }}
    }}
    main.is-leaving {{
      opacity: 0;
      transform: translate3d(0, 14px, 0) scale(0.99);
      transition: opacity 200ms ease, transform 220ms cubic-bezier(0.32, 0.72, 0, 1);
    }}
    .icon-btn:focus-visible, .back-pill:focus-visible, .legal-tab:focus-visible, footer a:focus-visible {{
      outline: 2px solid var(--primary);
      outline-offset: 2px;
    }}

    /* Main Content Container */
    main {{
      max-width: 820px;
      margin: 0 auto;
      padding: 24px 18px calc(52px + env(safe-area-inset-bottom, 0px));
      animation: legalPageIn 280ms cubic-bezier(0.32, 0.72, 0, 1) both;
    }}
    .legal-hero {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: calc(var(--radius) + 4px);
      padding: 26px 24px 22px;
      box-shadow: var(--shadow-card);
      margin-bottom: 16px;
    }}
    .legal-eyebrow {{
      display: inline-block;
      font-family: var(--font-mono);
      font-size: 0.7rem;
      font-weight: 600;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin-bottom: 10px;
    }}
    h1 {{
      font-size: clamp(1.42rem, 3.8vw, 1.85rem);
      font-weight: 800;
      letter-spacing: -0.03em;
      line-height: 1.2;
      color: var(--text);
      margin-bottom: 8px;
    }}
    .sub {{
      color: var(--text-2);
      font-size: 0.92rem;
      line-height: 1.58;
      max-width: 64ch;
    }}
    .legal-tabs {{
      position: relative;
      display: inline-flex;
      flex-wrap: nowrap;
      align-items: center;
      gap: 4px;
      padding: 4px;
      margin-top: 20px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 999px;
      max-width: 100%;
      overflow-x: auto;
      scrollbar-width: none;
    }}
    .legal-tabs::-webkit-scrollbar {{ display: none; }}
    .legal-glide-pill {{
      position: absolute;
      top: 4px;
      bottom: 4px;
      left: 0;
      border-radius: 999px;
      background: var(--primary);
      box-shadow: 0 2px 8px rgba(20, 20, 19, 0.16);
      pointer-events: none;
      z-index: 0;
      opacity: 0;
      transform-origin: left center;
      will-change: transform;
      backface-visibility: hidden;
      -webkit-backface-visibility: hidden;
      transition: opacity 150ms ease;
    }}
    .legal-glide-pill.ready {{ opacity: 1; }}
    .legal-tab {{
      position: relative;
      z-index: 1;
      display: inline-flex;
      align-items: center;
      min-height: 36px;
      padding: 6px 14px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
      color: var(--muted);
      white-space: nowrap;
      -webkit-tap-highlight-color: transparent;
      user-select: none;
      transition: color 220ms ease 40ms, background-color 220ms ease;
    }}
    .legal-tab.active {{
      background: var(--primary);
      color: var(--primary-ink);
      font-weight: 700;
      transition: color 260ms ease 140ms;
    }}
    .legal-tabs.has-glide .legal-tab.active {{
      background: transparent !important;
      color: var(--primary-ink) !important;
    }}
    @media (hover: hover) and (pointer: fine) {{
      .legal-tab:not(.active):hover {{ color: var(--text); }}
    }}
    .icon-btn:active, .back-pill:active {{
      transform: scale(0.95);
    }}
    .icon-btn, .back-pill {{
      will-change: transform;
      transition: transform 160ms cubic-bezier(0.22, 1, 0.36, 1), background-color 180ms ease, border-color 180ms ease;
    }}
    @keyframes legalCardIn {{
      from {{ opacity: 0; transform: translate3d(0, 10px, 0); }}
      to {{ opacity: 1; transform: translate3d(0, 0, 0); }}
    }}

    .legal-list {{
      display: flex;
      flex-direction: column;
      gap: 12px;
      will-change: transform, opacity;
      transition: opacity 240ms ease, transform 280ms cubic-bezier(0.32, 0.72, 0, 1);
    }}
    .legal-list.swapping,
    .legal-hero-copy.swapping {{
      opacity: 0;
      transform: translate3d(0, 8px, 0);
      transition: opacity 110ms ease, transform 110ms ease;
    }}
    .legal-hero-copy {{
      will-change: transform, opacity;
      transition: opacity 240ms ease, transform 280ms cubic-bezier(0.32, 0.72, 0, 1);
    }}
    .legal-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 20px 22px;
      box-shadow: var(--shadow-card);
      animation: legalCardIn 320ms cubic-bezier(0.32, 0.72, 0, 1) both;
    }}
    .legal-card:nth-child(2) {{ animation-delay: 40ms; }}
    .legal-card:nth-child(3) {{ animation-delay: 80ms; }}
    .legal-card:nth-child(4) {{ animation-delay: 120ms; }}
    .legal-card-head {{
      display: flex;
      align-items: center;
      gap: 11px;
      margin-bottom: 10px;
    }}
    .legal-num {{
      display: inline-grid;
      place-items: center;
      min-width: 28px;
      height: 28px;
      padding: 0 7px;
      border-radius: 8px;
      background: var(--surface-2);
      border: 1px solid var(--border);
      color: var(--muted);
      font-family: var(--font-mono);
      font-size: 0.72rem;
      font-weight: 600;
      font-variant-numeric: tabular-nums slashed-zero;
      flex-shrink: 0;
    }}
    h2 {{
      font-size: 1rem;
      font-weight: 700;
      letter-spacing: -0.015em;
      line-height: 1.3;
      color: var(--text);
    }}
    .legal-card p {{
      font-size: 0.9rem;
      line-height: 1.68;
      color: var(--text-2);
      padding-left: 39px;
    }}

    footer {{
      margin-top: 28px;
      padding-top: 18px;
      border-top: 1px solid var(--border);
      font-size: 0.78rem;
      color: var(--muted);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }}
    .footer-links {{
      display: inline-flex;
      align-items: center;
      gap: 16px;
      flex-wrap: wrap;
    }}
    footer a {{
      color: var(--text-2);
      text-decoration: underline;
      text-underline-offset: 3px;
      text-decoration-color: var(--border-strong);
    }}
    @media (hover: hover) and (pointer: fine) {{
      footer a:hover {{
        color: var(--text);
        text-decoration-color: var(--text);
      }}
    }}

    @media (max-width: 600px) {{
      .topbar-inner {{ padding: 10px 14px; }}
      main {{ padding: 16px 14px calc(44px + env(safe-area-inset-bottom, 0px)); }}
      .legal-hero {{ padding: 20px 16px 18px; }}
      .legal-card {{ padding: 16px; }}
      .legal-card p {{ padding-left: 0; font-size: 0.88rem; }}
      .back-pill span.back-full {{ display: none; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      *, *::before, *::after {{ transition: none !important; animation: none !important; }}
    }}
  </style>
  <script>
    window.__DH_BUILD_ID__ = "{BUILD_ID}";
    (function(){{
      try {{
        var t = localStorage.getItem("dh_theme");
        var active = (t === "dark" || t === "light") ? t : "{default_theme}";
        var root = document.documentElement;
        var col = active === "dark" ? "{dark_surface}" : "{surface}";
        if (active === "dark") root.setAttribute("data-theme", "dark");
        root.style.colorScheme = active;
        var tc = document.getElementById("metaThemeColor");
        if (tc) tc.setAttribute("content", col);
      }} catch (e) {{}}
    }})();
  </script>
</head>
<body>
  <div id="iosTopSampler" aria-hidden="true"></div>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="/" aria-label="{site_name} ana sayfası">
        {brand_icon_html}
        <span class="brand-text">
          <span class="brand-title">{site_name}</span>
          <span class="brand-sub">Yasal Bilgiler</span>
        </span>
      </a>
      <div class="top-actions">
        <button class="icon-btn" id="legalThemeBtn" type="button" onclick="toggleLegalTheme()" aria-label="Açık / koyu tema değiştir" title="Tema değiştir">
          <span class="theme-ico-slot theme-ico-moon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg></span>
          <span class="theme-ico-slot theme-ico-sun"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg></span>
        </button>
        <a class="back-pill" href="/">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>
          <span>Ana Sayfa<span class="back-full">'ya Dön</span></span>
        </a>
      </div>
    </div>
  </header>
  <main>
    <article>
      <div class="legal-hero">
        <div class="legal-hero-copy" id="legalHeroCopy">
          <span class="legal-eyebrow" id="legalEyebrow">{eyebrow}</span>
          <h1 id="legalTitle">{title}</h1>
          <p class="sub" id="legalSub">{subtitle}</p>
        </div>
        <nav class="legal-tabs" aria-label="Yasal Sayfalar">
          <a class="legal-tab {priv_active}" data-path="/gizlilik" href="/gizlilik"{priv_aria}>Gizlilik &amp; Çerez Politikası</a>
          <a class="legal-tab {terms_active}" data-path="/kullanim-kosullari" href="/kullanim-kosullari"{terms_aria}>Kullanım Koşulları</a>
        </nav>
      </div>
      <div class="legal-list" id="legalList">
        {body_html}
      </div>
    </article>
    <footer role="contentinfo">
      <span>&copy; {site_name} — Bağımsız fiyat takip dizini</span>
      <span class="footer-links">
        <a href="/">Ana Sayfa</a>
        <a href="/gizlilik" data-legal-link="/gizlilik">Gizlilik &amp; Çerez Politikası</a>
        <a href="/kullanim-kosullari" data-legal-link="/kullanim-kosullari">Kullanım Koşulları</a>
      </span>
    </footer>
  </main>
  <script>
    window.__LEGAL_PAGES__ = {json.dumps({k: {**val, "sections": [{"num": _split_legal_heading(h, i)[0], "heading": _split_legal_heading(h, i)[1], "body": p} for i, (h, p) in enumerate(val["sections"], start=1)]} for k, val in LEGAL_PAGES_DATA.items()}, ensure_ascii=False)};
    window.__LEGAL_BASE_URL__ = "{base_url}";
    (function(){{
      var DARK_COL = "{dark_surface}";
      var LIGHT_COL = "{surface}";
      var prefersReduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      var isIOS = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      function escHtml(s) {{
        return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
      }}
      function syncTop(dark, deferScheme) {{
        var col = dark ? DARK_COL : LIGHT_COL;
        var root = document.documentElement;
        if (!deferScheme) root.style.colorScheme = dark ? "dark" : "light";
        root.style.backgroundColor = "";
        var sampler = document.getElementById("iosTopSampler");
        if (sampler) sampler.style.backgroundColor = "";
        var prev = document.getElementById("metaThemeColor");
        if (prev) prev.remove();
        var fresh = document.createElement("meta");
        fresh.name = "theme-color";
        fresh.id = "metaThemeColor";
        fresh.content = col;
        document.head.appendChild(fresh);
        var btn = document.getElementById("legalThemeBtn");
        if (btn) {{
          btn.title = dark ? "Açık temaya geç" : "Koyu temaya geç";
          btn.setAttribute("aria-label", dark ? "Açık temaya geç" : "Koyu temaya geç");
        }}
      }}
      syncTop(document.documentElement.getAttribute("data-theme") === "dark", false);
      var fadeTimer = null;
      window.toggleLegalTheme = function() {{
        var root = document.documentElement;
        var toDark = root.getAttribute("data-theme") !== "dark";
        var btn = document.getElementById("legalThemeBtn");
        var apply = function(deferScheme) {{
          if (toDark) root.setAttribute("data-theme", "dark");
          else root.removeAttribute("data-theme");
          try {{ localStorage.setItem("dh_theme", toDark ? "dark" : "light"); }} catch (e) {{}}
          syncTop(toDark, deferScheme);
        }};
        if (isIOS) {{
          clearTimeout(fadeTimer);
          if (!prefersReduced) root.classList.add("theme-fade");
          apply(true);
          void root.offsetHeight;
          fadeTimer = setTimeout(function() {{
            root.style.colorScheme = toDark ? "dark" : "light";
            root.classList.remove("theme-fade");
          }}, 240);
          return;
        }}
        syncTop(toDark, false);
        if (!prefersReduced && typeof document.startViewTransition === "function" && btn) {{
          var rect = btn.getBoundingClientRect();
          var x = rect.left + rect.width / 2;
          var y = rect.top + rect.height / 2;
          var maxR = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
          var vt = document.startViewTransition(function() {{
            root.classList.add("vt-snap");
            apply(false);
            void root.offsetHeight;
          }});
          vt.ready.then(function() {{
            root.classList.remove("vt-snap");
            document.documentElement.animate(
              {{ clipPath: ["circle(0px at " + x + "px " + y + "px)", "circle(" + Math.ceil(maxR) + "px at " + x + "px " + y + "px)"] }},
              {{ duration: 480, easing: "cubic-bezier(0.32, 0.72, 0, 1)", pseudoElement: "::view-transition-new(root)" }}
            );
          }}).catch(function() {{ root.classList.remove("vt-snap"); }});
          vt.finished.then(function() {{ root.classList.remove("vt-snap"); }}).catch(function() {{ root.classList.remove("vt-snap"); }});
          return;
        }}
        clearTimeout(fadeTimer);
        if (!prefersReduced) root.classList.add("theme-fade");
        apply(false);
        void root.offsetHeight;
        fadeTimer = setTimeout(function() {{ root.classList.remove("theme-fade"); }}, 250);
      }};

      // In-place SPA gliding pill switcher for Gizlilik <-> Kullanım Koşulları (zero page reload!)
      var tabsNav = document.querySelector(".legal-tabs");
      if (tabsNav) {{
        var pill = document.createElement("span");
        pill.className = "legal-glide-pill";
        pill.setAttribute("aria-hidden", "true");
        tabsNav.prepend(pill);
        tabsNav.classList.add("has-glide");

        function glideTo(tabEl, instant) {{
          if (!tabEl) return;
          var x = tabEl.offsetLeft;
          var w = tabEl.offsetWidth;
          var hadPos = pill.classList.contains("ready") && pill.dataset.gx !== undefined;
          if (hadPos && Math.abs(Number(pill.dataset.gx) - x) < 1 && Math.abs(Number(pill.dataset.gw) - w) < 1) return;
          var fromRect = (hadPos && !instant && !prefersReduced && typeof pill.animate === "function") ? pill.getBoundingClientRect() : null;
          if (pill._glideAnim) {{ try {{ pill._glideAnim.cancel(); }} catch (e) {{}} pill._glideAnim = null; }}
          pill.style.left = x + "px";
          pill.style.width = w + "px";
          pill.style.transform = "translate3d(0, 0, 0)";
          pill.dataset.gx = String(x);
          pill.dataset.gw = String(w);
          pill.classList.add("ready");
          if (fromRect && fromRect.width > 0) {{
            var toRect = pill.getBoundingClientRect();
            var dx = fromRect.left - toRect.left;
            var sx = toRect.width > 0 ? (fromRect.width / toRect.width) : 1;
            if (Math.abs(dx) > 1 || Math.abs(sx - 1) > 0.02) {{
              pill._glideAnim = pill.animate(
                [
                  {{ transform: "translate3d(" + dx.toFixed(1) + "px, 0, 0) scaleX(" + sx.toFixed(4) + ")" }},
                  {{ transform: "translate3d(0, 0, 0) scaleX(1)" }}
                ],
                {{ duration: 480, easing: "cubic-bezier(0.4, 0, 0.2, 1)", fill: "none" }}
              );
              pill._glideAnim.onfinish = function() {{ pill._glideAnim = null; }};
            }}
          }}
        }}

        var swapTimer = null;
        function switchLegalPage(targetPath, pushHist) {{
          var data = window.__LEGAL_PAGES__ && window.__LEGAL_PAGES__[targetPath];
          if (!data) return false;
          var targetTab = tabsNav.querySelector('.legal-tab[data-path="' + targetPath + '"]');
          if (!targetTab) return false;
          tabsNav.querySelectorAll(".legal-tab").forEach(function(t) {{
            var on = t === targetTab;
            t.classList.toggle("active", on);
            if (on) t.setAttribute("aria-current", "page");
            else t.removeAttribute("aria-current");
          }});
          glideTo(targetTab, false);
          var heroCopy = document.getElementById("legalHeroCopy");
          var listEl = document.getElementById("legalList");
          clearTimeout(swapTimer);
          if (!prefersReduced) {{
            if (heroCopy) heroCopy.classList.add("swapping");
            if (listEl) listEl.classList.add("swapping");
          }}
          if (pushHist && window.location.pathname !== targetPath) {{
            try {{ history.pushState({{ path: targetPath }}, "", targetPath); }} catch (e) {{}}
          }}
          document.title = data.meta_title;
          var canon = document.querySelector('link[rel="canonical"]');
          if (canon) canon.setAttribute("href", window.__LEGAL_BASE_URL__ + targetPath);
          var doSwap = function() {{
            var ey = document.getElementById("legalEyebrow");
            var tt = document.getElementById("legalTitle");
            var sb = document.getElementById("legalSub");
            if (ey) ey.textContent = data.eyebrow;
            if (tt) tt.textContent = data.title;
            if (sb) sb.textContent = data.subtitle;
            if (listEl) {{
              listEl.innerHTML = data.sections.map(function(s) {{
                return '<section class="legal-card"><div class="legal-card-head"><span class="legal-num">' + escHtml(s.num) + '</span><h2>' + escHtml(s.heading) + '</h2></div><p>' + escHtml(s.body) + '</p></section>';
              }}).join("");
            }}
            requestAnimationFrame(function() {{
              if (heroCopy) heroCopy.classList.remove("swapping");
              if (listEl) listEl.classList.remove("swapping");
            }});
          }};
          if (prefersReduced) doSwap();
          else swapTimer = setTimeout(doSwap, 115);
          return true;
        }}

        requestAnimationFrame(function() {{ glideTo(tabsNav.querySelector(".legal-tab.active"), true); }});
        document.querySelectorAll(".legal-tab, a[data-legal-link]").forEach(function(a) {{
          a.addEventListener("click", function(e) {{
            if (e.metaKey || e.ctrlKey || e.shiftKey) return;
            var p = a.getAttribute("data-path") || a.getAttribute("data-legal-link");
            if (!p) return;
            if (window.location.pathname === p) {{ e.preventDefault(); return; }}
            if (switchLegalPage(p, true)) {{
              e.preventDefault();
              if (window.scrollY > 120) window.scrollTo({{ top: 0, behavior: "smooth" }});
            }}
          }});
        }});
        window.addEventListener("popstate", function() {{
          switchLegalPage(window.location.pathname, false);
        }});
        window.addEventListener("resize", function() {{
          glideTo(tabsNav.querySelector(".legal-tab.active"), true);
        }}, {{ passive: true }});
      }}

      // Stiff pull-down resistance at scroll top (~18px max elastic)
      if (window.matchMedia && window.matchMedia("(pointer: coarse)").matches) {{
        var mainEl = document.querySelector("main");
        if (mainEl) {{
          var sy = null, sx = null, pulling = false, locked = false;
          document.addEventListener("touchstart", function(e) {{
            if (e.touches.length !== 1 || window.scrollY > 0 || (e.target.closest && e.target.closest(".legal-tabs"))) {{
              sy = null; pulling = false; return;
            }}
            sy = e.touches[0].clientY; sx = e.touches[0].clientX;
            pulling = false; locked = false; mainEl.style.transition = "";
          }}, {{ passive: true }});
          document.addEventListener("touchmove", function(e) {{
            if (sy === null || e.touches.length !== 1) return;
            var dy = e.touches[0].clientY - sy;
            var dx = e.touches[0].clientX - sx;
            if (!pulling && !locked) {{
              if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 6) {{ locked = true; return; }}
              if (dy > 6 && window.scrollY <= 0) pulling = true;
              else if (dy < -4) {{ locked = true; return; }}
            }}
            if (pulling && dy > 0 && window.scrollY <= 0) {{
              e.preventDefault();
              var damped = Math.min(18, 18 * (1 - Math.exp(-dy / 160)));
              mainEl.style.transform = "translate3d(0, " + damped.toFixed(1) + "px, 0)";
            }}
          }}, {{ passive: false }});
          var endPull = function() {{
            if (!pulling) {{ sy = null; return; }}
            pulling = false; sy = null;
            if (prefersReduced) {{ mainEl.style.transform = ""; return; }}
            mainEl.style.transition = "transform 280ms cubic-bezier(0.22, 1, 0.36, 1)";
            mainEl.style.transform = "translate3d(0, 0, 0)";
            setTimeout(function() {{ mainEl.style.transition = ""; mainEl.style.transform = ""; }}, 300);
          }};
          document.addEventListener("touchend", endPull, {{ passive: true }});
          document.addEventListener("touchcancel", endPull, {{ passive: true }});
        }}
      }}

      document.querySelectorAll('a[href="/"]').forEach(function(homeLink) {{
        homeLink.addEventListener("click", function(e) {{
          if (e.metaKey || e.ctrlKey || e.shiftKey || prefersReduced) return;
          e.preventDefault();
          var m = document.querySelector("main");
          if (m) m.classList.add("is-leaving");
          setTimeout(function() {{ window.location.href = "/"; }}, 190);
        }});
      }});

      // Auto-update checker for iOS Standalone PWA
      var lastChk = 0;
      function checkUpd() {{
        var now = Date.now();
        if (now - lastChk < 12000) return;
        lastChk = now;
        fetch("/api/version?_t=" + now, {{ cache: "no-store" }}).then(function(r) {{
          return r.ok ? r.json() : null;
        }}).then(function(d) {{
          if (d && d.build_id && d.build_id !== window.__DH_BUILD_ID__) {{
            if (sessionStorage.getItem("dh_reloaded_for") === d.build_id) return;
            sessionStorage.setItem("dh_reloaded_for", d.build_id);
            window.location.reload();
          }}
        }}).catch(function() {{}});
      }}
      document.addEventListener("visibilitychange", function() {{
        if (document.visibilityState === "visible") checkUpd();
      }});
      window.addEventListener("pageshow", function(e) {{ if (e.persisted) checkUpd(); }});
    }})();
  </script>
</body>
</html>"""
        return HTMLResponse(
            content=page_html,
            headers={
                "Cache-Control": "no-cache, must-revalidate",
                "Pragma": "no-cache",
            },
        )

    @app.get("/gizlilik", response_class=HTMLResponse)
    def privacy_page():
        d = LEGAL_PAGES_DATA["/gizlilik"]
        return _render_legal_page(
            d["title"],
            d["subtitle"],
            d["sections"],
            path="/gizlilik",
            meta_title=d["meta_title"],
            meta_description=d["meta_description"],
        )

    @app.get("/kullanim-kosullari", response_class=HTMLResponse)
    def terms_page():
        d = LEGAL_PAGES_DATA["/kullanim-kosullari"]
        return _render_legal_page(
            d["title"],
            d["subtitle"],
            d["sections"],
            path="/kullanim-kosullari",
            meta_title=d["meta_title"],
            meta_description=d["meta_description"],
        )

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots_txt():
        base_url = _public_base_url()
        body = f"{ROBOTS_TXT}\nSitemap: {base_url}/sitemap.xml\n"
        return PlainTextResponse(
            body,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/sitemap.xml")
    def sitemap_xml() -> Response:
        base_url = _public_base_url()
        lastmod = date.today().isoformat()
        entries = [
            ("/", "hourly", "1.0"),
            ("/gizlilik", "monthly", "0.3"),
            ("/kullanim-kosullari", "monthly", "0.3"),
        ]
        url_nodes = "".join(
            f"  <url>\n"
            f"    <loc>{base_url}{path}</loc>\n"
            f"    <lastmod>{lastmod}</lastmod>\n"
            f"    <changefreq>{freq}</changefreq>\n"
            f"    <priority>{prio}</priority>\n"
            f"  </url>\n"
            for path, freq, prio in entries
        )
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{url_nodes}"
            "</urlset>\n"
        )
        return Response(
            content=xml,
            media_type="application/xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600, stale-while-revalidate=86400"},
        )

    @app.get("/.well-known/security.txt", response_class=PlainTextResponse)
    def security_txt():
        return PlainTextResponse(
            SECURITY_TXT,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        return {"ok": True, "build_id": BUILD_ID}

    @app.get("/api/version")
    def api_version() -> JSONResponse:
        return JSONResponse(
            content={"build_id": BUILD_ID},
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    @app.get("/api/auth/status")
    def api_auth_status(request: Request) -> dict[str, Any]:
        return {
            "auth_required": auth_required,
            "authenticated": _is_authenticated(request, raw_pw),
        }

    @app.post("/api/auth/login")
    def api_auth_login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
        if not auth_required:
            return {"ok": True, "authenticated": True}
        if not verify_secret(payload.password.strip(), raw_pw):
            log_security_event("auth_failed", request)
            raise HTTPException(status_code=401, detail="Şifre hatalı")
        token = create_signed_token(raw_pw, AUTH_TOKEN_PURPOSE, AUTH_COOKIE_MAX_AGE)
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=token,
            max_age=AUTH_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            path="/",
        )
        return {"ok": True, "authenticated": True}

    @app.post("/api/auth/logout")
    def api_auth_logout(request: Request, response: Response) -> dict[str, Any]:
        response.delete_cookie(
            key=AUTH_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
        )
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
        base_url = _public_base_url()
        raw_site_name = cfg.get("site_name") or "Deal Hunter"
        name = _html.escape(raw_site_name, quote=True)
        html = html_path.read_text(encoding="utf-8")
        html = html.replace("<!--GOOGLE_SITE_VERIFICATION-->", _google_verification_meta())
        if base_url != DEFAULT_PUBLIC_BASE_URL:
            html = html.replace(DEFAULT_PUBLIC_BASE_URL, base_url)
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
            f'id="metaThemeColor" content="{dark_surface if default_theme == "dark" else surface}"',
        )
        html = html.replace(
            'id="metaAppTitle" content="Deal Hunter"',
            f'id="metaAppTitle" content="{name}"',
        )
        html = html.replace(
            '<div class="brand-title">Deal Hunter</div>',
            f'<div class="brand-title">{name}</div>',
        )
        jsonld_tag = _build_home_jsonld(base_url, raw_site_name)
        ssr_vars = (
            f'{jsonld_tag}\n'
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
            f'<script>window.__DH_BUILD_ID__="{BUILD_ID}";(function(){{try{{var t=localStorage.getItem("dh_theme");'
            f'var active=(t==="dark"||t==="light")?t:"{default_theme}";'
            f'var tc=document.getElementById("metaThemeColor");'
            f'if(active==="dark"){{document.documentElement.setAttribute("data-theme","dark");'
            f'if(tc)tc.setAttribute("content","{dark_surface}");}}'
            f'else if(tc){{tc.setAttribute("content","{surface}");}}'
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
        return HTMLResponse(
            content=html,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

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
            "authenticated": _is_admin_request(request, raw_admin_key, is_cloud),
        }

    @app.post("/api/admin/login")
    def api_admin_login(payload: LoginPayload, request: Request, response: Response) -> dict[str, Any]:
        if not is_cloud and not raw_admin_key:
            return {"ok": True, "authenticated": True}
        if not raw_admin_key:
            log_security_event("admin_unconfigured", request)
            raise HTTPException(status_code=403, detail="Yönetici anahtarı tanımlı değil.")
        if not verify_secret(payload.password.strip(), raw_admin_key):
            log_security_event("admin_auth_failed", request)
            raise HTTPException(status_code=401, detail="Yönetici şifresi hatalı.")
        token = create_signed_token(raw_admin_key, ADMIN_TOKEN_PURPOSE, ADMIN_COOKIE_MAX_AGE)
        response.set_cookie(
            key=ADMIN_COOKIE_NAME,
            value=token,
            max_age=ADMIN_COOKIE_MAX_AGE,
            httponly=True,
            samesite="strict",
            secure=is_https_request(request),
            path="/",
        )
        return {"ok": True, "authenticated": True}

    @app.post("/api/admin/logout")
    def api_admin_logout(request: Request, response: Response) -> dict[str, Any]:
        response.delete_cookie(
            key=ADMIN_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="strict",
            secure=is_https_request(request),
        )
        return {"ok": True}

    @app.post("/api/admin/site-config")
    def api_admin_update_config(payload: SiteConfigPayload, request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, is_cloud):
            log_security_event("admin_forbidden", request)
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        updates = {k: v for k, v in payload.model_dump().items() if v is not None}
        return {"ok": True, "config": cfg_store.update_config(updates)}

    @app.post("/api/admin/site-config/reset")
    def api_admin_reset_config(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, is_cloud):
            log_security_event("admin_forbidden", request)
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        return {"ok": True, "config": cfg_store.reset_all()}

    @app.post("/api/admin/logo")
    async def api_admin_upload_logo(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, is_cloud):
            log_security_event("admin_forbidden", request)
            raise HTTPException(status_code=403, detail="Yönetici yetkisi gerekli.")
        raw = await request.body()
        if len(raw) > MAX_LOGO_BYTES:
            log_security_event("payload_too_large", request, detail=f"logo={len(raw)}")
            raise HTTPException(status_code=413, detail="Logo dosyası en fazla 15 MB olabilir.")
        try:
            cfg = cfg_store.save_logo(raw)
        except ValueError as exc:
            log_security_event("invalid_upload", request, detail=str(exc))
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "config": cfg}

    @app.delete("/api/admin/logo")
    def api_admin_delete_logo(request: Request) -> dict[str, Any]:
        if not _is_admin_request(request, raw_admin_key, is_cloud):
            log_security_event("admin_forbidden", request)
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
    def api_img_proxy(request: Request, url: str = Query(..., max_length=2048)) -> Response:
        import urllib.request

        target = url.strip()
        if not is_safe_public_url(target) or not eng.has_image_url(target):
            log_security_event("ssrf_blocked", request, detail=target[:120])
            raise HTTPException(status_code=403, detail="İzin verilmeyen görsel adresi.")

        cached = img_proxy_cache.get(target)
        if cached is not None:
            data, ctype = cached
            return Response(
                content=data,
                media_type=ctype,
                headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
            )

        max_img_bytes = 2 * 1024 * 1024
        last_exc: Exception | None = None
        data: bytes = b""
        ctype = ""
        for attempt in range(2):
            try:
                if img_http_client is not None:
                    current_url = target
                    for _hop in range(3):
                        with img_http_client.stream("GET", current_url) as resp:
                            if resp.status_code in {301, 302, 303, 307, 308}:
                                loc = resp.headers.get("location") or ""
                                next_url = urljoin(current_url, loc)
                                if not is_safe_public_url(next_url):
                                    log_security_event("ssrf_redirect_blocked", request, detail=next_url[:120])
                                    raise HTTPException(status_code=403, detail="Güvensiz yönlendirme engellendi.")
                                current_url = next_url
                                continue
                            if resp.status_code != 200:
                                raise RuntimeError(f"HTTP {resp.status_code}")
                            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                            if ctype not in ALLOWED_PROXY_IMAGE_TYPES:
                                raise HTTPException(status_code=502, detail="Görsel türü desteklenmiyor.")
                            chunks = bytearray()
                            for chunk in resp.iter_bytes():
                                chunks.extend(chunk)
                                if len(chunks) > max_img_bytes:
                                    raise HTTPException(status_code=502, detail="Görsel boyutu geçersiz.")
                            data = bytes(chunks)
                            break
                    else:
                        raise HTTPException(status_code=502, detail="Çok fazla yönlendirme.")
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
                        if not is_safe_public_url(resp.geturl()):
                            log_security_event("ssrf_redirect_blocked", request, detail=resp.geturl()[:120])
                            raise HTTPException(status_code=403, detail="Güvensiz yönlendirme engellendi.")
                        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                        if ctype not in ALLOWED_PROXY_IMAGE_TYPES:
                            raise HTTPException(status_code=502, detail="Görsel türü desteklenmiyor.")
                        data = resp.read(max_img_bytes + 1)
                if not data or len(data) > max_img_bytes:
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
        sync_in_prog = bool(getattr(eng, "sync_in_progress", False))
        cache_key = ("meta", round(float(getattr(eng, "_last_reload_at", 0.0)), 3), cfg_sig, sync_in_prog)

        def _compute():
            meta = eng.get_meta()
            meta["icons"] = _discover_icons()
            meta["watchlist_mode"] = "localstorage" if is_cloud else "server"
            meta["auth_required"] = auth_required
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

    @app.get("/api/suggest")
    def api_suggest(
        request: Request,
        q: str = Query(default="", max_length=120),
        domain: str = Query(default="all", max_length=32),
        limit: int = Query(default=8, ge=1, le=12),
    ) -> Response:
        eng.reload_if_changed()
        cache_key = (
            "suggest",
            round(float(getattr(eng, "_last_reload_at", 0.0)), 3),
            q.strip().lower(),
            domain.strip().lower(),
            limit,
        )
        return _cached_json_response(
            request,
            cache_key,
            lambda: eng.suggest(q=q, domain=domain, limit=limit),
            max_age=30,
            swr=120,
        )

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
        ssd_type: str = Query(default="", max_length=200),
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
            "ssd_type": ssd_type,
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
        if is_cloud and not _is_admin_request(request, raw_admin_key, is_cloud):
            log_security_event("admin_forbidden", request)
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
