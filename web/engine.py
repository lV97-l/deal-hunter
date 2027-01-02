"""Unified Search Engine, GitHub DB Sync, Price History & Watchlist Store."""

from __future__ import annotations

import difflib
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from core.filters import is_unwanted_pc_accessory
from web.market import compute_market_checks
from web.specs import PC_FACET_KEYS, extract_pc_specs, sort_facet_values

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DEFAULT_LOCAL_DB = DATA_DIR / "deal_hunter_local.db"
DEFAULT_GITHUB_DB = DATA_DIR / "deal_hunter_github.db"
DEFAULT_WATCHLIST_DB = DATA_DIR / "search_watchlist.db"
DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yaml"
CREATE_NO_WINDOW = 0x08000000

_TR_MAP = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ü": "u",
        "ü": "u",
        "Ö": "o",
        "ö": "o",
        "Ç": "c",
        "ç": "c",
    }
)


def normalize_text(value: str | None) -> str:
    """Lowercase and normalize Turkish characters & punctuation for resilient matching."""
    if not value:
        return ""
    text = urllib.parse.unquote(value).translate(_TR_MAP).lower()
    text = re.sub(r"[/_\-\.,|]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


_TITLE_COLLAR_MODIFIERS_RE = re.compile(
    r"\b(?:gomlek|polo|ceket|sal|fular|dik|hakim|bisiklet|v|degaje|kayik|balikci|bebe|madonna|kalp)\s+yaka(?:li)?\b"
    r"|\b(?:canta|kemer|cep|fular|atki)\s+detay(?:li)?\b"
)


def _infer_fashion_category_from_text(text: str) -> str | None:
    """Infer unambiguous fashion category from product title or URL slug, ignoring collar/detail modifiers."""
    tn = normalize_text(text)
    if not tn:
        return None
    cleaned = _TITLE_COLLAR_MODIFIERS_RE.sub(" ", tn)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    # High-specificity garment nouns first (e.g., 'triko elbise' -> Elbise, 'jean ceket' -> Ceket)
    if re.search(r"\b(?:elbise|etek|tulum|ferace)\b", cleaned):
        return "Elbise & Etek"
    if re.search(r"\b(?:ayakkabi|sneaker|bot|cizme|loafer|mokasen|sandalet|terlik|babet|stiletto|topuklu|espadril)\b", cleaned):
        return "Ayakkabı"
    if re.search(r"\b(?:canta|cantasi|valiz|clutch)\b", cleaned):
        return "Çanta"
    if re.search(r"\b(?:kaban|mont|parka|trenckot|palto|yagmurluk|pardesu|puffer)\b", cleaned):
        return "Mont & Kaban"
    if re.search(r"\b(?:ceket|blazer|bomber|biker|shacket)\b", cleaned):
        return "Ceket & Blazer"
    if re.search(r"\b(?:pantolon|esofman alti|jogger|chino|tayt|salopet|salvar)\b", cleaned):
        return "Pantolon & Jean"
    if re.search(r"\b(?:sort|bermuda|kapri|jort)\b", cleaned):
        return "Şort"
    if re.search(r"\b(?:sweatshirt|hoodie|kapusonlu ust|polar ust)\b", cleaned):
        return "Sweatshirt"
    if re.search(r"\b(?:kazak|hirka|suveter)\b", cleaned):
        return "Kazak & Triko"
    if re.search(r"\bgomlek\b", cleaned):
        return "Gömlek"
    if re.search(r"\b(?:tisort|t shirt|tshirt|bluz|atlet|bustiyer|crop top|body|polo)\b", cleaned):
        return "Tişört & Bluz"
    if re.search(r"\btriko\b", cleaned):
        return "Kazak & Triko"
    if re.search(r"\b(?:jean|jeans)\b", cleaned):
        return "Pantolon & Jean"
    return None


def canonicalize_category(category: str, domain: str, title: str = "", url: str = "") -> str:
    """Merge store-specific synonym category names into clean unified labels."""
    norm = normalize_text(category)
    if not norm and not title:
        return ""
    if domain == "pc":
        if "ekran kart" in norm:
            return "Ekran Kartı"
        if "islemci" in norm:
            return "İşlemci"
        if "anakart" in norm:
            return "Anakart"
        if "ram" in norm or "bellek" in norm:
            return "RAM"
        if "ssd" in norm or "solid state" in norm:
            return "SSD"
        if "psu" in norm or "guc kaynag" in norm or "power supply" in norm:
            return "PSU"
        if "kasa" in norm:
            return "Kasa"
        if "notebook" in norm or "laptop" in norm:
            return "Laptop"
        if "hazir sistem" in norm or "oem" in norm or "masaustu" in norm:
            return "Hazır Sistem"
        return category.strip()
    if domain == "fashion":
        if title:
            inferred = _infer_fashion_category_from_text(title)
            if inferred:
                return inferred
        if url:
            slug = urllib.parse.urlparse(url).path
            inferred = _infer_fashion_category_from_text(slug)
            if inferred:
                return inferred
        if "ayakkabi" in norm:
            return "Ayakkabı"
        if "canta" in norm:
            return "Çanta"
        if any(k in norm for k in ("tisort", "t-shirt", "bluz", "polo")) or re.search(r"\btop\b", norm):
            return "Tişört & Bluz"
        if "sweatshirt" in norm or "sweat" in norm or "hoodie" in norm:
            return "Sweatshirt"
        if "gomlek" in norm:
            return "Gömlek"
        if re.search(r"\bsort\b", norm) or "bermuda" in norm:
            return "Şort"
        if "elbise" in norm or "etek" in norm:
            return "Elbise & Etek"
        if any(k in norm for k in ("triko", "kazak", "hirka", "suveter")):
            return "Kazak & Triko"
        if any(k in norm for k in ("kaban", "mont", "dis giyim")):
            return "Mont & Kaban"
        if "ceket" in norm or "blazer" in norm:
            return "Ceket & Blazer"
        if any(k in norm for k in ("pantolon", "jean", "kot")):
            return "Pantolon & Jean"
        return category.strip()
    return category.strip()


def detect_fashion_gender(raw_category: str, url: str, title: str, domain: str) -> str:
    """Return 'women', 'men', or '' (non-fashion) for a product."""
    if domain != "fashion":
        return ""
    cat_norm = normalize_text(raw_category)
    if "erkek" in cat_norm:
        return "men"
    if "kadin" in cat_norm:
        return "women"
    url_low = (url or "").lower()
    if any(tok in url_low for tok in ("/erkek", "-erkek", "erkek-")):
        return "men"
    if any(tok in url_low for tok in ("/kadin", "-kadin", "kadin-")):
        return "women"
    title_norm = normalize_text(title)
    if "erkek " in title_norm or title_norm.endswith(" erkek"):
        return "men"
    return "women"


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        cleaned = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _find_git_exe() -> str | None:
    found = shutil.which("git")
    if found:
        return found
    win_default = Path(r"C:\Program Files\Git\cmd\git.exe")
    if win_default.exists():
        return str(win_default)
    return None


@dataclass(slots=True)
class IndexedProduct:
    product_key: str
    site: str
    external_id: str
    domain: str  # "pc" | "fashion"
    category: str
    gender: str  # "women" | "men" | ""
    title: str
    url: str
    image_url: str | None
    current_price: float
    in_stock: bool
    badges: list[str]
    first_seen_at: str
    last_seen_at: str
    low_30d: float | None
    all_time_low: float | None
    high_30d: float | None
    all_time_high: float | None
    drop_pct: float
    is_all_time_low: bool
    is_stale: bool
    source_db: str
    search_blob: str = field(repr=False)
    specs: dict[str, str] = field(default_factory=dict)
    market_check: dict[str, Any] | None = None

    def to_dict(self, watched: bool = False, target_price: float | None = None) -> dict[str, Any]:
        return {
            "product_key": self.product_key,
            "site": self.site,
            "external_id": self.external_id,
            "domain": self.domain,
            "category": self.category,
            "gender": self.gender,
            "title": self.title,
            "url": self.url,
            "image_url": self.image_url,
            "current_price": round(self.current_price, 2),
            "in_stock": self.in_stock,
            "is_stale": self.is_stale,
            "specs": self.specs,
            "market_check": self.market_check,
            "badges": self.badges,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "low_30d": round(self.low_30d, 2) if self.low_30d is not None else None,
            "all_time_low": round(self.all_time_low, 2) if self.all_time_low is not None else None,
            "high_30d": round(self.high_30d, 2) if self.high_30d is not None else None,
            "all_time_high": round(self.all_time_high, 2) if self.all_time_high is not None else None,
            "drop_pct": round(self.drop_pct, 1),
            "is_all_time_low": self.is_all_time_low,
            "watched": watched,
            "target_price": round(target_price, 2) if target_price is not None else None,
            "target_reached": (
                target_price is not None
                and self.current_price > 0
                and self.current_price <= target_price
            ),
        }


class WatchlistStore:
    """Lightweight standalone SQLite store for user's watched products & target prices."""

    def __init__(self, db_path: Path = DEFAULT_WATCHLIST_DB) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    product_key TEXT PRIMARY KEY,
                    site TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    image_url TEXT,
                    target_price REAL,
                    added_at TEXT NOT NULL
                )
                """
            )

    def get_all(self) -> dict[str, dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM watchlist ORDER BY added_at DESC"
            ).fetchall()
        return {row["product_key"]: dict(row) for row in rows}

    def upsert(
        self,
        product_key: str,
        site: str,
        external_id: str,
        title: str,
        url: str,
        image_url: str | None = None,
        target_price: float | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO watchlist (product_key, site, external_id, title, url, image_url, target_price, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_key) DO UPDATE SET
                    title = excluded.title,
                    url = excluded.url,
                    image_url = COALESCE(excluded.image_url, watchlist.image_url),
                    target_price = excluded.target_price
                """,
                (product_key, site, external_id, title, url, image_url, target_price, now),
            )
            row = conn.execute(
                "SELECT * FROM watchlist WHERE product_key = ?", (product_key,)
            ).fetchone()
        return dict(row) if row else {}

    def remove(self, product_key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM watchlist WHERE product_key = ?", (product_key,)
            )
            return cur.rowcount > 0


