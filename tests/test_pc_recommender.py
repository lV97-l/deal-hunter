from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from web.app import create_app
from web.engine import SearchEngine
from web.pc_recommender import _score_cpu, recommend_pcs
from tests.test_search_engine import _seed_db


def _build_fixture_engine(tmp_path: Path) -> SearchEngine:
    now = datetime.now(timezone.utc).isoformat()
    local_db = tmp_path / "local.db"
    github_db = tmp_path / "github.db"
    watchlist_db = tmp_path / "watchlist.db"

    products = [
        # GPUs
        ("itopya", "g1", "ASUS Dual RTX 5060 8GB GDDR7 Ekran Kartı", "https://itopya.com/g1", None, "Ekran Kartı", 18000.0, 1, "[]", now, now),
        ("sinerji", "g2", "MSI RTX 5070 12GB Ventus Ekran Kartı", "https://sinerji.gen.tr/g2", None, "Ekran Kartı", 32000.0, 1, "[]", now, now),
        ("vatanbilgisayar", "g3", "GT 730 4GB DDR3 Ekran Kartı", "https://vatan.com/g3", None, "Ekran Kartı", 2500.0, 1, "[]", now, now),
        # CPUs (AM5 + AM4 + APU)
        ("itopya", "c1", "AMD Ryzen 5 7500F AM5 İşlemci", "https://itopya.com/c1", None, "İşlemci", 6500.0, 1, "[]", now, now),
        ("itopya", "c2", "AMD Ryzen 5 5600 AM4 İşlemci", "https://itopya.com/c2", None, "İşlemci", 4200.0, 1, "[]", now, now),
        ("itopya", "c3", "AMD Ryzen 5 8600G AM5 APU İşlemci", "https://itopya.com/c3", None, "İşlemci", 7800.0, 1, "[]", now, now),
        # Motherboards
        ("itopya", "m1", "MSI PRO B650M-B AM5 DDR5 Micro-ATX Anakart", "https://itopya.com/m1", None, "Anakart", 4500.0, 1, "[]", now, now),
        ("itopya", "m2", "Gigabyte B550M DS3H AM4 DDR4 Micro-ATX Anakart", "https://itopya.com/m2", None, "Anakart", 3200.0, 1, "[]", now, now),
        # RAMs (include a cheap SO-DIMM laptop RAM that MUST be excluded!)
        ("itopya", "r0", "Crucial 16GB DDR5 SO-DIMM Notebook RAM", "https://itopya.com/r0", None, "RAM", 1500.0, 1, "[]", now, now),
        ("itopya", "r1", "Kingston Beast 16GB DDR5 6000MHz RAM", "https://itopya.com/r1", None, "RAM", 2800.0, 1, "[]", now, now),
        ("itopya", "r2", "Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz RAM", "https://itopya.com/r2", None, "RAM", 5200.0, 1, "[]", now, now),
        ("itopya", "r3", "G.Skill Ripjaws 16GB DDR4 3200MHz RAM", "https://itopya.com/r3", None, "RAM", 1900.0, 1, "[]", now, now),
        # SSDs
        ("itopya", "s1", "Kingston NV3 1TB NVMe M.2 SSD", "https://itopya.com/s1", None, "SSD", 2600.0, 1, "[]", now, now),
        ("itopya", "s2", "WD Green 500GB NVMe M.2 SSD", "https://itopya.com/s2", None, "SSD", 1700.0, 1, "[]", now, now),
        # PSUs & Cases (both separate and PSU'lu Kasa combo)
        ("itopya", "p1", "MSI MAG A650BN 650W 80+ Bronze PSU", "https://itopya.com/p1", None, "PSU", 2600.0, 1, "[]", now, now),
        ("itopya", "k1", "MSI MAG Forge 120A ATX Kasa", "https://itopya.com/k1", None, "Kasa", 2800.0, 1, "[]", now, now),
        ("itopya", "k2", "DeepCool CC560 V2 700W 80+ ATX Kasa", "https://itopya.com/k2", None, "Kasa", 4200.0, 1, "[]", now, now),
        # Prebuilt & Laptop
        ("gaminggentr", "pb1", "GAMING-5060 Ryzen 5 7500F RTX 5060 8GB 16GB DDR5 1TB SSD Hazır Sistem", "https://gaming.gen.tr/pb1", None, "Hazır Sistem", 37500.0, 1, "[]", now, now),
        ("vatanbilgisayar", "lp1", "Lenovo LOQ i7-13650HX RTX 4060 8GB 16GB DDR5 512GB SSD 144Hz Laptop", "https://vatan.com/lp1", None, "Laptop", 39000.0, 1, "[]", now, now),
    ]
    history = [(idx + 1, p[6], 1, now) for idx, p in enumerate(products)]
    _seed_db(local_db, products=products, history=history)
    return SearchEngine(local_db=local_db, github_db=github_db, watchlist_db=watchlist_db)


def test_cpu_parser_ignores_gpu_model_numbers() -> None:
    label, score, _, _ = _score_cpu(
        "AMD R5 3400G - RX 7600 - A520M - 500GB SSD - 16GB RAM",
        "https://vatan.com/amd-r5-3400g-rx-7600",
        {"cpu_family": "Ryzen 5"},
    )
    assert label == "Ryzen 5 3400G"
    assert score < 40.0


