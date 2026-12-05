"""JSON API scraper with dot-path field extraction."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

from loguru import logger

from core.models import CategoryConfig, ScrapedProduct
from scrapers.base import (
    BaseScraper,
    generate_external_id,
    parse_turkish_price,
    turkish_lower,
)

_OUT_OF_STOCK_STRINGS = {
    "false",
    "0",
    "no",
    "out_of_stock",
    "out of stock",
    "sold_out",
    "tükendi",
    "stokta yok",
    "temin edilemiyor",
}


def extract_path(data: Any, path: str) -> Any:
    """Extract a nested value from dicts/lists using dot notation (e.g. 'data.products' or 'images.0.url')."""
    if not path:
        return data

    current = data
    for segment in path.split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            current = current.get(segment)
        elif isinstance(current, (list, tuple)):
            try:
                idx = int(segment)
            except ValueError:
                return None
            if -len(current) <= idx < len(current):
                current = current[idx]
            else:
                return None
        else:
            return None
    return current


class ApiScraper(BaseScraper):
    """Config-driven JSON API scraper using ApiMappingConfig."""

    @staticmethod
    def _parse_in_stock(raw_stock: Any) -> bool:
        if raw_stock is None:
            return True
        if isinstance(raw_stock, bool):
            return raw_stock
        if isinstance(raw_stock, (int, float)):
            return raw_stock > 0
        if isinstance(raw_stock, str):
            normalized = turkish_lower(raw_stock.strip())
            if not normalized:
                return True
            return normalized not in _OUT_OF_STOCK_STRINGS
        return bool(raw_stock)

    @staticmethod
    def _parse_badges(raw_badges: Any) -> list[str]:
        if raw_badges is None:
            return []
        if isinstance(raw_badges, str):
            cleaned = raw_badges.strip()
            return [cleaned] if cleaned else []
        if isinstance(raw_badges, list):
            result: list[str] = []
            seen: set[str] = set()
            for entry in raw_badges:
                if isinstance(entry, dict):
                    val = entry.get("name") or entry.get("title") or entry.get("text") or entry.get("label")
                else:
                    val = entry
                if val is None:
                    continue
                text = str(val).strip()
                if text and text not in seen:
                    seen.add(text)
                    result.append(text)
            return result
        return []

    def _resolve_product_url(self, raw_url: str, url_prefix: str) -> str:
        cleaned = raw_url.strip()
        if cleaned.startswith(("http://", "https://")):
            return cleaned
        if url_prefix:
            return f"{url_prefix.rstrip('/')}/{cleaned.lstrip('/')}"
        return urljoin(self.site_config.base_url, cleaned)

    def parse_payload(self, payload: Any, category: CategoryConfig) -> list[ScrapedProduct]:
        """Parse a JSON API payload into ScrapedProduct items using site_config.api_mapping."""
        mapping = self.site_config.api_mapping
        if mapping is None:
            logger.warning(f"[{self.site_config.name}] No api_mapping configured for API scraper")
            return []

        items = extract_path(payload, mapping.items_path) if mapping.items_path else payload
        if not isinstance(items, list):
            logger.warning(
                f"[{self.site_config.name}] Expected list at items_path='{mapping.items_path}', "
                f"got {type(items).__name__}"
            )
            return []

        products: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        for item in items:
            if not isinstance(item, dict):
                continue

            raw_title = extract_path(item, mapping.title)
            title = str(raw_title).strip() if raw_title is not None else ""
            if not title:
                continue

            price = parse_turkish_price(extract_path(item, mapping.price))
            if price is None or price <= 0:
                continue

            old_price = None
            if mapping.old_price:
                parsed_old = parse_turkish_price(extract_path(item, mapping.old_price))
                if parsed_old is not None and parsed_old > 0:
                    old_price = parsed_old

            raw_url = extract_path(item, mapping.url)
            if raw_url is None or not str(raw_url).strip():
                continue
            full_url = self._resolve_product_url(str(raw_url), mapping.url_prefix)

            raw_id = extract_path(item, mapping.id) if mapping.id else None
            external_id = generate_external_id(
                self.site_config.name,
                full_url,
                str(raw_id) if raw_id is not None else None,
            )
            if external_id in seen_ids:
                continue
            seen_ids.add(external_id)

            image_url = None
            if mapping.image:
                raw_image = extract_path(item, mapping.image)
                if raw_image is not None and str(raw_image).strip():
                    image_url = urljoin(self.site_config.base_url, str(raw_image).strip())

            in_stock = True
            if mapping.in_stock:
                in_stock = self._parse_in_stock(extract_path(item, mapping.in_stock))

            badges: list[str] = []
            if mapping.badges:
                badges = self._parse_badges(extract_path(item, mapping.badges))

            products.append(
                ScrapedProduct(
                    site=self.site_config.name,
                    external_id=external_id,
                    title=title,
                    url=full_url,
                    price=price,
                    old_price=old_price,
                    currency="TRY",
                    in_stock=in_stock,
                    image_url=image_url,
                    category=category.name,
                    badges=badges,
                )
            )

        return products

    async def scrape_category(self, category: CategoryConfig) -> list[ScrapedProduct]:
        """Fetch and parse all configured pages of a JSON API category."""
        max_pages = max(1, category.max_pages)
        collected: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        for page in range(1, max_pages + 1):
            page_url = self._build_page_url(category.url, page, category.page_param)
            payload = await self.fetch_json(page_url)
            page_products = self.parse_payload(payload, category)

            if not page_products and page > 1:
                break

            new_count = 0
            for product in page_products:
                if product.external_id not in seen_ids:
                    seen_ids.add(product.external_id)
                    collected.append(product)
                    new_count += 1

            if page > 1 and new_count == 0:
                break

            if not category.page_param:
                break

        return collected
