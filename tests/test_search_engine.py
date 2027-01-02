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
    from web.engine import canonicalize_category

    assert normalize_text("İtopya Şık-Özel_Üst/Çeket") == "itopya sik ozel ust ceket"
    assert "5060" in normalize_text("/urun/gaming-dual5060-16gb-ram-7500f/")
    assert canonicalize_category("Ekran Kartları", "pc") == "Ekran Kartı"
    assert canonicalize_category("OEM Hazır Sistemler", "pc") == "Hazır Sistem"
    assert canonicalize_category("Gaming Notebook", "pc") == "Laptop"
    assert canonicalize_category("İşlemciler", "pc") == "İşlemci"
    assert canonicalize_category("Triko İndirim", "fashion") == "Kazak & Triko"
    assert canonicalize_category("Dış Giyim İndirim", "fashion") == "Mont & Kaban"
    assert canonicalize_category("Elbise & Etek İndirim", "fashion") == "Elbise & Etek"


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


def test_stale_products_marked_out_of_stock_and_unchanged_chart_extended(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    t_old = (now - timedelta(days=5)).isoformat()
    t_recent = (now - timedelta(minutes=10)).isoformat()

    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    _seed_db(
        local_db,
        products=[
            (
                "tebilon",
                "active_unchanged",
                "RTX 5060 Active",
                "https://www.tebilon.com/rtx-5060-active/",
                None,
                "Ekran Kartı",
                20000.0,
                1,
                "[]",
                t_old,
                t_recent,
            ),
            (
                "tebilon",
                "stale_removed",
                "RTX 5060 Stale",
                "https://www.tebilon.com/rtx-5060-stale/",
                None,
                "Ekran Kartı",
                19000.0,
                1,
                "[]",
                t_old,
                t_old,
            ),
        ],
        history=[
            (1, 20000.0, 1, t_old),
            (2, 19000.0, 1, t_old),
        ],
    )

    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)

    # Stale (>24h behind site's latest scan) is hidden when in_stock_only=True
    in_stock_res = eng.search(q="5060", domain="pc", in_stock_only=True)
    assert in_stock_res["total"] == 1
    assert in_stock_res["items"][0]["external_id"] == "active_unchanged"

    # Unchanged price history extends to last_seen_at with price_unchanged=True
    hist = eng.get_price_history("tebilon", "active_unchanged")
    assert hist is not None
    assert len(hist["history"]) == 2
    assert hist["history"][-1]["synthetic"] is True
    assert hist["price_unchanged"] is True


def test_generic_html_detects_tebilon_tukendi_and_fallback_keywords() -> None:
    from core.models import CategoryConfig, SelectorsConfig, SiteConfig
    from scrapers.generic_html import GenericHtmlScraper

    site_cfg = SiteConfig(
        name="tebilon",
        base_url="https://www.tebilon.com",
        selectors=SelectorsConfig(
            item=".showcase__productBox",
            title=".showcase__title a",
            price=".newPrice",
            url=".showcase__title a",
            stock=".out-of-stock, .stokYok",  # intentionally missing .tukendiButon to test fallback
        ),
        categories=[CategoryConfig(name="Ekran Kartı", url="https://www.tebilon.com/ekran-karti/")],
    )
    html = """
    <div class="showcase__productBox">
      <div class="showcase__title"><a href="/gpu-1/">RTX 5060 Windforce</a></div>
      <div class="newPrice">20.062 TL</div>
      <a class="customButton tukendiButon">GELİNCE HABER VER</a>
    </div>
    <div class="showcase__productBox">
      <div class="showcase__title"><a href="/gpu-2/">RTX 5060 InStock</a></div>
      <div class="newPrice">21.500 TL</div>
      <a class="customButton">SEPETE EKLE</a>
    </div>
    """
    scraper = GenericHtmlScraper(site_cfg)
    products = scraper.parse_html(html, site_cfg.categories[0])
    assert len(products) == 2
    by_title = {p.title: p for p in products}
    assert by_title["RTX 5060 Windforce"].in_stock is False
    assert by_title["RTX 5060 InStock"].in_stock is True


def test_pc_spec_extractor_and_disjunctive_facets(tmp_path: Path) -> None:
    from web.specs import extract_pc_specs

    # Vatan prebuilt without explicit VRAM -> guaranteed RTX 5060 = 8 GB, R5 5500F = AM4/DDR4
    s1 = extract_pc_specs(
        "AMD R5 5500F - RTX 5060 - A520M - 500GB SSD - 16GB RAM",
        "https://www.vatanbilgisayar.com/amd-r5-5500-rtx-5060-a520m-512gb-ssd-16gb-ramw.html",
        "OEM Hazır Sistemler",
    )
    assert s1["product_type"] == "Hazır Sistem"
    assert s1["gpu_model"] == "RTX 5060"
    assert s1["vram"] == "8 GB"
    assert s1["ram"] == "16 GB"
    assert s1["ssd"] == "500-512 GB"
    assert s1["cpu_family"] == "Ryzen 5"
    assert s1["socket"] == "AM4"
    assert s1["ddr"] == "DDR4"

    # Dual-VRAM GPU (RTX 5060 Ti) must NOT guess VRAM when omitted, and MUST capture when explicit
    s2_ambig = extract_pc_specs(
        "AMD R5 7500F - RTX 5060 TI - A620M - 1TB SSD - 32GB RAM",
        "https://example.com/r5-7500f-rtx-5060-ti-1tb-32gb",
        "Hazır Sistemler",
    )
    assert s2_ambig["gpu_model"] == "RTX 5060 Ti"
    assert "vram" not in s2_ambig
    assert s2_ambig["socket"] == "AM5"
    assert s2_ambig["ddr"] == "DDR5"

    s2_explicit = extract_pc_specs(
        "ASUS DUAL GeForce RTX 5060 Ti OC 16GB GDDR7",
        "https://example.com/asus-rtx-5060-ti-16gb",
        "Ekran Kartı",
    )
    assert s2_explicit["product_type"] == "Ekran Kartı"
    assert s2_explicit["vram"] == "16 GB"
    assert s2_explicit["brand"] == "ASUS"

    # Laptop with refresh rate
    s3 = extract_pc_specs(
        "GameRaider FLUX GR16 Intel Core i9-14900HX GeForce RTX 5060 8GB 64GB DDR5 4TB SSD 300Hz",
        "https://www.gaming.gen.tr/urun/800554/gameraider-flux-gr16/",
        "Notebook",
    )
    assert s3["product_type"] == "Laptop"
    assert s3["vram"] == "8 GB"
    assert s3["ram"] == "64 GB"
    assert s3["ssd"] == "4 TB"
    assert s3["refresh_rate"] == "300 Hz+"
    assert "socket" not in s3

    # End-to-end faceted filtering in SearchEngine
    now = datetime.now(timezone.utc).isoformat()
    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"
    _seed_db(
        local_db,
        products=[
            (
                "vatanbilgisayar",
                "g8",
                "MSI GeForce RTX 5060 8GB",
                "https://www.vatanbilgisayar.com/msi-rtx-5060-8gb",
                None,
                "Ekran Kartları",
                19999.0,
                1,
                "[]",
                now,
                now,
            ),
            (
                "vatanbilgisayar",
                "g16",
                "ASUS GeForce RTX 5060 Ti 16GB",
                "https://www.vatanbilgisayar.com/asus-rtx-5060-ti-16gb",
                None,
                "Ekran Kartları",
                26999.0,
                1,
                "[]",
                now,
                now,
            ),
        ],
        history=[(1, 19999.0, 1, now), (2, 26999.0, 1, now)],
    )
    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)
    res = eng.search(domain="pc", spec_filters={"vram": ["8 GB"]})
    assert res["total"] == 1
    assert res["items"][0]["external_id"] == "g8"
    # Disjunctive facet still lists both 8 GB and 16 GB so user can multi-select
    vram_vals = {f["value"] for f in res["facets"]["vram"]}
    assert vram_vals == {"8 GB", "16 GB"}


