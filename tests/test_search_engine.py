"""Unit tests for the Deal Hunter unified search engine & watchlist store."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from web.engine import SearchEngine, normalize_text


def _seed_db(db_path: Path, products: list[tuple], history: list[tuple]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            site TEXT NOT NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            image_url TEXT,
            category TEXT NOT NULL,
            current_price NUMERIC NOT NULL,
            in_stock INTEGER NOT NULL,
            badges_json TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );
        CREATE TABLE price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            price NUMERIC NOT NULL,
            in_stock INTEGER NOT NULL,
            recorded_at TEXT NOT NULL
        );
        """
    )
    conn.executemany(
        """
        INSERT INTO products (
            site, external_id, title, url, image_url, category,
            current_price, in_stock, badges_json, first_seen_at, last_seen_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        products,
    )
    conn.executemany(
        """
        INSERT INTO price_history (product_id, price, in_stock, recorded_at)
        VALUES (?, ?, ?, ?)
        """,
        history,
    )
    conn.commit()
    conn.close()


def test_normalize_text_handles_turkish_and_urls() -> None:
    assert normalize_text("İtopya Şık-Özel_Üst/Çeket") == "itopya sik ozel ust ceket"
    assert "5060" in normalize_text("/urun/gaming-dual5060-16gb-ram-7500f/")


def test_unified_search_filters_history_and_watchlist(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    t1 = (now - timedelta(days=10)).isoformat()
    t2 = (now - timedelta(days=1)).isoformat()

    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    _seed_db(
        local_db,
        products=[
            (
                "vatanbilgisayar",
                "v1",
                "AMD R5 5500F - RTX 5060 - 16GB RAM",
                "https://www.vatanbilgisayar.com/r5-5500f-rtx-5060-16gb.html",
                None,
                "OEM Hazır Sistemler",
                56515.0,
                1,
                "[]",
                t1,
                t2,
            ),
            (
                "lcw",
                "l1",
                "Siyah Deri Ceket",
                "https://www.lcw.com/siyah-deri-ceket",
                None,
                "Ceket",
                1299.0,
                1,
                "[]",
                t1,
                t2,
            ),
        ],
        history=[
            (1, 60000.0, 1, t1),
            (1, 56515.0, 1, t2),
            (2, 1999.0, 1, t1),
            (2, 1299.0, 1, t2),
        ],
    )

    _seed_db(
        github_db,
        products=[
            (
                "gaminggentr",
                "g1",
                "GAMING-DUAL5060",
                "https://www.gaming.gen.tr/urun/797713/gaming-dual5060-ryzen-5-5500f-rtx-5060-16gb-ram/",
                None,
                "Hazır Sistemler",
                53999.0,
                1,
                "[]",
                t1,
                t2,
            ),
            (
                "pckolik",
                "p1",
                "Placeholder Spike OEM",
                "https://pckolik.com.tr/hazir-sistem/spike",
                None,
                "Hazır Sistemler",
                73999.0,
                1,
                "[]",
                t1,
                t2,
            ),
        ],
        history=[
            (1, 53999.0, 1, t2),
            (2, 274999.0, 1, t1),
            (2, 73999.0, 1, t2),
        ],
    )

    eng = SearchEngine(
        local_db=local_db,
        github_db=github_db,
        watchlist_db=watchlist_db,
    )

    # Smart multi-word search matches URL specs on gaminggentr and title on vatan
    res = eng.search(q="5060 16gb", domain="pc", sort="price_asc")
    assert res["total"] == 2
    assert res["items"][0]["site"] == "gaminggentr"
    assert res["items"][0]["current_price"] == 53999.0
    assert res["items"][1]["site"] == "vatanbilgisayar"

    # Fashion domain isolation
    fash = eng.search(q="ceket", domain="fashion")
    assert fash["total"] == 1
    assert fash["items"][0]["site"] == "lcw"
    assert fash["items"][0]["drop_pct"] > 30.0

    # PcKolik placeholder spike (>50% max_discount_percent) is suppressed from deals
    deals = eng.search(domain="pc", deals_only=True, sort="drop_desc")
    sites_in_deals = [i["site"] for i in deals["items"]]
    assert "pckolik" not in sites_in_deals
    assert "vatanbilgisayar" in sites_in_deals

    # Price history endpoint data
    hist = eng.get_price_history("vatanbilgisayar", "v1")
    assert hist is not None
    assert len(hist["history"]) == 2
    assert hist["history"][0]["price"] == 60000.0
    assert hist["history"][1]["price"] == 56515.0

    # Watchlist target-reached detection
    eng.watchlist.upsert(
        product_key="gaminggentr::g1",
        site="gaminggentr",
        external_id="g1",
        title="GAMING-DUAL5060",
        url="https://www.gaming.gen.tr/urun/797713/gaming-dual5060-ryzen-5-5500f-rtx-5060-16gb-ram/",
        target_price=55000.0,
    )
    wl_items = eng.get_watchlist_enriched()
    assert len(wl_items) == 1
    assert wl_items[0]["target_reached"] is True
    meta = eng.get_meta()
    assert meta["counts"]["watchlist"] == 1
    assert meta["counts"]["watchlist_reached"] == 1
