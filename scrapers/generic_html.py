"""Generic CSS-selector-driven HTML scraper for Turkish e-commerce sites."""

from __future__ import annotations

from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from loguru import logger

from core.filters import is_unwanted_pc_accessory
from core.models import CategoryConfig, ScrapedProduct
from scrapers.base import (
    BaseScraper,
    generate_external_id,
    parse_turkish_price,
    turkish_lower,
)


class GenericHtmlScraper(BaseScraper):
    """Config-driven HTML scraper powered by BeautifulSoup + lxml."""

    @staticmethod
    def _extract_image_url(img_el: Tag | None, base_url: str) -> str | None:
        if img_el is None:
            return None

        for attr in ("data-src", "data-srcset", "data-s", "data-original", "data-lazy-src", "srcset", "src"):
            raw = img_el.get(attr)
            if isinstance(raw, list):
                raw = raw[0] if raw else None
            if not raw:
                continue
            candidate = str(raw).strip()
            if attr in ("data-srcset", "srcset"):
                # Pick first valid URL from comma-separated srcset (strip optional '200w'/'2x' descriptor)
                first_entry = candidate.split(",")[0].strip()
                candidate = first_entry.split()[0].strip() if first_entry else ""
            if not candidate or candidate.startswith("data:image"):
                continue
            return urljoin(base_url, candidate)
        return None

    @staticmethod
    def _extract_raw_id(item: Tag, id_attr: str | None) -> str | None:
        if not id_attr:
            return None
        val = item.get(id_attr)
        if isinstance(val, list):
            val = val[0] if val else None
        if val:
            return str(val).strip()

        nested = item.find(attrs={id_attr: True})
        if nested is not None:
            nested_val = nested.get(id_attr)
            if isinstance(nested_val, list):
                nested_val = nested_val[0] if nested_val else None
            if nested_val:
                return str(nested_val).strip()
        return None

    @staticmethod
    def _select_first_in_order(item: Tag, selector: str) -> Tag | None:
        """Evaluate comma-separated CSS selectors strictly left-to-right by priority.

        BeautifulSoup's `select_one('A, B')` returns the earliest match in DOM order,
        which breaks `sale_price, regular_price` when regular_price appears earlier
        in the HTML (e.g. Itopya 'Sepette' discount, Tebilon '.newPrice').
        """
        if "," not in selector:
            return item.select_one(selector)
        for part in selector.split(","):
            sub = part.strip()
            if not sub:
                continue
            found = item.select_one(sub)
            if found is not None:
                return found
        return None

    def parse_html(self, html: str, category: CategoryConfig) -> list[ScrapedProduct]:
        """Parse category HTML into ScrapedProduct items using site_config.selectors."""
        selectors = self.site_config.selectors
        if selectors is None:
            logger.warning(f"[{self.site_config.name}] No selectors configured for HTML scraper")
            return []

        soup = BeautifulSoup(html, "lxml")
        items = soup.select(selectors.item)
        out_of_stock_keywords = [
            turkish_lower(kw.strip()) for kw in selectors.out_of_stock_keywords if kw.strip()
        ]

        products: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        for item in items:
            # Title
            title_el = self._select_first_in_order(item, selectors.title)
            if title_el is None:
                continue
            title = title_el.get_text(" ", strip=True)
            if not title:
                title = str(title_el.get("title") or title_el.get("alt") or "").strip()
            if not title:
                continue
            if is_unwanted_pc_accessory(title, category.name):
                continue

            # Current price
            price_el = self._select_first_in_order(item, selectors.price)
            if price_el is None:
                continue
            price = parse_turkish_price(price_el.get_text(" ", strip=True))
            if price is None or price <= 0 or price > 10_000_000:
                continue

            # Old price (optional)
            old_price = None
            if selectors.old_price:
                old_price_el = self._select_first_in_order(item, selectors.old_price)
                if old_price_el is not None:
                    parsed_old = parse_turkish_price(old_price_el.get_text(" ", strip=True))
                    if parsed_old is not None and price < parsed_old <= 10_000_000:
                        old_price = parsed_old

            # URL
            url_el = self._select_first_in_order(item, selectors.url)
            href = None
            if url_el is not None:
                raw_href = url_el.get("href")
                if isinstance(raw_href, list):
                    raw_href = raw_href[0] if raw_href else None
                href = str(raw_href).strip() if raw_href else None
            elif item.name == "a" and item.get("href"):
                href = str(item.get("href")).strip()

            if not href:
                continue
            full_url = urljoin(self.site_config.base_url, href)

            # External ID
            raw_id = self._extract_raw_id(item, selectors.id_attr)
            external_id = generate_external_id(self.site_config.name, full_url, raw_id)
            if external_id in seen_ids:
                continue
            seen_ids.add(external_id)

            # Image URL
            image_url = None
            if selectors.image:
                img_el = self._select_first_in_order(item, selectors.image)
                image_url = self._extract_image_url(img_el, self.site_config.base_url)

            # Stock status: check explicit stock selector first, then always fall back to card text
            in_stock = True
            if selectors.stock:
                stock_els = item.select(selectors.stock)
                if stock_els:
                    stock_text = turkish_lower(
                        " ".join(el.get_text(" ", strip=True) for el in stock_els)
                    )
                    stock_classes = " ".join(
                        " ".join(el.get("class") or []) for el in stock_els
                    ).lower()
                    if any(kw in stock_text for kw in out_of_stock_keywords) or any(
                        cls_kw in stock_classes
                        for cls_kw in ("tukendi", "out-of-stock", "outofstock", "stokyok", "sold-out", "soldout")
                    ):
                        in_stock = False
            if in_stock and out_of_stock_keywords:
                item_text = turkish_lower(item.get_text(" ", strip=True))
                if any(kw in item_text for kw in out_of_stock_keywords):
                    in_stock = False

            # Badges
            badges: list[str] = []
            if selectors.badge:
                seen_badges: set[str] = set()
                for badge_el in item.select(selectors.badge):
                    badge_text = badge_el.get_text(" ", strip=True)
                    if badge_text and badge_text not in seen_badges:
                        seen_badges.add(badge_text)
                        badges.append(badge_text)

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
        """Fetch and parse all configured pages of a category."""
        max_pages = max(1, category.max_pages)
        collected: list[ScrapedProduct] = []
        seen_ids: set[str] = set()

        for page in range(1, max_pages + 1):
            page_url = self._build_page_url(category.url, page, category.page_param)
            html = await self.fetch_text(page_url)
            page_products = self.parse_html(html, category)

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
