from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import load_dotenv
from loguru import logger

from core.analyzer import DealAnalyzer
from core.database import DatabaseRepository
from core.models import AppConfig, SiteConfig, load_config
from core.notifier import TelegramNotifier
from scrapers.api_scraper import ApiScraper
from scrapers.base import BaseScraper
from scrapers.generic_html import GenericHtmlScraper
from scrapers.inditex_scraper import InditexScraper


def configure_logging(log_level: str = "INFO") -> None:
    """Configure loguru with console output and rotating log file."""
    logger.remove()
    level = log_level.upper()

    logger.add(
        sys.stderr,
        level=level,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        ),
    )

    log_path = Path("logs") / "deal_hunter.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger.add(
        str(log_path),
        level=level,
        rotation="10 MB",
        retention="14 days",
        encoding="utf-8",
        enqueue=False,
    )


def create_scraper(site_cfg: SiteConfig, proxy_url: str | None = None) -> BaseScraper:
    """Instantiate the appropriate scraper for a site configuration."""
    if site_cfg.type == "api":
        return ApiScraper(site_config=site_cfg, proxy_url=proxy_url)
    if site_cfg.type == "inditex":
        return InditexScraper(site_config=site_cfg, proxy_url=proxy_url)
    return GenericHtmlScraper(site_config=site_cfg, proxy_url=proxy_url)


async def run_site_job(
    site_cfg: SiteConfig,
    repo: DatabaseRepository,
    analyzer: DealAnalyzer,
    notifier: TelegramNotifier,
    proxy_url: str | None = None,
    force_seed: bool = False,
) -> dict[str, Any]:
    """Run one scrape + analyze + notify cycle for a single site."""
    has_existing = await repo.has_site_products(site_cfg.name)
    auto_seed = force_seed or not has_existing

    if auto_seed:
        reason = "--seed bayrağı aktif" if force_seed else "ilk çalışma (soğuk başlangıç)"
        logger.info(
            "[{}] Sessiz seed modu aktif ({}); ürünler kaydedilecek, bildirim gönderilmeyecek.",
            site_cfg.name,
            reason,
        )

    scraped_count = 0
    deals_count = 0
    notified_count = 0
    errors_count = 0
    site_chat_id = site_cfg.resolve_telegram_chat_id(default_chat_id=notifier.chat_id)

    scraper = create_scraper(site_cfg, proxy_url=proxy_url)
    async with scraper:
        for category in site_cfg.categories:
            try:
                products = await scraper.scrape_category(category)
            except Exception as exc:
                errors_count += 1
                logger.exception(
                    "[{}] '{}' kategorisi taranırken hata oluştu: {}",
                    site_cfg.name,
                    category.name,
                    exc,
                )
                continue

            logger.info(
                "[{}] '{}' kategorisinden {} ürün çekildi.",
                site_cfg.name,
                category.name,
                len(products),
            )

            for scraped in products:
                scraped_count += 1
                try:
                    product, event = await analyzer.evaluate(
                        scraped,
                        site_cfg,
                        category_cfg=category,
                        seed_mode=auto_seed,
                        min_discount_override=site_cfg.min_discount_percent,
                    )
                    if event is not None:
                        deals_count += 1
                        sent = await notifier.send_deal(event, chat_id=site_chat_id)
                        if sent:
                            await repo.record_notification(product.id, event)
                            notified_count += 1
                except Exception as exc:
                    errors_count += 1
                    logger.exception(
                        "[{}] Ürün işlenirken hata ({}): {}",
                        site_cfg.name,
                        scraped.title,
                        exc,
                    )

    logger.info(
        "[{}] Tur tamamlandı | taranan={}, fırsat={}, bildirim={}, hata={}, seed={}",
        site_cfg.name,
        scraped_count,
        deals_count,
        notified_count,
        errors_count,
        auto_seed,
    )
    return {
        "site": site_cfg.name,
        "scraped": scraped_count,
        "deals": deals_count,
        "notified": notified_count,
        "errors": errors_count,
        "seed_mode": auto_seed,
    }


def build_sqlite_url(db_path: str) -> str:
    """Convert a filesystem path (relative or absolute) to a sqlite+aiosqlite URL."""
    posix = Path(db_path).as_posix()
    return f"sqlite+aiosqlite:///{posix}"


def matches_runner(site_runner: str, target_runner: str) -> bool:
    """Return True if a site's runner setting matches the requested CLI runner."""
    if target_runner == "all":
        return True
    if target_runner == "github":
        return site_runner in ("github", "both")
    if target_runner == "local":
        return site_runner in ("local", "both")
    raise ValueError(f"Geçersiz runner değeri: {target_runner}")


