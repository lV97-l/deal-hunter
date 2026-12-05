from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from core.database import DatabaseRepository, Product
from core.models import DealEvent, DealType, ScrapedProduct


def _make_scraped(
    *,
    site: str = "vatanbilgisayar",
    external_id: str = "prod-1",
    title: str = "ASUS RTX 4070 Super",
    url: str = "https://www.vatanbilgisayar.com/asus-rtx-4070.html",
    price: str = "29999.90",
    in_stock: bool = True,
    badges: list[str] | None = None,
    scraped_at: datetime | None = None,
) -> ScrapedProduct:
    return ScrapedProduct(
        site=site,
        external_id=external_id,
        title=title,
        url=url,
        price=Decimal(price),
        in_stock=in_stock,
        image_url="https://cdn.vatanbilgisayar.com/img/rtx4070.jpg",
        category="Ekran Kartları",
        badges=badges or [],
        scraped_at=scraped_at or datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_crud_and_has_site_products() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        assert await repo.has_site_products("vatanbilgisayar") is False
        assert await repo.get_product("vatanbilgisayar", "prod-1") is None

        scraped = _make_scraped(badges=["Web'e Özel"])
        product, is_new = await repo.upsert_product_and_history(scraped)

        assert is_new is True
        assert product.id is not None
        assert product.current_price == Decimal("29999.90")
        assert product.badges == ["Web'e Özel"]
        assert await repo.has_site_products("vatanbilgisayar") is True
        assert await repo.has_site_products("itopya") is False

        fetched = await repo.get_product("vatanbilgisayar", "prod-1")
        assert fetched is not None
        assert fetched.id == product.id
        assert fetched.title == "ASUS RTX 4070 Super"


@pytest.mark.asyncio
async def test_unique_constraint_site_external_id() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        now = datetime.now(timezone.utc)
        async with repo.session_factory() as session:
            session.add(
                Product(
                    site="itopya",
                    external_id="sku-123",
                    title="Item A",
                    url="https://www.itopya.com/a",
                    current_price=Decimal("1000.00"),
                    in_stock=True,
                    badges_json="[]",
                    first_seen_at=now,
                    last_seen_at=now,
                )
            )
            await session.commit()

        with pytest.raises(IntegrityError):
            async with repo.session_factory() as session:
                session.add(
                    Product(
                        site="itopya",
                        external_id="sku-123",
                        title="Item A Duplicate",
                        url="https://www.itopya.com/a-dup",
                        current_price=Decimal("1100.00"),
                        in_stock=True,
                        badges_json="[]",
                        first_seen_at=now,
                        last_seen_at=now,
                    )
                )
                await session.commit()


@pytest.mark.asyncio
async def test_price_history_deduplication_and_window() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        p1, is_new1 = await repo.upsert_product_and_history(
            _make_scraped(price="10000.00", in_stock=True, scraped_at=t0)
        )
        assert is_new1 is True

        # Same price & stock -> should NOT insert a duplicate PriceHistory row
        p2, is_new2 = await repo.upsert_product_and_history(
            _make_scraped(
                price="10000.00",
                in_stock=True,
                title="Updated Title Only",
                scraped_at=t0 + timedelta(hours=1),
            )
        )
        assert is_new2 is False
        assert p2.title == "Updated Title Only"
        hist = await repo.get_price_history(p1.id, days=30, reference_time=t0 + timedelta(hours=2))
        assert len(hist) == 1

        # Price changed -> inserts new row
        await repo.upsert_product_and_history(
            _make_scraped(price="9500.00", in_stock=True, scraped_at=t0 + timedelta(days=5))
        )
        # Stock changed (price same) -> inserts new row
        await repo.upsert_product_and_history(
            _make_scraped(price="9500.00", in_stock=False, scraped_at=t0 + timedelta(days=10))
        )

        hist_all = await repo.get_price_history(
            p1.id, days=30, reference_time=t0 + timedelta(days=15)
        )
        assert len(hist_all) == 3
        assert [h.price for h in hist_all] == [
            Decimal("10000.00"),
            Decimal("9500.00"),
            Decimal("9500.00"),
        ]
        assert [h.in_stock for h in hist_all] == [True, True, False]

        # Window cutoff: 7 days before t0 + 15d -> excludes t0 (day 0) and day 5
        hist_recent = await repo.get_price_history(
            p1.id, days=7, reference_time=t0 + timedelta(days=15)
        )
        assert len(hist_recent) == 1
        assert hist_recent[0].in_stock is False


@pytest.mark.asyncio
async def test_sent_notification_record_and_latest() -> None:
    async with DatabaseRepository("sqlite+aiosqlite:///:memory:") as repo:
        t0 = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
        scraped = _make_scraped(price="20000.00", scraped_at=t0)
        product, _ = await repo.upsert_product_and_history(scraped)

        assert await repo.get_last_notification(product.id) is None

        ev1 = DealEvent(
            product=scraped,
            deal_type=DealType.PRICE_DROP,
            previous_price=Decimal("25000.00"),
            discount_pct=20.0,
            reason="Drop 1",
        )
        await repo.record_notification(product.id, ev1, sent_at=t0)

        scraped2 = _make_scraped(price="18000.00", scraped_at=t0 + timedelta(hours=2))
        ev2 = DealEvent(
            product=scraped2,
            deal_type=DealType.HISTORICAL_LOW,
            previous_price=Decimal("20000.00"),
            discount_pct=10.0,
            reason="Drop 2",
            is_historical_low=True,
        )
        await repo.record_notification(product.id, ev2, sent_at=t0 + timedelta(hours=2))

        latest = await repo.get_last_notification(product.id)
        assert latest is not None
        assert latest.deal_type == DealType.HISTORICAL_LOW.value
        assert latest.price_at_notification == Decimal("18000.00")
        assert latest.discount_pct == 10.0


@pytest.mark.asyncio
async def test_file_sqlite_creates_parent_directory(tmp_path) -> None:
    db_file = tmp_path / "nested" / "sub" / "deals.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    async with DatabaseRepository(db_url) as repo:
        assert db_file.parent.exists()
        assert await repo.has_site_products("any") is False
