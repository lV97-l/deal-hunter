from __future__ import annotations

import asyncio
import html
import time
from decimal import Decimal
from typing import Any

from curl_cffi.requests import AsyncSession
from loguru import logger

from core.models import DealEvent, DealType, TelegramConfig

TELEGRAM_API_BASE = "https://api.telegram.org"

_DEAL_HEADERS: dict[DealType, str] = {
    DealType.HISTORICAL_LOW: "🔥 TARİHİ EN DÜŞÜK FİYAT!",
    DealType.PRICE_DROP: "📉 FİYAT DÜŞTÜ!",
    DealType.BACK_IN_STOCK: "🔔 TEKRAR STOKTA!",
    DealType.NEW_SPECIAL_DEAL: "⚡ YENİ FIRSAT ÜRÜNÜ!",
}

_CURRENCY_SYMBOLS: dict[str, str] = {
    "TRY": "TL",
    "TL": "TL",
    "USD": "USD",
    "EUR": "EUR",
}


def format_price_tr(amount: Decimal, currency: str = "TRY") -> str:
    """Format a Decimal price in Turkish locale style (e.g., 42.999,90 TL)."""
    quantized = amount.quantize(Decimal("0.01"))
    formatted = f"{quantized:,.2f}"
    # Swap US separators (1,234.56) -> Turkish separators (1.234,56)
    formatted = formatted.replace(",", "_").replace(".", ",").replace("_", ".")
    symbol = _CURRENCY_SYMBOLS.get(currency.upper(), currency)
    return f"{formatted} {symbol}"


def format_message(event: DealEvent) -> str:
    """Format a DealEvent into a rich Turkish HTML message for Telegram."""
    product = event.product
    header = _DEAL_HEADERS.get(event.deal_type, "🏷️ FIRSAT BİLDİRİMİ!")
    title = html.escape(product.title)
    site = html.escape(product.site)
    category = html.escape(product.category) if product.category else ""
    currency = product.currency

    lines: list[str] = [
        f"<b>{header}</b>",
        "",
        f"📦 <b>{title}</b>",
    ]

    if category:
        lines.append(f"🏪 <b>Site:</b> {site} | <b>Kategori:</b> {category}")
    else:
        lines.append(f"🏪 <b>Site:</b> {site}")

    current_price_str = format_price_tr(product.price, currency)
    lines.append(f"💰 <b>Güncel Fiyat:</b> <b>{current_price_str}</b>")

    if event.previous_price is not None and event.previous_price != product.price:
        prev_str = format_price_tr(event.previous_price, currency)
        lines.append(f"🏷️ <b>Önceki Fiyat:</b> <s>{prev_str}</s>")

    if event.median_price_30d is not None and event.median_price_30d != event.previous_price:
        median_str = format_price_tr(event.median_price_30d, currency)
        lines.append(f"📈 <b>30G Medyan:</b> {median_str}")

    if event.historical_low is not None:
        low_str = format_price_tr(event.historical_low, currency)
        lines.append(f"📊 <b>30G En Düşük:</b> {low_str}")

    if event.all_time_low is not None and event.all_time_low != event.historical_low:
        atl_str = format_price_tr(event.all_time_low, currency)
        lines.append(f"🏆 <b>Tüm Zamanlar En Düşük:</b> {atl_str}")

    if event.discount_pct and event.discount_pct > 0:
        lines.append(f"💥 <b>İndirim:</b> %{event.discount_pct:.1f}")

    if product.badges:
        escaped_badges = ", ".join(html.escape(b) for b in product.badges if b)
        if escaped_badges:
            lines.append(f"🔖 <b>Etiketler:</b> {escaped_badges}")

    if event.reason:
        lines.append(f"ℹ️ <i>{html.escape(event.reason)}</i>")

    return "\n".join(lines)


def build_reply_markup(event: DealEvent) -> dict[str, Any]:
    """Build Telegram inline keyboard markup linking to the product page."""
    return {
        "inline_keyboard": [
            [
                {
                    "text": "🛒 Ürüne Git",
                    "url": event.product.url,
                }
            ]
        ]
    }


