from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from loguru import logger

from core.database import DatabaseRepository, PriceHistory, Product, ensure_utc, quantize_price
from core.models import (
    AnalyzerConfig,
    CategoryConfig,
    DealEvent,
    DealType,
    ScrapedProduct,
    SiteConfig,
)


def normalize_turkish(text: str) -> str:
    """Case-fold Turkish text properly, preserving İ/i and I/ı distinctions."""
    return (
        text.replace("İ", "i")
        .replace("I", "ı")
        .lower()
        .replace("\u0307", "")
    )


def _calc_discount_pct(reference_price: Decimal, current_price: Decimal) -> float:
    """Calculate percentage drop from `reference_price` to `current_price`."""
    if reference_price <= 0:
        return 0.0
    drop = (reference_price - current_price) / reference_price * Decimal("100")
    return round(float(drop), 2)


class DealAnalyzer:
    """Evaluates scraped products against historical prices to detect genuine deals."""

    def __init__(self, repo: DatabaseRepository, config: AnalyzerConfig) -> None:
        self.repo = repo
        self.config = config

    def _resolve_min_discount_pct(
        self,
        site_cfg: SiteConfig,
        category_cfg: CategoryConfig | None,
        min_discount_override: float | None = None,
    ) -> float:
        if min_discount_override is not None:
            return float(min_discount_override)
        if category_cfg is not None and category_cfg.min_discount_pct is not None:
            return float(category_cfg.min_discount_pct)
        if site_cfg.min_discount_percent is not None:
            return float(site_cfg.min_discount_percent)
        if site_cfg.min_discount_pct is not None:
            return float(site_cfg.min_discount_pct)
        return float(self.config.default_min_discount_pct)

    def _resolve_special_keywords(
        self, category_cfg: CategoryConfig | None
    ) -> list[str]:
        keywords: list[str] = []
        seen: set[str] = set()
        sources = list(self.config.special_deal_keywords)
        if category_cfg is not None:
            sources.extend(category_cfg.special_deal_keywords)
        for kw in sources:
            norm = normalize_turkish(kw).strip()
            if norm and norm not in seen:
                seen.add(norm)
                keywords.append(kw)
        return keywords

    def _match_special_keyword(
        self,
        scraped: ScrapedProduct,
        category_cfg: CategoryConfig | None,
    ) -> str | None:
        keywords = self._resolve_special_keywords(category_cfg)
        haystacks = [normalize_turkish(b) for b in scraped.badges]
        haystacks.append(normalize_turkish(scraped.title))

        for kw in keywords:
            norm_kw = normalize_turkish(kw).strip()
            if not norm_kw:
                continue
            for text in haystacks:
                if norm_kw in text:
                    return kw
        return None

    def _detect_pre_sale_spike(
        self,
        history: list[PriceHistory],
        median_price_30d: Decimal,
        now: datetime,
    ) -> tuple[bool, Decimal]:
        """Detect whether the price spiked artificially within `fake_discount_window_days`.

        Returns `(spike_detected, baseline_price)` where `baseline_price` represents
        the pre-spike reference price used to judge whether the new drop is genuine.
        """
        window_cutoff = now - timedelta(days=self.config.fake_discount_window_days)
        spike_factor = Decimal("1") + (
            Decimal(str(self.config.fake_discount_spike_pct)) / Decimal("100")
        )

        pre_window_prices: list[Decimal] = []
        window_entries: list[tuple[datetime, Decimal]] = []

        for row in history:
            row_price = quantize_price(row.price)
            if row_price <= 0:
                continue
            row_time = ensure_utc(row.recorded_at)
            if row_time < window_cutoff:
                pre_window_prices.append(row_price)
            else:
                window_entries.append((row_time, row_price))

        if not window_entries:
            return False, median_price_30d

        recent_prices = [p for _, p in window_entries]
        recent_max = max(recent_prices)

        # Baseline from prices prior to the fake-discount window (if available) and 30d median.
        baseline = median_price_30d
        pre_window_median: Decimal | None = None
        if pre_window_prices:
            pre_window_median = quantize_price(median(pre_window_prices))
            baseline = min(baseline, pre_window_median)

        # Case 1: Recent price spiked >= fake_discount_spike_pct above the 30d/pre-window baseline.
        if baseline > 0 and recent_max >= baseline * spike_factor:
            return True, baseline

        # Case 2: Within the recent window itself, price jumped >= fake_discount_spike_pct
        # from an earlier observed price (covers short histories / rapid hikes).
        if len(recent_prices) >= 2:
            running_min = recent_prices[0]
            for price in recent_prices[1:]:
                if running_min > 0 and price >= running_min * spike_factor:
                    return True, min(baseline, running_min)
                if price < running_min:
                    running_min = price

        # When no spike occurred and recent prices only moved at/below the pre-window baseline,
        # preserve the pre-window baseline so deduplicated multi-day history is not diluted
        # by multiple intraday flash-sale ticks.
        if pre_window_median is not None and recent_max <= pre_window_median:
            baseline = max(median_price_30d, pre_window_median)

        return False, baseline

    async def _passes_cooldown(
        self,
        product_id: int,
        current_price: Decimal,
        now: datetime,
    ) -> bool:
        """Return True if notification is allowed under cooldown & extra-drop override rules."""
        last_notif = await self.repo.get_last_notification(product_id)
        if last_notif is None:
            return True

        last_sent = ensure_utc(last_notif.sent_at)
        elapsed_hours = (now - last_sent).total_seconds() / 3600.0
        if elapsed_hours >= self.config.cooldown_hours:
            return True

        last_price = quantize_price(last_notif.price_at_notification)
        extra_drop_pct = _calc_discount_pct(last_price, current_price)
        if extra_drop_pct >= self.config.cooldown_override_extra_drop_pct:
            logger.info(
                "Cooldown overridden for product_id={}: extra drop {:.2f}% >= {:.2f}% (last={} -> now={})",
                product_id,
                extra_drop_pct,
                self.config.cooldown_override_extra_drop_pct,
                last_price,
                current_price,
            )
            return True

        logger.debug(
            "Notification suppressed by cooldown for product_id={}: elapsed={:.2f}h < {:.2f}h, extra_drop={:.2f}%",
            product_id,
            elapsed_hours,
            self.config.cooldown_hours,
            extra_drop_pct,
        )
        return False

    async def evaluate(
        self,
        scraped: ScrapedProduct,
        site_cfg: SiteConfig,
        category_cfg: CategoryConfig | None = None,
        seed_mode: bool = False,
        min_discount_override: float | None = None,
    ) -> tuple[Product, DealEvent | None]:
        """Persist the scraped product and evaluate whether it qualifies as a deal event."""
        now = ensure_utc(scraped.scraped_at)
        current_price = quantize_price(scraped.price)

        # Fetch existing product & historical prices BEFORE upserting.
        existing_product = await self.repo.get_product(
            scraped.site, scraped.external_id
        )
        history: list[PriceHistory] = []
        prior_all_time_low: Decimal | None = None
        if existing_product is not None:
            history = await self.repo.get_price_history(
                existing_product.id,
                days=self.config.history_days,
                reference_time=now,
            )
            prior_all_time_low = await self.repo.get_all_time_low_price(
                existing_product.id
            )

        product, is_new = await self.repo.upsert_product_and_history(scraped)

        if seed_mode:
            return product, None

        if not scraped.in_stock:
            return product, None

        min_discount_pct = self._resolve_min_discount_pct(
            site_cfg,
            category_cfg,
            min_discount_override=min_discount_override,
        )

        # 1. New product with special deal keyword in badges or title.
        if is_new or existing_product is None:
            if not site_cfg.notify_new_special_deal:
                return product, None
            matched_kw = self._match_special_keyword(scraped, category_cfg)
            if matched_kw is None:
                return product, None

            discount_pct = 0.0
            if scraped.old_price is not None:
                old_price_q = quantize_price(scraped.old_price)
                if old_price_q > current_price > 0:
                    discount_pct = _calc_discount_pct(old_price_q, current_price)

            event = DealEvent(
                product=scraped,
                deal_type=DealType.NEW_SPECIAL_DEAL,
                previous_price=scraped.old_price,
                historical_low=current_price,
                median_price_30d=None,
                discount_pct=discount_pct,
                reason=f"Yeni özel fırsat ürünü ('{matched_kw}')",
                is_historical_low=False,
            )
            return product, event

        # Extract historical metrics for existing product.
        previous_price = quantize_price(existing_product.current_price)
        history_prices = [
            quantize_price(h.price) for h in history if quantize_price(h.price) > 0
        ]
        if not history_prices:
            history_prices = [previous_price]

        historical_low = min(history_prices)
        all_time_low = (
            min(historical_low, quantize_price(prior_all_time_low))
            if prior_all_time_low is not None
            else historical_low
        )
        median_price_30d = quantize_price(median(history_prices))

        # 2. Back in stock transition (False -> True).
        if not existing_product.in_stock and scraped.in_stock and site_cfg.notify_back_in_stock:
            discount_pct = (
                _calc_discount_pct(previous_price, current_price)
                if previous_price > current_price
                else 0.0
            )
            event = DealEvent(
                product=scraped,
                deal_type=DealType.BACK_IN_STOCK,
                previous_price=previous_price,
                historical_low=historical_low,
                all_time_low=all_time_low,
                median_price_30d=median_price_30d,
                discount_pct=discount_pct,
                reason="Ürün yeniden stoğa girdi",
                is_historical_low=current_price < all_time_low,
            )
            if not await self._passes_cooldown(product.id, current_price, now):
                return product, None
            return product, event

        # 3. Price drop & fake discount analysis (product already in stock).
        if current_price >= previous_price or current_price <= 0:
            return product, None

        # Guard against inflated-then-reverted fake discounts across both 30d and all-time history:
        # the new price must be genuinely below both 30d low and all-time low.
        floor_price = min(historical_low, all_time_low)
        drop_vs_floor = _calc_discount_pct(floor_price, current_price)
        if current_price >= floor_price or drop_vs_floor < self.config.min_drop_below_low_pct:
            logger.info(
                "Fake/reverted discount rejected for {}:{} '{}' "
                "(prev={}, new={}, low_30d={}, all_time_low={}, drop_vs_floor={:.2f}% < {:.2f}%)",
                scraped.site,
                scraped.external_id,
                scraped.title,
                previous_price,
                current_price,
                historical_low,
                all_time_low,
                drop_vs_floor,
                self.config.min_drop_below_low_pct,
            )
            return product, None

        spike_detected, baseline_price = self._detect_pre_sale_spike(
            history=history,
            median_price_30d=median_price_30d,
            now=now,
        )

        drop_vs_median = _calc_discount_pct(median_price_30d, current_price)
        drop_vs_baseline = _calc_discount_pct(baseline_price, current_price)
        drop_vs_low = _calc_discount_pct(historical_low, current_price)
        is_hist_low = current_price < historical_low

        if spike_detected:
            # A pre-sale price hike occurred recently. Reject unless the new price
            # is genuinely below the pre-spike baseline/median by at least min_discount_pct
            # (or beats historical_low by at least min_discount_pct).
            genuine_drop_after_spike = (
                drop_vs_baseline >= min_discount_pct
                and (drop_vs_median >= min_discount_pct or is_hist_low)
            )
            if not genuine_drop_after_spike:
                logger.info(
                    "Fake discount rejected for {}:{} '{}' (prev={}, new={}, median_30d={}, baseline={}, low={})",
                    scraped.site,
                    scraped.external_id,
                    scraped.title,
                    previous_price,
                    current_price,
                    median_price_30d,
                    baseline_price,
                    historical_low,
                )
                return product, None

        event: DealEvent | None = None

        # Historical low check: strictly below 30d low AND meets discount threshold vs low or median/baseline.
        if is_hist_low and (
            drop_vs_low >= min_discount_pct
            or drop_vs_median >= min_discount_pct
            or drop_vs_baseline >= min_discount_pct
        ):
            effective_discount = max(drop_vs_baseline, drop_vs_low) if not spike_detected else drop_vs_baseline
            event = DealEvent(
                product=scraped,
                deal_type=DealType.HISTORICAL_LOW,
                previous_price=previous_price,
                historical_low=historical_low,
                all_time_low=all_time_low,
                median_price_30d=median_price_30d,
                discount_pct=effective_discount,
                reason=f"Tüm zamanların en düşük fiyatı (%{effective_discount:.1f} indirim)",
                is_historical_low=True,
            )
        else:
            # Regular genuine price drop vs baseline/median.
            effective_drop = drop_vs_baseline if spike_detected else max(drop_vs_median, drop_vs_baseline)
            if effective_drop >= min_discount_pct:
                event = DealEvent(
                    product=scraped,
                    deal_type=DealType.PRICE_DROP,
                    previous_price=previous_price,
                    historical_low=historical_low,
                    all_time_low=all_time_low,
                    median_price_30d=median_price_30d,
                    discount_pct=effective_drop,
                    reason=f"30 günlük medyan fiyata göre %{effective_drop:.1f} gerçek indirim",
                    is_historical_low=False,
                )

        if event is None:
            return product, None

        if (
            site_cfg.max_discount_percent is not None
            and event.discount_pct > site_cfg.max_discount_percent
        ):
            logger.info(
                "Anomalous placeholder discount rejected for {}:{} '{}' ({:.1f}% > max {:.1f}%, prev={} -> new={})",
                scraped.site,
                scraped.external_id,
                scraped.title,
                event.discount_pct,
                site_cfg.max_discount_percent,
                previous_price,
                current_price,
            )
            return product, None

        if not await self._passes_cooldown(product.id, current_price, now):
            return product, None

        return product, event

    analyze = evaluate
