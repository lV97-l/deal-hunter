from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class DealType(str, Enum):
    PRICE_DROP = "price_drop"
    HISTORICAL_LOW = "historical_low"
    BACK_IN_STOCK = "back_in_stock"
    NEW_SPECIAL_DEAL = "new_special_deal"


class ScrapedProduct(BaseModel):
    site: str
    external_id: str
    title: str
    url: str
    price: Decimal
    old_price: Decimal | None = None
    currency: str = "TRY"
    in_stock: bool = True
    image_url: str | None = None
    category: str = ""
    badges: list[str] = Field(default_factory=list)
    scraped_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DealEvent(BaseModel):
    product: ScrapedProduct
    deal_type: DealType
    previous_price: Decimal | None = None
    historical_low: Decimal | None = None
    all_time_low: Decimal | None = None
    median_price_30d: Decimal | None = None
    discount_pct: float = 0.0
    reason: str
    is_historical_low: bool = False


class SelectorsConfig(BaseModel):
    item: str
    title: str
    price: str
    old_price: str | None = None
    url: str
    image: str | None = None
    stock: str | None = None
    out_of_stock_keywords: list[str] = Field(
        default_factory=lambda: [
            "tükendi",
            "stokta yok",
            "temin edilemiyor",
            "gelince haber ver",
            "stok yok",
            "stoktan tükendi",
            "satışa kapalı",
            "out of stock",
            "sold out",
        ]
    )
    badge: str | None = None
    id_attr: str | None = None


class ApiMappingConfig(BaseModel):
    items_path: str
    id: str
    title: str
    price: str
    old_price: str | None = None
    url: str
    url_prefix: str = ""
    image: str | None = None
    in_stock: str | None = None
    badges: str | None = None


class CategoryConfig(BaseModel):
    name: str
    url: str
    min_discount_pct: float | None = None
    max_pages: int = 1
    page_param: str | None = None
    special_deal_keywords: list[str] = Field(
        default_factory=lambda: [
            "web'e özel",
            "webe özel",
            "fırsat",
            "kampanya",
            "şok",
        ]
    )


class SiteConfig(BaseModel):
    name: str
    enabled: bool = True
    type: Literal["html", "api", "inditex"] = "html"
    base_url: str
    runner: Literal["github", "local", "both"] = "github"
    telegram_chat_id_env: str | None = None
    min_discount_percent: float | None = None
    max_discount_percent: float | None = None
    notify_back_in_stock: bool = False
    notify_new_special_deal: bool = False
    use_playwright: bool = False
    playwright_fallback: bool = True
    interval_seconds: int = 180
    jitter_seconds: int = 45
    min_discount_pct: float = 10.0
    headers: dict[str, str] = Field(default_factory=dict)
    selectors: SelectorsConfig | None = None
    api_mapping: ApiMappingConfig | None = None
    categories: list[CategoryConfig] = Field(default_factory=list)

    def resolve_telegram_chat_id(self, default_chat_id: str | None = None) -> str | None:
        """Resolve this site's Telegram chat ID from its configured env var, with fallback."""
        if self.telegram_chat_id_env:
            env_value = os.getenv(self.telegram_chat_id_env, "").strip()
            if env_value:
                return env_value
        return default_chat_id


class AnalyzerConfig(BaseModel):
    history_days: int = 30
    default_min_discount_pct: float = 10.0
    fake_discount_window_days: int = 7
    fake_discount_spike_pct: float = 15.0
    min_drop_below_low_pct: float = 2.0
    cooldown_hours: float = 6.0
    cooldown_override_extra_drop_pct: float = 3.0
    special_deal_keywords: list[str] = Field(
        default_factory=lambda: [
            "web'e özel",
            "webe özel",
            "fırsat",
            "kampanya",
            "şok",
            "indirim",
        ]
    )


class TelegramConfig(BaseModel):
    chat_id: str | None = None
    rate_limit_per_second: float = 1.0
    max_retries: int = 3
    send_photo: bool = True


class AppConfig(BaseModel):
    database_url: str = "sqlite+aiosqlite:///./data/deal_hunter.db"
    log_level: str = "INFO"
    analyzer: AnalyzerConfig = Field(default_factory=AnalyzerConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    sites: list[SiteConfig] = Field(default_factory=list)


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load application configuration from a YAML file with environment overrides."""
    config_path = Path(path)
    raw_data: dict = {}
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if isinstance(loaded, dict):
                raw_data = loaded

    env_db_url = os.getenv("DATABASE_URL")
    if env_db_url:
        raw_data["database_url"] = env_db_url

    env_log_level = os.getenv("LOG_LEVEL")
    if env_log_level:
        raw_data["log_level"] = env_log_level

    return AppConfig.model_validate(raw_data)
