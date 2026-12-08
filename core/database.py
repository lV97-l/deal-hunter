from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
    select,
)
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from core.models import DealEvent, DealType, ScrapedProduct

_TWO_PLACES = Decimal("0.01")


def ensure_utc(dt: datetime) -> datetime:
    """Return a timezone-aware UTC datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def quantize_price(value: Decimal | float | int | str) -> Decimal:
    """Normalize monetary values to two decimal places."""
    return Decimal(str(value)).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("site", "external_id", name="uq_products_site_external_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str] = mapped_column(String(1024), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    category: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    current_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    in_stock: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    badges_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    price_history: Mapped[list[PriceHistory]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    notifications: Mapped[list[SentNotification]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def badges(self) -> list[str]:
        try:
            parsed = json.loads(self.badges_json or "[]")
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []


class PriceHistory(Base):
    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    in_stock: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    product: Mapped[Product] = relationship(back_populates="price_history")


class SentNotification(Base):
    __tablename__ = "sent_notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    deal_type: Mapped[str] = mapped_column(String(64), nullable=False)
    price_at_notification: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    discount_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    product: Mapped[Product] = relationship(back_populates="notifications")


class DatabaseRepository:
    """Async SQLAlchemy 2.0 repository compatible with SQLite (aiosqlite) and PostgreSQL (asyncpg)."""

    def __init__(self, database_url: str, echo: bool = False) -> None:
        self.database_url = database_url
        url = make_url(database_url)
        is_sqlite = url.drivername.startswith("sqlite")

        if is_sqlite and url.database:
            if url.database != ":memory:" and not url.database.startswith("file::memory:"):
                db_path = Path(url.database)
                if db_path.parent and str(db_path.parent) not in ("", "."):
                    db_path.parent.mkdir(parents=True, exist_ok=True)

        engine_kwargs: dict[str, Any] = {"echo": echo, "future": True}
        if not is_sqlite:
            engine_kwargs["pool_pre_ping"] = True

        self.engine: AsyncEngine = create_async_engine(database_url, **engine_kwargs)

        if is_sqlite:

            @event.listens_for(self.engine.sync_engine, "connect")
            def _enable_sqlite_fk(dbapi_connection: Any, _connection_record: Any) -> None:
                cursor = dbapi_connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                finally:
                    cursor.close()

        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    async def __aenter__(self) -> DatabaseRepository:
        await self.init_db()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def init_db(self) -> None:
        """Create all tables if they do not exist."""
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        """Dispose the async engine and release pooled connections."""
        await self.engine.dispose()

    async def has_site_products(self, site: str) -> bool:
        """Return True if at least one product is already stored for the given site."""
        async with self.session_factory() as session:
            stmt = select(Product.id).where(Product.site == site).limit(1)
            result = await session.execute(stmt)
            return result.scalar_one_or_none() is not None

    async def get_product(self, site: str, external_id: str) -> Product | None:
        """Fetch a single product by (site, external_id)."""
        async with self.session_factory() as session:
            stmt = select(Product).where(
                Product.site == site,
                Product.external_id == external_id,
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def upsert_product_and_history(
        self, scraped: ScrapedProduct
    ) -> tuple[Product, bool]:
        """Insert or update a product and append PriceHistory only when new, price changed, or stock changed."""
        now = ensure_utc(scraped.scraped_at)
        price = quantize_price(scraped.price)
        badges_json = json.dumps(scraped.badges, ensure_ascii=False)

        async with self.session_factory() as session:
            stmt = select(Product).where(
                Product.site == scraped.site,
                Product.external_id == scraped.external_id,
            )
            result = await session.execute(stmt)
            product = result.scalar_one_or_none()

            if product is None:
                product = Product(
                    site=scraped.site,
                    external_id=scraped.external_id,
                    title=scraped.title,
                    url=scraped.url,
                    image_url=scraped.image_url,
                    category=scraped.category,
                    current_price=price,
                    in_stock=scraped.in_stock,
                    badges_json=badges_json,
                    first_seen_at=now,
                    last_seen_at=now,
                )
                session.add(product)
                await session.flush()

                history_entry = PriceHistory(
                    product_id=product.id,
                    price=price,
                    in_stock=scraped.in_stock,
                    recorded_at=now,
                )
                session.add(history_entry)
                await session.commit()
                await session.refresh(product)
                return product, True

            previous_price = quantize_price(product.current_price)
            price_changed = previous_price != price
            stock_changed = bool(product.in_stock) != bool(scraped.in_stock)

            product.title = scraped.title
            product.url = scraped.url
            if scraped.image_url is not None:
                product.image_url = scraped.image_url
            if scraped.category:
                product.category = scraped.category
            product.current_price = price
            product.in_stock = scraped.in_stock
            product.badges_json = badges_json
            product.last_seen_at = now

            if price_changed or stock_changed:
                history_entry = PriceHistory(
                    product_id=product.id,
                    price=price,
                    in_stock=scraped.in_stock,
                    recorded_at=now,
                )
                session.add(history_entry)

            await session.commit()
            await session.refresh(product)
            return product, False

    async def get_price_history(
        self,
        product_id: int,
        days: int = 30,
        reference_time: datetime | None = None,
    ) -> list[PriceHistory]:
        """Return chronological price history rows for a product within the last `days` days."""
        ref = ensure_utc(reference_time) if reference_time is not None else datetime.now(timezone.utc)
        cutoff = ref - timedelta(days=days)

        async with self.session_factory() as session:
            stmt = (
                select(PriceHistory)
                .where(
                    PriceHistory.product_id == product_id,
                    PriceHistory.recorded_at >= cutoff,
                )
                .order_by(PriceHistory.recorded_at.asc(), PriceHistory.id.asc())
            )
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def get_all_time_low_price(self, product_id: int) -> Decimal | None:
        """Return the lowest positive historical price ever recorded for a product."""
        async with self.session_factory() as session:
            stmt = (
                select(PriceHistory.price)
                .where(
                    PriceHistory.product_id == product_id,
                    PriceHistory.price > 0,
                )
                .order_by(PriceHistory.price.asc())
                .limit(1)
            )
            result = await session.execute(stmt)
            val = result.scalar_one_or_none()
            return quantize_price(val) if val is not None else None

    async def get_last_notification(self, product_id: int) -> SentNotification | None:
        """Return the most recent sent notification for a product, if any."""
        async with self.session_factory() as session:
            stmt = (
                select(SentNotification)
                .where(SentNotification.product_id == product_id)
                .order_by(SentNotification.sent_at.desc(), SentNotification.id.desc())
                .limit(1)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def record_notification(
        self,
        product_id: int,
        event: DealEvent,
        sent_at: datetime | None = None,
    ) -> SentNotification:
        """Persist a sent deal notification for cooldown tracking and audit."""
        timestamp = ensure_utc(sent_at) if sent_at is not None else datetime.now(timezone.utc)
        deal_type_str = (
            event.deal_type.value
            if isinstance(event.deal_type, DealType)
            else str(event.deal_type)
        )
        notif = SentNotification(
            product_id=product_id,
            deal_type=deal_type_str,
            price_at_notification=quantize_price(event.product.price),
            discount_pct=float(event.discount_pct),
            sent_at=timestamp,
        )
        async with self.session_factory() as session:
            session.add(notif)
            await session.commit()
            await session.refresh(notif)
            return notif
