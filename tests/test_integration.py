from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

import main as app_main
from core.analyzer import DealAnalyzer
from core.database import DatabaseRepository
from core.models import (
    AnalyzerConfig,
    CategoryConfig,
    ScrapedProduct,
    SiteConfig,
    TelegramConfig,
)
from core.notifier import TelegramNotifier


class FakeScraper:
    """In-memory async scraper stub for end-to-end run_site_job testing."""

    def __init__(self, products: list[ScrapedProduct]) -> None:
        self._products = products

    async def __aenter__(self) -> FakeScraper:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def scrape_category(self, category: CategoryConfig) -> list[ScrapedProduct]:
        return list(self._products)


@pytest.mark.asyncio
async def test_end_to_end_run_site_job_lifecycle(monkeypatch) -> None:
    site_cfg = SiteConfig(
        name="test_store",
        base_url="https://test.example.com",
        min_discount_pct=10.0,
        categories=[
            CategoryConfig(
                name="Ekran Kartı",
                url="https://test.example.com/gpu",
                min_discount_pct=10.0,
            )
        ],
    )

    batches: list[list[ScrapedProduct]] = []

    def fake_create_scraper(_site_cfg: SiteConfig, proxy_url: str | None = None) -> FakeScraper:
        return FakeScraper(batches.pop(0))

    monkeypatch.setattr(app_main, "create_scraper", fake_create_scraper)

    t0 = datetime.now(timezone.utc)

    def make_gpu(ext_id: str, price: str, at: datetime) -> ScrapedProduct:
        return ScrapedProduct(
            site="test_store",
            external_id=ext_id,
            title=f"GPU {ext_id}",
            url=f"https://test.example.com/{ext_id}",
            price=Decimal(price),
            in_stock=True,
            category="Ekran Kartı",
            scraped_at=at,
        )

    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(
            repo=repo,
            config=AnalyzerConfig(
                cooldown_hours=6.0,
                cooldown_override_extra_drop_pct=3.0,
                fake_discount_window_days=7,
                fake_discount_spike_pct=15.0,
            ),
        )
        async with TelegramNotifier(
            bot_token=None,
            chat_id=None,
            config=TelegramConfig(),
            dry_run=True,
        ) as notifier:
            # 1. Seed run (cold start auto-seed -> no notifications)
            batches.append(
                [
                    make_gpu("gpu-a", "20000.00", t0 - timedelta(days=10)),
                    make_gpu("gpu-b", "10000.00", t0 - timedelta(days=10)),
                ]
            )
            res_seed = await app_main.run_site_job(site_cfg, repo, analyzer, notifier)
            assert res_seed["seed_mode"] is True
            assert res_seed["scraped"] == 2
            assert res_seed["notified"] == 0

            # 2. Genuine price drop on gpu-a (20,000 -> 17,000 = 15% drop) + pre-sale spike on gpu-b (10,000 -> 13,000)
            batches.append(
                [
                    make_gpu("gpu-a", "17000.00", t0),
                    make_gpu("gpu-b", "13000.00", t0),
                ]
            )
            res_drop = await app_main.run_site_job(site_cfg, repo, analyzer, notifier)
            assert res_drop["seed_mode"] is False
            assert res_drop["deals"] == 1
            assert res_drop["notified"] == 1

            # 3. Fake discount on gpu-b (13,000 -> 9,900, only 1% below 10,000 baseline)
            #    + tiny drop on gpu-a (17,000 -> 16,900, < 3% extra drop within 6h cooldown)
            batches.append(
                [
                    make_gpu("gpu-a", "16900.00", t0 + timedelta(minutes=30)),
                    make_gpu("gpu-b", "9900.00", t0 + timedelta(minutes=30)),
                ]
            )
            res_suppressed = await app_main.run_site_job(site_cfg, repo, analyzer, notifier)
            assert res_suppressed["deals"] == 0
            assert res_suppressed["notified"] == 0

            # 4. Extra-drop cooldown override on gpu-a (16,900 -> 16,000, ~5.88% below last notif 17,000)
            batches.append(
                [
                    make_gpu("gpu-a", "16000.00", t0 + timedelta(hours=1)),
                ]
            )
            res_override = await app_main.run_site_job(site_cfg, repo, analyzer, notifier)
            assert res_override["deals"] == 1
            assert res_override["notified"] == 1
