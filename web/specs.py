"""Structured PC hardware & system specification extractor for faceted search."""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

# Canonical GPU patterns ordered from most specific to least specific
_GPU_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    # NVIDIA RTX 50 series
    (re.compile(r"\brtx\s*5090\b", re.I), "RTX 5090", "NVIDIA"),
    (re.compile(r"\brtx\s*5080\b", re.I), "RTX 5080", "NVIDIA"),
    (re.compile(r"\brtx\s*5070\s*ti\b", re.I), "RTX 5070 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*5070\b", re.I), "RTX 5070", "NVIDIA"),
    (re.compile(r"\brtx\s*5060\s*ti\b", re.I), "RTX 5060 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*5060\b", re.I), "RTX 5060", "NVIDIA"),
    (re.compile(r"\brtx\s*5050\b", re.I), "RTX 5050", "NVIDIA"),
    # NVIDIA RTX 40 series
    (re.compile(r"\brtx\s*4090\b", re.I), "RTX 4090", "NVIDIA"),
    (re.compile(r"\brtx\s*4080\s*super\b", re.I), "RTX 4080 Super", "NVIDIA"),
    (re.compile(r"\brtx\s*4080\b", re.I), "RTX 4080", "NVIDIA"),
    (re.compile(r"\brtx\s*4070\s*ti\s*super\b", re.I), "RTX 4070 Ti Super", "NVIDIA"),
    (re.compile(r"\brtx\s*4070\s*ti\b", re.I), "RTX 4070 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*4070\s*super\b", re.I), "RTX 4070 Super", "NVIDIA"),
    (re.compile(r"\brtx\s*4070\b", re.I), "RTX 4070", "NVIDIA"),
    (re.compile(r"\brtx\s*4060\s*ti\b", re.I), "RTX 4060 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*4060\b", re.I), "RTX 4060", "NVIDIA"),
    (re.compile(r"\brtx\s*4050\b", re.I), "RTX 4050", "NVIDIA"),
    # NVIDIA RTX 30 / 20 / GTX / GT
    (re.compile(r"\brtx\s*3090\s*ti\b", re.I), "RTX 3090 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*3090\b", re.I), "RTX 3090", "NVIDIA"),
    (re.compile(r"\brtx\s*3080\s*ti\b", re.I), "RTX 3080 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*3080\b", re.I), "RTX 3080", "NVIDIA"),
    (re.compile(r"\brtx\s*3070\s*ti\b", re.I), "RTX 3070 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*3070\b", re.I), "RTX 3070", "NVIDIA"),
    (re.compile(r"\brtx\s*3060\s*ti\b", re.I), "RTX 3060 Ti", "NVIDIA"),
    (re.compile(r"\brtx\s*3060\b", re.I), "RTX 3060", "NVIDIA"),
    (re.compile(r"\brtx\s*3050\b", re.I), "RTX 3050", "NVIDIA"),
    (re.compile(r"\brtx\s*2080\b", re.I), "RTX 2080", "NVIDIA"),
    (re.compile(r"\brtx\s*2070\b", re.I), "RTX 2070", "NVIDIA"),
    (re.compile(r"\brtx\s*2060\b", re.I), "RTX 2060", "NVIDIA"),
    (re.compile(r"\bgtx\s*1660\b", re.I), "GTX 1660", "NVIDIA"),
    (re.compile(r"\bgtx\s*1650\b", re.I), "GTX 1650", "NVIDIA"),
    (re.compile(r"\bgt\s*1030\b", re.I), "GT 1030", "NVIDIA"),
    (re.compile(r"\bgt\s*730\b", re.I), "GT 730", "NVIDIA"),
    (re.compile(r"\bgt\s*710\b", re.I), "GT 710", "NVIDIA"),
    # AMD Radeon RX 9000 / 7000 / 6000 / 500
    (re.compile(r"\brx\s*9070\s*xt\b", re.I), "RX 9070 XT", "AMD"),
    (re.compile(r"\brx\s*9070\s*gre\b", re.I), "RX 9070 GRE", "AMD"),
    (re.compile(r"\brx\s*9070\b", re.I), "RX 9070", "AMD"),
    (re.compile(r"\brx\s*9060\s*xt\b", re.I), "RX 9060 XT", "AMD"),
    (re.compile(r"\brx\s*9060\b", re.I), "RX 9060", "AMD"),
    (re.compile(r"\brx\s*7900\s*xtx\b", re.I), "RX 7900 XTX", "AMD"),
    (re.compile(r"\brx\s*7900\s*xt\b", re.I), "RX 7900 XT", "AMD"),
    (re.compile(r"\brx\s*7900\s*gre\b", re.I), "RX 7900 GRE", "AMD"),
    (re.compile(r"\brx\s*7800\s*xt\b", re.I), "RX 7800 XT", "AMD"),
    (re.compile(r"\brx\s*7700\s*xt\b", re.I), "RX 7700 XT", "AMD"),
    (re.compile(r"\brx\s*7600\s*xt\b", re.I), "RX 7600 XT", "AMD"),
    (re.compile(r"\brx\s*7600\b", re.I), "RX 7600", "AMD"),
    (re.compile(r"\brx\s*6900\s*xt\b", re.I), "RX 6900 XT", "AMD"),
    (re.compile(r"\brx\s*6800\s*xt\b", re.I), "RX 6800 XT", "AMD"),
    (re.compile(r"\brx\s*6800\b", re.I), "RX 6800", "AMD"),
    (re.compile(r"\brx\s*6750\s*xt\b", re.I), "RX 6750 XT", "AMD"),
    (re.compile(r"\brx\s*6700\s*xt\b", re.I), "RX 6700 XT", "AMD"),
    (re.compile(r"\brx\s*6600\b", re.I), "RX 6600", "AMD"),
    (re.compile(r"\brx\s*580\b", re.I), "RX 580", "AMD"),
    # Intel Arc
    (re.compile(r"\barc\s*b580\b", re.I), "Arc B580", "Intel"),
    (re.compile(r"\barc\s*b570\b", re.I), "Arc B570", "Intel"),
    (re.compile(r"\barc\s*a770\b", re.I), "Arc A770", "Intel"),
    (re.compile(r"\barc\s*a750\b", re.I), "Arc A750", "Intel"),
]

