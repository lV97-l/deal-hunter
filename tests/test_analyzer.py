from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from core.analyzer import DealAnalyzer, normalize_turkish
from core.database import DatabaseRepository
from core.models import (
    AnalyzerConfig,
    CategoryConfig,
    DealType,
    ScrapedProduct,
    SiteConfig,
)


def _site_cfg(min_discount_pct: float = 10.0) -> SiteConfig:
    return SiteConfig(
        name="vatanbilgisayar",
        base_url="https://www.vatanbilgisayar.com",
        min_discount_pct=min_discount_pct,
    )


def _category_cfg(min_discount_pct: float | None = None) -> CategoryConfig:
    return CategoryConfig(
        name="Ekran Kartları",
        url="https://www.vatanbilgisayar.com/ekran-kartlari/",
        min_discount_pct=min_discount_pct,
    )


def _scraped(
    *,
    external_id: str = "gpu-1",
    title: str = "MSI RTX 4070 Ti",
    price: str = "30000.00",
    old_price: str | None = None,
    in_stock: bool = True,
    badges: list[str] | None = None,
    scraped_at: datetime,
) -> ScrapedProduct:
    return ScrapedProduct(
        site="vatanbilgisayar",
        external_id=external_id,
        title=title,
        url=f"https://www.vatanbilgisayar.com/{external_id}.html",
        price=Decimal(price),
        old_price=Decimal(old_price) if old_price is not None else None,
        in_stock=in_stock,
        category="Ekran Kartları",
        badges=badges or [],
        scraped_at=scraped_at,
    )


def test_normalize_turkish_case_folding() -> None:
    assert normalize_turkish("İNDİRİM FIRSATI") == "indirim fırsatı"
    assert normalize_turkish("WEB'E ÖZEL IŞIK") == "web'e özel ışık"


@pytest.mark.asyncio
async def test_seed_mode_is_silent() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig())
        t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)

        product, event = await analyzer.evaluate(
            _scraped(price="25000.00", badges=["Web'e Özel"], scraped_at=t0),
            _site_cfg(),
            _category_cfg(),
            seed_mode=True,
        )
        assert product.id is not None
        assert event is None


@pytest.mark.asyncio
async def test_new_special_deal_alert_turkish_keywords() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig())
        t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)

        # Normal new product without special keyword -> no alert
        _, ev_normal = await analyzer.evaluate(
            _scraped(external_id="plain-1", title="Standart RTX 4060", price="15000.00", scraped_at=t0),
            _site_cfg(),
            _category_cfg(),
        )
        assert ev_normal is None

        # New product with uppercase Turkish "WEB'E ÖZEL" badge -> NEW_SPECIAL_DEAL
        special_site = _site_cfg()
        special_site.notify_new_special_deal = True
        _, ev_special = await analyzer.evaluate(
            _scraped(
                external_id="special-1",
                title="ASUS Dual RTX 4070",
                price="24000.00",
                old_price="30000.00",
                badges=["WEB'E ÖZEL"],
                scraped_at=t0,
            ),
            special_site,
            _category_cfg(),
        )
        assert ev_special is not None
        assert ev_special.deal_type == DealType.NEW_SPECIAL_DEAL
        assert ev_special.discount_pct == 20.0


@pytest.mark.asyncio
async def test_genuine_price_drop_and_historical_low() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig())
        site = _site_cfg(min_discount_pct=10.0)
        cat = _category_cfg()
        t0 = datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)

        # Build history: 18000 (day -20), 20000 (day -15), 20000 (day -10), 20000 (day -5)
        # Median = 20000, historical_low = 18000
        await repo.upsert_product_and_history(_scraped(price="18000.00", scraped_at=t0 - timedelta(days=20)))
        await repo.upsert_product_and_history(_scraped(price="20000.00", scraped_at=t0 - timedelta(days=15)))
        await repo.upsert_product_and_history(_scraped(price="20500.00", scraped_at=t0 - timedelta(days=10)))
        await repo.upsert_product_and_history(_scraped(price="20000.00", scraped_at=t0 - timedelta(days=5)))

        # Drop to 18000 -> equal to prior 30d/all-time low (reverted fake discount) -> suppressed!
        _, ev_reverted = await analyzer.evaluate(
            _scraped(price="18000.00", scraped_at=t0),
            site,
            cat,
        )
        assert ev_reverted is None

        # Drop to 15000 -> strictly below 30d & all-time low (18000) -> HISTORICAL_LOW
        _, ev_low = await analyzer.evaluate(
            _scraped(price="15000.00", scraped_at=t0 + timedelta(days=1)),
            site,
            cat,
        )
        assert ev_low is not None
        assert ev_low.deal_type == DealType.HISTORICAL_LOW
        assert ev_low.is_historical_low is True
        assert ev_low.historical_low == Decimal("18000.00")
        assert ev_low.all_time_low == Decimal("18000.00")


