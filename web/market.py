"""Peer-group market comparison & genuine/fake discount detector for PC hardware."""

from __future__ import annotations

import re
from statistics import median
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from web.engine import IndexedProduct

_CPU_SKU_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ryzen", re.compile(r"\bryzen\s*(?:threadripper\s*(?:pro\s*)?)?[3579]?\s*(\d{4}[a-z0-9]{0,4})\b", re.I)),
    ("intel-core", re.compile(r"\b(?:core\s*)?(i[3579])[\s\-]*(\d{4,5}[a-z]{0,2})\b", re.I)),
    ("intel-ultra", re.compile(r"\b(?:core\s*)?ultra\s*([579])[\s\-]*(\d{3}[a-z]{0,2})\b", re.I)),
    ("athlon", re.compile(r"\bathlon\s*(\d{4}[a-z]{0,2})\b", re.I)),
    ("xeon", re.compile(r"\bxeon\s*([a-z0-9\-]{4,12})\b", re.I)),
)

_CHIPSET_RE = re.compile(
    r"\b(x870e|x870|x670e|x670|x570|b850|b860|b760|b650e|b650|b550|b450|"
    r"z890|z790|z690|h810|h610|h510|a620|a520|a320)\b",
    re.I,
)

_PSU_EFF_RE = re.compile(r"\b(titanium|platinum|gold|bronze)\b", re.I)

_SPECIAL_EDITION_RULES: tuple[tuple[str, re.Pattern[str], frozenset[str] | None], ...] = (
    (
        "Özel Sürüm",
        re.compile(
            r"(?:özel\s*sürüm|ozel\s*surum|özel\s*seri|ozel\s*seri|"
            r"special\s*edition|limited\s*edition|collector(?:'?s)?\s*edition|"
            r"anniversary|\b\d{1,2}\.?\s*yıl\b|\b\d{1,2}th\s*anniversary\b|"
            r"\bedition\s*20\b|\bedition20\b|dragon\s*edit(?:ion|on)|"
            r"epic\s*edition|mlg\s*edition|signature\s*edition|founders\s*edition|"
            r"noctua\s*edition|evangelion|hatsune\s*miku|gundam|starfield|"
            r"cyberpunk|monster\s*hunter|dhahab|\bcall\s*of\s*duty\b)",
            re.I,
        ),
        None,
    ),
    (
        "Sıvı Soğutmalı",
        re.compile(
            r"(?:sıvı\s*soğut|sivi\s*sogut|liquid\s*cool|waterforce|"
            r"waterblock|frostbite|suprim\s*liquid|\bastral\b.*\blc\b|\bhybrid\b)",
            re.I,
        ),
        frozenset({"Ekran Kartı", "Anakart"}),
    ),
    (
        "Gizli Bağlantı (BTF)",
        re.compile(r"(?:\bbtf\b|project\s*zero|gizli\s*bağlantı|gizli\s*baglanti)", re.I),
        None,
    ),
    (
        "Amiral Gemisi Seri",
        re.compile(
            r"(?:\brog\s*astral\b|\bastral\s*50\d0\b|\bastral50\d0\b|\brog\s*matrix\b|"
            r"\brog\s*thor\b|\brog\s*loki\b|\brog\s*strix\s*helios\b|\brog\s*hyperion\b|"
            r"\bgodlike\b|\bkingpin\b|\bhall\s*of\s*fame\b|\bkudan\b|"
            r"\bzenbook\s*duo\b|\btitan\s*18\b)",
            re.I,
        ),
        None,
    ),
)


def detect_special_edition(product: "IndexedProduct") -> tuple[bool, str]:
    """Return `(True, reason)` if a PC product is a special/collector/flagship/niche edition."""
    if product.domain != "pc":
        return (False, "")
    title = product.title or ""
    cat = product.category
    for reason, rx, cats in _SPECIAL_EDITION_RULES:
        if cats is not None and cat not in cats:
            continue
        if rx.search(title):
            return (True, reason)
    return (False, "")