class TelegramNotifier:
    """Async Telegram Bot API notifier with rate-limiting, 429 retry, and photo fallback."""

    def __init__(
        self,
        bot_token: str | None,
        chat_id: str | None,
        config: TelegramConfig | None = None,
        dry_run: bool = False,
    ) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.config = config or TelegramConfig()
        self.dry_run = dry_run

        self._session: AsyncSession | None = None
        self._owns_session: bool = False
        self._lock = asyncio.Lock()
        self._last_sent_at: float = 0.0

    async def __aenter__(self) -> TelegramNotifier:
        if not self.dry_run and self._session is None:
            self._session = AsyncSession(timeout=15)
            self._owns_session = True
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._session is not None and self._owns_session:
            await self._session.close()
            self._session = None
            self._owns_session = False

    def _get_session(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(timeout=15)
            self._owns_session = True
        return self._session

    @staticmethod
    def format_message(event: DealEvent) -> str:
        return format_message(event)

    @staticmethod
    def build_reply_markup(event: DealEvent) -> dict[str, Any]:
        return build_reply_markup(event)

    async def _wait_rate_limit(self) -> None:
        rate = self.config.rate_limit_per_second
        if rate <= 0:
            return
        min_interval = 1.0 / rate
        now = time.monotonic()
        elapsed = now - self._last_sent_at
        if self._last_sent_at > 0 and elapsed < min_interval:
            await asyncio.sleep(min_interval - elapsed)
        self._last_sent_at = time.monotonic()

    async def _post_telegram(
        self,
        method: str,
        payload: dict[str, Any],
    ) -> tuple[bool, int, dict[str, Any]]:
        """Send a request to Telegram Bot API with rate-limiting and HTTP 429 retry."""
        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/{method}"
        session = self._get_session()
        max_attempts = max(1, self.config.max_retries + 1)

        last_status = 0
        last_body: dict[str, Any] = {}

        for attempt in range(1, max_attempts + 1):
            try:
                async with self._lock:
                    await self._wait_rate_limit()
                    resp = await session.post(url, json=payload, timeout=15)
            except Exception as exc:
                logger.warning(
                    "Telegram {} isteği hata verdi (deneme {}/{}): {}",
                    method,
                    attempt,
                    max_attempts,
                    exc,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(min(2.0 * attempt, 10.0))
                    continue
                return False, 0, {"error": str(exc)}

            last_status = resp.status_code
            try:
                last_body = resp.json()
            except Exception:
                last_body = {"raw": getattr(resp, "text", "")}

            if last_status == 200 and last_body.get("ok", True):
                return True, last_status, last_body

            if last_status == 429:
                retry_after = float(
                    last_body.get("parameters", {}).get("retry_after", 1.0)
                )
                logger.warning(
                    "Telegram 429 rate limit ({}), {} sn bekleniyor (deneme {}/{})",
                    method,
                    retry_after,
                    attempt,
                    max_attempts,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(retry_after)
                    continue
                return False, last_status, last_body

            if last_status >= 500:
                logger.warning(
                    "Telegram {} sunucu hatası {} (deneme {}/{})",
                    method,
                    last_status,
                    attempt,
                    max_attempts,
                )
                if attempt < max_attempts:
                    await asyncio.sleep(min(2.0 * attempt, 10.0))
                    continue
                return False, last_status, last_body

            # Non-retryable 4xx (e.g., 400 bad photo URL / 401 unauthorized)
            return False, last_status, last_body

        return False, last_status, last_body

    async def send_deal(
        self,
        event: DealEvent,
        chat_id: str | None = None,
    ) -> bool:
        """Send a DealEvent notification to Telegram (or log it in dry-run mode)."""
        target_chat_id = (
            chat_id.strip() if isinstance(chat_id, str) else chat_id
        ) or self.chat_id
        message = self.format_message(event)
        reply_markup = self.build_reply_markup(event)

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Telegram bildirimi ({} | {} | chat_id={}):\n{}\nLink: {}",
                event.product.site,
                event.deal_type.value,
                target_chat_id or "<default>",
                message,
                event.product.url,
            )
            return True

        if not self.bot_token or not target_chat_id:
            logger.warning(
                "TELEGRAM_BOT_TOKEN veya TELEGRAM_CHAT_ID tanımlı değil; bildirim atlandı ({}).",
                event.product.title,
            )
            return False

        # Try sendPhoto first if enabled and image_url is available (and caption fits Telegram's 1024-char limit)
        if (
            self.config.send_photo
            and event.product.image_url
            and len(message) <= 1024
        ):
            photo_payload: dict[str, Any] = {
                "chat_id": target_chat_id,
                "photo": event.product.image_url,
                "caption": message,
                "parse_mode": "HTML",
                "reply_markup": reply_markup,
            }
            ok, status, body = await self._post_telegram("sendPhoto", photo_payload)
            if ok:
                logger.info(
                    "Telegram fotoğraflı bildirim gönderildi: {} ({})",
                    event.product.title,
                    event.deal_type.value,
                )
                return True

            if status == 400:
                logger.warning(
                    "Telegram sendPhoto reddedildi (400: {}), sendMessage fallback deneniyor.",
                    body.get("description", body),
                )
            else:
                logger.error(
                    "Telegram sendPhoto başarısız (HTTP {}): {}",
                    status,
                    body,
                )
                return False

        # Fallback or default: sendMessage
        msg_payload: dict[str, Any] = {
            "chat_id": target_chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
            "reply_markup": reply_markup,
        }
        ok, status, body = await self._post_telegram("sendMessage", msg_payload)
        if ok:
            logger.info(
                "Telegram metin bildirimi gönderildi: {} ({})",
                event.product.title,
                event.deal_type.value,
            )
            return True

        logger.error(
            "Telegram sendMessage başarısız (HTTP {}): {}",
            status,
            body,
        )
        return False
