from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

import main as app_main
from core.analyzer import DealAnalyzer
from core.database import DatabaseRepository
from core.models import (
    AnalyzerConfig,
    AppConfig,
    CategoryConfig,
    DealEvent,
    DealType,
    ScrapedProduct,
    SiteConfig,
    TelegramConfig,
)
from core.notifier import TelegramNotifier


def _make_site(
    name: str,
    *,
    enabled: bool = True,
    runner: str = "github",
    telegram_chat_id_env: str | None = None,
    min_discount_percent: float | None = None,
    min_discount_pct: float = 10.0,
) -> SiteConfig:
    return SiteConfig(
        name=name,
        enabled=enabled,
        base_url=f"https://{name}.example.com",
        runner=runner,  # type: ignore[arg-type]
        telegram_chat_id_env=telegram_chat_id_env,
        min_discount_percent=min_discount_percent,
        min_discount_pct=min_discount_pct,
        categories=[
            CategoryConfig(
                name="Test Category",
                url=f"https://{name}.example.com/cat",
            )
        ],
    )


def _make_product(
    site: str,
    ext_id: str,
    price: str,
    scraped_at: datetime,
) -> ScrapedProduct:
    return ScrapedProduct(
        site=site,
        external_id=ext_id,
        title=f"Product {ext_id}",
        url=f"https://{site}.example.com/{ext_id}",
        price=Decimal(price),
        in_stock=True,
        image_url=f"https://cdn.{site}.example.com/{ext_id}.jpg",
        category="Test Category",
        scraped_at=scraped_at,
    )


class _StubScraper:
    def __init__(self, products: list[ScrapedProduct]) -> None:
        self._products = products

    async def __aenter__(self) -> _StubScraper:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def scrape_category(self, category: CategoryConfig) -> list[ScrapedProduct]:
        return list(self._products)


def test_site_config_runner_and_chat_id_resolution(monkeypatch) -> None:
    default_site = _make_site("default_site")
    assert default_site.runner == "github"
    assert default_site.telegram_chat_id_env is None
    assert default_site.min_discount_percent is None

    with pytest.raises(ValidationError):
        SiteConfig(
            name="bad_runner",
            base_url="https://bad.example.com",
            runner="invalid",  # type: ignore[arg-type]
        )

    fashion_site = _make_site(
        "zara",
        runner="local",
        telegram_chat_id_env="TELEGRAM_FASHION_CHAT_ID",
        min_discount_percent=25.0,
    )
    monkeypatch.delenv("TELEGRAM_FASHION_CHAT_ID", raising=False)
    assert fashion_site.resolve_telegram_chat_id("-100DEFAULT") == "-100DEFAULT"

    monkeypatch.setenv("TELEGRAM_FASHION_CHAT_ID", "   ")
    assert fashion_site.resolve_telegram_chat_id("-100DEFAULT") == "-100DEFAULT"

    monkeypatch.setenv("TELEGRAM_FASHION_CHAT_ID", "-1005840896777")
    assert fashion_site.resolve_telegram_chat_id("-100DEFAULT") == "-1005840896777"


def test_select_sites_filters_by_runner() -> None:
    config = AppConfig(
        sites=[
            _make_site("gh_only", runner="github"),
            _make_site("local_only", runner="local"),
            _make_site("hybrid_both", runner="both"),
            _make_site("disabled_gh", enabled=False, runner="github"),
            _make_site("disabled_local", enabled=False, runner="local"),
        ]
    )

    assert [s.name for s in app_main.select_sites(config, None, runner="all")] == [
        "gh_only",
        "local_only",
        "hybrid_both",
    ]
    assert [s.name for s in app_main.select_sites(config, None, runner="github")] == [
        "gh_only",
        "hybrid_both",
    ]
    assert [s.name for s in app_main.select_sites(config, None, runner="local")] == [
        "local_only",
        "hybrid_both",
    ]
    # Explicit --site still selects the requested site regardless of runner
    assert [s.name for s in app_main.select_sites(config, "local_only", runner="github")] == [
        "local_only",
    ]


