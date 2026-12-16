"""Persistent Site Appearance & Logo Config Store (GCS + Local Fallback).

Stores admin-editable appearance settings (site name, subtitle, theme colors,
card radius) and custom uploaded logo + auto-generated PWA icons (180/192/512).
Persists to Google Cloud Storage when GCS_BUCKET is configured, or to local
`data/` directory during local development / tests.
"""

from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from PIL import Image

logger = logging.getLogger("deal_hunter.site_config")

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_LOGO_BYTES = 15 * 1024 * 1024  # 15 MB (supports 2K/4K Nano Banana PNGs)
MAX_IMAGE_DIM = 8192
MAX_IMAGE_PIXELS = 40_000_000  # ~6324x6324 cap to prevent decompression bomb OOM
ALLOWED_UPLOAD_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})
ALLOWED_ASSET_NAMES = {"logo.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png"}

DEFAULT_SITE_CONFIG: dict[str, Any] = {
    "site_name": "Deal Hunter",
    "site_subtitle": "",
    "default_theme": "light",
    # Warm Editorial Light Mode (default — off-white stone + deep charcoal)
    "bg_color": "#f8f7f4",
    "surface_color": "#ffffff",
    "accent_color": "#141413",
    "text_color": "#141413",
    "muted_color": "#6b6a65",
    # Warm Charcoal Dark Mode
    "dark_bg_color": "#111110",
    "dark_surface_color": "#1a1917",
    "dark_accent_color": "#f5f4f0",
    "dark_text_color": "#f5f4f0",
    "dark_muted_color": "#9c9990",
    "card_radius": 12,
    "logo_size": 42,
    "logo_zoom": 100,
    "pwa_logo_scale": 81,
    "has_custom_logo": False,
    "logo_version": 1,
}


def _hex_to_rgba(hex_color: str) -> tuple[int, int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)


def sanitize_site_config(raw: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_SITE_CONFIG)
    if base:
        cfg.update(base)

    if "site_name" in raw and isinstance(raw["site_name"], str):
        name = raw["site_name"].strip()[:40]
        cfg["site_name"] = name or DEFAULT_SITE_CONFIG["site_name"]

    if "site_subtitle" in raw and isinstance(raw["site_subtitle"], str):
        cfg["site_subtitle"] = raw["site_subtitle"].strip()[:80]

    if "default_theme" in raw and isinstance(raw["default_theme"], str):
        dt = raw["default_theme"].strip().lower()
        if dt in ("light", "dark"):
            cfg["default_theme"] = dt

    for key in (
        "bg_color",
        "surface_color",
        "accent_color",
        "text_color",
        "muted_color",
        "dark_bg_color",
        "dark_surface_color",
        "dark_accent_color",
        "dark_text_color",
        "dark_muted_color",
    ):
        val = raw.get(key)
        if isinstance(val, str) and HEX_COLOR_RE.match(val.strip()):
            cfg[key] = val.strip().lower()

    if "card_radius" in raw:
        try:
            rad = int(raw["card_radius"])
            cfg["card_radius"] = max(4, min(24, rad))
        except (TypeError, ValueError):
            pass

    if "logo_size" in raw:
        try:
            sz = int(raw["logo_size"])
            cfg["logo_size"] = max(28, min(80, sz))
        except (TypeError, ValueError):
            pass

    if "logo_zoom" in raw:
        try:
            zm = int(raw["logo_zoom"])
            cfg["logo_zoom"] = max(100, min(200, zm))
        except (TypeError, ValueError):
            pass

    if "pwa_logo_scale" in raw:
        try:
            sc = int(raw["pwa_logo_scale"])
            cfg["pwa_logo_scale"] = max(55, min(200, sc))
        except (TypeError, ValueError):
            pass

    if "has_custom_logo" in raw:
        cfg["has_custom_logo"] = bool(raw["has_custom_logo"])
    if "logo_version" in raw:
        try:
            cfg["logo_version"] = max(1, int(raw["logo_version"]))
        except (TypeError, ValueError):
            pass

    return cfg


def _trim_transparent(im: Image.Image) -> Image.Image:
    """Trim transparent margins while ignoring faint alpha<=12 edge specks."""
    alpha = im.getchannel("A")
    mask = alpha.point(lambda a: 255 if a > 12 else 0)
    bbox = mask.getbbox() or im.getbbox()
    return im.crop(bbox) if bbox else im