# Unambiguous desktop VRAM mapping (never guess dual-VRAM models like RTX 5060 Ti / RX 9060 XT / RTX 3050)
_GUARANTEED_DESKTOP_VRAM: dict[str, str] = {
    "RTX 5090": "32 GB",
    "RTX 5080": "16 GB",
    "RTX 5070 Ti": "16 GB",
    "RTX 5070": "12 GB",
    "RTX 5060": "8 GB",
    "RTX 5050": "8 GB",
    "RTX 4090": "24 GB",
    "RTX 4080 Super": "16 GB",
    "RTX 4080": "16 GB",
    "RTX 4070 Ti Super": "16 GB",
    "RTX 4070 Ti": "12 GB",
    "RTX 4070 Super": "12 GB",
    "RTX 4070": "12 GB",
    "RTX 4060": "8 GB",
    "RTX 3090 Ti": "24 GB",
    "RTX 3090": "24 GB",
    "RTX 3080 Ti": "12 GB",
    "RTX 3070 Ti": "8 GB",
    "RTX 3070": "8 GB",
    "RTX 3060 Ti": "8 GB",
    "RX 9070 XT": "16 GB",
    "RX 9070 GRE": "12 GB",
    "RX 9070": "16 GB",
    "RX 7900 XTX": "24 GB",
    "RX 7900 XT": "20 GB",
    "RX 7900 GRE": "16 GB",
    "RX 7800 XT": "16 GB",
    "RX 7700 XT": "12 GB",
    "RX 7600 XT": "16 GB",
    "RX 7600": "8 GB",
    "RX 6900 XT": "16 GB",
    "RX 6800 XT": "16 GB",
    "RX 6800": "16 GB",
    "RX 6750 XT": "12 GB",
    "RX 6700 XT": "12 GB",
    "RX 6600": "8 GB",
    "Arc B580": "12 GB",
    "Arc B570": "10 GB",
}