def test_cli_parser_runner_and_db_path(tmp_path) -> None:
    parser = app_main.build_arg_parser()

    defaults = parser.parse_args([])
    assert defaults.runner == "all"
    assert defaults.db_path is None

    parsed = parser.parse_args(["--runner", "local", "--db-path", "data/deal_hunter_local.db", "--once"])
    assert parsed.runner == "local"
    assert parsed.db_path == "data/deal_hunter_local.db"
    assert parsed.once is True

    assert app_main.build_sqlite_url("data/deal_hunter_local.db") == "sqlite+aiosqlite:///data/deal_hunter_local.db"

    abs_db = tmp_path / "nested" / "verify_local.db"
    abs_url = app_main.build_sqlite_url(str(abs_db))
    assert abs_url.startswith("sqlite+aiosqlite:///")
    repo = DatabaseRepository(abs_url)
    assert abs_db.parent.exists()


@pytest.mark.asyncio
async def test_analyzer_min_discount_override_and_site_min_discount_percent() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig(default_min_discount_pct=7.0))
        t0 = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)

        # Site with min_discount_percent=25.0 (fashion channel)
        fashion_site = _make_site("zara", min_discount_percent=25.0, min_discount_pct=7.0)
        await repo.upsert_product_and_history(
            _make_product("zara", "dress-1", "1000.00", t0 - timedelta(days=10))
        )

        # 15% drop (1000 -> 850) must be rejected under 25% threshold
        _, ev_small = await analyzer.evaluate(
            _make_product("zara", "dress-1", "850.00", t0),
            fashion_site,
            min_discount_override=fashion_site.min_discount_percent,
        )
        assert ev_small is None

        # 30% drop (1000 -> 700) must be accepted under 25% threshold
        _, ev_big = await analyzer.analyze(
            _make_product("zara", "dress-1", "700.00", t0 + timedelta(hours=1)),
            fashion_site,
            min_discount_override=fashion_site.min_discount_percent,
        )
        assert ev_big is not None
        assert ev_big.discount_pct >= 25.0

        # Explicit min_discount_override takes precedence even over site min_discount_pct
        pc_site = _make_site("tebilon", min_discount_pct=7.0)
        await repo.upsert_product_and_history(
            _make_product("tebilon", "gpu-1", "10000.00", t0 - timedelta(days=10))
        )
        _, ev_rejected = await analyzer.evaluate(
            _make_product("tebilon", "gpu-1", "9000.00", t0),
            pc_site,
            min_discount_override=15.0,
        )
        assert ev_rejected is None


@pytest.mark.asyncio
async def test_notifier_per_call_chat_id_override_and_fallback() -> None:
    cfg = TelegramConfig(rate_limit_per_second=0.0, max_retries=1, send_photo=True)
    notifier = TelegramNotifier("TOKEN", "-100DEFAULT", config=cfg, dry_run=False)

    resp_400 = MagicMock(status_code=400)
    resp_400.json.return_value = {"ok": False, "description": "Bad Request"}
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"ok": True, "result": {"message_id": 1}}

    mock_session = MagicMock()
    mock_session.post = AsyncMock(side_effect=[resp_400, resp_200, resp_200])
    notifier._session = mock_session

    event = DealEvent(
        product=_make_product("zara", "coat-1", "1500.00", datetime.now(timezone.utc)),
        deal_type=DealType.PRICE_DROP,
        previous_price=Decimal("2500.00"),
        historical_low=Decimal("2000.00"),
        median_price_30d=Decimal("2500.00"),
        discount_pct=40.0,
        reason="Test",
        is_historical_low=True,
    )

    # Custom chat_id applies to both sendPhoto and fallback sendMessage
    ok_custom = await notifier.send_deal(event, chat_id="-1005840896777")
    assert ok_custom is True
    assert mock_session.post.call_args_list[0].kwargs["json"]["chat_id"] == "-1005840896777"
    assert mock_session.post.call_args_list[1].kwargs["json"]["chat_id"] == "-1005840896777"

    # None / empty chat_id falls back to notifier.chat_id
    ok_default = await notifier.send_deal(event, chat_id=None)
    assert ok_default is True
    assert mock_session.post.call_args_list[2].kwargs["json"]["chat_id"] == "-100DEFAULT"