def test_unwanted_pc_accessory_filter() -> None:
    from core.filters import is_unwanted_pc_accessory

    # Should be filtered out
    assert is_unwanted_pc_accessory("Unitek Type-C to Type-C (100W) 3Mt Hızlı Şarj Kablosu", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("Hawk Gaming HM160 12000DPI Kablosuz Mouse", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("Hawk Gaming HK258GP RGB Türkçe Klavye", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("MSI MPG PCI-E 4.0 X16 Riser Kablo", "Ekran Kartı") is True
    assert is_unwanted_pc_accessory("Dark UGA34 USB 3.0 / 2.0 - VGA Harici Ekran Kartı", "Ekran Kartı") is True
    assert is_unwanted_pc_accessory("AMD Wraith Spire RGB LED İşlemci Soğutucusu", "İşlemci") is True
    assert is_unwanted_pc_accessory("HP Travel 15.6'' Notebook Sırt Çantası", "Notebook") is True
    assert is_unwanted_pc_accessory("Lian Li VECTOR V100R Beyaz ATX Kasa", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("Lexar NM610PRO 1TB Gen3x4 3300/2600MB/sn NVMe PCIe M.2 SSD", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("Lexar THOR RGB 2nd Gen LD5U16G60C36BV-RGS 16GB (1x16GB) DDR5 6000MHz CL36 Ram", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("ASUS PRIME B650M-R DDR5 Soket AM5 Anakart", "OEM Hazır Sistemler") is True
    assert is_unwanted_pc_accessory("Corsair RM750e 750W 80+ Gold Güç Kaynağı", "OEM Hazır Sistemler") is True
    assert is_unwanted_pc_accessory("ASUS TUF Gaming VG249Q3A 23.8 inç 180Hz Monitör", "Gaming Notebook") is True
    # Category mismatch: standalone desktop CPU leaking into Laptop / OEM Hazır Sistemler
    assert is_unwanted_pc_accessory("Intel Core Ultra 5 Processor 250KF Plus Arrow Lake 3.3 GHz 18 Çekirdek 30MB", "Gaming Notebook") is True
    assert is_unwanted_pc_accessory("Intel Core Ultra 5 Processor 250KF Plus Arrow Lake 3.3 GHz 18 Çekirdek 30MB", "OEM Hazır Sistemler") is True

    # Real hardware must NOT be filtered out (even with bundled bag/cooler)
    assert is_unwanted_pc_accessory("Intel Core Ultra 5 Processor 250KF Plus Arrow Lake 3.3 GHz 18 Çekirdek 30MB", "İşlemci") is False
    assert is_unwanted_pc_accessory("AMD Ryzen 5 7500X3D TRAY-GIGABYTE GeForce RTX 5060 EAGLE OC ICE", "Hazır Sistemler") is False
    assert is_unwanted_pc_accessory("MSI NB CYBORG 15 B13WFKG-490XTR I7-13620H 16GB DDR5 RTX5060 GDDR7 8GB", "Notebook") is False
    assert is_unwanted_pc_accessory("XPS 13 Ci7-1165G7 2.80 GHz 8GB 512GB SSD 13.3\" Win10 Pro", "Notebook") is False
    assert is_unwanted_pc_accessory("GameRaider FLUX GR16 Core i9-14900HX RTX 5060 FreeDos Gaming Laptop – Çanta Hediyeli", "Notebook") is False
    assert is_unwanted_pc_accessory("AMD Ryzen 5 3400G + Wraith Spire 3.7GHz İşlemci", "İşlemci") is False
    assert is_unwanted_pc_accessory("ASUS Dual GeForce RTX 5060 OC 8GB", "Ekran Kartı") is False
    assert is_unwanted_pc_accessory("Siyah Deri Ceket", "Ceket") is False
    # Standalone components ARE accepted in their own dedicated categories
    assert is_unwanted_pc_accessory("Lexar NM610PRO 1TB Gen3x4 3300/2600MB/sn NVMe PCIe M.2 SSD", "SSD") is False
    assert is_unwanted_pc_accessory("Lexar THOR RGB 2nd Gen 32GB (2x16GB) DDR5 6000MHz CL36 Ram", "RAM") is False
    assert is_unwanted_pc_accessory("ASUS PRIME B650M-R DDR5 Soket AM5 Micro-ATX Anakart", "Anakart") is False
    assert is_unwanted_pc_accessory("Corsair RM750e 750W 80+ Gold Güç Kaynağı", "PSU") is False
    assert is_unwanted_pc_accessory("Lian Li VECTOR V100R Beyaz ATX Kasa", "Kasa") is False
    # Peripherals/UPS/USB sticks are STILL blocked even inside component categories
    assert is_unwanted_pc_accessory("Tunçmatik 1000VA Kesintisiz Güç Kaynağı UPS", "PSU") is True
    assert is_unwanted_pc_accessory("SanDisk Ultra 128GB USB Bellek", "SSD") is True


def test_new_component_spec_extraction() -> None:
    from web.specs import extract_pc_specs

    s_ram = extract_pc_specs("Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz CL30", "https://ex.com/ram", "RAM")
    assert s_ram["product_type"] == "RAM"
    assert s_ram["ram"] == "32 GB"
    assert s_ram["ddr"] == "DDR5"
    assert s_ram["brand"] == "CORSAIR"

    s_ssd = extract_pc_specs("Samsung 990 PRO 2TB NVMe M.2 SSD", "https://ex.com/ssd", "SSD")
    assert s_ssd["product_type"] == "SSD"
    assert s_ssd["ssd"] == "2 TB"
    assert s_ssd["brand"] == "SAMSUNG"

    s_psu = extract_pc_specs("FSP Hydro G Pro 850W 80+ Gold ATX 3.0 Güç Kaynağı", "https://ex.com/psu", "PSU")
    assert s_psu["product_type"] == "PSU"
    assert s_psu["psu_watt"] == "850W"
    assert s_psu["brand"] == "FSP"

    s_mb = extract_pc_specs("ASUS TUF GAMING B650M-PLUS WIFI AM5 Micro-ATX Anakart", "https://ex.com/mb", "Anakart")
    assert s_mb["product_type"] == "Anakart"
    assert s_mb["socket"] == "AM5"
    assert s_mb["ddr"] == "DDR5"
    assert s_mb["case_form"] == "Micro-ATX"

    s_case = extract_pc_specs("Lian Li Lancool 216 ATX Mid Tower Kasa 750W", "https://ex.com/kasa", "Kasa")
    assert s_case["product_type"] == "Kasa"
    assert s_case["case_form"] == "ATX"
    assert s_case["psu_watt"] == "750W"
    assert s_case["brand"] == "LIAN LI"


def test_gamegaraj_image_selector_skips_badge_icon_and_vram_ignores_system_ram() -> None:
    from core.models import CategoryConfig, SelectorsConfig, SiteConfig
    from scrapers.generic_html import GenericHtmlScraper
    from web.specs import extract_pc_specs

    site_cfg = SiteConfig(
        name="gamegaraj",
        base_url="https://www.gamegaraj.com",
        selectors=SelectorsConfig(
            item="div[data-product-id]",
            title="a[title]",
            price="p.font-extrabold.text-gray-900",
            url="a[title]",
            image="img.js-product-card-fold-image, img.js-product-card-lazy-image, img[data-src], img",
            id_attr="data-product-id",
        ),
        categories=[CategoryConfig(name="Gaming Laptop", url="https://www.gamegaraj.com/laptop/gaming-laptop/")],
    )
    html = """
    <div data-product-id="9643">
      <div class="absolute left-5 top-5 z-10">
        <img src="https://gamegaraj.mncdn.com/Frontend/Img/icon/tekcekımozel.png?v=1" alt="tekcekımozel" />
      </div>
      <picture>
        <img class="js-product-card-lazy-image"
             src="https://gamegaraj.mncdn.com/Frontend/Img/preload-product.jpg"
             data-src="https://gamegaraj.mncdn.com/mnresize/300/300/Products%2FLaptop%2Fslayer-sr7t.webp" />
      </picture>
      <a href="/urun/slayer-sr7t-5060" title="Game Garaj Slayer SR7T-5060 C8 AMD Ryzen 7 255 RTX5060 16GB RAM 500GB SSD 300Hz">
        Game Garaj Slayer SR7T-5060 C8 AMD Ryzen 7 255 RTX5060 16GB RAM 500GB SSD 300Hz
      </a>
      <p class="font-extrabold text-gray-900">78.499 TL</p>
    </div>
    """
    scraper = GenericHtmlScraper(site_cfg)
    products = scraper.parse_html(html, site_cfg.categories[0])
    assert len(products) == 1
    assert "slayer-sr7t.webp" in (products[0].image_url or "")
    assert "Frontend/Img/icon" not in (products[0].image_url or "")

    specs = extract_pc_specs(products[0].title, products[0].url, "Gaming Laptop")
    assert specs["gpu_model"] == "RTX 5060"
    assert specs["vram"] == "8 GB"
    assert specs["ram"] == "16 GB"


def test_web_ui_has_no_emojis_and_meta_exposes_icons(tmp_path: Path) -> None:
    import re
    import pytest
    from fastapi import HTTPException
    from web.app import STATIC_DIR, create_app

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    emoji_re = re.compile(
        "["
        "\U0001F300-\U0001FAFF"
        "\u2600-\u27BF"
        "]"
    )
    assert emoji_re.findall(html) == []
    # Single authoritative category selector (no duplicate category dropdown or sidebar product_type)
    assert 'id="categoryFilter"' not in html
    assert 'key: "product_type"' not in html

    eng = SearchEngine(
        local_db=tmp_path / "local.db",
        github_db=tmp_path / "github.db",
        watchlist_db=tmp_path / "watchlist.db",
    )
    app = create_app(engine=eng, enable_background_sync=False)
    routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
    meta = routes["/api/meta"]()
    icons = meta.get("icons")
    assert isinstance(icons, dict)
    from PIL import Image

    for slug in (
        "logo", "all", "gpu", "cpu", "motherboard", "ram", "ssd",
        "psu", "case", "prebuilt", "laptop", "jacket", "dress",
        "knitwear", "coat", "pants",
        "domain_pc", "domain_fashion", "empty_search", "empty_watchlist",
    ):
        assert slug in icons
        resp = routes["/static/icons/{filename}"](f"{slug}.png")
        icon_path = Path(resp.path)
        assert icon_path.is_file()
        with Image.open(icon_path) as im:
            assert im.mode == "RGBA"
            assert im.getpixel((0, 0))[3] == 0

    serve_icon = routes["/static/icons/{filename}"]
    with pytest.raises(HTTPException) as exc1:
        serve_icon("nonexistent.png")
    assert exc1.value.status_code == 404

    with pytest.raises(HTTPException) as exc2:
        serve_icon("../index.html")
    assert exc2.value.status_code == 404


def test_pc_filter_blocks_chargers_enclosures_optical_lcd_led_kits() -> None:
    from core.filters import is_unwanted_pc_accessory

    # Must block
    assert is_unwanted_pc_accessory(
        "HP 741727-001 19.5V 45W 4.5mm. x 3mm. Orijinal Notebook Şarj Adaptörü", "Notebook"
    )
    assert is_unwanted_pc_accessory(
        "ASUS Cobble USB3.2 Gen 2X1USB-C Gri SSD Kutusu-ESD-A1A", "SSD"
    )
    assert is_unwanted_pc_accessory(
        "ASUS SDRW-08D2S-U Lite USB 2.0 Siyah Optik Okuyucu", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        'CORSAIR XENEON EDGE 14.5" Dokunmatik LCD Siyah Yayıncı Ekranı', "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Thermalright Trofeo Vision 9.16 LCD BLACK Manyetik Type-C Temalı LCD Ekran", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "HYTE LS10 qRGB 330mm Led Şerit 3’lü Paket (ACC-HYTE-LS10-B-3)", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "ASUS TUF Gaming GT502 Horizon Series ARGB Siyah Aydınlatma Kit", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        'Toshiba 2.5" 1TB USB 3.0 Canvio Ready Siyah', "SSD"
    )
    assert is_unwanted_pc_accessory(
        'Toshiba 2.5" 2TB USB3.2 G1 Canvio Siyah', "SSD"
    )
    assert is_unwanted_pc_accessory(
        'Toshiba 2.5" 4TB Canvio Basics Siyah', "SSD"
    )
    assert is_unwanted_pc_accessory(
        "Crucial 1TB X9 Serisi Portable 1050MB/1050MB SSD (Solid State Disk)", "SSD"
    )
    assert is_unwanted_pc_accessory(
        "James Donkey Akira Kablosuz Hall Effect Kahverengi Gamepad (2.4G, Bluetooth, Kablolu) (PC Uyumlu)", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "GamePower Force RGB Kablosuz Beyaz Gamepad (2.4G, Bluetooth, Kablolu) (PC Uyumlu & Taşıma Çantası Hediyeli)", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Lexar NM610PRO 500GB Gen3x4 3300/1700MB/sn NVMe PCIe M.2 SSD Disk (LNM610P500G-RNNNG)", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Intel Core Ultra 5 Processor 250KF Plus Arrow Lake 3.3 GHz 18 Çekirdek 30MB L2 Önbellek Soket 1851 İşlemci Tray", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Lexar THOR RGB 2nd Gen LD5U16G60C36BV-RGS 16GB (1x16GB) DDR5 6000MHz CL36 Ram (Bellek)", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Gigabyte A520M K V2 1.0 DDR4 AMD A520 Soket AM4 DDR4 5100(OC)MHz mATX Gaming (Oyuncu) Anakart", "Kasa"
    )
    assert is_unwanted_pc_accessory(
        "Kingston 128GB USB3.2 Data Traveler EXODIA M", "RAM"
    )

    # Must preserve real hardware & real bundles
    assert not is_unwanted_pc_accessory(
        "GamePower Aura 4*120mm Siyah Fan A-RGB Şerit Led 650W 80+ Bronze Power Supply Gaming Kasa", "Kasa"
    )
    assert not is_unwanted_pc_accessory(
        "Samsung 990 PRO 2TB NVMe SSD Disk + ProArt PA40SU NVMe USB4 SSD Kutusu Bundle", "SSD"
    )
    assert not is_unwanted_pc_accessory(
        'Acer Aspire Lite Al15-32 N4500 FHD UMA 4GB Ram 128 SSD 15.6" W11H Notebook', "Laptop"
    )


def test_extract_pc_specs_ssd_type() -> None:
    from web.specs import extract_pc_specs

    nvme_specs = extract_pc_specs(
        "Kingston 500GB NV3 Gen4 NVMe M.2 SSD (5000MB Okuma / 3000MB Yazma)", "", "SSD"
    )
    assert nvme_specs.get("ssd_type") == "NVMe SSD"

    nvme2_specs = extract_pc_specs(
        "SAMSUNG 1TB 990 PRO NVMe2.0 Dahili SSD Siyah MZ-V9P1T0BW", "", "SSD"
    )
    assert nvme2_specs.get("ssd_type") == "NVMe SSD"

    sata_specs = extract_pc_specs(
        'COLORFUL SL500-256GB SATA 3.0 2.5" 500-450MB/s PCIe 256 GB SSD', "", "SSD"
    )
    assert sata_specs.get("ssd_type") == "SATA SSD"

    sata_simple = extract_pc_specs(
        "GOODRAM 512GB CX400 SATA 3.0 SSD (550MB Okuma / 490MB Yazma)", "", "SSD"
    )
    assert sata_simple.get("ssd_type") == "SATA SSD"


def test_market_check_detects_genuine_market_and_fake_deals(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    t1 = (now - timedelta(days=5)).isoformat()
    t2 = (now - timedelta(hours=1)).isoformat()

    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    # 5 in-stock RTX 5060 Ti 16GB cards:
    # Peers normal prices ~35k-38k, genuine deal at 29.999, fake deal at 59.999 (after -35% drop!)
    _seed_db(
        local_db,
        products=[
            ("vatanbilgisayar", "g1", "ASUS RTX 5060 Ti 16GB Dual", "https://vatan.com/g1", None, "Ekran Kartı", 36000.0, 1, "[]", t1, t2),
            ("itopya", "g2", "MSI RTX 5060 Ti 16GB Ventus", "https://itopya.com/g2", None, "Ekran Kartı", 37000.0, 1, "[]", t1, t2),
            ("sinerji", "g3", "Gigabyte RTX 5060 Ti 16GB Windforce", "https://sinerji.com/g3", None, "Ekran Kartı", 38000.0, 1, "[]", t1, t2),
            ("tebilon", "g4", "Gainward RTX 5060 Ti 16GB Genuine Deal", "https://tebilon.com/g4", None, "Ekran Kartı", 29999.0, 1, "[]", t1, t2),
            ("pckolik", "g5", "PNY RTX 5060 Ti 16GB Fake Deal", "https://pckolik.com/g5", None, "Ekran Kartı", 59999.0, 1, "[]", t1, t2),
        ],
        history=[
            (1, 36000.0, 1, t2),
            (2, 37000.0, 1, t2),
            (3, 38000.0, 1, t2),
            (4, 38000.0, 1, t1),
            (4, 29999.0, 1, t2),
            (5, 89999.0, 1, t1),
            (5, 59999.0, 1, t2),
        ],
    )

    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)
    deals = eng.search(domain="pc", deals_only=True, sort="drop_desc")
    by_id = {i["external_id"]: i for i in deals["items"]}
    assert by_id["g4"]["market_check"]["status"] == "genuine"
    assert by_id["g4"]["market_check"]["label"] == "Gerçek Fırsat"
    assert by_id["g5"]["market_check"]["status"] == "fake"
    assert by_id["g5"]["market_check"]["label"] == "Sahte İndirim"

    # hide_fake_deals removes g5 while preserving g4
    clean_deals = eng.search(domain="pc", deals_only=True, hide_fake_deals=True)
    clean_ids = {i["external_id"] for i in clean_deals["items"]}
    assert "g4" in clean_ids
    assert "g5" not in clean_ids

    # Modal history includes top 3 cheapest peer alternatives
    hist = eng.get_price_history("pckolik", "g5")
    assert hist is not None
    assert len(hist["peer_alternatives"]) == 3
    assert hist["peer_alternatives"][0]["current_price"] == 29999.0


def test_generic_html_extracts_data_srcset_lazy_images() -> None:
    from bs4 import BeautifulSoup
    from scrapers.generic_html import GenericHtmlScraper

    html = (
        '<img class="lazy" '
        'data-srcset="https://cdn.example.com/laptop-1.jpg 200w, https://cdn.example.com/laptop-2.jpg 400w" />'
    )
    img_el = BeautifulSoup(html, "lxml").select_one("img")
    assert GenericHtmlScraper._extract_image_url(img_el, "https://www.teknosa.com") == (
        "https://cdn.example.com/laptop-1.jpg"
    )


def test_special_edition_protected_from_fake_and_median_inflation(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    t1 = (now - timedelta(days=4)).isoformat()
    t2 = (now - timedelta(hours=1)).isoformat()

    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    _seed_db(
        local_db,
        products=[
            # 4 standard RTX 5090 32GB cards (~600k-620k)
            ("vatanbilgisayar", "s1", "MSI RTX 5090 32GB Ventus", "https://vatan.com/s1", None, "Ekran Kartı", 600000.0, 1, "[]", t1, t2),
            ("sinerji", "s2", "Gigabyte RTX 5090 32GB Windforce", "https://sinerji.com/s2", None, "Ekran Kartı", 610000.0, 1, "[]", t1, t2),
            ("tebilon", "s3", "Palit RTX 5090 32GB GameRock", "https://tebilon.com/s3", None, "Ekran Kartı", 620000.0, 1, "[]", t1, t2),
            ("pckolik", "s4", "PNY RTX 5090 32GB Fake Deal", "https://pckolik.com/s4", None, "Ekran Kartı", 720000.0, 1, "[]", t1, t2),
            # Collector/anniversary edition at 800k (-7.3% drop) -> must be 'special', NOT 'fake'
            ("itopya", "sp1", "ASUS ROG ASTRAL 20.Yıl Özel Sürüm GeForce RTX 5090 32GB OC", "https://itopya.com/sp1", None, "Ekran Kartı", 799999.0, 1, "[]", t1, t2),
            # Special edition that IS genuinely cheaper than standard median -> must still be 'genuine' + is_special
            ("gaminggentr", "sp2", "MSI GeForce RTX 5090 32GB SUPRIM LIQUID SOC", "https://gaming.gen.tr/sp2", None, "Ekran Kartı", 540000.0, 1, "[]", t1, t2),
            # Undiscounted Edition 20 -> still gets is_special=True so card renders 'Özel Seri'
            ("vatanbilgisayar", "sp3", "ASUS ROG ASTRAL GeForce RTX 5090 EDITION 20 32GB", "https://vatan.com/sp3", None, "Ekran Kartı", 957619.0, 1, "[]", t1, t2),
            # Special edition with 0 peers -> still gets market_check with status='special'
            ("vatanbilgisayar", "sp4", "ASUS ROG THOR 3000W TITANIUM III EDITION 20 PSU", "https://vatan.com/sp4", None, "PSU", 69499.0, 1, "[]", t1, t2),
        ],
        history=[
            (1, 600000.0, 1, t2),
            (2, 610000.0, 1, t2),
            (3, 620000.0, 1, t2),
            (4, 850000.0, 1, t1),
            (4, 720000.0, 1, t2),
            (5, 862999.0, 1, t1),
            (5, 799999.0, 1, t2),
            (6, 650000.0, 1, t1),
            (6, 540000.0, 1, t2),
            (7, 957619.0, 1, t2),
            (8, 69499.0, 1, t2),
        ],
    )

    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)
    all_pc = eng.search(domain="pc", page_size=50)
    all_by_id = {i["external_id"]: i for i in all_pc["items"]}

    # Undiscounted Edition 20 still carries is_special=True ('Özel Sürüm')
    assert all_by_id["sp3"]["market_check"]["is_special"] is True
    assert all_by_id["sp3"]["market_check"]["special_reason"] == "Özel Sürüm"

    # Zero-peer special edition still gets market_check with status='special'
    assert all_by_id["sp4"]["market_check"]["status"] == "special"
    assert all_by_id["sp4"]["market_check"]["is_special"] is True
    assert all_by_id["sp4"]["market_check"]["peer_count"] == 0

    deals = eng.search(domain="pc", deals_only=True, sort="drop_desc")
    by_id = {i["external_id"]: i for i in deals["items"]}

    # Special edition at 800k is protected as 'special', NOT 'fake'
    assert by_id["sp1"]["market_check"]["status"] == "special"
    assert by_id["sp1"]["market_check"]["label"] == "Özel Seri"
    assert by_id["sp1"]["market_check"]["is_special"] is True
    assert by_id["sp1"]["market_check"]["special_reason"] == "Özel Sürüm"

    # Special edition below standard median STILL gets 'genuine'
    assert by_id["sp2"]["market_check"]["status"] == "genuine"
    assert by_id["sp2"]["market_check"]["is_special"] is True

    # Standard overpriced card s4 is still flagged 'fake', and its peer median excludes sp1 & sp2 (only s1,s2,s3 -> 610000)
    assert by_id["s4"]["market_check"]["status"] == "fake"
    assert by_id["s4"]["market_check"]["peer_count"] == 3
    assert by_id["s4"]["market_check"]["peer_median"] == 610000.0

    # hide_fake_deals hides s4 while preserving sp1 ('special') and sp2 ('genuine')
    clean = eng.search(domain="pc", deals_only=True, hide_fake_deals=True)
    clean_ids = {i["external_id"] for i in clean["items"]}
    assert "sp1" in clean_ids
    assert "sp2" in clean_ids
    assert "s4" not in clean_ids

    # genuine_only keeps only status=='genuine' (sp2)
    gen_only = eng.search(domain="pc", genuine_only=True)
    assert [i["external_id"] for i in gen_only["items"]] == ["sp2"]

    # atl_only keeps only products at their all-time low (where history had a higher price before)
    atl_only = eng.search(domain="pc", atl_only=True)
    atl_ids = {i["external_id"] for i in atl_only["items"]}
    assert {"s4", "sp1", "sp2"}.issubset(atl_ids)
    assert "s1" not in atl_ids


def test_fashion_new_categories_and_gender_filter(tmp_path: Path) -> None:
    from web.engine import canonicalize_category, detect_fashion_gender

    assert canonicalize_category("Kadın - Tişört & Bluz", "fashion") == "Tişört & Bluz"
    assert canonicalize_category("Erkek - Gömlek", "fashion") == "Gömlek"
    assert canonicalize_category("Erkek - Sweatshirt", "fashion") == "Sweatshirt"
    assert canonicalize_category("Kadın - Şort", "fashion") == "Şort"
    assert canonicalize_category("Erkek - Ayakkabı", "fashion") == "Ayakkabı"
    assert canonicalize_category("Kadın - Çanta", "fashion") == "Çanta"

    assert detect_fashion_gender("Erkek - Tişört", "https://koton.com/p/1", "Basic Tişört", "fashion") == "men"
    assert detect_fashion_gender("Kadın - Gömlek", "https://koton.com/p/2", "Oversize Gömlek", "fashion") == "women"
    assert detect_fashion_gender("Pantolon", "https://mavi.com/erkek/pantolon/p/3", "Slim Pantolon", "fashion") == "men"
    assert detect_fashion_gender("Elbise", "https://zara.com/p/4", "Midi Elbise", "fashion") == "women"

    now = datetime.now(timezone.utc).isoformat()
    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"
    _seed_db(
        local_db,
        products=[
            ("koton", "f1", "Oversize Pamuk Tişört", "https://www.koton.com/kadin-tisort/1", None, "Kadın - Tişört & Bluz", 499.0, 1, "[]", now, now),
            ("koton", "f2", "Slim Fit Erkek Tişört", "https://www.koton.com/erkek-tisort/2", None, "Erkek - Tişört", 449.0, 1, "[]", now, now),
            ("defacto", "f3", "Spor Ayakkabı", "https://www.defacto.com.tr/erkek-ayakkabi/3", None, "Erkek - Ayakkabı", 1299.0, 1, "[]", now, now),
        ],
        history=[(1, 499.0, 1, now), (2, 449.0, 1, now), (3, 1299.0, 1, now)],
    )
    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)

    all_f = eng.search(domain="fashion")
    assert all_f["total"] == 3
    men_f = eng.search(domain="fashion", gender="men")
    assert {i["external_id"] for i in men_f["items"]} == {"f2", "f3"}
    women_f = eng.search(domain="fashion", gender="women")
    assert [i["external_id"] for i in women_f["items"]] == ["f1"]
    tshirts = eng.search(domain="fashion", category="Tişört & Bluz")
    assert {i["external_id"] for i in tshirts["items"]} == {"f1", "f2"}


def test_cloud_auth_and_localstorage_watchlist(tmp_path: Path) -> None:
    import asyncio
    import json
    from web.app import create_app

    now = datetime.now(timezone.utc).isoformat()
    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"
    _seed_db(
        local_db,
        products=[
            ("itopya", "gpu1", "ASUS RTX 5060 8GB", "https://www.itopya.com/gpu1", None, "Ekran Kartı", 18500.0, 1, "[]", now, now),
        ],
        history=[(1, 18500.0, 1, now)],
    )
    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        app_password="gizli-sifre",
        cloud_mode=True,
    )

    async def call_asgi(method: str, path: str, body: dict | None = None, cookie: str = ""):
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = [(b"host", b"testserver")]
        if body is not None:
            headers.append((b"content-type", b"application/json"))
        if cookie:
            headers.append((b"cookie", cookie.encode("utf-8")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": b"",
            "headers": headers,
        }
        sent = False
        status = 0
        resp_headers: list[tuple[bytes, bytes]] = []
        chunks: list[bytes] = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                resp_headers.extend(message.get("headers", []))
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await app(scope, receive, send)
        set_cookies = [v.decode("utf-8") for k, v in resp_headers if k.lower() == b"set-cookie"]
        return status, json.loads(b"".join(chunks).decode("utf-8")), set_cookies

    def req(method: str, path: str, body: dict | None = None, cookie: str = ""):
        return asyncio.run(call_asgi(method, path, body, cookie))

    # Health & auth status are always reachable
    st_code, _, _ = req("GET", "/api/health")
    assert st_code == 200
    st_code, auth_st, _ = req("GET", "/api/auth/status")
    assert st_code == 200 and auth_st == {"auth_required": True, "authenticated": False}

    # Protected APIs reject unauthenticated requests
    assert req("GET", "/api/meta")[0] == 401
    assert req("GET", "/api/search")[0] == 401

    # Wrong password fails
    assert req("POST", "/api/auth/login", {"password": "yanlis"})[0] == 401

    # Correct password sets session cookie and unlocks APIs
    st_code, _, set_cookies = req("POST", "/api/auth/login", {"password": "gizli-sifre"})
    assert st_code == 200 and set_cookies
    session_cookie = set_cookies[0].split(";", 1)[0]

    assert req("GET", "/api/auth/status", cookie=session_cookie)[1]["authenticated"] is True

    st_code, meta, _ = req("GET", "/api/meta", cookie=session_cookie)
    assert st_code == 200
    assert meta["watchlist_mode"] == "localstorage"
    assert meta["auth_required"] is True

    # Cloud localStorage watchlist lookup enriches live DB price & target_reached
    st_code, lookup, _ = req(
        "POST",
        "/api/watchlist/lookup",
        {
            "items": [
                {
                    "site": "itopya",
                    "external_id": "gpu1",
                    "title": "ASUS RTX 5060 8GB",
                    "url": "https://www.itopya.com/gpu1",
                    "target_price": 19000.0,
                    "added_at": now,
                }
            ]
        },
        cookie=session_cookie,
    )
    assert st_code == 200
    items = lookup["items"]
    assert len(items) == 1
    assert items[0]["current_price"] == 18500.0
    assert items[0]["target_reached"] is True

    # Logout clears cookie
    st_code, _, out_cookies = req("POST", "/api/auth/logout", cookie=session_cookie)
    assert st_code == 200 and any("Max-Age=0" in c or "dh_session=" in c for c in out_cookies)


def test_smart_image_merge_rejects_swatches(tmp_path: Path) -> None:
    older = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    newer = datetime.now(timezone.utc).isoformat()
    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    _seed_db(
        local_db,
        products=[
            (
                "bershka",
                "b1",
                "Regular fit kısa kollu t-shirt",
                "https://www.bershka.com/tr/tshirt-1.html",
                "https://static.bershka.net/assets/public/x/04740589047-a4o/04740589047-a4o.jpg?ts=1",
                "Erkek - Tişört",
                590.0,
                1,
                "[]",
                older,
                older,
            ),
        ],
        history=[(1, 590.0, 1, older)],
    )
    _seed_db(
        github_db,
        products=[
            (
                "bershka",
                "b1",
                "Regular fit kısa kollu t-shirt",
                "https://www.bershka.com/tr/tshirt-1.html",
                "https://static.bershka.net/assets/public/x/04740589047-r/04740589047-r.jpg?ts=2",
                "Erkek - Tişört",
                590.0,
                1,
                "[]",
                older,
                newer,
            ),
            (
                "pullandbear",
                "p1",
                "Kruvaze kaşe kaban",
                "https://www.pullandbear.com/tr/kaban-1.html",
                "https://static.pullandbear.net/assets/public/x/COLOR_401/COLOR_401.jpg?ts=2",
                "Kadın - Kabanlar",
                1990.0,
                1,
                "[]",
                newer,
                newer,
            ),
        ],
        history=[(1, 590.0, 1, newer), (2, 1990.0, 1, newer)],
    )

    eng = SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)
    res = eng.search(domain="fashion")
    by_ext = {i["external_id"]: i for i in res["items"]}
    # Newer github row had swatch -r.jpg; older local row's real -a4o.jpg MUST win
    assert by_ext["b1"]["image_url"].endswith("04740589047-a4o.jpg?ts=1")
    # Swatch-only product must not render an 18x18 COLOR_ square
    assert by_ext["p1"]["image_url"] is None


def test_title_aware_fashion_recategorization() -> None:
    from web.engine import canonicalize_category

    # Misplaced Mavi items inside Erkek - Ceket
    assert canonicalize_category("Erkek - Ceket", "fashion", title="Kahverengi İnterlok Eşofman Altı Loose") == "Pantolon & Jean"
    assert canonicalize_category("Erkek - Ceket", "fashion", title="Yarı Dik Yakalı Kırmızı Kazak Boxy Fit") == "Kazak & Triko"
    assert (
        canonicalize_category(
            "Erkek - Ceket",
            "fashion",
            title="SADECE ONLINE'DA MARCUS Slim Straight",
            url="https://www.mavi.com/marcus-siyah-comfort-jean-pantolon/p/0035123313",
        )
        == "Pantolon & Jean"
    )
    # Combined store categories split accurately by title
    assert canonicalize_category("Erkek - Tişört & Sweatshirt", "fashion", title="Gri Kapüşonlu Örme Sweatshirt") == "Sweatshirt"
    assert canonicalize_category("Erkek - Ceket & Mont", "fashion", title="Siyah Slim Fit Blazer Ceket") == "Ceket & Blazer"
    assert canonicalize_category("Kadın - Ceket", "fashion", title="Kısa Suni Deri Trençkot") == "Mont & Kaban"
    # Collar / detail modifiers must NOT hijack garment type
    assert canonicalize_category("Kadın - Elbise", "fashion", title="Gömlek Yaka Kapitone Kadın Ferace") == "Elbise & Etek"
    assert canonicalize_category("Kadın - Elbise", "fashion", title="Gömlek Yaka Ekose Elbise") == "Elbise & Etek"
    assert canonicalize_category("Erkek - Kazak", "fashion", title="Polo Yaka Yün Triko Kazak") == "Kazak & Triko"
    assert canonicalize_category("Kadın - Ceket", "fashion", title="Kemer Detaylı Jean Ceket") == "Ceket & Blazer"


def test_blocked_gaminggen_images_resolve_from_clean_stores() -> None:
    from web.engine import IndexedProduct, _resolve_blocked_store_images

    def _mk(site: str, eid: str, title: str, cat: str, brand: str, img: str | None) -> IndexedProduct:
        return IndexedProduct(
            product_key=f"{site}::{eid}",
            site=site,
            external_id=eid,
            title=title,
            url=f"https://{site}.com/{eid}",
            image_url=img,
            category=cat,
            domain="pc",
            gender=None,
            current_price=10000.0,
            in_stock=True,
            badges=[],
            first_seen_at="2026-12-01",
            last_seen_at="2026-12-16",
            low_30d=10000.0,
            all_time_low=10000.0,
            high_30d=10000.0,
            all_time_high=10000.0,
            drop_pct=0.0,
            is_all_time_low=True,
            is_stale=False,
            source_db="local",
            specs={"brand": brand},
            search_blob=title.lower(),
        )

    clean_asus = _mk("sinerji", "1", "ASUS Prime H610M-K DDR5 5600MHz Anakart", "Anakart", "ASUS", "https://static.sinerji.gen.tr/asus-h610m-k.jpg")
    clean_msi = _mk("vatan", "2", "MSI PRO H610M-S DDR4 Anakart", "Anakart", "MSI", "https://cdn.vatanbilgisayar.com/msi-h610m-s.jpg")
    gg_match = _mk("gaminggentr", "3", "ASUS Prime H610M-K 5600MHz DDR5 Soket 1700 Anakart", "Anakart", "ASUS", "https://www.gaming.gen.tr/wp-content/uploads/asus-h610m-k-300x300.jpg")
    gg_unique = _mk("gaminggentr", "4", "Enermax MAXPRO III EMP600W 600W Güç Kaynağı", "PSU", "Enermax", "https://www.gaming.gen.tr/wp-content/uploads/emp600w-300x300.jpg")

    matched = _resolve_blocked_store_images([clean_asus, clean_msi, gg_match, gg_unique])
    assert matched == 1
    assert gg_match.image_url == "https://static.sinerji.gen.tr/asus-h610m-k.jpg"
    assert gg_unique.image_url is None


def test_fuzzy_search_and_suggest_handles_typos_and_compounds() -> None:
    from web.engine import _expand_query_tokens

    toks, changed = _expand_query_tokens("rtx5060")
    assert toks == ["rtx", "5060"] and changed is True

    toks2, changed2 = _expand_query_tokens("nvida anakrt")
    assert toks2 == ["nvidia", "anakart"] and changed2 is True

    toks3, changed3 = _expand_query_tokens("oversze tisrot")
    assert toks3 == ["oversize", "tisort"] and changed3 is True


def test_seo_geo_endpoints_and_metadata(tmp_path: Path, monkeypatch) -> None:
    import re
    from fastapi.testclient import TestClient
    from web.app import create_app
    from web.engine import SearchEngine

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.com")
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", "test-token-123")
    monkeypatch.delenv("APP_PASSWORD", raising=False)

    eng = SearchEngine(local_db=tmp_path / "local.db", github_db=tmp_path / "gh.db")
    app = create_app(engine=eng, enable_background_sync=False, app_password="")
    client = TestClient(app)

    # robots.txt keeps AI bots blocked and exposes Sitemap URL
    r_robots = client.get("/robots.txt")
    assert r_robots.status_code == 200
    assert "Sitemap: https://example.com/sitemap.xml" in r_robots.text
    assert "User-agent: GPTBot" in r_robots.text
    assert "Disallow: /admin" in r_robots.text

    # sitemap.xml lists public routes
    r_sm = client.get("/sitemap.xml")
    assert r_sm.status_code == 200
    assert "xml" in r_sm.headers["content-type"]
    for path in ("/", "/gizlilik", "/kullanim-kosullari"):
        assert f"<loc>https://example.com{path}</loc>" in r_sm.text
    assert "<lastmod>" in r_sm.text

    # Home + legal pages: unique titles (50-60 chars), descriptions (140-160 chars), canonical, JSON-LD, 1 h1
    titles, descs = set(), set()
    for path in ("/", "/gizlilik", "/kullanim-kosullari"):
        resp = client.get(path)
        assert resp.status_code == 200
        html = resp.text
        m_title = re.search(r"<title>(.*?)</title>", html, re.S)
        m_desc = re.search(r'<meta name="description" content="([^"]+)"', html)
        assert m_title and m_desc
        t, d = m_title.group(1), m_desc.group(1)
        assert 50 <= len(t) <= 60, f"{path} title len={len(t)}: {t!r}"
        assert 140 <= len(d) <= 160, f"{path} desc len={len(d)}: {d!r}"
        titles.add(t)
        descs.add(d)
        assert f'href="https://example.com{path}"' in html
        assert 'name="google-site-verification" content="test-token-123"' in html
        assert 'application/ld+json' in html
        assert len(re.findall(r"<h1\b", html)) == 1

    assert len(titles) == 3 and len(descs) == 3
    home_html = client.get("/").text
    assert '"Organization"' in home_html
    assert '"WebSite"' in home_html
    assert '"FAQPage"' in home_html

    # Legal pages use opaque sticky header, iOS safe-area/status-bar sync, dark mode, proper CSP, animations, and no blur
    for path in ("/gizlilik", "/kullanim-kosullari"):
        lresp = client.get(path)
        assert "style-src" in lresp.headers.get("content-security-policy", "")
        assert "no-cache" in lresp.headers.get("cache-control", "")
        lhtml = lresp.text
        assert 'id="iosTopSampler"' in lhtml
        assert 'id="metaThemeColor"' in lhtml
        assert 'env(safe-area-inset-top' in lhtml
        assert 'backdrop-filter' not in lhtml
        assert 'dh_theme' in lhtml
        assert 'legal-tabs' in lhtml
        assert 'legal-glide-pill' in lhtml
        assert 'overscroll-behavior-y: none' in lhtml
        assert 'window.__DH_BUILD_ID__' in lhtml

    # PWA auto-update endpoint & home no-store caching + removed green dots
    r_ver = client.get("/api/version")
    assert r_ver.status_code == 200
    assert "no-store" in r_ver.headers.get("cache-control", "")
    assert r_ver.json().get("build_id")

    r_home = client.get("/")
    assert "no-store" in r_home.headers.get("cache-control", "")
    assert "window.__DH_BUILD_ID__" in r_home.text
    assert ".cselect-opt.active::after" not in r_home.text
    assert 'class="qt-dot"' not in r_home.text









