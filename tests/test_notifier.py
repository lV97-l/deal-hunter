from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.models import DealEvent, DealType, ScrapedProduct, TelegramConfig
from core.notifier import TelegramNotifier, build_reply_markup, format_message, format_price_tr


def _make_event(
    *,
    deal_type: DealType = DealType.HISTORICAL_LOW,
    image_url: str | None = "https://cdn.example.com/gpu.jpg",
) -> DealEvent:
    product = ScrapedProduct(
        site="vatanbilgisayar",
        external_id="p-100",
        title="ASUS <RTX 4070> & Super",
        url="https://www.vatanbilgisayar.com/asus-rtx-4070.html",
        price=Decimal("24999.90"),
        old_price=Decimal("31999.00"),
        in_stock=True,
        image_url=image_url,
        category="Ekran Kartları",
        badges=["Web'e Özel", "Fırsat"],
    )
    return DealEvent(
        product=product,
        deal_type=deal_type,
        previous_price=Decimal("29999.90"),
        historical_low=Decimal("26500.00"),
        median_price_30d=Decimal("29500.00"),
        discount_pct=16.7,
        reason="Son 30 günün en düşük fiyatı (%16.7 indirim)",
        is_historical_low=True,
    )


def test_format_message_and_reply_markup() -> None:
    assert format_price_tr(Decimal("42999.90")) == "42.999,90 TL"
    event = _make_event()

    msg = format_message(event)
    assert "TARİHİ EN DÜŞÜK FİYAT!" in msg
    assert "ASUS &lt;RTX 4070&gt; &amp; Super" in msg
    assert "24.999,90 TL" in msg
    assert "29.999,90 TL" in msg
    assert "26.500,00 TL" in msg
    assert "%16.7" in msg
    assert "Web&#x27;e Özel" in msg or "Web'e Özel" in msg

    markup = build_reply_markup(event)
    assert markup == {
        "inline_keyboard": [
            [
                {
                    "text": "🛒 Ürüne Git",
                    "url": "https://www.vatanbilgisayar.com/asus-rtx-4070.html",
                }
            ]
        ]
    }


@pytest.mark.asyncio
async def test_send_photo_falls_back_to_send_message_on_400() -> None:
    cfg = TelegramConfig(rate_limit_per_second=100.0, max_retries=2, send_photo=True)
    notifier = TelegramNotifier("TOKEN", "123456", config=cfg, dry_run=False)

    resp_400 = MagicMock(status_code=400)
    resp_400.json.return_value = {"ok": False, "description": "Bad Request: failed to get HTTP URL content"}

    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"ok": True, "result": {"message_id": 42}}

    mock_session = MagicMock()
    mock_session.post = AsyncMock(side_effect=[resp_400, resp_200])
    notifier._session = mock_session

    ok = await notifier.send_deal(_make_event())
    assert ok is True
    assert mock_session.post.await_count == 2
    first_url = mock_session.post.call_args_list[0].args[0]
    second_url = mock_session.post.call_args_list[1].args[0]
    assert first_url.endswith("/sendPhoto")
    assert second_url.endswith("/sendMessage")


@pytest.mark.asyncio
async def test_http_429_retry_after_succeeds(monkeypatch) -> None:
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    monkeypatch.setattr("core.notifier.asyncio.sleep", fake_sleep)

    cfg = TelegramConfig(rate_limit_per_second=0.0, max_retries=3, send_photo=False)
    notifier = TelegramNotifier("TOKEN", "123456", config=cfg, dry_run=False)

    resp_429 = MagicMock(status_code=429)
    resp_429.json.return_value = {
        "ok": False,
        "error_code": 429,
        "parameters": {"retry_after": 2},
    }
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"ok": True, "result": {"message_id": 99}}

    mock_session = MagicMock()
    mock_session.post = AsyncMock(side_effect=[resp_429, resp_200])
    notifier._session = mock_session

    ok = await notifier.send_deal(_make_event())
    assert ok is True
    assert mock_session.post.await_count == 2
    assert 2.0 in sleep_calls


@pytest.mark.asyncio
async def test_dry_run_mode_makes_no_network_calls() -> None:
    cfg = TelegramConfig(rate_limit_per_second=1.0, max_retries=3, send_photo=True)
    async with TelegramNotifier(None, None, config=cfg, dry_run=True) as notifier:
        assert notifier._session is None
        ok = await notifier.send_deal(_make_event())
        assert ok is True
        assert notifier._session is None