@pytest.mark.asyncio
async def test_fake_discount_pre_sale_spike_rejected() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig())
        site = _site_cfg(min_discount_pct=10.0)
        cat = _category_cfg()
        t0 = datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc)

        # Stable price 10,000 TL for 20 days, then spiked +30% to 13,000 TL 2 days ago
        await repo.upsert_product_and_history(_scraped(price="10000.00", scraped_at=t0 - timedelta(days=20)))
        await repo.upsert_product_and_history(_scraped(price="10100.00", scraped_at=t0 - timedelta(days=12)))
        await repo.upsert_product_and_history(_scraped(price="10000.00", scraped_at=t0 - timedelta(days=9)))
        await repo.upsert_product_and_history(_scraped(price="13000.00", scraped_at=t0 - timedelta(days=2)))

        # "Discount" back to 9,900 TL (looks like 23.8% off 13,000, but only 1% off 10,000 baseline)
        _, ev_fake = await analyzer.evaluate(
            _scraped(price="9900.00", scraped_at=t0),
            site,
            cat,
        )
        assert ev_fake is None

        # Genuine drop to 8,500 TL (15% off pre-spike 10,000 baseline) -> accepted!
        _, ev_real = await analyzer.evaluate(
            _scraped(price="8500.00", scraped_at=t0 + timedelta(hours=1)),
            site,
            cat,
        )
        assert ev_real is not None
        assert ev_real.deal_type == DealType.HISTORICAL_LOW
        assert ev_real.discount_pct == 15.0


@pytest.mark.asyncio
async def test_back_in_stock_alert() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig())
        site = _site_cfg()
        site.notify_back_in_stock = True
        t0 = datetime(2026, 3, 10, 10, 0, tzinfo=timezone.utc)

        await repo.upsert_product_and_history(
            _scraped(price="25000.00", in_stock=False, scraped_at=t0 - timedelta(hours=3))
        )

        _, ev = await analyzer.evaluate(
            _scraped(price="25000.00", in_stock=True, scraped_at=t0),
            site,
        )
        assert ev is not None
        assert ev.deal_type == DealType.BACK_IN_STOCK


@pytest.mark.asyncio
async def test_cooldown_suppression_and_extra_drop_override() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        cfg = AnalyzerConfig(cooldown_hours=6.0, cooldown_override_extra_drop_pct=3.0)
        analyzer = DealAnalyzer(repo, cfg)
        site = _site_cfg(min_discount_pct=10.0)
        t0 = datetime(2026, 3, 15, 10, 0, tzinfo=timezone.utc)

        await repo.upsert_product_and_history(_scraped(price="20000.00", scraped_at=t0 - timedelta(days=10)))

        # First genuine drop: 20,000 -> 17,000 (15% drop) -> notified
        product, ev1 = await analyzer.evaluate(_scraped(price="17000.00", scraped_at=t0), site)
        assert ev1 is not None
        await repo.record_notification(product.id, ev1, sent_at=t0)

        # 2 hours later, small additional drop: 17,000 -> 16,800 (~1.18% < 3%) -> suppressed by cooldown
        _, ev2 = await analyzer.evaluate(
            _scraped(price="16800.00", scraped_at=t0 + timedelta(hours=2)),
            site,
        )
        assert ev2 is None

        # 3 hours later, big extra drop: 16,800 -> 16,000 (~5.88% vs last_notif 17,000 >= 3%) -> overrides cooldown!
        product, ev3 = await analyzer.evaluate(
            _scraped(price="16000.00", scraped_at=t0 + timedelta(hours=3)),
            site,
        )
        assert ev3 is not None
        assert ev3.deal_type == DealType.HISTORICAL_LOW
        await repo.record_notification(product.id, ev3, sent_at=t0 + timedelta(hours=3))

        # 7 hours after ev3 (>= 6h cooldown), genuine drop 16,000 -> 15,500 (>2% below low) -> allowed again
        _, ev4 = await analyzer.evaluate(
            _scraped(price="15500.00", scraped_at=t0 + timedelta(hours=10)),
            site,
        )
        assert ev4 is not None