def build_logo_variants(
    raw_bytes: bytes,
    bg_color: str = "#09090b",
    pwa_logo_scale: int = 78,
) -> dict[str, bytes]:
    """Validate uploaded image and generate logo.png + opaque PWA Home Screen icons."""
    if not raw_bytes or len(raw_bytes) > MAX_LOGO_BYTES:
        raise ValueError("Logo dosyası boş veya 15 MB sınırını aşıyor.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            fmt = (src.format or "").upper()
            if fmt not in ALLOWED_UPLOAD_FORMATS:
                raise ValueError("Sadece PNG, JPG veya WEBP görsel yüklenebilir.")
            if src.width <= 0 or src.height <= 0 or src.width > MAX_IMAGE_DIM or src.height > MAX_IMAGE_DIM:
                raise ValueError("Görsel boyutu en fazla 8192×8192 piksel olabilir.")
            if src.width * src.height > MAX_IMAGE_PIXELS:
                raise ValueError("Görsel piksel sayısı güvenlik sınırını aşıyor.")
            im = src.convert("RGBA")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Geçerli bir PNG, WEBP veya JPG görsel yükleyin.") from exc

    im = _trim_transparent(im)

    out: dict[str, bytes] = {}

    # 1. Main site logo (RGBA, max 512x512)
    logo_im = im.copy()
    logo_im.thumbnail((512, 512), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    logo_im.save(buf, format="PNG", optimize=True)
    out["logo.png"] = buf.getvalue()

    # 2. Opaque PWA icons (180, 192, 512) with 55%..200% center-zoom support
    bg_rgba = _hex_to_rgba(bg_color if HEX_COLOR_RE.match(bg_color) else "#09090b")
    scale_ratio = max(55, min(200, int(pwa_logo_scale))) / 100.0
    aspect = im.width / max(1, im.height)
    for fname, size in (
        ("apple-touch-icon.png", 180),
        ("icon-192.png", 192),
        ("icon-512.png", 512),
    ):
        canvas = Image.new("RGBA", (size, size), bg_rgba)
        target_max = max(16, int(round(size * scale_ratio)))
        if im.width >= im.height:
            new_w = target_max
            new_h = max(1, int(round(target_max / aspect)))
        else:
            new_h = target_max
            new_w = max(1, int(round(target_max * aspect)))
        resized = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
        x = (size - new_w) // 2
        y = (size - new_h) // 2
        canvas.paste(resized, (x, y), resized)
        pbuf = io.BytesIO()
        canvas.convert("RGB").save(pbuf, format="PNG", optimize=True)
        out[fname] = pbuf.getvalue()

    return out


class SiteConfigStore:
    """Thread-safe site theme & logo store backed by GCS or local directory."""

    def __init__(
        self,
        local_dir: Path | None = None,
        gcs_bucket: str | None = None,
        cache_ttl: float = 30.0,
    ) -> None:
        self._local_dir = local_dir or (Path(__file__).resolve().parent.parent / "data" / "site_assets")
        self._bucket_name = (
            gcs_bucket if gcs_bucket is not None else os.environ.get("GCS_BUCKET", "")
        ).strip()
        self._cache_ttl = max(1.0, float(cache_ttl))
        self._lock = threading.Lock()
        self._config_cache: tuple[float, dict[str, Any]] | None = None
        self._asset_cache: dict[str, tuple[float, bytes | None]] = {}
        self._gcs_bucket_obj: Any = None

    def _get_gcs_bucket(self) -> Any | None:
        if not self._bucket_name:
            return None
        if self._gcs_bucket_obj is not None:
            return self._gcs_bucket_obj
        try:
            from google.cloud import storage  # type: ignore

            client = storage.Client()
            self._gcs_bucket_obj = client.bucket(self._bucket_name)
            return self._gcs_bucket_obj
        except Exception as exc:
            logger.warning("GCS client init failed (%s); falling back to local storage", exc)
            return None

    def _read_blob(self, name: str) -> bytes | None:
        bucket = self._get_gcs_bucket()
        if bucket is not None:
            try:
                blob = bucket.blob(name)
                if not blob.exists():
                    return None
                return blob.download_as_bytes()
            except Exception as exc:
                logger.warning("GCS read failed for %s: %s", name, exc)
                return None

        path = self._local_dir / name
        if path.is_file():
            return path.read_bytes()
        return None

    def _write_blob(self, name: str, data: bytes, content_type: str) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is not None:
            blob = bucket.blob(name)
            blob.upload_from_string(data, content_type=content_type)
            return

        self._local_dir.mkdir(parents=True, exist_ok=True)
        (self._local_dir / name).write_bytes(data)

    def _delete_blob(self, name: str) -> None:
        bucket = self._get_gcs_bucket()
        if bucket is not None:
            try:
                blob = bucket.blob(name)
                if blob.exists():
                    blob.delete()
            except Exception as exc:
                logger.warning("GCS delete failed for %s: %s", name, exc)
            return

        path = self._local_dir / name
        if path.exists():
            path.unlink(missing_ok=True)

    def get_config(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if self._config_cache and now < self._config_cache[0]:
                return dict(self._config_cache[1])

        raw_bytes = self._read_blob("site_config.json")
        if raw_bytes:
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                cfg = sanitize_site_config(parsed)
            except Exception:
                cfg = dict(DEFAULT_SITE_CONFIG)
        else:
            cfg = dict(DEFAULT_SITE_CONFIG)

        with self._lock:
            self._config_cache = (now + self._cache_ttl, cfg)
        return dict(cfg)

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.get_config()
        merged = sanitize_site_config(updates, base=current)

        # Regenerate PWA icons automatically if scale or bg_color changed
        pwa_changed = (
            merged.get("pwa_logo_scale") != current.get("pwa_logo_scale")
            or merged.get("bg_color") != current.get("bg_color")
        )
        if pwa_changed:
            source_logo = self._read_blob("logo.png") if merged.get("has_custom_logo") else None
            if not source_logo:
                default_logo = Path(__file__).resolve().parent / "static" / "icons" / "logo.png"
                if default_logo.is_file():
                    source_logo = default_logo.read_bytes()
            if source_logo:
                try:
                    variants = build_logo_variants(
                        source_logo,
                        bg_color=merged.get("bg_color", "#09090b"),
                        pwa_logo_scale=int(merged.get("pwa_logo_scale", 78)),
                    )
                    to_save = (
                        ("logo.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png")
                        if merged.get("has_custom_logo")
                        else ("apple-touch-icon.png", "icon-192.png", "icon-512.png")
                    )
                    for fname in to_save:
                        self._write_blob(fname, variants[fname], "image/png")
                    merged["logo_version"] = int(time.time())
                    with self._lock:
                        now = time.monotonic()
                        for fname in to_save:
                            self._asset_cache[fname] = (now + self._cache_ttl, variants[fname])
                except Exception as exc:
                    logger.warning("PWA icon regeneration skipped: %s", exc)

        payload = json.dumps(merged, ensure_ascii=False, indent=2).encode("utf-8")
        self._write_blob("site_config.json", payload, "application/json")
        with self._lock:
            self._config_cache = (time.monotonic() + self._cache_ttl, merged)
        return dict(merged)

    def save_logo(self, raw_bytes: bytes) -> dict[str, Any]:
        current = self.get_config()
        variants = build_logo_variants(
            raw_bytes,
            bg_color=current.get("bg_color", "#09090b"),
            pwa_logo_scale=int(current.get("pwa_logo_scale", 78)),
        )
        for fname, png_bytes in variants.items():
            self._write_blob(fname, png_bytes, "image/png")

        version = int(time.time())
        updated = self.update_config({"has_custom_logo": True, "logo_version": version})
        with self._lock:
            now = time.monotonic()
            for fname, png_bytes in variants.items():
                self._asset_cache[fname] = (now + self._cache_ttl, png_bytes)
        return updated

    def delete_logo(self) -> dict[str, Any]:
        for fname in ALLOWED_ASSET_NAMES:
            self._delete_blob(fname)
        updated = self.update_config({"has_custom_logo": False, "logo_version": int(time.time())})
        with self._lock:
            self._asset_cache.clear()
        return updated

    def reset_all(self) -> dict[str, Any]:
        for fname in ALLOWED_ASSET_NAMES:
            self._delete_blob(fname)
        fresh = dict(DEFAULT_SITE_CONFIG)
        fresh["logo_version"] = int(time.time())
        payload = json.dumps(fresh, ensure_ascii=False, indent=2).encode("utf-8")
        self._write_blob("site_config.json", payload, "application/json")
        with self._lock:
            self._config_cache = (time.monotonic() + self._cache_ttl, fresh)
            self._asset_cache.clear()
        return dict(fresh)

    def get_asset(self, filename: str) -> bytes | None:
        if filename not in ALLOWED_ASSET_NAMES:
            return None
        cfg = self.get_config()
        if filename == "logo.png" and not cfg.get("has_custom_logo"):
            return None
        now = time.monotonic()
        with self._lock:
            cached = self._asset_cache.get(filename)
            if cached and now < cached[0]:
                return cached[1]
        data = self._read_blob(filename)
        with self._lock:
            self._asset_cache[filename] = (now + self._cache_ttl, data)
        return data
