"""FastAPI web server for Deal Hunter Search Engine."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from web.engine import SearchEngine

STATIC_DIR = Path(__file__).resolve().parent / "static"
ICONS_DIR = STATIC_DIR / "icons"
ALLOWED_ICON_EXTS = {".png", ".webp", ".svg"}
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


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
) -> FastAPI:
    eng = engine or SearchEngine()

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
        return meta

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


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    import uvicorn

    app = create_app(enable_background_sync=True)
    uvicorn.run(app, host=host, port=port, log_config=None, access_log=False)


if __name__ == "__main__":
    run_server()
