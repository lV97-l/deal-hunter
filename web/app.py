"""FastAPI web server for Deal Hunter Search Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import hmac
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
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

logger = logging.getLogger("deal_hunter.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
ICONS_DIR = STATIC_DIR / "icons"
ALLOWED_ICON_EXTS = {".png", ".webp", ".svg"}
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
AUTH_COOKIE_NAME = "dh_session"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 days

ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /api/\n"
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


def _is_authenticated(request: Request, expected_token: str | None) -> bool:
    if not expected_token:
        return True
    cookie = request.cookies.get(AUTH_COOKIE_NAME, "")
    return bool(cookie) and hmac.compare_digest(cookie, expected_token)


def _is_cloud_mode() -> bool:
    return os.environ.get("CLOUD_MODE", "").strip().lower() in {"1", "true", "yes"}


def _rate_limit_rule(path: str) -> tuple[str, int, float] | None:
    """Return (bucket_name, max_requests, window_seconds) for an API path."""
    if path == "/api/auth/login":
        return ("auth_login", 5, 60.0)
    if path == "/api/sync":
        return ("sync", 5, 60.0)
    if path == "/api/recommend-pc":
        return ("recommend_pc", 15, 60.0)
    if path in {
        "/api/search",
        "/api/pc-parts",
        "/api/product/history",
        "/api/watchlist/lookup",
    }:
        return ("api_read", 90, 60.0)
    return None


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
) -> FastAPI:
    eng = engine or SearchEngine()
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

    rate_limiter = SlidingWindowRateLimiter(max_keys=10_000)
    recommend_cache = TTLCache(max_entries=256, ttl_sec=45.0)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_background_sync:
            eng.start_background_sync()
        try:
            yield
        finally:
            eng.stop_background_sync()

    app = FastAPI(
        title="Deal Hunter Arama Motoru",
        lifespan=lifespan,
        docs_url=None if is_cloud else "/docs",
        redoc_url=None if is_cloud else "/redoc",
        openapi_url=None if is_cloud else "/openapi.json",
    )
    app.state.engine = eng
    app.state.rate_limiter = rate_limiter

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
                and path != "/api/health"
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
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > MAX_JSON_BODY_BYTES:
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
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/.well-known/security.txt", response_class=PlainTextResponse)
    def security_txt():
        return PlainTextResponse(
            SECURITY_TXT,
            headers={"Cache-Control": "public, max-age=86400"},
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
        return FileResponse(html_path, headers={"Cache-Control": "no-cache"})

    @app.get("/static/icons/{filename}")
    def serve_icon(filename: str):
        safe_name = Path(filename).name
        if safe_name != filename or Path(safe_name).suffix.lower() not in ALLOWED_ICON_EXTS:
            raise HTTPException(status_code=404, detail="İkon bulunamadı")
        icon_path = ICONS_DIR / safe_name
        if not icon_path.is_file():
            raise HTTPException(status_code=404, detail="İkon bulunamadı")
        return FileResponse(icon_path, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/meta")
    def api_meta() -> dict[str, Any]:
        meta = eng.get_meta()
        meta["icons"] = _discover_icons()
        meta["watchlist_mode"] = "localstorage" if is_cloud else "server"
        meta["auth_required"] = bool(expected_token)
        meta["can_sync"] = not is_cloud
        return meta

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
    ) -> dict[str, Any]:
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
        return eng.search(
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
        )

    @app.get("/api/product/history")
    def api_product_history(
        site: str = Query(..., max_length=64),
        external_id: str = Query(..., max_length=128),
    ) -> dict[str, Any]:
        data = eng.get_price_history(site=site, external_id=external_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı")
        return data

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
        if is_cloud:
            provided = (request.headers.get("x-admin-key") or "").strip()
            if not raw_admin_key or not provided or not hmac.compare_digest(provided, raw_admin_key):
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
