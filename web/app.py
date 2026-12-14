"""FastAPI web server for Deal Hunter Search Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import hmac
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from web.engine import SearchEngine

STATIC_DIR = Path(__file__).resolve().parent / "static"
ICONS_DIR = STATIC_DIR / "icons"
ALLOWED_ICON_EXTS = {".png", ".webp", ".svg"}
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
AUTH_COOKIE_NAME = "dh_session"
AUTH_COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 days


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


class LoginPayload(BaseModel):
    password: str = ""


class WatchlistLookupEntry(BaseModel):
    product_key: str | None = None
    site: str
    external_id: str
    title: str = ""
    url: str = ""
    image_url: str | None = None
    target_price: float | None = Field(default=None, ge=0)
    added_at: str = ""


class WatchlistLookupPayload(BaseModel):
    items: list[WatchlistLookupEntry] = Field(default_factory=list)


def _discover_icons() -> dict[str, str]:
    """Return {slug: '/static/icons/<file>?v=<mtime>'} for installed custom icons."""
    if not ICONS_DIR.exists():
        return {}
    found: dict[str, str] = {}
    for path in sorted(ICONS_DIR.iterdir()):
        if path.is_file() and path.suffix.lower() in ALLOWED_ICON_EXTS:
            # Prefer webp > png > svg if multiple exist for same slug
            slug = path.stem.lower()
            version = int(path.stat().st_mtime)
            found[slug] = f"/static/icons/{path.name}?v={version}"
    return found


class WatchlistPayload(BaseModel):
    site: str
    external_id: str
    title: str
    url: str
    image_url: str | None = None
    target_price: float | None = Field(default=None, ge=0)


def create_app(
    engine: SearchEngine | None = None,
    enable_background_sync: bool = True,
    app_password: str | None = None,
    cloud_mode: bool | None = None,
) -> FastAPI:
    eng = engine or SearchEngine()
    raw_pw = (
        app_password
        if app_password is not None
        else os.environ.get("APP_PASSWORD", "")
    ).strip()
    expected_token = _make_auth_token(raw_pw) if raw_pw else None
    is_cloud = _is_cloud_mode() if cloud_mode is None else bool(cloud_mode)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if enable_background_sync:
            eng.start_background_sync()
        try:
            yield
        finally:
            eng.stop_background_sync()

    app = FastAPI(title="Deal Hunter Arama Motoru", lifespan=lifespan)
    app.state.engine = eng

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
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=expected_token,
            max_age=AUTH_COOKIE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=is_https,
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
        return FileResponse(html_path)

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
        return meta

    @app.get("/api/recommend-pc")
    def api_recommend_pc(
        budget: float = Query(default=60000, ge=5000, le=2_000_000),
        profile: str = Query(default="balanced"),
        flex_pct: float = Query(default=0.0, ge=0.0, le=10.0),
        top_n: int = Query(default=3, ge=1, le=5),
        cpu_brand: str = Query(default="any"),
        gpu_brand: str = Query(default="any"),
        locked: str = Query(default=""),
    ) -> dict[str, Any]:
        from web.pc_recommender import recommend_pcs

        eng.reload_if_changed()
        with eng._index_lock:
            snapshot = list(eng._products)
        locked_keys = [k.strip() for k in locked.split(",") if k.strip()] if locked else []
        return recommend_pcs(
            products=snapshot,
            budget=budget,
            profile=profile,
            flex_pct=flex_pct,
            top_n=top_n,
            cpu_brand=cpu_brand,
            gpu_brand=gpu_brand,
            locked_keys=locked_keys,
        )

    @app.get("/api/pc-parts")
    def api_pc_parts(
        q: str = Query(default=""),
        category: str = Query(default=""),
        limit: int = Query(default=16, ge=1, le=50),
    ) -> dict[str, Any]:
        from web.pc_recommender import search_pc_parts

        eng.reload_if_changed()
        with eng._index_lock:
            snapshot = list(eng._products)
        return {"items": search_pc_parts(snapshot, q=q, category=category, limit=limit)}

    @app.get("/api/search")
    def api_search(
        q: str = Query(default=""),
        domain: str = Query(default="all"),
        site: str = Query(default=""),
        category: str = Query(default=""),
        gender: str = Query(default="all"),
        min_price: float | None = Query(default=None, ge=0),
        max_price: float | None = Query(default=None, ge=0),
        in_stock_only: bool = Query(default=True),
        deals_only: bool = Query(default=False),
        hide_fake_deals: bool = Query(default=False),
        atl_only: bool = Query(default=False),
        genuine_only: bool = Query(default=False),
        sort: str = Query(default="price_asc"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=48, ge=1, le=200),
        product_type: str = Query(default=""),
        vram: str = Query(default=""),
        gpu_model: str = Query(default=""),
        gpu_brand: str = Query(default=""),
        ram: str = Query(default=""),
        cpu_family: str = Query(default=""),
        ssd: str = Query(default=""),
        ddr: str = Query(default=""),
        socket: str = Query(default=""),
        psu_watt: str = Query(default=""),
        case_form: str = Query(default=""),
        brand: str = Query(default=""),
        refresh_rate: str = Query(default=""),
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
            k: [v.strip() for v in raw.split(",") if v.strip()]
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
        site: str = Query(...),
        external_id: str = Query(...),
    ) -> dict[str, Any]:
        data = eng.get_price_history(site=site, external_id=external_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Ürün bulunamadı")
        return data

    @app.get("/api/watchlist")
    def api_watchlist_list() -> dict[str, Any]:
        items = eng.get_watchlist_enriched()
        return {"items": items, "total": len(items)}

    @app.post("/api/watchlist/lookup")
    def api_watchlist_lookup(payload: WatchlistLookupPayload) -> dict[str, Any]:
        raw_entries = [entry.model_dump() for entry in payload.items]
        items = eng.enrich_watchlist_entries(raw_entries)
        return {"items": items, "total": len(items)}

    @app.post("/api/watchlist")
    def api_watchlist_upsert(payload: WatchlistPayload) -> dict[str, Any]:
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
        site: str = Query(...),
        external_id: str = Query(...),
    ) -> dict[str, Any]:
        pkey = f"{site.lower()}::{external_id}"
        removed = eng.watchlist.remove(pkey)
        return {"ok": removed, "product_key": pkey}

    @app.post("/api/sync")
    def api_sync() -> dict[str, Any]:
        return eng.sync_github_db()

    return app


def run_server(host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    bind_host = host or os.environ.get("HOST") or DEFAULT_HOST
    bind_port = int(port or os.environ.get("PORT") or DEFAULT_PORT)
    app = create_app(enable_background_sync=True)
    uvicorn.run(app, host=bind_host, port=bind_port, log_config=None, access_log=False)


if __name__ == "__main__":
    run_server()