_GUARANTEED_LAPTOP_VRAM: dict[str, str] = {
    "RTX 5090": "24 GB",
    "RTX 5080": "16 GB",
    "RTX 5070 Ti": "12 GB",
    "RTX 5070": "8 GB",
    "RTX 5060": "8 GB",
    "RTX 5050": "8 GB",
    "RTX 4090": "16 GB",
    "RTX 4080": "12 GB",
    "RTX 4070": "8 GB",
    "RTX 4060": "8 GB",
    "RTX 4050": "6 GB",
}

_BRAND_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\basus\b|\brog\b|\btuf\b", re.I), "ASUS"),
    (re.compile(r"\bmsi\b", re.I), "MSI"),
    (re.compile(r"\bgigabyte\b|\baorus\b", re.I), "GIGABYTE"),
    (re.compile(r"\bgalax\b", re.I), "GALAX"),
    (re.compile(r"\bpalit\b", re.I), "PALIT"),
    (re.compile(r"\bpny\b", re.I), "PNY"),
    (re.compile(r"\bsapphire\b", re.I), "SAPPHIRE"),
    (re.compile(r"\bxfx\b", re.I), "XFX"),
    (re.compile(r"\bzotac\b", re.I), "ZOTAC"),
    (re.compile(r"\binno3d\b", re.I), "INNO3D"),
    (re.compile(r"\bgainward\b", re.I), "GAINWARD"),
    (re.compile(r"\bpowercolor\b", re.I), "POWERCOLOR"),
    (re.compile(r"\blenovo\b|\bloq\b|\blegion\b|\bideapad\b", re.I), "LENOVO"),
    (re.compile(r"\bhp\b|\bvictus\b|\bomen\b", re.I), "HP"),
    (re.compile(r"\bacer\b|\bnitro\b|\bpredator\b", re.I), "ACER"),
    (re.compile(r"\bdell\b|\balienware\b", re.I), "DELL"),
    (re.compile(r"\bmonster\b|\babra\b|\btulpar\b", re.I), "MONSTER"),
    (re.compile(r"\bcasper\b|\bexcalibur\b", re.I), "CASPER"),
    (re.compile(r"\bgameraider\b", re.I), "GAMERAIDER"),
    (re.compile(r"\bgamegaraj\b|\bslayer\b", re.I), "GAMEGARAGE"),
    (re.compile(r"\bcorsair\b", re.I), "CORSAIR"),
    (re.compile(r"\bkingston\b", re.I), "KINGSTON"),
    (re.compile(r"\bg\.?\s*skill\b|\bgskill\b", re.I), "G.SKILL"),
    (re.compile(r"\bsamsung\b", re.I), "SAMSUNG"),
    (re.compile(r"\blexar\b", re.I), "LEXAR"),
    (re.compile(r"\bcrucial\b", re.I), "CRUCIAL"),
    (re.compile(r"\bwd\b|\bwestern\s*digital\b", re.I), "WD"),
    (re.compile(r"\bxpg\b|\badata\b", re.I), "XPG / ADATA"),
    (re.compile(r"\bfsp\b", re.I), "FSP"),
    (re.compile(r"\bcooler\s*master\b", re.I), "COOLER MASTER"),
    (re.compile(r"\blian\s*li\b", re.I), "LIAN LI"),
    (re.compile(r"\bnzxt\b", re.I), "NZXT"),
    (re.compile(r"\bthermaltake\b", re.I), "THERMALTAKE"),
    (re.compile(r"\bdeepcool\b", re.I), "DEEPCOOL"),
    (re.compile(r"\bseasonic\b", re.I), "SEASONIC"),
    (re.compile(r"\bbe\s*quiet\b", re.I), "BE QUIET!"),
    (re.compile(r"\bamd\b|\bryzen\b", re.I), "AMD"),
    (re.compile(r"\bintel\b", re.I), "INTEL"),
]