_INDITEX_CDN_HOSTS = (
    "zara.net",
    "bershka.net",
    "pullandbear.net",
    "stradivarius.net",
    "massimodutti.net",
    "oysho.net",
    "inditex.com",
)
_INDITEX_SWATCH_RE = re.compile(
    r"(?:-r\.(?:jpe?g|png|webp)$|/color_[^/]+\.(?:jpe?g|png|webp)$)",
    re.IGNORECASE,
)
_INDITEX_BANNER_RE = re.compile(
    r"(?:-e|-h1?|-ult1)\.(?:jpe?g|png|webp)$",
    re.IGNORECASE,
)


def _is_inditex_image_url(low_url: str) -> bool:
    return any(host in low_url for host in _INDITEX_CDN_HOSTS)


def _is_bad_product_image(image_url: Any) -> bool:
    if not image_url:
        return True
    s = str(image_url).strip()
    if not s:
        return True
    low = s.lower().split("?", 1)[0]
    if "/frontend/img/icon/" in s.lower() or low.endswith((".m3u8", ".mp4", ".webm", ".mov")):
        return True
    if _is_inditex_image_url(low) and _INDITEX_SWATCH_RE.search(low):
        return True
    return False


def _image_quality_rank(image_url: Any) -> int:
    """0 = bad/missing/swatch, 1 = landscape editorial banner, 2 = clean product photo."""
    if _is_bad_product_image(image_url):
        return 0
    low = str(image_url).strip().lower().split("?", 1)[0]
    if _is_inditex_image_url(low) and _INDITEX_BANNER_RE.search(low):
        return 1
    return 2


_BLOCKED_IMAGE_HOSTS = ("gaming.gen.tr",)
_GENERIC_MODEL_TOKENS = frozenset(
    {
        "ddr3", "ddr4", "ddr5", "gddr6", "gddr6x", "gddr7",
        "am4", "am5", "lga1700", "lga1851", "lga1200",
        "pcie3", "pcie4", "pcie5", "gen3", "gen4", "gen5",
        "nvme", "sata3", "usb3", "usb32", "hdmi2", "dp14",
        "matx", "microatx", "minitx", "eatx", "atx3", "atx31",
        "80plus", "win11", "w11", "freedos", "fullhd", "qhd", "uhd",
    }
)
_SPEC_UNIT_RE = re.compile(
    r"^(?:\d+(?:x\d+)?(?:gb|tb|mb|mhz|ghz|hz|w|mm|cm|inc|ms|nm|bit|pin|rpm|cl\d+)|"
    r"(?:rtx|gtx|rx)\d{3,4}(?:ti|super|xt|xtx)?)$"
)
_MODEL_CODE_RE = re.compile(r"\b[a-z0-9][a-z0-9\-]{3,24}[a-z0-9]\b")
_TITLE_WORD_RE = re.compile(r"[a-z0-9]{2,}")