def extract_peer_group(product: "IndexedProduct") -> tuple[str | None, str]:
    """Return `(peer_key, human_label)` for an in-stock PC product, or `(None, '')`."""
    if product.domain != "pc":
        return (None, "")

    cat = product.category
    specs = product.specs or {}
    title = product.title or ""

    if cat == "Ekran Kartı":
        gpu = specs.get("gpu_model")
        vram = specs.get("vram")
        if gpu and vram:
            return (f"gpu::{gpu}::{vram}", f"{gpu} {vram} Ekran Kartları")
        if gpu:
            return (f"gpu::{gpu}", f"{gpu} Ekran Kartları")
        return (None, "")

    if cat == "İşlemci":
        for prefix, rx in _CPU_SKU_PATTERNS:
            m = rx.search(title)
            if m:
                sku = "-".join(g.upper() for g in m.groups() if g)
                return (f"cpu::{prefix}::{sku}", f"{sku} İşlemciler")
        return (None, "")

    if cat == "Anakart":
        m = _CHIPSET_RE.search(title)
        if not m:
            return (None, "")
        chip = m.group(1).upper()
        ddr = specs.get("ddr")
        if ddr:
            return (f"mb::{chip}::{ddr}", f"{chip} {ddr} Anakartlar")
        return (f"mb::{chip}", f"{chip} Anakartlar")

    if cat == "RAM":
        ram = specs.get("ram")
        ddr = specs.get("ddr")
        if ram and ddr:
            return (f"ram::{ram}::{ddr}", f"{ram} {ddr} RAM")
        return (None, "")

    if cat == "SSD":
        ssd = specs.get("ssd")
        if not ssd:
            return (None, "")
        low = title.lower()
        iface = "NVMe" if ("nvme" in low or "m.2" in low or "m2" in low or "pcie" in low) else "SATA"
        return (f"ssd::{ssd}::{iface}", f"{ssd} {iface} SSD")

    if cat == "PSU":
        watt = specs.get("psu_watt")
        if not watt:
            return (None, "")
        m = _PSU_EFF_RE.search(title)
        if m:
            eff = m.group(1).capitalize()
            return (f"psu::{watt}::{eff}", f"{watt} {eff} PSU")
        return (f"psu::{watt}", f"{watt} PSU")

    if cat == "Laptop":
        gpu = specs.get("gpu_model")
        vram = specs.get("vram")
        ram = specs.get("ram")
        if gpu and vram:
            return (f"laptop::{gpu}::{vram}", f"{gpu} {vram} Laptoplar")
        if gpu:
            return (f"laptop::{gpu}", f"{gpu} Laptoplar")
        cpu = specs.get("cpu_family")
        if cpu and ram:
            return (f"laptop::{cpu}::{ram}", f"{cpu} · {ram} Laptoplar")
        return (None, "")

    if cat == "Hazır Sistem":
        gpu = specs.get("gpu_model")
        vram = specs.get("vram")
        if gpu and vram:
            return (f"prebuilt::{gpu}::{vram}", f"{gpu} {vram} Hazır Sistemler")
        if gpu:
            return (f"prebuilt::{gpu}", f"{gpu} Hazır Sistemler")
        return (None, "")

    if cat == "Kasa":
        form = specs.get("case_form")
        watt = specs.get("psu_watt")
        if form and watt:
            return (f"case::{form}::{watt}", f"{form} {watt} Kasalar")
        if form:
            return (f"case::{form}::nopsu", f"{form} Güç Kaynaksız Kasalar")
        return (None, "")

    return (None, "")


def compute_market_checks(
    products: list["IndexedProduct"],
    min_peers: int = 3,
) -> tuple[dict[str, dict[str, Any]], dict[str, list["IndexedProduct"]]]:
    """Precompute peer-based deal verdicts for all PC products in O(N).

    Returns:
      - `checks_by_key`: `{product_key: market_check_dict}` (populated for products with >= `min_peers` peers)
      - `peers_by_group`: `{peer_key: [sorted in-stock IndexedProduct...]}` for modal alternatives
    """
    all_groups: dict[str, list["IndexedProduct"]] = {}
    std_groups: dict[str, list["IndexedProduct"]] = {}
    group_labels: dict[str, str] = {}
    product_group: dict[str, str] = {}
    special_map: dict[str, tuple[bool, str]] = {}

    for p in products:
        if p.domain != "pc" or p.current_price <= 0:
            continue
        is_spec, spec_reason = detect_special_edition(p)
        special_map[p.product_key] = (is_spec, spec_reason)
        gkey, glabel = extract_peer_group(p)
        if not gkey:
            continue
        product_group[p.product_key] = gkey
        group_labels[gkey] = glabel
        if p.in_stock:
            all_groups.setdefault(gkey, []).append(p)
            if not is_spec:
                std_groups.setdefault(gkey, []).append(p)

    for gkey in all_groups:
        all_groups[gkey].sort(key=lambda x: x.current_price)
    for gkey in std_groups:
        std_groups[gkey].sort(key=lambda x: x.current_price)

    checks_by_key: dict[str, dict[str, Any]] = {}
    for p in products:
        if p.domain != "pc" or p.current_price <= 0:
            continue
        is_spec, spec_reason = special_map.get(p.product_key, (False, ""))
        gkey = product_group.get(p.product_key)
        peers: list["IndexedProduct"] = []
        if gkey:
            # Prefer standard (non-special) peers so collector/flagship outliers don't inflate medians
            std_peers = [o for o in std_groups.get(gkey, []) if o.product_key != p.product_key]
            if len(std_peers) >= min_peers:
                peers = std_peers
            else:
                peers = [o for o in all_groups.get(gkey, []) if o.product_key != p.product_key]

        if len(peers) < min_peers:
            if is_spec:
                checks_by_key[p.product_key] = {
                    "status": "special",
                    "label": "Özel Seri",
                    "is_special": True,
                    "special_reason": spec_reason,
                    "peer_key": gkey or "",
                    "peer_label": group_labels.get(gkey, "") if gkey else "",
                    "peer_count": 0,
                    "peer_median": None,
                    "peer_min": None,
                    "diff_vs_median_pct": None,
                }
            continue

        peer_prices = [o.current_price for o in peers]
        p_med = float(median(peer_prices))
        p_min = float(peer_prices[0])
        if p_med <= 0:
            continue

        diff_pct = ((p.current_price - p_med) / p_med) * 100.0
        # Verdict badge only applies to discounted products (>= 5% drop)
        if p.drop_pct >= 5.0:
            if diff_pct <= -5.0:
                status = "genuine"
                label = "Gerçek Fırsat"
            elif is_spec and diff_pct >= 5.0:
                status = "special"
                label = "Özel Seri"
            elif diff_pct >= 5.0:
                status = "fake"
                label = "Sahte İndirim"
            else:
                status = "market"
                label = "Piyasa Fiyatı"
        else:
            status = "normal"
            label = "Piyasa Karşılaştırması"

        checks_by_key[p.product_key] = {
            "status": status,
            "label": label,
            "is_special": is_spec,
            "special_reason": spec_reason,
            "peer_key": gkey,
            "peer_label": group_labels[gkey],
            "peer_count": len(peers),
            "peer_median": round(p_med, 2),
            "peer_min": round(p_min, 2),
            "diff_vs_median_pct": round(diff_pct, 1),
        }

    return checks_by_key, all_groups