@pytest.mark.asyncio
async def test_run_site_job_routes_chat_id_and_min_discount_per_site(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_PC_CHAT_ID", "-1005665759666")
    monkeypatch.setenv("TELEGRAM_FASHION_CHAT_ID", "-1005840896777")

    pc_site = _make_site(
        "tebilon",
        runner="github",
        telegram_chat_id_env="TELEGRAM_PC_CHAT_ID",
        min_discount_percent=7.0,
    )
    fashion_site = _make_site(
        "zara",
        runner="github",
        telegram_chat_id_env="TELEGRAM_FASHION_CHAT_ID",
        min_discount_percent=25.0,
    )

    batches: dict[str, list[list[ScrapedProduct]]] = {
        "tebilon": [],
        "zara": [],
    }

    def fake_create_scraper(site_cfg: SiteConfig, proxy_url: str | None = None) -> _StubScraper:
        return _StubScraper(batches[site_cfg.name].pop(0))

    monkeypatch.setattr(app_main, "create_scraper", fake_create_scraper)

    sent_calls: list[tuple[str, str | None]] = []

    async def spy_send_deal(self: TelegramNotifier, event: DealEvent, chat_id: str | None = None) -> bool:
        sent_calls.append((event.product.site, chat_id))
        return True

    monkeypatch.setattr(TelegramNotifier, "send_deal", spy_send_deal)

    t0 = datetime.now(timezone.utc)

    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig(default_min_discount_pct=7.0))
        async with TelegramNotifier("TOKEN", "-100FALLBACK", TelegramConfig(), dry_run=True) as notifier:
            # Seed both sites
            batches["tebilon"].append([_make_product("tebilon", "gpu-1", "10000.00", t0 - timedelta(days=10))])
            batches["zara"].append([_make_product("zara", "dress-1", "2000.00", t0 - timedelta(days=10))])

            await app_main.run_site_job(pc_site, repo, analyzer, notifier)
            await app_main.run_site_job(fashion_site, repo, analyzer, notifier)
            assert sent_calls == []

            # 10% drop on PC (>= 7%) -> notifies PC channel
            # 15% drop on Fashion (< 25%) -> suppressed
            batches["tebilon"].append([_make_product("tebilon", "gpu-1", "9000.00", t0)])
            batches["zara"].append([_make_product("zara", "dress-1", "1700.00", t0)])

            res_pc = await app_main.run_site_job(pc_site, repo, analyzer, notifier)
            res_fashion_small = await app_main.run_site_job(fashion_site, repo, analyzer, notifier)

            assert res_pc["notified"] == 1
            assert res_fashion_small["notified"] == 0
            assert sent_calls == [("tebilon", "-1005665759666")]

            # 30% drop on Fashion (2000 -> 1400 >= 25%) -> notifies Fashion channel
            batches["zara"].append([_make_product("zara", "dress-1", "1400.00", t0 + timedelta(hours=1))])
            res_fashion_big = await app_main.run_site_job(fashion_site, repo, analyzer, notifier)

            assert res_fashion_big["notified"] == 1
            assert sent_calls == [
                ("tebilon", "-1005665759666"),
                ("zara", "-1005840896777"),
            ]


@pytest.mark.asyncio
async def test_site_notification_type_toggles_suppress_stock_and_new_special() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig(default_min_discount_pct=7.0))
        t0 = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)

        fashion_site = SiteConfig(
            name="zara",
            base_url="https://www.zara.com",
            min_discount_percent=25.0,
            notify_back_in_stock=False,
            notify_new_special_deal=False,
        )

        # 1. New product with "İndirim" badge must NOT trigger NEW_SPECIAL_DEAL
        new_special = ScrapedProduct(
            site="zara",
            external_id="coat-99",
            title="İndirimli Kaban",
            url="https://www.zara.com/tr/tr/coat-99.html",
            price=Decimal("2000.00"),
            old_price=Decimal("2500.00"),
            in_stock=True,
            category="Kaban",
            badges=["İndirim"],
            scraped_at=t0,
        )
        _, ev_new = await analyzer.evaluate(new_special, fashion_site, min_discount_override=25.0)
        assert ev_new is None

        # 2. Out of stock -> back in stock at same price must NOT trigger BACK_IN_STOCK
        oos_prod = ScrapedProduct(
            site="zara",
            external_id="coat-99",
            title="İndirimli Kaban",
            url="https://www.zara.com/tr/tr/coat-99.html",
            price=Decimal("2000.00"),
            in_stock=False,
            category="Kaban",
            scraped_at=t0 + timedelta(hours=1),
        )
        await analyzer.evaluate(oos_prod, fashion_site, min_discount_override=25.0)

        bis_same_price = ScrapedProduct(
            site="zara",
            external_id="coat-99",
            title="İndirimli Kaban",
            url="https://www.zara.com/tr/tr/coat-99.html",
            price=Decimal("2000.00"),
            in_stock=True,
            category="Kaban",
            scraped_at=t0 + timedelta(hours=2),
        )
        _, ev_bis = await analyzer.evaluate(bis_same_price, fashion_site, min_discount_override=25.0)
        assert ev_bis is None

        # 3. Genuine 30% price drop (2000 -> 1400) MUST still trigger!
        real_drop = ScrapedProduct(
            site="zara",
            external_id="coat-99",
            title="İndirimli Kaban",
            url="https://www.zara.com/tr/tr/coat-99.html",
            price=Decimal("1400.00"),
            in_stock=True,
            category="Kaban",
            scraped_at=t0 + timedelta(hours=3),
        )
        _, ev_drop = await analyzer.evaluate(real_drop, fashion_site, min_discount_override=25.0)
        assert ev_drop is not None
        assert ev_drop.discount_pct >= 25.0


