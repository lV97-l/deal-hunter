"""Base scraper infrastructure, Turkish price parsing, and fetch/fallback utilities."""

from __future__ import annotations

import asyncio
import hashlib
import math
import random
import re
from abc import ABC, abstractmethod
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from curl_cffi.requests import AsyncSession
from loguru import logger

from core.models import CategoryConfig, ScrapedProduct, SiteConfig

_PRICE_TOKEN_RE = re.compile(
    r"-?(?:"
    r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
    r"|\d{1,3}(?:\s+\d{3})+(?:[.,]\d{1,2})?"
    r"|\d+[.,]\d{1,2}"
    r"|\d+"
    r")"
)

_CHALLENGE_STATUS_CODES = {403, 429, 503}
_CHALLENGE_MARKERS = (
    "cf-browser-verification",
    "just a moment",
    "challenge-platform",
    "cf-chl-bypass",
    "attention required! | cloudflare",
)


def turkish_lower(text: str) -> str:
    """Lowercase text safely for Turkish locale ('İ' -> 'i', 'I' -> 'ı')."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def parse_turkish_price(raw: str | int | float | Decimal | None) -> Decimal | None:
    """Parse Turkish and international price representations into a Decimal.

    Examples:
        "42.999,90 TL" -> Decimal("42999.90")
        "1.250 TL"     -> Decimal("1250")
        "899,50 ₺"     -> Decimal("899.50")
        "1299.99"      -> Decimal("1299.99")
        42999.9        -> Decimal("42999.9")
    """
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, Decimal):
        if not raw.is_finite() or raw < 0:
            return None
        return raw

    if isinstance(raw, int):
        return Decimal(raw) if raw >= 0 else None

    if isinstance(raw, float):
        if not math.isfinite(raw) or raw < 0:
            return None
        return Decimal(str(raw))

    text = str(raw).replace("\xa0", " ").strip()
    if not text:
        return None

    match = _PRICE_TOKEN_RE.search(text)
    if not match:
        return None

    token = re.sub(r"\s+", "", match.group(0))
    if token.startswith("-"):
        return None

    has_dot = "." in token
    has_comma = "," in token

    if has_dot and has_comma:
        # Whichever separator appears last is the decimal separator.
        if token.rfind(",") > token.rfind("."):
            normalized = token.replace(".", "").replace(",", ".")
        else:
            normalized = token.replace(",", "")
    elif has_comma:
        if token.count(",") > 1:
            normalized = token.replace(",", "")
        else:
            left, right = token.split(",", 1)
            if len(right) == 3 and left != "0":
                normalized = left + right
            else:
                normalized = f"{left}.{right}"
    elif has_dot:
        if token.count(".") > 1:
            normalized = token.replace(".", "")
        else:
            left, right = token.split(".", 1)
            if len(right) == 3 and left != "0":
                normalized = left + right
            else:
                normalized = token
    else:
        normalized = token

    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return None

    if not value.is_finite() or value < 0:
        return None
    return value


def generate_external_id(site: str, url: str, raw_id: str | None = None) -> str:
    """Return raw_id if present, otherwise a deterministic hash of site + normalized URL."""
    if raw_id is not None:
        cleaned = str(raw_id).strip()
        if cleaned:
            return cleaned

    parts = urlsplit(url.strip())
    normalized_path = parts.path.rstrip("/") or "/"
    sorted_query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=False)))
    normalized_url = urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            normalized_path,
            sorted_query,
            "",
        )
    )
    digest = hashlib.sha1(
        f"{site.strip().lower()}|{normalized_url}".encode("utf-8")
    ).hexdigest()
    return digest[:20]


class BaseScraper(ABC):
    """Abstract async scraper with curl_cffi TLS impersonation and lazy Playwright fallback."""

    def __init__(
        self,
        site_config: SiteConfig,
        proxy_url: str | None = None,
        max_retries: int = 3,
        delay_range: tuple[float, float] = (0.8, 2.2),
    ) -> None:
        self.site_config = site_config
        self.proxy_url = proxy_url
        self.max_retries = max(1, max_retries)
        self.delay_range = delay_range

        self._session: AsyncSession | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None

    async def __aenter__(self) -> BaseScraper:
        await self._ensure_session()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def _ensure_session(self) -> AsyncSession:
        if self._session is None:
            kwargs: dict[str, Any] = {
                "impersonate": "chrome",
                "timeout": 30,
            }
            if self.proxy_url:
                kwargs["proxies"] = {
                    "http": self.proxy_url,
                    "https": self.proxy_url,
                }
            self._session = AsyncSession(**kwargs)
        return self._session

    async def _ensure_playwright_context(self) -> Any:
        if self._context is not None:
            return self._context

        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        launch_kwargs: dict[str, Any] = {"headless": True}
        if self.proxy_url:
            launch_kwargs["proxy"] = {"server": self.proxy_url}

        self._browser = await self._playwright.chromium.launch(**launch_kwargs)
        context_kwargs: dict[str, Any] = {
            "locale": "tr-TR",
            "timezone_id": "Europe/Istanbul",
        }
        if self.site_config.headers:
            context_kwargs["extra_http_headers"] = dict(self.site_config.headers)

        self._context = await self._browser.new_context(**context_kwargs)
        return self._context

    async def close(self) -> None:
        """Close curl_cffi session and any lazily launched Playwright resources."""
        if self._session is not None:
            try:
                await self._session.close()
            except Exception as exc:
                logger.debug(f"[{self.site_config.name}] Error closing curl_cffi session: {exc}")
            finally:
                self._session = None

        if self._context is not None:
            try:
                await self._context.close()
            except Exception as exc:
                logger.debug(f"[{self.site_config.name}] Error closing Playwright context: {exc}")
            finally:
                self._context = None

        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:
                logger.debug(f"[{self.site_config.name}] Error closing Playwright browser: {exc}")
            finally:
                self._browser = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:
                logger.debug(f"[{self.site_config.name}] Error stopping Playwright: {exc}")
            finally:
                self._playwright = None

    def _merged_headers(self, headers: dict[str, str] | None = None) -> dict[str, str]:
        merged = dict(self.site_config.headers)
        if headers:
            merged.update(headers)
        return merged

    async def _apply_jitter_delay(self) -> None:
        low, high = self.delay_range
        if high > 0:
            delay = random.uniform(max(0.0, low), max(low, high))
            if delay > 0:
                await asyncio.sleep(delay)

    @staticmethod
    def _is_challenge_response(status_code: int, body: str) -> bool:
        if status_code in _CHALLENGE_STATUS_CODES:
            return True
        # Full e-commerce pages (>65KB) often embed Cloudflare's passive
        # challenge-platform telemetry script on normal HTTP 200 responses.
        if len(body) > 65_000:
            return False
        lower_body = body.lower()
        return any(marker in lower_body for marker in _CHALLENGE_MARKERS)

    @staticmethod
    def _build_page_url(base_url: str, page: int, page_param: str | None) -> str:
        if page <= 1 or not page_param:
            return base_url
        parts = urlsplit(base_url)
        query_items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != page_param]
        query_items.append((page_param, str(page)))
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(query_items),
                parts.fragment,
            )
        )

    async def _fetch_with_playwright(
        self,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            page = None
            try:
                context = await self._ensure_playwright_context()
                page = await context.new_page()
                if headers:
                    await page.set_extra_http_headers(headers)
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                return await page.content()
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    f"[{self.site_config.name}] Playwright fetch failed "
                    f"(attempt {attempt + 1}/{self.max_retries}) for {url}: {exc}"
                )
                if attempt + 1 < self.max_retries:
                    backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                    await asyncio.sleep(backoff)
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        pass

        assert last_exc is not None
        raise last_exc

    async def fetch_text(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        force_playwright: bool = False,
    ) -> str:
        """Fetch raw HTML/text with jitter, exponential retry, and optional Playwright fallback."""
        merged_headers = self._merged_headers(headers)
        await self._apply_jitter_delay()

        if force_playwright or self.site_config.use_playwright:
            return await self._fetch_with_playwright(url, headers=merged_headers)

        session = await self._ensure_session()
        last_exc: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                response = await session.get(url, headers=merged_headers)
                status = response.status_code
                body = response.text

                if self._is_challenge_response(status, body):
                    if self.site_config.playwright_fallback:
                        logger.warning(
                            f"[{self.site_config.name}] Challenge/block detected "
                            f"(HTTP {status}) for {url}; falling back to Playwright"
                        )
                        return await self._fetch_with_playwright(url, headers=merged_headers)

                    if status in {429, 503} and attempt + 1 < self.max_retries:
                        backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                        logger.warning(
                            f"[{self.site_config.name}] HTTP {status} for {url}; "
                            f"retrying in {backoff:.2f}s"
                        )
                        await asyncio.sleep(backoff)
                        continue

                    raise RuntimeError(f"Blocked or challenged (HTTP {status}) for {url}")

                if 500 <= status < 600:
                    last_exc = RuntimeError(f"Server error HTTP {status} for {url}")
                    if attempt + 1 < self.max_retries:
                        backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                        logger.warning(
                            f"[{self.site_config.name}] HTTP {status} for {url}; "
                            f"retrying in {backoff:.2f}s"
                        )
                        await asyncio.sleep(backoff)
                        continue
                    raise last_exc

                if status >= 400:
                    raise RuntimeError(f"HTTP {status} for {url}")

                return body
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < self.max_retries:
                    backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                    logger.warning(
                        f"[{self.site_config.name}] Request error "
                        f"(attempt {attempt + 1}/{self.max_retries}) for {url}: {exc}"
                    )
                    await asyncio.sleep(backoff)
                else:
                    raise

        assert last_exc is not None
        raise last_exc

    async def fetch_json(
        self,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Fetch and decode JSON response using curl_cffi with exponential backoff retry."""
        merged_headers = self._merged_headers(headers)
        if not any(k.lower() == "accept" for k in merged_headers):
            merged_headers["Accept"] = "application/json"

        await self._apply_jitter_delay()
        session = await self._ensure_session()
        last_exc: Exception | None = None

        for attempt in range(self.max_retries):
            try:
                response = await session.get(url, headers=merged_headers)
                status = response.status_code

                if status == 429 or 500 <= status < 600:
                    last_exc = RuntimeError(f"Transient HTTP {status} for {url}")
                    if attempt + 1 < self.max_retries:
                        backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                        logger.warning(
                            f"[{self.site_config.name}] JSON HTTP {status} for {url}; "
                            f"retrying in {backoff:.2f}s"
                        )
                        await asyncio.sleep(backoff)
                        continue
                    raise last_exc

                if status >= 400:
                    raise RuntimeError(f"HTTP {status} for {url}")

                return response.json()
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < self.max_retries:
                    backoff = (2 ** attempt) + random.uniform(0.2, 0.8)
                    logger.warning(
                        f"[{self.site_config.name}] JSON fetch error "
                        f"(attempt {attempt + 1}/{self.max_retries}) for {url}: {exc}"
                    )
                    await asyncio.sleep(backoff)
                else:
                    raise

        assert last_exc is not None
        raise last_exc

    @abstractmethod
    async def scrape_category(self, category: CategoryConfig) -> list[ScrapedProduct]:
        """Scrape a single category and return normalized ScrapedProduct items."""

    async def scrape_all(self) -> list[ScrapedProduct]:
        """Scrape all configured categories with per-category error isolation."""
        all_products: list[ScrapedProduct] = []
        for category in self.site_config.categories:
            try:
                products = await self.scrape_category(category)
                all_products.extend(products)
            except Exception as exc:
                logger.error(
                    f"[{self.site_config.name}] Failed scraping category "
                    f"'{category.name}' ({category.url}): {exc}"
                )
        return all_products