def select_sites(
    config: AppConfig,
    site_name: str | None,
    runner: str = "all",
) -> list[SiteConfig]:
    """Select enabled sites (filtered by runner), or a specific site by name (case-insensitive)."""
    if site_name:
        target = site_name.strip().lower()
        matched = [s for s in config.sites if s.name.strip().lower() == target]
        if not matched:
            available = ", ".join(s.name for s in config.sites) or "(yok)"
            raise ValueError(
                f"'{site_name}' adlı site config içinde bulunamadı. Mevcut siteler: {available}"
            )
        return matched
    return [
        s
        for s in config.sites
        if s.enabled and matches_runner(s.runner, runner)
    ]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deal-hunter",
        description="Türkiye e-ticaret fiyat düşüşü ve fırsat takip botu (Telegram).",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="YAML yapılandırma dosyasının yolu (varsayılan: config.yaml).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Seçili siteler için tek bir tarama turu çalıştır ve çık.",
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Sessiz seed modu: ürünleri ve fiyatları veritabanına kaydet, Telegram bildirimi gönderme.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Tam analiz çalıştır, Telegram API çağırmak yerine bildirimleri logla.",
    )
    parser.add_argument(
        "--site",
        default=None,
        help="Sadece belirtilen isimdeki tek bir siteyi çalıştır.",
    )
    parser.add_argument(
        "--runner",
        choices=["all", "github", "local"],
        default="all",
        help="Çalıştırılacak runner filtresi: all, github veya local (varsayılan: all).",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="SQLite veritabanı dosya yolu override (ör. data/deal_hunter_local.db).",
    )
    return parser


async def run_app(args: argparse.Namespace) -> int:
    load_dotenv()

    config = load_config(args.config)
    if getattr(args, "db_path", None):
        config.database_url = build_sqlite_url(args.db_path)

    configure_logging(config.log_level)

    try:
        target_sites = select_sites(
            config,
            args.site,
            runner=getattr(args, "runner", "all"),
        )
    except ValueError as exc:
        logger.error("{}", exc)
        return 1

    if not target_sites:
        logger.warning("Çalıştırılacak aktif site bulunamadı.")
        return 0

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID") or config.telegram.chat_id
    proxy_url = os.getenv("PROXY_URL") or None

    repo = DatabaseRepository(config.database_url)
    await repo.init_db()

    analyzer = DealAnalyzer(repo=repo, config=config.analyzer)
    notifier = TelegramNotifier(
        bot_token=bot_token,
        chat_id=chat_id,
        config=config.telegram,
        dry_run=args.dry_run,
    )

    scheduler: AsyncIOScheduler | None = None
    try:
        async with notifier:
            if args.once:
                logger.info(
                    "Tek seferlik paralel tarama başlatılıyor ({} site, maks. 4 eşzamanlı)...",
                    len(target_sites),
                )
                semaphore = asyncio.Semaphore(4)

                async def _bounded_run(site_cfg: SiteConfig) -> dict[str, Any]:
                    async with semaphore:
                        return await run_site_job(
                            site_cfg=site_cfg,
                            repo=repo,
                            analyzer=analyzer,
                            notifier=notifier,
                            proxy_url=proxy_url,
                            force_seed=args.seed,
                        )

                results = await asyncio.gather(
                    *(_bounded_run(s) for s in target_sites),
                    return_exceptions=True,
                )
                for site_cfg, res in zip(target_sites, results):
                    if isinstance(res, Exception):
                        logger.error("[{}] Tarama hatası: {}", site_cfg.name, res)
                return 0

            # Scheduler mode
            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()

            def _request_shutdown(signum: int, _frame: Any = None) -> None:
                logger.info("Kapatma sinyali alındı ({}), güvenli kapanış başlatılıyor...", signum)
                loop.call_soon_threadsafe(stop_event.set)

            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    signal.signal(sig, _request_shutdown)
                except (ValueError, OSError, AttributeError):
                    pass

            logger.info(
                "Başlangıç taraması başlatılıyor ({} site)...",
                len(target_sites),
            )
            initial_tasks = [
                run_site_job(
                    site_cfg=site_cfg,
                    repo=repo,
                    analyzer=analyzer,
                    notifier=notifier,
                    proxy_url=proxy_url,
                    force_seed=args.seed,
                )
                for site_cfg in target_sites
            ]
            results = await asyncio.gather(*initial_tasks, return_exceptions=True)
            for site_cfg, res in zip(target_sites, results):
                if isinstance(res, Exception):
                    logger.error("[{}] Başlangıç turu hatası: {}", site_cfg.name, res)

            scheduler = AsyncIOScheduler()
            for site_cfg in target_sites:
                scheduler.add_job(
                    run_site_job,
                    trigger=IntervalTrigger(
                        seconds=site_cfg.interval_seconds,
                        jitter=site_cfg.jitter_seconds,
                    ),
                    kwargs={
                        "site_cfg": site_cfg,
                        "repo": repo,
                        "analyzer": analyzer,
                        "notifier": notifier,
                        "proxy_url": proxy_url,
                        "force_seed": args.seed,
                    },
                    id=f"site_{site_cfg.name}",
                    name=f"Scrape {site_cfg.name}",
                    max_instances=1,
                    coalesce=True,
                )
                logger.info(
                    "[{}] Zamanlayıcıya eklendi: her {} sn (+/- {} sn jitter).",
                    site_cfg.name,
                    site_cfg.interval_seconds,
                    site_cfg.jitter_seconds,
                )

            scheduler.start()
            logger.info("Zamanlayıcı çalışıyor. Durdurmak için Ctrl+C basın.")
            await stop_event.wait()
            return 0
    finally:
        if scheduler is not None and scheduler.running:
            scheduler.shutdown(wait=False)
            logger.info("Zamanlayıcı durduruldu.")
        await repo.close()
        logger.info("Veritabanı bağlantısı kapatıldı.")


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run_app(args))
    except KeyboardInterrupt:
        logger.info("Kullanıcı tarafından durduruldu (KeyboardInterrupt).")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