def test_custom_build_compatibility_and_psu_combo(tmp_path: Path) -> None:
    eng = _build_fixture_engine(tmp_path)
    res = recommend_pcs(eng._products, budget=42000, profile="gaming", flex_pct=0.0, top_n=3)

    assert res["custom"], "Expected at least one custom build under 42,000 TL"
    top = res["custom"][0]
    assert top["total_price"] <= 42000
    parts_by_role = {p["role"]: p for p in top["parts"]}

    # Must NEVER pick laptop SO-DIMM RAM
    assert "so-dimm" not in parts_by_role["RAM"]["title"].lower()
    # Must match socket & DDR
    cpu_sock = parts_by_role["İşlemci"]["specs"]["socket"]
    mobo_sock = parts_by_role["Anakart"]["specs"]["socket"]
    mobo_ddr = parts_by_role["Anakart"]["specs"]["ddr"]
    ram_ddr = parts_by_role["RAM"]["specs"]["ddr"]
    assert cpu_sock == mobo_sock
    assert mobo_ddr == ram_ddr
    # DeepCool 700W PSU combo (4200 TL) beats separate Case+PSU (5400 TL)
    assert "Kasa + PSU" in parts_by_role

    assert res["prebuilt"] and res["prebuilt"][0]["total_price"] <= 42000
    assert res["laptop"] and res["laptop"][0]["total_price"] <= 42000


def test_office_profile_allows_igpu_and_flex_expands_budget(tmp_path: Path) -> None:
    eng = _build_fixture_engine(tmp_path)
    # Tight 25K budget in office mode -> should build an AM5 8600G APU system without discrete GPU
    res_office = recommend_pcs(eng._products, budget=25000, profile="office")
    assert res_office["custom"]
    top_office = res_office["custom"][0]
    assert top_office["total_price"] <= 25000
    assert "Dahili GPU (APU)" in top_office["highlights"]

    # Flex +5% increases effective budget
    res_flex = recommend_pcs(eng._products, budget=36000, profile="balanced", flex_pct=5.0)
    assert res_flex["effective_budget"] == 37800.0
    assert res_flex["prebuilt"] and res_flex["prebuilt"][0]["total_price"] == 37500.0


def test_recommend_pc_api_endpoint(tmp_path: Path) -> None:
    eng = _build_fixture_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False)

    async def get_json(query: str):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/recommend-pc",
            "raw_path": b"/api/recommend-pc",
            "query_string": query.encode("utf-8"),
            "headers": [(b"host", b"testserver")],
        }
        status = 0
        chunks: list[bytes] = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        await app(scope, receive, send)
        return status, json.loads(b"".join(chunks).decode("utf-8"))

    status, data = asyncio.run(get_json("budget=42000&profile=gaming&flex_pct=0"))
    assert status == 200
    assert data["profile"] == "gaming"
    assert data["custom"] and data["prebuilt"] and data["laptop"]
    assert data["best_overall_mode"] in ("custom", "prebuilt", "laptop")


def test_brand_filters_and_locked_parts(tmp_path: Path) -> None:
    eng = _build_fixture_engine(tmp_path)

    # 1. Brand filter: Intel CPU + NVIDIA GPU -> laptop (i7 + RTX 4060) matches, AMD prebuilt excluded
    res_brand = recommend_pcs(
        eng._products,
        budget=45000,
        profile="gaming",
        cpu_brand="intel",
        gpu_brand="nvidia",
    )
    assert res_brand["laptop"] and "Lenovo LOQ" in res_brand["laptop"][0]["product"]["title"]
    assert res_brand["prebuilt"] == []  # fixture prebuilt is AMD Ryzen 5 7500F

    # 2. Multi-part lock: lock RTX 5070 + Ryzen 5 7500F under 55K -> both must be present & marked locked
    res_lock = recommend_pcs(
        eng._products,
        budget=55000,
        profile="gaming",
        locked_keys=["sinerji::g2", "itopya::c1"],
    )
    assert res_lock["lock_warning"] is None
    assert res_lock["custom"]
    parts = {p["role"]: p for p in res_lock["custom"][0]["parts"]}
    assert parts["Ekran Kartı"]["product_key"] == "sinerji::g2"
    assert parts["Ekran Kartı"]["locked"] is True
    assert parts["İşlemci"]["product_key"] == "itopya::c1"
    assert parts["İşlemci"]["locked"] is True
    assert parts["Anakart"]["specs"]["socket"] == "AM5"

    # 3. Incompatible lock (AM5 CPU + AM4 Motherboard) produces clear warning
    res_conflict = recommend_pcs(
        eng._products,
        budget=60000,
        profile="gaming",
        locked_keys=["itopya::c1", "itopya::m2"],
    )
    assert res_conflict["custom"] == []
    assert res_conflict["lock_warning"] and "uyumsuz" in res_conflict["lock_warning"].lower()

    # 4. search_pc_parts excludes laptop SO-DIMM RAM
    from web.pc_recommender import search_pc_parts

    ram_hits = search_pc_parts(eng._products, q="ddr5", category="RAM")
    assert ram_hits and all("so-dimm" not in r["title"].lower() for r in ram_hits)