_VRAM_AFTER_GPU_RE = re.compile(
    r"(?:rtx|rx|arc|gt)\s*\d{3,4}(?:\s*(?:ti|xt|xtx|super|evo|oc|plus|max|dual|ventus|shadow|windforce|eagle|prime|tuf|rog|gaming|white|pro|v2|gddr\d))*\s*[-/]?\s*(4|6|8|10|12|16|20|24|32)\s*g(?:b)?\b(?!\s*(?:ram\b|ddr[45]\b|lpddr\d|sodimm\b))",
    re.I,
)
_ANY_VRAM_RE = re.compile(r"\b(4|6|8|10|12|16|20|24|32)\s*g(?:b)?\b", re.I)

_RAM_RE = re.compile(
    r"\b(8|16|24|32|48|64|96|128)\s*gb\s*(?:ddr[45]\s*)?(?:ram\b|ddr[45]\b|lpddr\d\w*)"
    r"|\b2\s*x\s*(8|16|32)\s*gb\b"
    r"|\b(8|16|24|32|48|64)\s*gb\b(?=[^a-z0-9]*(?:256|480|500|512|1000|1024|1\s*tb|2\s*tb|4\s*tb)(?:\s*gb)?\s*(?:ssd|nvme|m\.?2)?)",
    re.I,
)

_SSD_RE = re.compile(
    r"\b(256\s*gb|480\s*gb|500\s*gb|512\s*gb|1\s*tb|2\s*tb|4\s*tb)\b(?:\s*(?:m\.?2|nvme|pcie|gen\d|ssd))?"
    r"|\b(256|480|500|512|1000|1024)\s*ssd\b"
    r"|\b(1|2|4)\s*tb\s*ssd\b",
    re.I,
)
_SSD_NVME_RE = re.compile(r"\bnvme|\bm\.?2\b|\bpcie\b|\bpci-e\b|\bgen\s*[345]\b|\b(?:2280|2230|2242)\b", re.I)
_SSD_SATA_25_RE = re.compile(r"\bsata\b.*\b2\.5|\b2\.5.*\bsata\b", re.I)
_SSD_SATA_RE = re.compile(r"\bsata\b|\b2\.5\s*(?:\"|inç|inc)", re.I)

_HZ_RE = re.compile(r"\b(120|144|165|180|240|300|360)\s*hz\b", re.I)
_PSU_WATT_RE = re.compile(r"\b(450|500|550|600|650|700|750|800|850|1000|1050|1200|1300|1500|1600)\s*w\b", re.I)
_CASE_FORM_RE = re.compile(r"\b(e[\-\s]?atx|micro[\-\s]?atx|m[\-\s]?atx|mini[\-\s]?itx|atx)\b", re.I)
_STANDALONE_RAM_CAP_RE = re.compile(
    r"\b([24])\s*x\s*(8|16|32|48|64)\s*gb\b|\b(8|16|24|32|48|64|96|128)\s*gb\b",
    re.I,
)


