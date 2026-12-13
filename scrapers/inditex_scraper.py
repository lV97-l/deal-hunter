"""Dedicated JSON API scraper for Inditex brands (Zara, Bershka, Pull&Bear, Stradivarius)."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from loguru import logger

from core.models import CategoryConfig, ScrapedProduct
from scrapers.base import BaseScraper, generate_external_id

_ITXREST_CATEGORY_RE = re.compile(
    r"^(https?://[^/]+/itxrest/\d+/catalog/store/\d+/\d+)/category/\d+/product"
)


class InditexScraper(BaseScraper):
    """Scraper for Zara (?ajax=true) and ItxRest v3 (Bershka, Pull&Bear, Stradivarius) JSON APIs."""

    MAX_ITXREST_PRODUCTS = 120
    ITXREST_BATCH_SIZE = 40

    @staticmethod
    def _kurus_to_tl(raw: Any) -> float | None:
        if raw is None:
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if val <= 0:
            return None
        return round(val / 100.0, 2)

    def _parse_zara_payload(self, payload: dict[str, Any], category: CategoryConfig) -> list[ScrapedProduct]:
        products: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        for group in payload.get("productGroups", []) or []:
            for elem in group.get("elements", []) or []:
                for comp in elem.get("commercialComponents", []) or []:
                    if not isinstance(comp, dict):
                        continue
                    title = str(comp.get("name") or "").strip()
                    price = self._kurus_to_tl(comp.get("price"))
                    if not title or price is None:
                        continue

                    old_price = self._kurus_to_tl(comp.get("oldPrice"))
                    if old_price is not None and old_price <= price:
                        old_price = None

                    seo = comp.get("seo") or {}
                    keyword = str(seo.get("keyword") or "").strip()
                    seo_pid = str(seo.get("seoProductId") or "").strip()
                    if keyword and seo_pid:
                        url = f"{self.site_config.base_url.rstrip('/')}/tr/tr/{keyword}-p{seo_pid}.html"
                    else:
                        url = category.url

                    ext_id = str(comp.get("id") or seo_pid or generate_external_id(url, title)).strip()
                    if ext_id in seen_ids:
                        continue
                    seen_ids.add(ext_id)

                    image_url = self._extract_zara_image(comp)

                    availability = str(comp.get("availability") or "in_stock").lower()
                    in_stock = availability not in ("out_of_stock", "sold_out", "coming_soon")

                    badges: list[str] = []
                    if old_price and old_price > price:
                        badges.append("İndirim")

                    products.append(
                        ScrapedProduct(
                            site=self.site_config.name,
                            external_id=ext_id,
                            title=title,
                            url=url,
                            price=price,
                            old_price=old_price,
                            in_stock=in_stock,
                            image_url=image_url,
                            category=category.name,
                            badges=badges,
                        )
                    )
        return products

    def _parse_itxrest_item(self, item: dict[str, Any], category: CategoryConfig) -> ScrapedProduct | None:
        if not isinstance(item, dict):
            return None
        title = str(item.get("name") or "").strip()
        if not title:
            return None

        summaries = item.get("bundleProductSummaries") or []
        detail = summaries[0].get("detail", {}) if summaries and isinstance(summaries[0], dict) else item.get("detail", {})
        colors = detail.get("colors") or []

        min_price: float | None = None
        max_old_price: float | None = None
        any_in_stock = False

        for color in colors:
            if not isinstance(color, dict):
                continue
            for size in color.get("sizes") or []:
                if not isinstance(size, dict):
                    continue
                p = self._kurus_to_tl(size.get("price"))
                op = self._kurus_to_tl(size.get("oldPrice"))
                vis = str(size.get("visibilityValue") or "").upper()
                if vis == "SHOW":
                    any_in_stock = True
                if p is not None and (min_price is None or p < min_price):
                    min_price = p
                if op is not None and (max_old_price is None or op > max_old_price):
                    max_old_price = op

        if min_price is None:
            return None
        if max_old_price is not None and max_old_price <= min_price:
            max_old_price = None

        raw_url = str(item.get("productUrl") or "").strip()
        if raw_url.startswith(("http://", "https://")):
            url = raw_url
        elif raw_url:
            slug = raw_url.lstrip("/")
            if not slug.endswith(".html"):
                slug = f"{slug}.html"
            if not slug.startswith("tr/"):
                slug = f"tr/{slug}"
            url = urljoin(f"{self.site_config.base_url.rstrip('/')}/", slug)
        else:
            url = category.url

        ext_id = str(item.get("id") or generate_external_id(url, title)).strip()

        image_url = self._extract_itxrest_image(detail)

        badges: list[str] = []
        if max_old_price and max_old_price > min_price:
            badges.append("İndirim")

        return ScrapedProduct(
            site=self.site_config.name,
            external_id=ext_id,
            title=title,
            url=url,
            price=min_price,
            old_price=max_old_price,
            in_stock=any_in_stock or bool(colors),
            image_url=image_url,
            category=category.name,
            badges=badges,
        )

    _INDITEX_CDN_HOSTS = {
        "zara": "https://static.zara.net/",
        "bershka": "https://static.bershka.net/",
        "pullandbear": "https://static.pullandbear.net/",
        "stradivarius": "https://static.e-stradivarius.net/",
    }
    _SWATCH_URL_RE = re.compile(
        r"(?:-r\.(?:jpe?g|png|webp)$|/color_[^/]+\.(?:jpe?g|png|webp)$)",
        re.IGNORECASE,
    )
    _LANDSCAPE_BANNER_RE = re.compile(
        r"(?:-e|-h1?|-ult1)\.(?:jpe?g|png|webp)$",
        re.IGNORECASE,
    )

    def _is_inditex_swatch(self, clean_low_url: str, extra_info: Any = None) -> bool:
        if self._SWATCH_URL_RE.search(clean_low_url):
            return True
        if isinstance(extra_info, dict):
            orig = str(extra_info.get("originalName") or "").strip().lower()
            if orig in ("r", "r1") or orig.startswith("color_"):
                return True
        return False

    def _is_landscape_banner(self, url: str) -> bool:
        return bool(self._LANDSCAPE_BANNER_RE.search(url.lower().split("?", 1)[0]))

    def _normalize_inditex_image(
        self,
        raw_url: Any,
        media_type: Any = None,
        extra_info: Any = None,
    ) -> str | None:
        if not isinstance(raw_url, str):
            return None
        url = raw_url.strip()
        if not url:
            return None
        mtype = str(media_type or "").strip().lower()
        low = url.lower().split("?", 1)[0]
        if mtype == "video" or low.endswith((".m3u8", ".mp4", ".webm", ".mov")):
            return None
        if self._is_inditex_swatch(low, extra_info):
            return None
        url = url.replace("{width}", "750")
        if url.startswith("//"):
            url = f"https:{url}"
        elif not url.startswith(("http://", "https://")):
            cdn = self._INDITEX_CDN_HOSTS.get(self.site_config.name.lower())
            if cdn:
                url = f"{cdn}{url.lstrip('/')}"
            else:
                url = urljoin(f"{self.site_config.base_url.rstrip('/')}/", url.lstrip("/"))
        return url

    def _extract_zara_image(self, comp: dict[str, Any]) -> str | None:
        # 1. Scan all colors and all xmedia entries, preferring portrait static images over videos/landscape banners
        fallback: str | None = None
        colors = (comp.get("detail") or {}).get("colors") or []
        if isinstance(colors, list):
            for color in colors:
                if not isinstance(color, dict):
                    continue
                for xm in color.get("xmedia") or []:
                    if not isinstance(xm, dict):
                        continue
                    norm = self._normalize_inditex_image(xm.get("url"), xm.get("type"), xm.get("extraInfo"))
                    if norm:
                        if not self._is_landscape_banner(norm):
                            return norm
                        if fallback is None:
                            fallback = norm
        # 2. Fallback: top-level xmedia on component if present
        for xm in comp.get("xmedia") or []:
            if isinstance(xm, dict):
                norm = self._normalize_inditex_image(xm.get("url"), xm.get("type"), xm.get("extraInfo"))
                if norm:
                    if not self._is_landscape_banner(norm):
                        return norm
                    if fallback is None:
                        fallback = norm
        return fallback

    def _extract_itxrest_image(self, detail: dict[str, Any]) -> str | None:
        fallback: str | None = None
        xmedia = detail.get("xmedia") or []
        if isinstance(xmedia, list):
            for xm in xmedia:
                if not isinstance(xm, dict):
                    continue
                for xitem in xm.get("xmediaItems") or []:
                    medias = xitem.get("medias") or [] if isinstance(xitem, dict) else []
                    for media in medias:
                        if not isinstance(media, dict):
                            continue
                        norm = self._normalize_inditex_image(
                            media.get("url"),
                            media.get("type"),
                            media.get("extraInfo"),
                        )
                        if norm:
                            if not self._is_landscape_banner(norm):
                                return norm
                            if fallback is None:
                                fallback = norm
        return fallback

    def _build_products_array_url(self, category_url: str, product_ids: list[Any]) -> str | None:
        m = _ITXREST_CATEGORY_RE.match(category_url)
        if not m:
            return None
        store_base = m.group(1)
        parsed = urlparse(category_url)
        qs = parse_qs(parsed.query)
        params = {
            "languageId": (qs.get("languageId") or ["-43"])[0],
            "productIds": ",".join(str(pid) for pid in product_ids),
            "appId": (qs.get("appId") or ["1"])[0],
        }
        return f"{store_base}/productsArray?{urlencode(params)}"

    async def scrape_category(self, category: CategoryConfig) -> list[ScrapedProduct]:
        """Fetch and parse a Zara or ItxRest v3 Inditex category endpoint."""
        payload = await self.fetch_json(category.url)
        if not isinstance(payload, dict):
            return []

        # Zara format
        if "productGroups" in payload:
            return self._parse_zara_payload(payload, category)

        # ItxRest v3 format (Bershka, Pull&Bear, Stradivarius)
        results: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        inline_products = payload.get("products")
        raw_items: list[dict[str, Any]] = []
        if isinstance(inline_products, dict):
            raw_items.extend(v for v in inline_products.values() if isinstance(v, dict))
        elif isinstance(inline_products, list):
            raw_items.extend(v for v in inline_products if isinstance(v, dict))

        for item in raw_items:
            parsed = self._parse_itxrest_item(item, category)
            if parsed and parsed.external_id not in seen_ids:
                seen_ids.add(parsed.external_id)
                results.append(parsed)

        # Fetch remaining productIds via productsArray if category returned only partial inline products
        all_pids = payload.get("productIds") or []
        missing_pids = [pid for pid in all_pids if str(pid) not in seen_ids]
        remaining_budget = max(0, self.MAX_ITXREST_PRODUCTS - len(results))
        missing_pids = missing_pids[:remaining_budget]

        for i in range(0, len(missing_pids), self.ITXREST_BATCH_SIZE):
            batch = missing_pids[i : i + self.ITXREST_BATCH_SIZE]
            batch_url = self._build_products_array_url(category.url, batch)
            if not batch_url:
                break
            try:
                batch_payload = await self.fetch_json(batch_url)
            except Exception as exc:
                logger.warning(f"[{self.site_config.name}] productsArray batch failed: {exc}")
                continue
            if not isinstance(batch_payload, dict):
                continue
            for item in batch_payload.get("products") or []:
                parsed = self._parse_itxrest_item(item, category)
                if parsed and parsed.external_id not in seen_ids:
                    seen_ids.add(parsed.external_id)
                    results.append(parsed)

        return results