def _is_blocked_image_host(url: str | None) -> bool:
    if not url:
        return False
    low = url.lower()
    return any(h in low for h in _BLOCKED_IMAGE_HOSTS)


def _extract_sku_codes(title: str) -> set[str]:
    """Extract specific hardware model/SKU codes (must mix letters and digits, excluding generic spec units)."""
    low = normalize_text(title)
    codes: set[str] = set()
    for tok in _MODEL_CODE_RE.findall(low):
        if len(tok) < 5:
            continue
        has_alpha = any("a" <= c <= "z" for c in tok)
        has_digit = any("0" <= c <= "9" for c in tok)
        if not (has_alpha and has_digit):
            continue
        compact = tok.replace("-", "")
        if compact in _GENERIC_MODEL_TOKENS or _SPEC_UNIT_RE.match(compact):
            continue
        codes.add(tok)
        if "-" in tok and len(compact) >= 5:
            codes.add(compact)
    return codes


def _resolve_blocked_store_images(indexed: list[IndexedProduct]) -> int:
    """Replace blocked-host product images with clean cross-store matches from our own DB, or clear for 0ms icon fallback."""
    blocked_items = [p for p in indexed if _is_blocked_image_host(p.image_url)]
    if not blocked_items:
        return 0

    sku_to_img: dict[tuple[str, str, str], str] = {}
    cat_brand_candidates: dict[tuple[str, str], list[tuple[set[str], str]]] = {}

    for p in indexed:
        if not p.image_url or _is_blocked_image_host(p.image_url):
            continue
        if p.domain != "pc":
            continue
        cat = p.category or ""
        brand = (p.specs.get("brand") or "").lower()
        for code in _extract_sku_codes(p.title):
            key = (cat, brand, code)
            if key not in sku_to_img:
                sku_to_img[key] = p.image_url
        if brand:
            toks = set(_TITLE_WORD_RE.findall(normalize_text(p.title)))
            if len(toks) >= 3:
                cat_brand_candidates.setdefault((cat, brand), []).append((toks, p.image_url))

    matched = 0
    for item in blocked_items:
        cat = item.category or ""
        brand = (item.specs.get("brand") or "").lower()
        found_img: str | None = None

        for code in sorted(_extract_sku_codes(item.title), key=len, reverse=True):
            hit = sku_to_img.get((cat, brand, code))
            if hit:
                found_img = hit
                break

        if not found_img:
            cands = cat_brand_candidates.get((cat, brand)) if brand else None
            if cands:
                it_toks = set(_TITLE_WORD_RE.findall(normalize_text(item.title)))
                best_score = 0.0
                best_url: str | None = None
                for c_toks, c_url in cands:
                    inter = len(it_toks & c_toks)
                    if inter < 3:
                        continue
                    score = inter / len(it_toks | c_toks)
                    if score > best_score:
                        best_score = score
                        best_url = c_url
                if best_score >= 0.48 and best_url:
                    found_img = best_url

        if found_img:
            item.image_url = found_img
            matched += 1
        else:
            item.image_url = None

    return matched


_TYPO_ALIASES: dict[str, str] = {
    "nvida": "nvidia",
    "nvdia": "nvidia",
    "nvidea": "nvidia",
    "geforse": "geforce",
    "geforcr": "geforce",
    "ryzn": "ryzen",
    "ryzn5": "ryzen 5",
    "ryzn7": "ryzen 7",
    "itnel": "intel",
    "ekrankarti": "ekran karti",
    "ekrankartı": "ekran karti",
    "anakrt": "anakart",
    "ankart": "anakart",
    "islmci": "islemci",
    "islemci": "islemci",
    "leptop": "laptop",
    "laptoop": "laptop",
    "notbook": "notebook",
    "notebok": "notebook",
    "monitr": "monitor",
    "klvye": "klavye",
    "tisrot": "tisort",
    "tishirt": "tisort",
    "tshirt": "tisort",
    "t-shirt": "tisort",
    "sweatshrt": "sweatshirt",
    "swetshirt": "sweatshirt",
    "sweat": "sweatshirt",
    "pantlon": "pantolon",
    "pantoln": "pantolon",
    "ayakkbi": "ayakkabi",
    "ayakabi": "ayakkabi",
    "ayakkab": "ayakkabi",
    "kazk": "kazak",
    "cekt": "ceket",
    "blazr": "blazer",
    "gomlk": "gomlek",
    "elbse": "elbise",
    "esofman": "esofman",
    "eşofmn": "esofman",
    "oversze": "oversize",
    "ovrsz": "oversize",
}
_COMPOUND_GPU_RE = re.compile(r"^(rtx|gtx|rx)(\d{3,4})$")

_POPULAR_SEARCHES: dict[str, list[str]] = {
    "pc": [
        "RTX 5060",
        "RTX 5070",
        "Ryzen 7500F",
        "7800X3D",
        "32GB DDR5",
        "1TB SSD",
        "B650 Anakart",
        "RTX 4060 Laptop",
    ],
    "fashion": [
        "Oversize Tişört",
        "Keten Gömlek",
        "Blazer Ceket",
        "Sweatshirt",
        "Jean Pantolon",
        "Triko Kazak",
        "Elbise",
        "Ayakkabı",
    ],
    "all": [
        "RTX 5060",
        "RTX 5070",
        "Ryzen 7500F",
        "Oversize Tişört",
        "Blazer Ceket",
        "32GB DDR5",
        "1TB SSD",
        "Sweatshirt",
    ],
}


def _expand_query_tokens(raw_q: str) -> tuple[list[str], bool]:
    """Normalize query, apply typo aliases, and split compound tokens like rtx5060 -> rtx 5060."""
    raw_tokens = [t for t in normalize_text(raw_q).split() if t]
    out: list[str] = []
    changed = False
    for tok in raw_tokens:
        if tok in _TYPO_ALIASES:
            rep = _TYPO_ALIASES[tok]
            out.extend(rep.split())
            if rep != tok:
                changed = True
            continue
        m = _COMPOUND_GPU_RE.match(tok)
        if m:
            out.extend([m.group(1), m.group(2)])
            changed = True
            continue
        out.append(tok)
    return out, changed