def _normalize_blob(title: str, url: str) -> str:
    url_path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
    raw = f"{title} {url_path}"
    raw = re.sub(r"[™®©\*]+", " ", raw)
    raw = re.sub(r"[/_\-\.,|+]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _detect_product_type(category: str) -> str:
    cat = (
        category.replace("İ", "i")
        .replace("I", "i")
        .replace("ı", "i")
        .replace("Ş", "s")
        .replace("ş", "s")
        .replace("Ğ", "g")
        .replace("ğ", "g")
        .replace("Ü", "u")
        .replace("ü", "u")
        .lower()
    )
    if "ekran kart" in cat:
        return "Ekran Kartı"
    if "islemci" in cat:
        return "İşlemci"
    if "anakart" in cat:
        return "Anakart"
    if "ram" in cat or "bellek" in cat:
        return "RAM"
    if "ssd" in cat or "solid state" in cat:
        return "SSD"
    if "psu" in cat or "guc kaynag" in cat or "power supply" in cat:
        return "PSU"
    if "kasa" in cat:
        return "Kasa"
    if "notebook" in cat or "laptop" in cat:
        return "Laptop"
    return "Hazır Sistem"


def _detect_cpu_and_socket(blob: str, is_laptop: bool) -> tuple[str | None, str | None, str | None]:
    """Return (cpu_family, socket, inferred_ddr)."""
    cpu_family: str | None = None
    socket: str | None = None
    inferred_ddr: str | None = None

    # AMD Ryzen
    m_ryzen = re.search(r"\b(?:ryzen|r)\s*([3579])\s*(\d{4}[a-z0-9]*)\b", blob, re.I)
    if m_ryzen:
        tier, model = m_ryzen.group(1), m_ryzen.group(2)
        cpu_family = f"Ryzen {tier}"
        if not is_laptop:
            if model.startswith(("3", "4", "5")):
                socket = "AM4"
                inferred_ddr = "DDR4"
            elif model.startswith(("7", "8", "9")):
                socket = "AM5"
                inferred_ddr = "DDR5"
    else:
        m_ryzen_short = re.search(r"\bryzen\s*(\d{4}[a-z0-9]*)\b", blob, re.I)
        if m_ryzen_short:
            model = m_ryzen_short.group(1)
            if model.startswith(("55", "56", "75", "76", "84", "85", "96")):
                cpu_family = "Ryzen 5"
            elif model.startswith(("57", "58", "77", "78", "87", "97", "98")):
                cpu_family = "Ryzen 7"
            elif model.startswith(("59", "79", "99")):
                cpu_family = "Ryzen 9"
            if not is_laptop:
                if model.startswith(("3", "4", "5")):
                    socket = "AM4"
                    inferred_ddr = "DDR4"
                elif model.startswith(("7", "8", "9")):
                    socket = "AM5"
                    inferred_ddr = "DDR5"

    # Intel Core Ultra
    if cpu_family is None:
        m_ultra = re.search(r"\b(?:core\s*)?(?:ultra|u)\s*([579])\b", blob, re.I)
        if m_ultra:
            cpu_family = f"Core Ultra {m_ultra.group(1)}"
            if not is_laptop:
                socket = "LGA1851"
                inferred_ddr = "DDR5"

    # Intel Core i3/i5/i7/i9
    if cpu_family is None:
        m_intel = re.search(r"\bi([3579])\s*(\d{4,5}[a-z]*)?\b", blob, re.I)
        if m_intel:
            tier = m_intel.group(1)
            model = m_intel.group(2) or ""
            cpu_family = f"Intel i{tier}"
            if not is_laptop and model.startswith(("12", "13", "14")):
                socket = "LGA1700"

    # Fallback socket / DDR from motherboard chipset in prebuilt titles
    if not is_laptop:
        if re.search(r"\b(?:a620|b650|x670|b850|x870)\w*\b", blob, re.I):
            socket = socket or "AM5"
            inferred_ddr = inferred_ddr or "DDR5"
        elif re.search(r"\b(?:a520|b450|b550|x570)\w*\b", blob, re.I):
            socket = socket or "AM4"
            inferred_ddr = inferred_ddr or "DDR4"
        elif re.search(r"\b(?:h810|b860|z890)\w*\b", blob, re.I):
            socket = socket or "LGA1851"
            inferred_ddr = inferred_ddr or "DDR5"
        elif re.search(r"\b(?:h610|b660|b760|z690|z790)\w*\b", blob, re.I):
            socket = socket or "LGA1700"

    return cpu_family, socket, inferred_ddr


def extract_pc_specs(title: str, url: str, category: str) -> dict[str, str]:
    """Extract normalized PC hardware/system facets from title, URL, and category."""
    ptype = _detect_product_type(category)
    blob = _normalize_blob(title, url)
    specs: dict[str, str] = {"product_type": ptype}

    # 1. GPU model & brand (only for GPU, Hazır Sistem, Laptop)
    gpu_model: str | None = None
    gpu_brand: str | None = None
    if ptype in ("Ekran Kartı", "Hazır Sistem", "Laptop"):
        for pat, canonical, brand in _GPU_PATTERNS:
            if pat.search(blob):
                gpu_model = canonical
                gpu_brand = brand
                break
        if gpu_model:
            specs["gpu_model"] = gpu_model
        if gpu_brand:
            specs["gpu_brand"] = gpu_brand

    # 2. VRAM
    vram: str | None = None
    if ptype == "Ekran Kartı":
        m = _ANY_VRAM_RE.search(title) or _ANY_VRAM_RE.search(blob)
        if m:
            vram = f"{m.group(1)} GB"
        elif gpu_model:
            vram = _GUARANTEED_DESKTOP_VRAM.get(gpu_model)
    elif ptype in ("Hazır Sistem", "Laptop"):
        m = _VRAM_AFTER_GPU_RE.search(blob)
        if m:
            vram = f"{m.group(1)} GB"
        elif gpu_model:
            lookup = _GUARANTEED_LAPTOP_VRAM if ptype == "Laptop" else _GUARANTEED_DESKTOP_VRAM
            vram = lookup.get(gpu_model)
    if vram:
        specs["vram"] = vram

    # 3. CPU family, Socket, DDR
    if ptype in ("İşlemci", "Anakart", "Hazır Sistem", "Laptop", "RAM"):
        if ptype != "RAM":
            cpu_family, socket, inferred_ddr = _detect_cpu_and_socket(
                blob, is_laptop=(ptype == "Laptop")
            )
            if cpu_family and ptype != "Anakart":
                specs["cpu_family"] = cpu_family
            if socket:
                specs["socket"] = socket
        else:
            inferred_ddr = None

        m_ddr = re.search(r"\b(ddr4|ddr5)\b", blob, re.I)
        if m_ddr:
            specs["ddr"] = m_ddr.group(1).upper()
        elif inferred_ddr and ptype in ("Hazır Sistem", "Anakart"):
            specs["ddr"] = inferred_ddr

    # 4. RAM & SSD capacity
    if ptype in ("Hazır Sistem", "Laptop"):
        m_ram = _RAM_RE.search(blob)
        if m_ram:
            if m_ram.group(2):
                specs["ram"] = f"{int(m_ram.group(2)) * 2} GB"
            else:
                val = m_ram.group(1) or m_ram.group(3)
                if val:
                    specs["ram"] = f"{val} GB"
    elif ptype == "RAM":
        m_sram = _STANDALONE_RAM_CAP_RE.search(blob)
        if m_sram:
            if m_sram.group(1) and m_sram.group(2):
                specs["ram"] = f"{int(m_sram.group(1)) * int(m_sram.group(2))} GB"
            elif m_sram.group(3):
                specs["ram"] = f"{m_sram.group(3)} GB"

    if ptype in ("Hazır Sistem", "Laptop", "SSD"):
        m_ssd = _SSD_RE.search(blob)
        if m_ssd:
            if m_ssd.group(1):
                raw_ssd = re.sub(r"\s+", " ", m_ssd.group(1).upper())
            elif m_ssd.group(2):
                n = int(m_ssd.group(2))
                raw_ssd = "1 TB" if n >= 1000 else f"{n} GB"
            else:
                raw_ssd = f"{m_ssd.group(3)} TB"
            if raw_ssd in ("480 GB", "500 GB", "512 GB", "480GB", "500GB", "512GB"):
                specs["ssd"] = "500-512 GB"
            elif raw_ssd in ("256 GB", "256GB"):
                specs["ssd"] = "256 GB"
            elif raw_ssd in ("1 TB", "1TB"):
                specs["ssd"] = "1 TB"
            elif raw_ssd in ("2 TB", "2TB"):
                specs["ssd"] = "2 TB"
            elif raw_ssd in ("4 TB", "4TB"):
                specs["ssd"] = "4 TB"

        if ptype == "SSD":
            raw_ssd_blob = f"{title} {url}"
            if _SSD_SATA_25_RE.search(raw_ssd_blob) and not re.search(r"\bnvme|\bm\.?2\b", raw_ssd_blob, re.I):
                specs["ssd_type"] = "SATA SSD"
            elif _SSD_NVME_RE.search(raw_ssd_blob):
                specs["ssd_type"] = "NVMe SSD"
            elif _SSD_SATA_RE.search(raw_ssd_blob):
                specs["ssd_type"] = "SATA SSD"

    # 5. PSU Wattage & Case/Motherboard Form Factor
    if ptype in ("PSU", "Kasa", "Hazır Sistem"):
        m_w = _PSU_WATT_RE.search(blob)
        if m_w:
            w = int(m_w.group(1))
            specs["psu_watt"] = "1200W+" if w >= 1200 else f"{w}W"

    if ptype in ("Kasa", "Anakart"):
        m_form = _CASE_FORM_RE.search(title)
        if m_form:
            raw_f = re.sub(r"[\-\s]+", "", m_form.group(1).upper())
            if raw_f == "EATX":
                specs["case_form"] = "E-ATX"
            elif raw_f in ("MICROATX", "MATX"):
                specs["case_form"] = "Micro-ATX"
            elif raw_f == "MINIITX":
                specs["case_form"] = "Mini-ITX"
            else:
                specs["case_form"] = "ATX"

    # 6. Laptop Refresh Rate
    if ptype == "Laptop":
        m_hz = _HZ_RE.search(blob)
        if m_hz:
            hz_val = int(m_hz.group(1))
            specs["refresh_rate"] = "300 Hz+" if hz_val >= 300 else f"{hz_val} Hz"

    # 7. Brand
    for pat, brand_name in _BRAND_PATTERNS:
        if pat.search(title):
            specs["brand"] = brand_name
            break

    return specs


# Ordered facet metadata for UI rendering
PC_FACET_KEYS: tuple[str, ...] = (
    "product_type",
    "vram",
    "gpu_model",
    "ram",
    "cpu_family",
    "ssd",
    "ssd_type",
    "ddr",
    "socket",
    "psu_watt",
    "case_form",
    "gpu_brand",
    "brand",
    "refresh_rate",
)


def sort_facet_values(key: str, counts: dict[str, int]) -> list[dict[str, Any]]:
    """Sort facet values intuitively (numeric for VRAM/RAM/SSD/Hz/Watt, popularity for others)."""
    def _num_key(val: str) -> tuple[int, str]:
        m = re.search(r"(\d+)", val)
        num = int(m.group(1)) if m else 9999
        if "TB" in val.upper():
            num *= 1024
        return (num, val)

    if key in ("vram", "ram", "ssd", "refresh_rate", "psu_watt"):
        ordered = sorted(counts.items(), key=lambda kv: _num_key(kv[0]))
    elif key == "product_type":
        order = {
            "Hazır Sistem": 0,
            "Ekran Kartı": 1,
            "Laptop": 2,
            "İşlemci": 3,
            "Anakart": 4,
            "RAM": 5,
            "SSD": 6,
            "PSU": 7,
            "Kasa": 8,
        }
        ordered = sorted(counts.items(), key=lambda kv: (order.get(kv[0], 99), -kv[1]))
    else:
        ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    return [{"value": k, "count": v} for k, v in ordered]