@pytest.mark.asyncio
async def test_max_discount_percent_rejects_placeholder_price_drops() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig(default_min_discount_pct=7.0))
        t0 = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)

        pc_site = SiteConfig(
            name="pckolik",
            base_url="https://pckolik.com.tr",
            min_discount_percent=7.0,
            max_discount_percent=50.0,
        )

        # Seed inflated placeholder price (274,999 TL)
        await repo.upsert_product_and_history(
            _make_product("pckolik", "fps-v8", "274999.00", t0)
        )

        # Drop to 73,999 TL (73.1%) must be rejected as placeholder anomaly (> 50%)
        _, ev_placeholder = await analyzer.evaluate(
            _make_product("pckolik", "fps-v8", "73999.00", t0 + timedelta(days=3)),
            pc_site,
            min_discount_override=pc_site.min_discount_percent,
        )
        assert ev_placeholder is None

        # Genuine 20% drop on another product (100,000 -> 80,000) must still pass
        await repo.upsert_product_and_history(
            _make_product("pckolik", "real-pc", "100000.00", t0)
        )
        _, ev_real = await analyzer.evaluate(
            _make_product("pckolik", "real-pc", "80000.00", t0 + timedelta(days=3)),
            pc_site,
            min_discount_override=pc_site.min_discount_percent,
        )
        assert ev_real is not None
        assert 19.9 <= ev_real.discount_pct <= 20.1


@pytest.mark.asyncio
async def test_all_time_and_30d_low_guard_rejects_inflated_then_reverted_fake_deals() -> None:
    from core.notifier import format_message

    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        analyzer = DealAnalyzer(repo, AnalyzerConfig(default_min_discount_pct=7.0, min_drop_below_low_pct=2.0))
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        pc_site = SiteConfig(
            name="pckolik",
            base_url="https://pckolik.com.tr",
            min_discount_percent=7.0,
            max_discount_percent=50.0,
        )

        # 45 days ago (outside 30d window): normal price was 50,000 TL
        await repo.upsert_product_and_history(
            _make_product("pckolik", "gpu-atl", "50000.00", now - timedelta(days=45))
        )
        # 20 days ago (inside 30d window): inflated to 60,000 TL
        await repo.upsert_product_and_history(
            _make_product("pckolik", "gpu-atl", "60000.00", now - timedelta(days=20))
        )

        # Today: reverted back to 50,000 TL (would look like -16.7% in 30d window!) -> MUST BE REJECTED
        _, ev_reverted = await analyzer.evaluate(
            _make_product("pckolik", "gpu-atl", "50000.00", now),
            pc_site,
            min_discount_override=7.0,
        )
        assert ev_reverted is None

        # Tiny drop to 49,500 TL (-1% vs all-time low < 2% guard) -> MUST BE REJECTED
        _, ev_tiny = await analyzer.evaluate(
            _make_product("pckolik", "gpu-atl", "49500.00", now + timedelta(hours=1)),
            pc_site,
            min_discount_override=7.0,
        )
        assert ev_tiny is None

        # Genuine new all-time low: 45,000 TL (-10% vs all-time low) -> MUST PASS
        _, ev_real = await analyzer.evaluate(
            _make_product("pckolik", "gpu-atl", "45000.00", now + timedelta(hours=2)),
            pc_site,
            min_discount_override=7.0,
        )
        assert ev_real is not None
        assert ev_real.all_time_low == Decimal("49500.00")

        # Card formatting displays All-Time Low when different from 30d low
        ev_real.historical_low = Decimal("60000.00")
        ev_real.all_time_low = Decimal("50000.00")
        msg = format_message(ev_real)
        assert "30G En Düşük" in msg
        assert "Tüm Zamanlar En Düşük" in msg