class SearchEngine:
    """Unified in-memory search index across local + GitHub Deal Hunter SQLite databases."""

    def __init__(
        self,
        local_db: Path = DEFAULT_LOCAL_DB,
        github_db: Path = DEFAULT_GITHUB_DB,
        watchlist_db: Path = DEFAULT_WATCHLIST_DB,
        config_path: Path = DEFAULT_CONFIG_PATH,
        repo_root: Path = REPO_ROOT,
        sync_interval_seconds: int = 900,
    ) -> None:
        self.local_db = Path(local_db)
        self.github_db = Path(github_db)
        self.config_path = Path(config_path)
        self.repo_root = Path(repo_root)
        self.sync_interval_seconds = sync_interval_seconds
        self.watchlist = WatchlistStore(watchlist_db)

        self._site_domains: dict[str, str] = {}
        self._site_max_discount: dict[str, float] = {}
        self._load_config()

        self._index_lock = threading.RLock()
        self._reload_lock = threading.Lock()
        self._products: list[IndexedProduct] = []
        self._by_key: dict[str, IndexedProduct] = {}
        self._known_image_urls: set[str] = set()
        self._peer_groups: dict[str, list[IndexedProduct]] = {}
        self._vocab_by_domain: dict[str, list[str]] = {"all": [], "pc": [], "fashion": []}
        self._vocab_sets: dict[str, set[str]] = {"all": set(), "pc": set(), "fashion": set()}
        self._mtimes: tuple[float, float] = (-1.0, -1.0)
        self._last_reload_at: float = 0.0
        self._min_reload_interval: float = 15.0

        self._sync_lock = threading.Lock()
        self._sync_stop = threading.Event()
        self._sync_thread: threading.Thread | None = None
        self.sync_in_progress: bool = False
        self.last_sync_at: str | None = None
        self.last_sync_status: str = "never"
        self.last_sync_error: str | None = None

        self.reload_if_changed(force=True)

    def _load_config(self) -> None:
        if not self.config_path.exists():
            return
        try:
            data = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
            for site_cfg in data.get("sites", []):
                name = str(site_cfg.get("name", "")).strip().lower()
                if not name:
                    continue
                chat_env = str(site_cfg.get("telegram_chat_id_env") or "")
                self._site_domains[name] = (
                    "fashion" if "FASHION" in chat_env.upper() else "pc"
                )
                max_disc = site_cfg.get("max_discount_percent")
                if max_disc is not None:
                    self._site_max_discount[name] = float(max_disc)
        except Exception:
            pass

    def _domain_for_site(self, site: str) -> str:
        return self._site_domains.get(site.lower(), "pc")

    def _current_mtimes(self) -> tuple[float, float]:
        local_m = self.local_db.stat().st_mtime if self.local_db.exists() else 0.0
        gh_m = self.github_db.stat().st_mtime if self.github_db.exists() else 0.0
        return (local_m, gh_m)

    def _read_db_products(self, db_path: Path, source_label: str) -> list[dict[str, Any]]:
        if not db_path.exists() or db_path.stat().st_size == 0:
            return []
        cutoff_30d = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    p.id,
                    p.site,
                    p.external_id,
                    p.title,
                    p.url,
                    p.image_url,
                    p.category,
                    p.current_price,
                    p.in_stock,
                    p.badges_json,
                    p.first_seen_at,
                    p.last_seen_at,
                    MIN(CASE
                        WHEN ph.price > 0
                         AND ph.price < 10000000
                         AND NOT (LOWER(p.site) = 'koton' AND ph.price >= 100000)
                        THEN ph.price END) AS all_time_low,
                    MAX(CASE
                        WHEN ph.price > 0
                         AND ph.price < 10000000
                         AND NOT (LOWER(p.site) = 'koton' AND ph.price >= 100000)
                        THEN ph.price END) AS all_time_high,
                    MIN(CASE
                        WHEN ph.price > 0
                         AND ph.price < 10000000
                         AND NOT (LOWER(p.site) = 'koton' AND ph.price >= 100000)
                         AND ph.recorded_at >= ?
                        THEN ph.price END) AS low_30d,
                    MAX(CASE
                        WHEN ph.price > 0
                         AND ph.price < 10000000
                         AND NOT (LOWER(p.site) = 'koton' AND ph.price >= 100000)
                         AND ph.recorded_at >= ?
                        THEN ph.price END) AS high_30d
                FROM products p
                LEFT JOIN price_history ph ON ph.product_id = p.id
                WHERE p.current_price > 0
                  AND p.current_price < 10000000
                  AND NOT (LOWER(p.site) = 'koton' AND p.current_price >= 100000)
                GROUP BY p.id
                """,
                (cutoff_30d, cutoff_30d),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["_source_db"] = source_label
                result.append(d)
            return result
        except sqlite3.Error:
            return []
        finally:
            if conn is not None:
                conn.close()

    def reload_if_changed(self, force: bool = False) -> None:
        mtimes = self._current_mtimes()
        if not force and mtimes == self._mtimes:
            return

        if force or self._last_reload_at == 0.0:
            with self._reload_lock:
                self._build_and_swap_index(self._current_mtimes())
            return

        if (time.monotonic() - self._last_reload_at) < self._min_reload_interval:
            return

        if not self._reload_lock.acquire(blocking=False):
            return

        def _bg_reload() -> None:
            try:
                self._build_and_swap_index(self._current_mtimes())
            finally:
                self._reload_lock.release()

        threading.Thread(target=_bg_reload, name="IndexReload", daemon=True).start()

    def _build_and_swap_index(self, mtimes: tuple[float, float]) -> None:
        if True:

            raw_rows = self._read_db_products(self.local_db, "local") + self._read_db_products(
                self.github_db, "github"
            )

            dedup: dict[tuple[str, str], dict[str, Any]] = {}
            for row in raw_rows:
                key = (str(row["site"]).lower(), str(row["url"]))
                existing = dedup.get(key)
                if existing is None:
                    dedup[key] = row
                elif str(row.get("last_seen_at") or "") > str(existing.get("last_seen_at") or ""):
                    if _image_quality_rank(existing.get("image_url")) > _image_quality_rank(row.get("image_url")):
                        row["image_url"] = existing.get("image_url")
                    dedup[key] = row
                else:
                    if _image_quality_rank(row.get("image_url")) > _image_quality_rank(existing.get("image_url")):
                        existing["image_url"] = row.get("image_url")

            # Determine each site's latest scan timestamp to detect disappeared/stale listings (>24h)
            site_latest_seen: dict[str, datetime] = {}
            for row in dedup.values():
                s_name = str(row["site"]).lower()
                dt = _parse_iso(str(row.get("last_seen_at") or ""))
                if dt is not None:
                    prev_dt = site_latest_seen.get(s_name)
                    if prev_dt is None or dt > prev_dt:
                        site_latest_seen[s_name] = dt

            indexed: list[IndexedProduct] = []
            by_key: dict[str, IndexedProduct] = {}
            for row in dedup.values():
                site = str(row["site"]).lower()
                ext_id = str(row["external_id"])
                pkey = f"{site}::{ext_id}"
                domain = self._domain_for_site(site)
                price = float(row["current_price"])
                low_30d = float(row["low_30d"]) if row["low_30d"] is not None else price
                all_time_low = (
                    float(row["all_time_low"]) if row["all_time_low"] is not None else price
                )
                high_30d = float(row["high_30d"]) if row["high_30d"] is not None else price
                all_time_high = (
                    float(row["all_time_high"]) if row["all_time_high"] is not None else price
                )

                ref_high = high_30d if high_30d > 0 else all_time_high
                drop_pct = 0.0
                if ref_high > price and ref_high > 0:
                    drop_pct = ((ref_high - price) / ref_high) * 100.0

                max_disc = self._site_max_discount.get(site)
                if max_disc is not None and drop_pct > max_disc:
                    # Guard against placeholder price spikes (e.g., PcKolik +200k TL spikes)
                    drop_pct = 0.0

                is_atl = all_time_high > price and price <= all_time_low + 0.01

                last_seen_str = str(row["last_seen_at"] or "")
                last_dt = _parse_iso(last_seen_str)
                site_latest = site_latest_seen.get(site)
                is_stale = bool(
                    last_dt is not None
                    and site_latest is not None
                    and (site_latest - last_dt) > timedelta(hours=24)
                )
                effective_in_stock = bool(row["in_stock"]) and not is_stale

                try:
                    badges = json.loads(row["badges_json"] or "[]")
                    if not isinstance(badges, list):
                        badges = []
                except json.JSONDecodeError:
                    badges = []

                title = str(row["title"] or "")
                url = str(row["url"] or "")
                raw_category = str(row["category"] or "")
                if domain == "pc" and (price < 100.0 or is_unwanted_pc_accessory(title, raw_category)):
                    continue
                category = canonicalize_category(raw_category, domain, title=title, url=url)
                gender = detect_fashion_gender(raw_category, url, title, domain)
                url_path = urllib.parse.urlparse(url).path
                specs = extract_pc_specs(title, url, raw_category) if domain == "pc" else {}
                spec_tokens = " ".join(specs.values())
                gender_token = "erkek" if gender == "men" else ("kadin" if gender == "women" else "")
                blob = normalize_text(f"{title} {url_path} {raw_category} {category} {gender_token} {site} {spec_tokens}")

                raw_image_url = row["image_url"]
                if raw_image_url:
                    img_s = str(raw_image_url).strip()
                    if _is_bad_product_image(img_s):
                        raw_image_url = None
                    elif site == "inventus" and "loading.gif" in img_s.lower():
                        m_pid = re.search(r"[?&]PID=(\d+)", url, re.I)
                        raw_image_url = (
                            f"https://inventus.com.tr/images/products/v3/{m_pid.group(1)}_01.jpg"
                            if m_pid
                            else None
                        )
                    elif img_s.startswith("//"):
                        raw_image_url = f"https:{img_s}"
                    elif not img_s.startswith(("http://", "https://")):
                        cdn_map = {
                            "bershka": "https://static.bershka.net/",
                            "zara": "https://static.zara.net/",
                            "pullandbear": "https://static.pullandbear.net/",
                            "stradivarius": "https://static.e-stradivarius.net/",
                        }
                        cdn_base = cdn_map.get(site)
                        raw_image_url = f"{cdn_base}{img_s.lstrip('/')}" if cdn_base else None

                item = IndexedProduct(
                    product_key=pkey,
                    site=site,
                    external_id=ext_id,
                    domain=domain,
                    category=category,
                    gender=gender,
                    title=title,
                    url=url,
                    image_url=raw_image_url,
                    current_price=price,
                    in_stock=effective_in_stock,
                    badges=badges,
                    first_seen_at=str(row["first_seen_at"] or ""),
                    last_seen_at=last_seen_str,
                    low_30d=low_30d,
                    all_time_low=all_time_low,
                    high_30d=high_30d,
                    all_time_high=all_time_high,
                    drop_pct=drop_pct,
                    is_all_time_low=is_atl,
                    is_stale=is_stale,
                    source_db=str(row["_source_db"]),
                    specs=specs,
                    search_blob=blob,
                )
                indexed.append(item)
                by_key[pkey] = item

            checks_by_key, peer_groups = compute_market_checks(indexed)
            for item in indexed:
                item.market_check = checks_by_key.get(item.product_key)

            _resolve_blocked_store_images(indexed)

            known_imgs = {p.image_url for p in indexed if p.image_url}
            vocab_counts: dict[str, dict[str, int]] = {"all": {}, "pc": {}, "fashion": {}}
            for p in indexed:
                dom_key = p.domain if p.domain in ("pc", "fashion") else "pc"
                seen_w = set(p.search_blob.split())
                for w in seen_w:
                    if len(w) < 3 or len(w) > 24:
                        continue
                    vocab_counts["all"][w] = vocab_counts["all"].get(w, 0) + 1
                    vocab_counts[dom_key][w] = vocab_counts[dom_key].get(w, 0) + 1
            vocab_lists = {
                dk: [w for w, c in sorted(vc.items(), key=lambda kv: -kv[1]) if c >= 2][:4500]
                for dk, vc in vocab_counts.items()
            }
            vocab_sets = {dk: set(vl) for dk, vl in vocab_lists.items()}
            with self._index_lock:
                self._products = indexed
                self._by_key = by_key
                self._known_image_urls = known_imgs
                self._peer_groups = peer_groups
                self._vocab_by_domain = vocab_lists
                self._vocab_sets = vocab_sets
                self._mtimes = mtimes
                self._last_reload_at = time.monotonic()

    def _download_raw_bytes(self, url: str, timeout: int = 45) -> bytes:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "DealHunter-CloudSync/1.0", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def _sync_cloud_http(self) -> None:
        """Download latest GitHub + Local SQLite snapshots directly from GitHub raw branches."""
        repo = os.environ.get("GITHUB_REPO", "lV97-l/deal-hunter").strip() or "lV97-l/deal-hunter"
        gh_branch = os.environ.get("GITHUB_DB_BRANCH", "db-state").strip() or "db-state"
        local_branch = os.environ.get("LOCAL_DB_BRANCH", "db-state-local").strip() or "db-state-local"

        bust = int(time.time())
        gh_url = f"https://raw.githubusercontent.com/{repo}/{gh_branch}/data/deal_hunter.db?t={bust}"
        local_url = f"https://raw.githubusercontent.com/{repo}/{local_branch}/data/deal_hunter_local.db.gz?t={bust}"

        errors: list[str] = []
        updated_any = False

        try:
            gh_bytes = self._download_raw_bytes(gh_url)
            if gh_bytes and gh_bytes.startswith(b"SQLite format 3"):
                self.github_db.parent.mkdir(parents=True, exist_ok=True)
                tmp_gh = self.github_db.with_suffix(".db.tmp")
                tmp_gh.write_bytes(gh_bytes)
                os.replace(tmp_gh, self.github_db)
                updated_any = True
        except Exception as exc:
            errors.append(f"github_db: {exc}")

        try:
            gz_bytes = self._download_raw_bytes(local_url)
            if gz_bytes:
                raw_local = gzip.decompress(gz_bytes)
                if raw_local.startswith(b"SQLite format 3"):
                    self.local_db.parent.mkdir(parents=True, exist_ok=True)
                    tmp_loc = self.local_db.with_suffix(".db.tmp")
                    tmp_loc.write_bytes(raw_local)
                    os.replace(tmp_loc, self.local_db)
                    updated_any = True
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                errors.append(f"local_db: HTTP {exc.code}")
        except Exception as exc:
            errors.append(f"local_db: {exc}")

        if not updated_any and errors:
            raise RuntimeError("; ".join(errors))

    def sync_github_db(self) -> dict[str, Any]:
        """Fetch latest DB snapshots atomically (HTTP in cloud mode, git fetch locally) and reload index."""
        if not self._sync_lock.acquire(blocking=False):
            return {
                "ok": False,
                "status": "already_running",
                "last_sync_at": self.last_sync_at,
            }
        self.sync_in_progress = True
        try:
            cloud_sync = os.environ.get("CLOUD_SYNC_MODE", "").strip().lower() in {
                "1",
                "true",
                "yes",
            }
            if cloud_sync:
                self._sync_cloud_http()
            else:
                git_exe = _find_git_exe()
                if not git_exe:
                    raise RuntimeError("git.exe bulunamadı")

                flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
                fetch_res = subprocess.run(
                    [git_exe, "fetch", "origin", "db-state"],
                    cwd=str(self.repo_root),
                    capture_output=True,
                    timeout=45,
                    creationflags=flags,
                )
                if fetch_res.returncode != 0:
                    err = fetch_res.stderr.decode("utf-8", errors="ignore").strip()
                    raise RuntimeError(f"git fetch hatası: {err or fetch_res.returncode}")

                show_res = subprocess.run(
                    [git_exe, "show", "origin/db-state:data/deal_hunter.db"],
                    cwd=str(self.repo_root),
                    capture_output=True,
                    timeout=45,
                    creationflags=flags,
                )
                if show_res.returncode != 0 or not show_res.stdout:
                    err = show_res.stderr.decode("utf-8", errors="ignore").strip()
                    raise RuntimeError(f"git show hatası: {err or show_res.returncode}")

                self.github_db.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self.github_db.with_suffix(".db.tmp")
                tmp_path.write_bytes(show_res.stdout)
                os.replace(tmp_path, self.github_db)

            self.last_sync_at = datetime.now(timezone.utc).isoformat()
            self.last_sync_status = "ok"
            self.last_sync_error = None
            self.reload_if_changed(force=True)
            return {
                "ok": True,
                "status": "ok",
                "last_sync_at": self.last_sync_at,
                "total_products": len(self._products),
            }
        except Exception as exc:
            self.last_sync_status = "error"
            self.last_sync_error = str(exc)
            return {
                "ok": False,
                "status": "error",
                "error": str(exc),
                "last_sync_at": self.last_sync_at,
            }
        finally:
            self.sync_in_progress = False
            self._sync_lock.release()

    def start_background_sync(self) -> None:
        """Start daemon thread that syncs GitHub DB on startup and every `sync_interval_seconds`."""
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return
        self._sync_stop.clear()

        def _loop() -> None:
            while not self._sync_stop.is_set():
                self.sync_github_db()
                if self._sync_stop.wait(self.sync_interval_seconds):
                    break

        self._sync_thread = threading.Thread(
            target=_loop, name="GitHubDBSync", daemon=True
        )
        self._sync_thread.start()

    def stop_background_sync(self) -> None:
        self._sync_stop.set()

    def has_image_url(self, url: str) -> bool:
        self.reload_if_changed()
        with self._index_lock:
            return url in self._known_image_urls

    def get_meta(self) -> dict[str, Any]:
        self.reload_if_changed()
        with self._index_lock:
            products = list(self._products)
            by_key = dict(self._by_key)

        pc_count = sum(1 for p in products if p.domain == "pc")
        fashion_count = sum(1 for p in products if p.domain == "fashion")
        deals_count = sum(1 for p in products if p.in_stock and p.drop_pct >= 5.0)

        sites_by_domain: dict[str, set[str]] = {"pc": set(), "fashion": set()}
        cats_by_domain: dict[str, set[str]] = {"pc": set(), "fashion": set()}
        for p in products:
            sites_by_domain.setdefault(p.domain, set()).add(p.site)
            if p.category:
                cats_by_domain.setdefault(p.domain, set()).add(p.category)

        wl = self.watchlist.get_all()
        reached_count = 0
        for pkey, w in wl.items():
            prod = by_key.get(pkey)
            tp = w.get("target_price")
            if prod and tp is not None and prod.current_price <= float(tp):
                reached_count += 1

        return {
            "total_products": len(products),
            "counts": {
                "pc": pc_count,
                "fashion": fashion_count,
                "deals": deals_count,
                "watchlist": len(wl),
                "watchlist_reached": reached_count,
            },
            "sites": {k: sorted(v) for k, v in sites_by_domain.items()},
            "categories": {k: sorted(v) for k, v in cats_by_domain.items()},
            "sync": {
                "in_progress": self.sync_in_progress,
                "last_sync_at": self.last_sync_at,
                "status": self.last_sync_status,
                "error": self.last_sync_error,
                "has_local_db": self.local_db.exists(),
                "has_github_db": self.github_db.exists(),
            },
        }

    def search(
        self,
        q: str = "",
        domain: str = "all",
        site: str = "",
        category: str = "",
        gender: str = "all",
        min_price: float | None = None,
        max_price: float | None = None,
        in_stock_only: bool = True,
        deals_only: bool = False,
        hide_fake_deals: bool = False,
        atl_only: bool = False,
        genuine_only: bool = False,
        sort: str = "price_asc",
        page: int = 1,
        page_size: int = 48,
        spec_filters: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        self.reload_if_changed()
        raw_norm_tokens = [t for t in normalize_text(q).split() if t]
        tokens, alias_changed = _expand_query_tokens(q)
        site_low = site.strip().lower()
        cat_norm = normalize_text(category)

        active_specs: dict[str, set[str]] = {}
        if spec_filters:
            for fk, vals in spec_filters.items():
                cleaned = {v.strip() for v in vals if v and v.strip()}
                if cleaned:
                    active_specs[fk] = cleaned

        with self._index_lock:
            pool = list(self._products)
            dom_vocab = list(self._vocab_by_domain.get(domain if domain in ("pc", "fashion") else "all", []))
            dom_vset = self._vocab_sets.get(domain if domain in ("pc", "fashion") else "all", set())

        def _filter_pool(tok_list: list[str]) -> list[IndexedProduct]:
            out: list[IndexedProduct] = []
            for p in pool:
                if domain in ("pc", "fashion") and p.domain != domain:
                    continue
                if gender in ("women", "men") and p.domain == "fashion" and p.gender != gender:
                    continue
                if in_stock_only and not p.in_stock:
                    continue
                if deals_only and p.drop_pct < 5.0:
                    continue
                if hide_fake_deals and p.market_check and p.market_check.get("status") == "fake":
                    continue
                if atl_only and not p.is_all_time_low:
                    continue
                if genuine_only and (not p.market_check or p.market_check.get("status") != "genuine"):
                    continue
                if site_low and p.site != site_low:
                    continue
                if cat_norm and normalize_text(p.category) != cat_norm:
                    continue
                if min_price is not None and p.current_price < min_price:
                    continue
                if max_price is not None and p.current_price > max_price:
                    continue
                if tok_list and not all(tok in p.search_blob for tok in tok_list):
                    continue
                out.append(p)
            return out

        base_matched = _filter_pool(tokens)
        corrected_query: str | None = " ".join(tokens) if (alias_changed and base_matched and tokens != raw_norm_tokens) else None

        # Smart fuzzy fallback when exact search yields 0 results
        if tokens and not base_matched and dom_vocab:
            fuzzy_tokens: list[str] = []
            did_fix = False
            for tok in tokens:
                if tok in dom_vset or len(tok) < 3 or tok.isdigit():
                    fuzzy_tokens.append(tok)
                    continue
                cutoff = 0.72 if len(tok) >= 5 else 0.75
                hits = difflib.get_close_matches(tok, dom_vocab, n=1, cutoff=cutoff)
                if hits:
                    fuzzy_tokens.append(hits[0])
                    if hits[0] != tok:
                        did_fix = True
                else:
                    fuzzy_tokens.append(tok)
            if did_fix:
                fuzzy_res = _filter_pool(fuzzy_tokens)
                if fuzzy_res:
                    base_matched = fuzzy_res
                    corrected_query = " ".join(fuzzy_tokens)

        def _matches_specs(prod: IndexedProduct, ignore_key: str | None = None) -> bool:
            for fk, allowed in active_specs.items():
                if fk == ignore_key:
                    continue
                val = prod.specs.get(fk)
                if val not in allowed:
                    return False
            return True

        matched = [p for p in base_matched if _matches_specs(p)] if active_specs else base_matched

        facets: dict[str, list[dict[str, Any]]] = {}
        if domain == "pc":
            for fk in PC_FACET_KEYS:
                counts: dict[str, int] = {}
                for p in base_matched:
                    if not _matches_specs(p, ignore_key=fk):
                        continue
                    val = p.specs.get(fk)
                    if val:
                        counts[val] = counts.get(val, 0) + 1
                if counts:
                    facets[fk] = sort_facet_values(fk, counts)

        if sort == "price_desc":
            matched.sort(key=lambda x: x.current_price, reverse=True)
        elif sort == "drop_desc":
            matched.sort(key=lambda x: (-x.drop_pct, x.current_price))
        elif sort == "newest":
            matched.sort(key=lambda x: x.last_seen_at, reverse=True)
        else:
            matched.sort(key=lambda x: x.current_price)

        total = len(matched)
        page = max(1, page)
        page_size = max(1, min(page_size, 200))
        start = (page - 1) * page_size
        page_items = matched[start : start + page_size]

        wl = self.watchlist.get_all()
        serialized = []
        for p in page_items:
            w = wl.get(p.product_key)
            serialized.append(
                p.to_dict(
                    watched=w is not None,
                    target_price=float(w["target_price"])
                    if w and w.get("target_price") is not None
                    else None,
                )
            )

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, (total + page_size - 1) // page_size),
            "items": serialized,
            "facets": facets,
            "corrected_query": corrected_query,
        }

    def suggest(self, q: str = "", domain: str = "all", limit: int = 8) -> dict[str, Any]:
        """Return popular searches when empty, or smart fuzzy-tolerant suggestions while typing."""
        self.reload_if_changed()
        dom = domain if domain in ("pc", "fashion") else "all"
        popular = list(_POPULAR_SEARCHES.get(dom, _POPULAR_SEARCHES["all"]))[:limit]
        raw = (q or "").strip()
        if not raw:
            return {"popular": popular, "suggestions": [{"text": t, "kind": "popular"} for t in popular]}

        tokens, _ = _expand_query_tokens(raw)
        with self._index_lock:
            pool = list(self._products)
            dom_vocab = list(self._vocab_by_domain.get(dom, []))
            dom_vset = self._vocab_sets.get(dom, set())

        effective_tokens: list[str] = []
        for tok in tokens:
            if tok in dom_vset or len(tok) < 3 or tok.isdigit():
                effective_tokens.append(tok)
            else:
                hits = difflib.get_close_matches(tok, dom_vocab, n=1, cutoff=0.72)
                effective_tokens.append(hits[0] if hits else tok)

        suggestions: list[dict[str, str]] = []
        seen: set[str] = set()

        def _add(text: str, kind: str) -> None:
            key = normalize_text(text)
            if not key or key in seen:
                return
            seen.add(key)
            suggestions.append({"text": text, "kind": kind})

        for pop in popular:
            pn = normalize_text(pop)
            if all(t in pn for t in effective_tokens):
                _add(pop, "popular")

        cat_counts: dict[str, int] = {}
        brand_counts: dict[str, int] = {}
        gpu_counts: dict[str, int] = {}
        top_titles: list[str] = []
        for p in pool:
            if dom in ("pc", "fashion") and p.domain != dom:
                continue
            if not p.in_stock:
                continue
            if all(t in p.search_blob for t in effective_tokens):
                if p.category:
                    cat_counts[p.category] = cat_counts.get(p.category, 0) + 1
                br = p.specs.get("brand")
                if br:
                    brand_counts[br] = brand_counts.get(br, 0) + 1
                gm = p.specs.get("gpu_model")
                if gm:
                    gpu_counts[gm] = gpu_counts.get(gm, 0) + 1
                if len(top_titles) < 12:
                    top_titles.append(p.title)

        for gm, _ in sorted(gpu_counts.items(), key=lambda kv: -kv[1])[:3]:
            _add(gm, "model")
        for br, _ in sorted(brand_counts.items(), key=lambda kv: -kv[1])[:2]:
            _add(br, "brand")
        for cat, _ in sorted(cat_counts.items(), key=lambda kv: -kv[1])[:2]:
            _add(cat, "category")
        for t in top_titles:
            if len(suggestions) >= limit:
                break
            short_t = t[:54].rstrip()
            _add(short_t, "product")

        return {"popular": popular, "suggestions": suggestions[:limit]}

    def get_price_history(self, site: str, external_id: str) -> dict[str, Any] | None:
        self.reload_if_changed()
        pkey = f"{site.lower()}::{external_id}"
        with self._index_lock:
            product = self._by_key.get(pkey)

        if product is None:
            return None

        points_by_ts: dict[str, dict[str, Any]] = {}
        for db_path in (self.local_db, self.github_db):
            if not db_path.exists() or db_path.stat().st_size == 0:
                continue
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT ph.price, ph.in_stock, ph.recorded_at
                    FROM price_history ph
                    JOIN products p ON p.id = ph.product_id
                    WHERE LOWER(p.site) = ? AND p.external_id = ?
                      AND ph.price > 0
                      AND ph.price < 10000000
                      AND NOT (LOWER(p.site) = 'koton' AND ph.price >= 100000)
                    ORDER BY ph.recorded_at ASC
                    """,
                    (site.lower(), external_id),
                ).fetchall()
                for r in rows:
                    ts = str(r["recorded_at"])
                    points_by_ts[ts] = {
                        "recorded_at": ts,
                        "price": round(float(r["price"]), 2),
                        "in_stock": bool(r["in_stock"]),
                    }
            except sqlite3.Error:
                pass
            finally:
                if conn is not None:
                    conn.close()

        history = [points_by_ts[k] for k in sorted(points_by_ts.keys())]

        # Extend the step chart to product.last_seen_at so unchanged prices draw a flat line
        last_seen_dt = _parse_iso(product.last_seen_at)
        if history and last_seen_dt is not None:
            last_hist_dt = _parse_iso(history[-1]["recorded_at"])
            if last_hist_dt is None or (last_seen_dt - last_hist_dt) >= timedelta(seconds=60):
                history.append(
                    {
                        "recorded_at": product.last_seen_at,
                        "price": round(product.current_price, 2),
                        "in_stock": product.in_stock,
                        "synthetic": True,
                    }
                )
        elif not history and product.last_seen_at:
            history.append(
                {
                    "recorded_at": product.last_seen_at,
                    "price": round(product.current_price, 2),
                    "in_stock": product.in_stock,
                    "synthetic": True,
                }
            )

        distinct_prices = {pt["price"] for pt in history}
        price_unchanged = len(history) >= 2 and len(distinct_prices) <= 1

        peer_alternatives: list[dict[str, Any]] = []
        if product.market_check:
            gkey = product.market_check.get("peer_key")
            with self._index_lock:
                group_list = list(self._peer_groups.get(gkey, [])) if gkey else []
            for peer in group_list:
                if peer.product_key == product.product_key:
                    continue
                peer_alternatives.append(
                    {
                        "site": peer.site,
                        "external_id": peer.external_id,
                        "title": peer.title,
                        "url": peer.url,
                        "current_price": round(peer.current_price, 2),
                    }
                )
                if len(peer_alternatives) >= 3:
                    break

        wl = self.watchlist.get_all().get(pkey)
        return {
            "product": product.to_dict(
                watched=wl is not None,
                target_price=float(wl["target_price"])
                if wl and wl.get("target_price") is not None
                else None,
            ),
            "history": history,
            "price_unchanged": price_unchanged,
            "peer_alternatives": peer_alternatives,
        }

    def get_watchlist_enriched(self) -> list[dict[str, Any]]:
        wl = self.watchlist.get_all()
        return self.enrich_watchlist_entries(list(wl.values()))

    def enrich_watchlist_entries(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self.reload_if_changed()
        with self._index_lock:
            by_key = dict(self._by_key)

        items: list[dict[str, Any]] = []
        for w in entries:
            site = str(w.get("site") or "").strip().lower()
            ext_id = str(w.get("external_id") or "").strip()
            pkey = str(w.get("product_key") or (f"{site}::{ext_id}" if site and ext_id else "")).strip()
            if not pkey:
                continue
            prod = by_key.get(pkey)
            raw_tp = w.get("target_price")
            tp = float(raw_tp) if raw_tp is not None and raw_tp != "" else None
            added_at = str(w.get("added_at") or "")
            if prod is not None:
                entry = prod.to_dict(watched=True, target_price=tp)
                entry["added_at"] = added_at
            else:
                entry = {
                    "product_key": pkey,
                    "site": site,
                    "external_id": ext_id,
                    "domain": self._domain_for_site(site),
                    "category": "",
                    "gender": "",
                    "title": str(w.get("title") or ""),
                    "url": str(w.get("url") or ""),
                    "image_url": w.get("image_url"),
                    "current_price": 0.0,
                    "in_stock": False,
                    "badges": [],
                    "first_seen_at": added_at,
                    "last_seen_at": added_at,
                    "low_30d": None,
                    "all_time_low": None,
                    "high_30d": None,
                    "all_time_high": None,
                    "drop_pct": 0.0,
                    "is_all_time_low": False,
                    "watched": True,
                    "target_price": tp,
                    "target_reached": False,
                    "added_at": added_at,
                }
            items.append(entry)

        # Put target_reached items first, then most recently added
        items.sort(key=lambda x: (not x["target_reached"], x.get("added_at", "")), reverse=False)
        return items
