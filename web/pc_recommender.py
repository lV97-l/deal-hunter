"""Budget-based PC Recommendation Engine (Custom Build + Prebuilt + Laptop).

Scores and optimizes in-stock PC inventory from SearchEngine across 4 usage profiles:
- balanced (Dengeli)
- gaming (Oyun)
- work (İş / Üretkenlik)
- office (Günlük / Ofis)
"""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------------------
# Usage Profiles
# ---------------------------------------------------------------------------

PROFILES: dict[str, dict[str, Any]] = {
    "balanced": {
        "label": "Dengeli",
        "desc": "Oyun ve günlük/iş kullanımı arasında dengeli donanım",
        "weights": {"gpu": 0.45, "cpu": 0.28, "ram": 0.12, "ssd": 0.08, "value": 0.07},
        "bottleneck_weight": 0.65,
        "allow_igpu_desktop": False,
        "allow_workstation_gpu": False,
    },
    "gaming": {
        "label": "Oyun",
        "desc": "Ekran kartı ve FPS odaklı, darboğaz dengeli yapı",
        "weights": {"gpu": 0.60, "cpu": 0.22, "ram": 0.09, "ssd": 0.05, "value": 0.04},
        "bottleneck_weight": 1.0,
        "allow_igpu_desktop": False,
        "allow_workstation_gpu": False,
    },
    "work": {
        "label": "İş / Üretkenlik",
        "desc": "Çok çekirdekli işlemci, yüksek RAM ve hızlı depolama odaklı",
        "weights": {"gpu": 0.20, "cpu": 0.43, "ram": 0.22, "ssd": 0.10, "value": 0.05},
        "bottleneck_weight": 0.15,
        "allow_igpu_desktop": True,
        "allow_workstation_gpu": True,
    },
    "office": {
        "label": "Günlük / Ofis",
        "desc": "Akıcı ofis/tarayıcı deneyimi ve fiyat/performans (harici GPU şart değil)",
        "weights": {"gpu": 0.08, "cpu": 0.38, "ram": 0.24, "ssd": 0.18, "value": 0.12},
        "bottleneck_weight": 0.0,
        "allow_igpu_desktop": True,
        "allow_workstation_gpu": False,
    },
}

# ---------------------------------------------------------------------------
# GPU Benchmark Scores (0–100) & TDP (Watts)
# Grounded in TechPowerUp / Tom's Hardware 1440p/4K raster + RT/upscaling
# Mapped on a perceptual tier curve (score = 100 * rel**0.72, RTX 5090 = 100)
# so GPU & CPU scores align naturally for bottleneck parity checks.
# Every laptop GPU is strictly weaker than its desktop namesake.
# ---------------------------------------------------------------------------

def _gpu_curve(rel_vs_5090: float) -> float:
    return round(min(100.0, max(1.0, 100.0 * (max(0.005, rel_vs_5090 / 100.0) ** 0.72))), 1)


_DESKTOP_GPU_SCORES: dict[str, tuple[float, int]] = {
    # model: (score_0_100, tdp_watts)
    "RTX 5090": (_gpu_curve(100.0), 575),
    "RTX 4090": (_gpu_curve(86.0), 450),
    "RTX 5080": (_gpu_curve(77.0), 360),
    "RTX 4080 Super": (_gpu_curve(70.0), 320),
    "RTX 5070 Ti": (_gpu_curve(69.0), 300),
    "RTX 4080": (_gpu_curve(68.5), 320),
    "RX 7900 XTX": (_gpu_curve(67.0), 355),
    "RX 9070 XT": (_gpu_curve(66.0), 304),
    "RTX 4070 Ti Super": (_gpu_curve(63.5), 285),
    "RX 7900 XT": (_gpu_curve(59.5), 315),
    "RTX 4070 Ti": (_gpu_curve(58.5), 285),
    "RTX 5070": (_gpu_curve(57.5), 250),
    "RX 9070": (_gpu_curve(56.5), 220),
    "RX 9070 GRE": (_gpu_curve(52.5), 220),
    "RTX 4070 Super": (_gpu_curve(55.0), 220),
    "RX 7900 GRE": (_gpu_curve(52.0), 260),
    "RTX 3090 Ti": (_gpu_curve(51.5), 450),
    "RX 7800 XT": (_gpu_curve(50.5), 263),
    "RTX 3090": (_gpu_curve(48.5), 350),
    "RTX 4070": (_gpu_curve(48.5), 200),
    "RTX 3080 Ti": (_gpu_curve(47.5), 350),
    "RX 6900 XT": (_gpu_curve(46.0), 300),
    "RX 7700 XT": (_gpu_curve(44.5), 245),
    "RTX 3080": (_gpu_curve(44.0), 320),
    "RTX 5060 Ti": (_gpu_curve(44.5), 180),  # 16GB base; 8GB adjusted down below
    "RX 9060 XT": (_gpu_curve(42.5), 170),   # 16GB base; 8GB adjusted down below
    "RX 6800 XT": (_gpu_curve(42.5), 300),
    "RTX 3070 Ti": (_gpu_curve(39.5), 290),
    "RTX 4060 Ti": (_gpu_curve(38.5), 165),  # 16GB base; 8GB adjusted down below
    "RX 6800": (_gpu_curve(38.0), 250),
    "RTX 5060": (_gpu_curve(37.0), 145),
    "RX 6750 XT": (_gpu_curve(36.0), 250),
    "RTX 3070": (_gpu_curve(35.5), 220),
    "RX 9060": (_gpu_curve(34.5), 140),
    "RX 6700 XT": (_gpu_curve(34.0), 230),
    "Arc B580": (_gpu_curve(34.0), 190),
    "RTX 3060 Ti": (_gpu_curve(32.5), 200),
    "RTX 4060": (_gpu_curve(31.5), 115),
    "RX 7600 XT": (_gpu_curve(31.5), 190),
    "Arc B570": (_gpu_curve(30.0), 150),
    "RTX 5050": (_gpu_curve(29.0), 130),
    "RX 7600": (_gpu_curve(28.5), 165),
    "Arc A770": (_gpu_curve(27.5), 225),
    "RTX 3060": (_gpu_curve(27.0), 170),     # 12GB base; 8GB adjusted down below
    "Arc A750": (_gpu_curve(25.5), 225),
    "RTX 2080": (_gpu_curve(25.5), 215),
    "RX 6600": (_gpu_curve(23.5), 132),
    "RTX 4050": (_gpu_curve(23.0), 115),
    "RTX 2070": (_gpu_curve(22.0), 175),
    "RTX 2060": (_gpu_curve(19.5), 160),
    "RTX 3050": (_gpu_curve(18.0), 130),     # 8GB base; 6GB adjusted down below
    "GTX 1660": (_gpu_curve(17.0), 120),
    "RX 580": (_gpu_curve(14.0), 185),
    "GTX 1650": (_gpu_curve(12.0), 75),
    "GT 1030": (_gpu_curve(6.0), 30),
    "GT 730": (_gpu_curve(3.5), 38),
    "GT 710": (_gpu_curve(2.5), 25),
}

_LAPTOP_GPU_SCORES: dict[str, float] = {
    "RTX 5090": 77.0,     # ~desktop 5070 Ti / 4080S (24GB GDDR7)
    "RTX 4090": 71.0,     # ~desktop 4070 Ti Super (16GB)
    "RTX 5080": 67.5,     # ~desktop RTX 5070 (16GB GDDR7)
    "RTX 4080": 62.0,     # ~desktop RX 7800 XT (12GB)
    "RTX 5070 Ti": 61.0,  # ~desktop RTX 4070 / 7800 XT (12GB GDDR7)
    "RTX 5070": 52.0,     # ~desktop RTX 5060 Ti 8GB (8GB GDDR7)
    "RTX 4070": 46.5,     # ~desktop Arc B580 / 4060 Ti 8GB (8GB)
    "RTX 5060": 43.5,     # ~desktop RTX 4060 (8GB GDDR7)
    "RTX 4060": 38.5,     # ~88% of desktop RTX 4060 (8GB)
    "RTX 5050": 35.5,     # ~86% of desktop RTX 5050 (8GB)
    "RTX 4050": 29.5,     # strictly below desktop 4050 (6GB)
    "RTX 3060": 29.0,     # strictly below desktop 3060 (6GB)
    "RTX 3050": 20.0,     # strictly below desktop 3050 (6GB; 4GB lower)
}

_WORKSTATION_GPU_RE = re.compile(
    r"\b(?:h100|h200|a100|a30|a16|a10|l40s?|l4|v100s?|quadro|alveo|tesla|"
    r"rtx\s*pro\s*\d+|rtx\s*\d{4}\s*ada|rtx\s*a\d{4}|ai\s*pro\s*r\d+|arc\s*pro\s*b\d+)\b"
    r"|iş\s*istasyonu|sunucu\s*ekran\s*kart",
    re.I,
)

# ---------------------------------------------------------------------------
# CPU Benchmark Patterns (ordered most specific -> least specific)
# Each entry: (regex, label, score_0_100, tdp_watts, has_igpu)
# ---------------------------------------------------------------------------

_CPU_PATTERNS: list[tuple[re.Pattern[str], str, float, int, bool]] = [
    # AMD Ryzen 9000 Desktop
    (re.compile(r"\b9950x3d\b", re.I), "Ryzen 9 9950X3D", 100.0, 170, True),
    (re.compile(r"\b9950x\b", re.I), "Ryzen 9 9950X", 96.0, 170, True),
    (re.compile(r"\b9900x3d\b", re.I), "Ryzen 9 9900X3D", 94.0, 120, True),
    (re.compile(r"\b9900x\b", re.I), "Ryzen 9 9900X", 90.0, 120, True),
    (re.compile(r"\b9800x3d\b", re.I), "Ryzen 7 9800X3D", 95.0, 120, True),
    (re.compile(r"\b9700x\b", re.I), "Ryzen 7 9700X", 83.0, 65, True),
    (re.compile(r"\b9600x\b", re.I), "Ryzen 5 9600X", 76.0, 65, True),
    (re.compile(r"\b9600\b", re.I), "Ryzen 5 9600", 74.0, 65, True),
    # AMD Ryzen 8000 Desktop APU
    (re.compile(r"\b8700g\b", re.I), "Ryzen 7 8700G", 72.0, 65, True),
    (re.compile(r"\b8600g\b", re.I), "Ryzen 5 8600G", 64.0, 65, True),
    (re.compile(r"\b8500g\b", re.I), "Ryzen 5 8500G", 56.0, 65, True),
    (re.compile(r"\b8400f\b", re.I), "Ryzen 5 8400F", 62.0, 65, False),
    # AMD Ryzen 7000 Desktop
    (re.compile(r"\b7950x3d\b", re.I), "Ryzen 9 7950X3D", 94.0, 120, True),
    (re.compile(r"\b7950x\b", re.I), "Ryzen 9 7950X", 91.0, 170, True),
    (re.compile(r"\b7900x3d\b", re.I), "Ryzen 9 7900X3D", 88.0, 120, True),
    (re.compile(r"\b7900x\b", re.I), "Ryzen 9 7900X", 86.0, 170, True),
    (re.compile(r"\b7900\b", re.I), "Ryzen 9 7900", 84.0, 65, True),
    (re.compile(r"\b7800x3d\b", re.I), "Ryzen 7 7800X3D", 88.0, 120, True),
    (re.compile(r"\b7700x\b", re.I), "Ryzen 7 7700X", 78.0, 105, True),
    (re.compile(r"\b7700\b", re.I), "Ryzen 7 7700", 76.0, 65, True),
    (re.compile(r"\b7600x3d\b", re.I), "Ryzen 5 7600X3D", 79.0, 65, True),
    (re.compile(r"\b7600x\b", re.I), "Ryzen 5 7600X", 72.0, 105, True),
    (re.compile(r"\b7600\b", re.I), "Ryzen 5 7600", 70.0, 65, True),
    (re.compile(r"\b7500f\b", re.I), "Ryzen 5 7500F", 69.0, 65, False),
    # AMD Ryzen 5000 / 3000 Desktop
    (re.compile(r"\b5950x\b", re.I), "Ryzen 9 5950X", 78.0, 105, False),
    (re.compile(r"\b5900x\b", re.I), "Ryzen 9 5900X", 74.0, 105, False),
    (re.compile(r"\b5800x3d\b", re.I), "Ryzen 7 5800X3D", 74.0, 105, False),
    (re.compile(r"\b5700x3d\b", re.I), "Ryzen 7 5700X3D", 70.0, 105, False),
    (re.compile(r"\b5800x\b", re.I), "Ryzen 7 5800X", 64.0, 105, False),
    (re.compile(r"\b5700x\b", re.I), "Ryzen 7 5700X", 62.0, 65, False),
    (re.compile(r"\b5700g\b", re.I), "Ryzen 7 5700G", 57.0, 65, True),
    (re.compile(r"\b5600x\b", re.I), "Ryzen 5 5600X", 56.0, 65, False),
    (re.compile(r"\b5600gt?\b", re.I), "Ryzen 5 5600G", 51.0, 65, True),
    (re.compile(r"\b5600\b", re.I), "Ryzen 5 5600", 54.0, 65, False),
    (re.compile(r"\b5500\b", re.I), "Ryzen 5 5500", 47.0, 65, False),
    (re.compile(r"\b4600g\b", re.I), "Ryzen 5 4600G", 42.0, 65, True),
    (re.compile(r"\b3600\b", re.I), "Ryzen 5 3600", 40.0, 65, False),
    (re.compile(r"\b3400g\b", re.I), "Ryzen 5 3400G", 34.0, 65, True),
    # Intel Core Ultra 200S Desktop
    (re.compile(r"\b285k\b", re.I), "Core Ultra 9 285K", 95.0, 125, True),
    (re.compile(r"\b265kf\b", re.I), "Core Ultra 7 265KF", 87.0, 125, False),
    (re.compile(r"\b265k\b", re.I), "Core Ultra 7 265K", 87.0, 125, True),
    (re.compile(r"\b245kf\b", re.I), "Core Ultra 5 245KF", 77.0, 125, False),
    (re.compile(r"\b245k\b", re.I), "Core Ultra 5 245K", 77.0, 125, True),
    (re.compile(r"\b225f?\b", re.I), "Core Ultra 5 225", 68.0, 65, False),
    # Intel 14th / 13th / 12th Desktop & HX Laptop
    (re.compile(r"\b14900hx\b", re.I), "Core i9-14900HX", 92.0, 55, True),
    (re.compile(r"\b14900k[fs]?\b", re.I), "Core i9-14900K", 94.0, 253, True),
    (re.compile(r"\b14900f\b", re.I), "Core i9-14900F", 90.0, 180, False),
    (re.compile(r"\b14700hx\b", re.I), "Core i7-14700HX", 85.0, 55, True),
    (re.compile(r"\b14700kf\b", re.I), "Core i7-14700KF", 88.0, 253, False),
    (re.compile(r"\b14700k\b", re.I), "Core i7-14700K", 88.0, 253, True),
    (re.compile(r"\b14700f\b", re.I), "Core i7-14700F", 84.0, 180, False),
    (re.compile(r"\b14600kf\b", re.I), "Core i5-14600KF", 78.0, 181, False),
    (re.compile(r"\b14600k\b", re.I), "Core i5-14600K", 78.0, 181, True),
    (re.compile(r"\b14400f\b", re.I), "Core i5-14400F", 64.0, 65, False),
    (re.compile(r"\b14400\b", re.I), "Core i5-14400", 64.0, 65, True),
    (re.compile(r"\b14100f\b", re.I), "Core i3-14100F", 46.0, 60, False),
    (re.compile(r"\b14100\b", re.I), "Core i3-14100", 46.0, 60, True),
    (re.compile(r"\b13900hx\b", re.I), "Core i9-13900HX", 88.0, 55, True),
    (re.compile(r"\b13900k[fs]?\b", re.I), "Core i9-13900K", 90.0, 253, True),
    (re.compile(r"\b13700hx\b", re.I), "Core i7-13700HX", 80.0, 55, True),
    (re.compile(r"\b13700k[fs]?\b", re.I), "Core i7-13700K", 83.0, 253, True),
    (re.compile(r"\b13650hx\b", re.I), "Core i7-13650HX", 76.0, 55, True),
    (re.compile(r"\b13620h\b", re.I), "Core i7-13620H", 68.0, 45, True),
    (re.compile(r"\b13600kf\b", re.I), "Core i5-13600KF", 75.0, 181, False),
    (re.compile(r"\b13600k\b", re.I), "Core i5-13600K", 75.0, 181, True),
    (re.compile(r"\b13500h\b", re.I), "Core i5-13500H", 65.0, 45, True),
    (re.compile(r"\b13450hx\b", re.I), "Core i5-13450HX", 67.0, 55, True),
    (re.compile(r"\b13420h\b", re.I), "Core i5-13420H", 58.0, 45, True),
    (re.compile(r"\b13400f\b", re.I), "Core i5-13400F", 61.0, 65, False),
    (re.compile(r"\b13400\b", re.I), "Core i5-13400", 61.0, 65, True),
    (re.compile(r"\b13100f\b", re.I), "Core i3-13100F", 44.0, 60, False),
    (re.compile(r"\b13100\b", re.I), "Core i3-13100", 44.0, 60, True),
    (re.compile(r"\b12700h\b", re.I), "Core i7-12700H", 66.0, 45, True),
    (re.compile(r"\b12700k[f]?\b", re.I), "Core i7-12700K", 74.0, 190, True),
    (re.compile(r"\b12600k[f]?\b", re.I), "Core i5-12600K", 66.0, 150, True),
    (re.compile(r"\b12450hx?\b", re.I), "Core i5-12450H", 55.0, 45, True),
    (re.compile(r"\b12400f\b", re.I), "Core i5-12400F", 55.0, 65, False),
    (re.compile(r"\b12400\b", re.I), "Core i5-12400", 55.0, 65, True),
    (re.compile(r"\b12100f\b", re.I), "Core i3-12100F", 42.0, 60, False),
    (re.compile(r"\b12100\b", re.I), "Core i3-12100", 42.0, 60, True),
    (re.compile(r"\b1335u\b|\b1235u\b", re.I), "Core i5-U", 46.0, 15, True),
    # Laptop Core Ultra / Ryzen AI / Mobile Ryzen / Apple M
    (re.compile(r"\b285hx?\b|\b275hx\b", re.I), "Core Ultra 9 200H", 92.0, 55, True),
    (re.compile(r"\b255hx?\b|\b258v\b", re.I), "Core Ultra 7 200H", 82.0, 45, True),
    (re.compile(r"\b185h\b", re.I), "Core Ultra 9 185H", 80.0, 45, True),
    (re.compile(r"\b155h\b", re.I), "Core Ultra 7 155H", 74.0, 45, True),
    (re.compile(r"\b125h\b", re.I), "Core Ultra 5 125H", 64.0, 45, True),
    (re.compile(r"\b(?:hx\s*370|ai\s*9)\b", re.I), "Ryzen AI 9", 86.0, 45, True),
    (re.compile(r"\b(?:ai\s*7|350)\b", re.I), "Ryzen AI 7", 76.0, 45, True),
    (re.compile(r"\b7945hx\b|\b8945hx\b", re.I), "Ryzen 9 HX", 90.0, 55, True),
    (re.compile(r"\b8945hs\b|\b7940hs\b", re.I), "Ryzen 9 HS", 80.0, 45, True),
    (re.compile(r"\b8845hs\b|\b7840hs\b|\b260\b", re.I), "Ryzen 7 HS", 76.0, 45, True),
    (re.compile(r"\b7735hs\b|\b7435hs\b|\b6800h\b", re.I), "Ryzen 7 H/HS", 66.0, 45, True),
    (re.compile(r"\b8645hs\b|\b7640hs\b|\b7535hs\b", re.I), "Ryzen 5 HS", 62.0, 45, True),
    (re.compile(r"\b7520u\b|\b7320u\b|\b5500u\b", re.I), "Ryzen 5 U", 40.0, 15, True),
    (re.compile(r"\bm4\s*max\b", re.I), "Apple M4 Max", 96.0, 40, True),
    (re.compile(r"\bm4\s*pro\b", re.I), "Apple M4 Pro", 88.0, 30, True),
    (re.compile(r"\bm4\b", re.I), "Apple M4", 78.0, 22, True),
    (re.compile(r"\bm3\s*max\b", re.I), "Apple M3 Max", 90.0, 40, True),
    (re.compile(r"\bm3\s*pro\b", re.I), "Apple M3 Pro", 80.0, 30, True),
    (re.compile(r"\bm3\b", re.I), "Apple M3", 70.0, 22, True),
    (re.compile(r"\bm2\b", re.I), "Apple M2", 62.0, 20, True),
    (re.compile(r"\bm1\b", re.I), "Apple M1", 54.0, 20, True),
    (re.compile(r"\bn150\b|\bn100\b|\bn4500\b|\bceleron\b", re.I), "Intel N-Serisi", 22.0, 10, True),
]

_CPU_FAMILY_FALLBACK: dict[str, tuple[float, int]] = {
    "Ryzen 9": (85.0, 120),
    "Core i9": (86.0, 150),
    "Core Ultra 9": (86.0, 100),
    "Ryzen 7": (72.0, 85),
    "Core i7": (72.0, 100),
    "Core Ultra 7": (76.0, 85),
    "Ryzen 5": (58.0, 65),
    "Core i5": (58.0, 65),
    "Core Ultra 5": (66.0, 65),
    "Ryzen 3": (38.0, 65),
    "Core i3": (40.0, 60),
}

_SODIMM_RE = re.compile(r"\b(?:so[\-\s]?dimm|notebook|laptop|dizustu)\b", re.I)
_GB_RE = re.compile(r"(\d+)\s*gb", re.I)
_TB_RE = re.compile(r"(\d+)\s*tb", re.I)
_WATT_RE = re.compile(r"(\d+)\s*w", re.I)


def _norm_blob(title: str, url: str = "") -> str:
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path) if url else ""
    raw = f"{title} {path}"
    return re.sub(r"[/_\-\.,|+]+", " ", raw)


def _parse_gb(val: str | None) -> int:
    if not val:
        return 0
    s = str(val).strip().lower()
    m_tb = _TB_RE.search(s)
    if m_tb:
        return int(m_tb.group(1)) * 1024
    m_gb = _GB_RE.search(s)
    if m_gb:
        return int(m_gb.group(1))
    return 0


def _parse_watt(val: str | None) -> int:
    if not val:
        return 0
    m = _WATT_RE.search(str(val))
    return int(m.group(1)) if m else 0


_STRIP_GPU_FOR_CPU_RE = re.compile(
    r"\b(?:rtx|gtx|rx|gt|arc)\s*\d{3,4}(?:\s*(?:ti|xt|xtx|super))?\b",
    re.I,
)


def _score_cpu(title: str, url: str, specs: dict[str, str]) -> tuple[str, float, int, bool]:
    blob = _STRIP_GPU_FOR_CPU_RE.sub(" ", _norm_blob(title, url))
    for pat, label, score, tdp, has_igpu in _CPU_PATTERNS:
        if pat.search(blob):
            return label, score, tdp, has_igpu
    fam = specs.get("cpu_family")
    if fam and fam in _CPU_FAMILY_FALLBACK:
        sc, tdp = _CPU_FAMILY_FALLBACK[fam]
        return fam, sc, tdp, False
    return "Bilinmiyor", 35.0, 65, False


def _is_workstation_gpu(title: str) -> bool:
    return bool(_WORKSTATION_GPU_RE.search(title or ""))


def _score_gpu(specs: dict[str, str], is_laptop: bool = False, title: str = "") -> tuple[str, float, int]:
    model = specs.get("gpu_model") or ""
    vram_gb = _parse_gb(specs.get("vram"))
    if model:
        if is_laptop:
            base = _LAPTOP_GPU_SCORES.get(model)
            if base is None:
                d_base = _DESKTOP_GPU_SCORES.get(model, (26.0, 120))[0]
                base = round(d_base * 0.80, 1)
            if model == "RTX 3050" and 0 < vram_gb <= 4:
                base -= 2.5
            elif vram_gb >= 16 and model in ("RTX 5090", "RTX 5080", "RTX 4090"):
                base += 0.5
            return model, round(min(100.0, max(1.0, base)), 1), 0
        base, tdp = _DESKTOP_GPU_SCORES.get(model, (26.0, 150))
        # Dual-VRAM adjustments (base is higher-VRAM variant for modern dual-tier cards)
        if model in ("RTX 5060 Ti", "RX 9060 XT"):
            if 0 < vram_gb <= 8:
                base -= 3.8
        elif model == "RTX 4060 Ti":
            if 0 < vram_gb <= 8:
                base -= 2.8
        elif model == "RTX 3060":
            if 0 < vram_gb <= 8:
                base -= 2.7
        elif model == "RTX 3050":
            if 0 < vram_gb <= 6:
                base -= 3.6
        elif model == "Arc A770" and vram_gb >= 16:
            base += 1.5
        return model, round(min(100.0, max(1.0, base)), 1), tdp

    # Workstation / AI accelerator card fallback (only allowed in work profile)
    if _is_workstation_gpu(title):
        t_vram = vram_gb
        if not t_vram:
            m_v = _GB_RE.search(title or "")
            t_vram = int(m_v.group(1)) if m_v else 0
        if t_vram >= 48:
            ws_sc = 90.0
        elif t_vram >= 24:
            ws_sc = 76.0
        elif t_vram >= 16:
            ws_sc = 56.0
        elif t_vram >= 12:
            ws_sc = 38.0
        elif t_vram >= 8:
            ws_sc = 24.0
        else:
            ws_sc = 11.0
        return "İş İstasyonu GPU", ws_sc, (300 if t_vram >= 24 else 70)

    # Integrated GPU fallback (strict word boundaries so "Slim3" never matches "m3")
    t_low = (title or "").lower()
    if re.search(r"\b(?:apple\s*)?m[34]\s*max\b", t_low):
        return "Apple Max GPU", 52.0, 0
    if re.search(r"\b(?:apple\s*)?m[34]\s*pro\b", t_low):
        return "Apple Pro GPU", 38.0, 0
    if re.search(r"\bapple\s*m[1-4]\b|\bmacbook\b|\bm[1-4]\s*(?:çip|chip|8-?core|10-?core)\b", t_low):
        return "Apple GPU", 26.0, 0
    if re.search(r"\b(?:890m|880m|780m|8700g)\b", t_low):
        return "Dahili Radeon", 19.0, 0
    return "Dahili GPU", 12.0, 0


def _score_ram_gb(gb: int, ddr: str = "") -> float:
    if gb >= 64:
        sc = 100.0
    elif gb >= 48:
        sc = 95.0
    elif gb >= 32:
        sc = 90.0
    elif gb >= 24:
        sc = 78.0
    elif gb >= 16:
        sc = 68.0
    elif gb >= 12:
        sc = 45.0
    elif gb >= 8:
        sc = 32.0
    else:
        sc = 15.0
    if ddr == "DDR5":
        sc = min(100.0, sc + 6.0)
    return sc


def _score_ssd_gb(gb: int) -> float:
    if gb >= 4000:
        return 100.0
    if gb >= 2000:
        return 94.0
    if gb >= 1000:
        return 82.0
    if gb >= 480:
        return 60.0
    if gb >= 240:
        return 35.0
    return 15.0


def _compute_composite_score(
    gpu_score: float,
    cpu_score: float,
    ram_score: float,
    ssd_score: float,
    price: float,
    budget: float,
    profile_key: str,
    deal_drop_pct: float = 0.0,
    extra_bonus: float = 0.0,
    *,
    ddr: str = "",
    vram_gb: int = 0,
    is_laptop: bool = False,
    is_discrete_gpu: bool = False,
) -> tuple[float, dict[str, float], list[str]]:
    prof = PROFILES.get(profile_key, PROFILES["balanced"])
    w = prof["weights"]
    warnings: list[str] = []

    # Value score: uses active profile's hardware weights + gentle deal tie-breaker (max +3.0)
    hw_weight_sum = w["gpu"] + w["cpu"] + w["ram"] + w["ssd"]
    raw_perf = (
        w["gpu"] * gpu_score
        + w["cpu"] * cpu_score
        + w["ram"] * ram_score
        + w["ssd"] * ssd_score
    ) / max(hw_weight_sum, 0.01)
    budget_util = min(1.0, price / max(budget, 1.0))
    deal_bonus = min(3.0, max(0.0, deal_drop_pct) * 0.12)
    value_score = min(100.0, raw_perf * (1.14 - 0.24 * budget_util) + deal_bonus)

    total = (
        w["gpu"] * gpu_score
        + w["cpu"] * cpu_score
        + w["ram"] * ram_score
        + w["ssd"] * ssd_score
        + w["value"] * value_score
        + extra_bonus
    )

    # Asymmetric bottleneck penalty for discrete GPUs (no gpu_score >= 25 blind spot!)
    bw = prof["bottleneck_weight"]
    bottleneck_pen = 0.0
    if bw > 0 and is_discrete_gpu:
        if cpu_score - gpu_score > 16.0:
            # Weak GPU paired with overpowered CPU (e.g. RX 580 + Core Ultra 5)
            bottleneck_pen = min(22.0, (cpu_score - gpu_score - 16.0) * 0.45 * bw)
        elif gpu_score - cpu_score > 20.0:
            # Strong GPU held back by weak CPU
            bottleneck_pen = min(14.0, (gpu_score - cpu_score - 20.0) * 0.32 * bw)
        if bottleneck_pen >= 1.5:
            total -= bottleneck_pen
            warnings.append(f"Darboğaz -{bottleneck_pen:.1f}")
        else:
            bottleneck_pen = 0.0

    # Gaming/Balanced tier mismatch penalty for obsolete/entry GPUs on mid/high budgets
    if profile_key == "gaming" and budget >= 35000 and gpu_score < 32.0:
        total -= 12.0
    elif profile_key == "balanced" and budget >= 45000 and gpu_score < 28.0:
        total -= 7.0

    # High-budget DDR4 penalty (desktop only)
    if not is_laptop and ddr.upper() == "DDR4" and budget >= 85000:
        total -= 6.5
        warnings.append("DDR4 Platform")

    # Surface 8GB (or less) VRAM note on mid/high gaming/balanced systems
    if is_discrete_gpu and 0 < vram_gb <= 8 and profile_key in ("gaming", "balanced") and budget >= 52000:
        warnings.append(f"{vram_gb} GB VRAM")

    total = max(1.0, min(100.0, round(total, 1)))
    breakdown = {
        "gpu": round(gpu_score, 1),
        "cpu": round(cpu_score, 1),
        "ram": round(ram_score, 1),
        "ssd": round(ssd_score, 1),
        "value": round(value_score, 1),
        "bottleneck_penalty": round(bottleneck_pen, 1),
    }
    return total, breakdown, warnings


def _product_card(p: Any, role: str | None = None) -> dict[str, Any]:
    out = {
        "product_key": p.product_key,
        "site": p.site,
        "title": p.title,
        "url": p.url,
        "image_url": p.image_url,
        "price": round(float(p.current_price), 2),
        "drop_pct": round(float(p.drop_pct), 1),
        "is_all_time_low": bool(p.is_all_time_low),
        "specs": dict(p.specs),
    }
    if role:
        out["role"] = role
    return out


# ---------------------------------------------------------------------------
# 1. Prebuilt & Laptop Recommendations
# ---------------------------------------------------------------------------

def _detect_cpu_brand(cpu_label: str, title: str, specs: dict[str, str]) -> str:
    low = f"{cpu_label} {specs.get('cpu_family') or ''} {title}".lower()
    if any(k in low for k in ("ryzen", "amd ", "threadripper", "epyc")):
        return "amd"
    if any(k in low for k in ("core ", "intel", "celeron", "pentium", "ultra ", "i3-", "i5-", "i7-", "i9-")):
        return "intel"
    if any(k in low for k in ("apple", "macbook", "m1", "m2", "m3", "m4")):
        return "apple"
    return ""


def _detect_gpu_brand(gpu_label: str, specs: dict[str, str]) -> str:
    gb = (specs.get("gpu_brand") or "").strip().lower()
    if gb in ("nvidia", "amd", "intel"):
        return gb
    low = (gpu_label or "").lower()
    if any(k in low for k in ("rtx", "gtx", "geforce", "gt ")):
        return "nvidia"
    if any(k in low for k in ("rx ", "radeon")):
        return "amd"
    if "arc" in low:
        return "intel"
    if "apple" in low:
        return "apple"
    return ""


def _recommend_single_systems(
    products: list[Any],
    category_name: str,
    budget: float,
    profile: str,
    top_n: int,
    is_laptop: bool,
    cpu_brand: str = "any",
    gpu_brand: str = "any",
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for p in products:
        if p.category != category_name or not p.in_stock:
            continue
        price = float(p.current_price)
        if price <= 0 or price > budget:
            continue
        # Skip fake/suspiciously cheap listings (e.g. accessories/cables)
        if price < 8000:
            continue

        prof_cfg = PROFILES.get(profile, PROFILES["balanced"])
        if not prof_cfg.get("allow_workstation_gpu", False) and _is_workstation_gpu(p.title):
            continue

        cpu_label, cpu_score, _, _ = _score_cpu(p.title, p.url, p.specs)
        gpu_label, gpu_score, _ = _score_gpu(p.specs, is_laptop=is_laptop, title=p.title)
        vram_gb = _parse_gb(p.specs.get("vram"))

        if cpu_brand != "any" and _detect_cpu_brand(cpu_label, p.title, p.specs) != cpu_brand:
            continue
        if gpu_brand != "any" and _detect_gpu_brand(gpu_label, p.specs) != gpu_brand:
            continue

        ram_gb = _parse_gb(p.specs.get("ram"))
        ssd_gb = _parse_gb(p.specs.get("ssd"))
        ddr = p.specs.get("ddr") or ""

        # For gaming profile, require a genuine discrete GPU if budget >= 28K
        is_discrete = bool(p.specs.get("gpu_model")) or gpu_label == "İş İstasyonu GPU"
        if profile == "gaming" and budget >= 28000 and (not is_discrete or gpu_score < 22.0):
            continue

        ram_score = _score_ram_gb(ram_gb, ddr)
        ssd_score = _score_ssd_gb(ssd_gb)

        # Laptop display bonus (144Hz+, OLED, QHD)
        extra_bonus = 0.0
        if is_laptop:
            hz = int(re.sub(r"\D", "", p.specs.get("refresh_rate") or "0") or 0)
            if hz >= 144:
                extra_bonus += 2.0
            if any(k in p.title.lower() for k in ("oled", "2.5k", "qhd")):
                extra_bonus += 1.5

        score, breakdown, warnings = _compute_composite_score(
            gpu_score=gpu_score,
            cpu_score=cpu_score,
            ram_score=ram_score,
            ssd_score=ssd_score,
            price=price,
            budget=budget,
            profile_key=profile,
            deal_drop_pct=float(p.drop_pct),
            extra_bonus=extra_bonus,
            ddr=ddr,
            vram_gb=vram_gb,
            is_laptop=is_laptop,
            is_discrete_gpu=is_discrete,
        )

        highlights: list[str] = []
        if gpu_label != "Dahili GPU":
            vram = p.specs.get("vram")
            highlights.append(f"{gpu_label} ({vram})" if vram else gpu_label)
        else:
            highlights.append(gpu_label)
        if cpu_label != "Bilinmiyor":
            highlights.append(cpu_label)
        if ram_gb:
            highlights.append(f"{ram_gb} GB RAM" + (f" {ddr}" if ddr else ""))
        if ssd_gb:
            highlights.append(f"{ssd_gb // 1024} TB SSD" if ssd_gb >= 1024 else f"{ssd_gb} GB SSD")

        candidates.append(
            {
                "mode": "laptop" if is_laptop else "prebuilt",
                "score": score,
                "total_price": round(price, 2),
                "remaining_budget": round(budget - price, 2),
                "breakdown": breakdown,
                "warnings": warnings,
                "highlights": highlights,
                "product": _product_card(p),
            }
        )

    candidates.sort(key=lambda x: (-x["score"], x["total_price"]))

    # Deduplicate near-identical listings (same site + same normalized title)
    picked: list[dict[str, Any]] = []
    seen_sig: set[tuple[str, str]] = set()
    for c in candidates:
        sig = (c["product"]["site"], c["product"]["title"].lower()[:50])
        if sig in seen_sig:
            continue
        seen_sig.add(sig)
        picked.append(c)
        if len(picked) >= top_n:
            break
    return picked


# ---------------------------------------------------------------------------
# 2. Custom PC Builder (Parça Parça Toplama)
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _PartInfo:
    product: Any
    price: float
    score: float
    label: str
    socket: str = ""
    ddr: str = ""
    capacity_gb: int = 0
    tdp: int = 0
    watt: int = 0
    has_igpu: bool = False
    form: str = ""


def _pareto_prune(items: list[_PartInfo], max_keep: int = 14) -> list[_PartInfo]:
    """Keep Pareto-optimal (price vs score) items + cheapest options so search stays <50ms."""
    if len(items) <= max_keep:
        return items
    by_price = sorted(items, key=lambda x: (x.price, -x.score))
    frontier: list[_PartInfo] = []
    best_score = -1.0
    for it in by_price:
        if it.score > best_score:
            frontier.append(it)
            best_score = it.score
    if len(frontier) <= max_keep:
        return frontier
    # Sample evenly across the Pareto frontier while keeping first & last
    step = (len(frontier) - 1) / (max_keep - 1)
    return [frontier[round(i * step)] for i in range(max_keep)]


def _case_supports_mobo(case_form: str, mobo_form: str) -> bool:
    cf = case_form.upper()
    mf = mobo_form.upper()
    if not cf or not mf:
        return True
    if mf == "E-ATX":
        return cf == "E-ATX"
    if mf == "ATX":
        return cf in ("ATX", "E-ATX")
    if mf == "MICRO-ATX":
        return cf in ("MICRO-ATX", "ATX", "E-ATX")
    return True


def _recommend_custom_builds(
    products: list[Any],
    budget: float,
    profile: str,
    top_n: int,
    cpu_brand: str = "any",
    gpu_brand: str = "any",
    locked_keys: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    prof = PROFILES.get(profile, PROFILES["balanced"])
    locked_set = {k.strip() for k in (locked_keys or []) if k and k.strip()}

    # Resolve locked products by category
    locked_by_cat: dict[str, Any] = {}
    locked_meta: list[dict[str, Any]] = []
    for p in products:
        if p.product_key in locked_set and p.in_stock:
            if p.category not in locked_by_cat:
                locked_by_cat[p.category] = p
                locked_meta.append(_product_card(p, role=p.category))

    locked_total = sum(float(p.current_price) for p in locked_by_cat.values())
    if locked_by_cat and locked_total > budget:
        return (
            [],
            locked_meta,
            f"Kilitli parçaların toplamı ({locked_total:,.0f} TL) bütçeyi ({budget:,.0f} TL) aşıyor.",
        )

    # Check direct socket / DDR conflict between locked parts before searching
    l_cpu = locked_by_cat.get("İşlemci")
    l_mobo = locked_by_cat.get("Anakart")
    l_ram = locked_by_cat.get("RAM")
    if l_cpu and l_mobo:
        cs = (l_cpu.specs.get("socket") or "").upper()
        ms = (l_mobo.specs.get("socket") or "").upper()
        if cs and ms and cs != ms:
            return [], locked_meta, f"Kilitli işlemci ({cs}) ile anakart ({ms}) soketi uyumsuz."
    if l_mobo and l_ram:
        md = (l_mobo.specs.get("ddr") or "").upper()
        rd = (l_ram.specs.get("ddr") or "").upper()
        if md and rd and md != rd:
            return [], locked_meta, f"Kilitli anakart ({md}) ile RAM ({rd}) tipi uyumsuz."

    allow_igpu = (bool(prof["allow_igpu_desktop"]) or budget < 26000) and ("Ekran Kartı" not in locked_by_cat) and (gpu_brand == "any")

    # Budget-tier sensible minimums
    min_ram_gb = 32 if (profile == "work" and budget >= 45000) or budget >= 85000 else (16 if budget >= 20000 else 8)
    min_ssd_gb = 1000 if budget >= 48000 else (480 if budget >= 18000 else 240)

    gpus: list[_PartInfo] = []
    cpus_by_sock: dict[str, list[_PartInfo]] = {}
    mobos_by_sock_ddr: dict[tuple[str, str], list[_PartInfo]] = {}
    rams_by_ddr: dict[str, list[_PartInfo]] = {}
    ssds: list[_PartInfo] = []
    psus: list[_PartInfo] = []
    cases_plain: list[_PartInfo] = []
    cases_with_psu: list[_PartInfo] = []

    for p in products:
        if not p.in_stock:
            continue
        price = float(p.current_price)
        if price <= 0 or price >= budget:
            continue
        cat = p.category
        sp = p.specs
        is_locked = p.product_key in locked_set

        if cat in locked_by_cat and not is_locked:
            continue

        if cat == "Ekran Kartı":
            if not is_locked and not prof.get("allow_workstation_gpu", False) and _is_workstation_gpu(p.title):
                continue
            label, sc, tdp = _score_gpu(sp, is_laptop=False, title=p.title)
            if not is_locked:
                if sc < 15.0:
                    continue
                if gpu_brand != "any" and _detect_gpu_brand(label, sp) != gpu_brand:
                    continue
            gpus.append(_PartInfo(p, price, max(sc, 10.0), label, tdp=tdp))

        elif cat == "İşlemci":
            sock = (sp.get("socket") or "").upper()
            if sock not in ("AM5", "AM4", "LGA1700", "LGA1851"):
                continue
            label, sc, tdp, has_igpu = _score_cpu(p.title, p.url, sp)
            if not is_locked:
                if sc < 38.0:
                    continue
                if cpu_brand != "any" and _detect_cpu_brand(label, p.title, sp) != cpu_brand:
                    continue
            cpus_by_sock.setdefault(sock, []).append(
                _PartInfo(p, price, max(sc, 20.0), label, socket=sock, tdp=tdp, has_igpu=has_igpu)
            )

        elif cat == "Anakart":
            sock = (sp.get("socket") or "").upper()
            ddr = (sp.get("ddr") or "").upper()
            if sock not in ("AM5", "AM4", "LGA1700", "LGA1851") or ddr not in ("DDR4", "DDR5"):
                continue
            form = sp.get("case_form") or ""
            t_low = p.title.lower()
            m_sc = 60.0
            if any(k in t_low for k in ("x870", "x670", "z890", "z790")):
                m_sc = 85.0
            elif any(k in t_low for k in ("b850", "b650", "b760", "b550")):
                m_sc = 72.0
            mobos_by_sock_ddr.setdefault((sock, ddr), []).append(
                _PartInfo(p, price, m_sc, p.title[:40], socket=sock, ddr=ddr, form=form)
            )

        elif cat == "RAM":
            if not is_locked and _SODIMM_RE.search(p.title):
                continue
            ddr = (sp.get("ddr") or "").upper()
            gb = _parse_gb(sp.get("ram"))
            if ddr not in ("DDR4", "DDR5") or gb < 8:
                continue
            rams_by_ddr.setdefault(ddr, []).append(
                _PartInfo(p, price, _score_ram_gb(gb, ddr), f"{gb} GB {ddr}", ddr=ddr, capacity_gb=gb)
            )

        elif cat == "SSD":
            gb = _parse_gb(sp.get("ssd"))
            if gb < 240:
                continue
            is_nvme = any(k in p.title.lower() for k in ("nvme", "m.2", "m2", "pcie", "gen4", "gen5"))
            sc = _score_ssd_gb(gb) + (3.0 if is_nvme else 0.0)
            ssds.append(_PartInfo(p, price, min(100.0, sc), f"{gb // 1024} TB SSD" if gb >= 1024 else f"{gb} GB SSD", capacity_gb=gb))

        elif cat == "PSU":
            watt = _parse_watt(sp.get("psu_watt"))
            if watt < 450:
                continue
            is_gold = "gold" in p.title.lower() or "platinum" in p.title.lower()
            psus.append(_PartInfo(p, price, float(watt) + (30.0 if is_gold else 0.0), f"{watt}W PSU", watt=watt))

        elif cat == "Kasa":
            watt = _parse_watt(sp.get("psu_watt"))
            form = sp.get("case_form") or ""
            if watt >= 500 and "PSU" not in locked_by_cat:
                cases_with_psu.append(_PartInfo(p, price, float(watt), f"Kasa ({watt}W PSU)", watt=watt, form=form))
            else:
                cases_plain.append(_PartInfo(p, price, 50.0, "Kasa", form=form))

    if not ssds or (not cases_plain and not cases_with_psu):
        warn = "Kilitli parçalarla uyumlu kombinasyon bütçe içinde bulunamadı." if locked_by_cat else None
        return [], locked_meta, warn

    # Prune SSDs (bypass min_ssd_gb if SSD is locked)
    ssd_pool = ssds if "SSD" in locked_by_cat else ([s for s in ssds if s.capacity_gb >= min_ssd_gb] or ssds)
    ssd_candidates = _pareto_prune(ssd_pool, max_keep=4)

    psus_sorted = sorted(psus, key=lambda x: x.price)
    cases_plain_sorted = sorted(cases_plain, key=lambda x: x.price)
    cases_psu_sorted = sorted(cases_with_psu, key=lambda x: x.price)

    def best_case_and_psu(req_watt: int, mobo_form: str) -> tuple[float, _PartInfo | None, _PartInfo | None]:
        sep_case = next((c for c in cases_plain_sorted if _case_supports_mobo(c.form, mobo_form)), None)
        sep_psu = next((u for u in psus_sorted if u.watt >= req_watt), None)
        sep_cost = (sep_case.price + sep_psu.price) if (sep_case and sep_psu) else float("inf")

        combo_case = next(
            (c for c in cases_psu_sorted if c.watt >= req_watt and _case_supports_mobo(c.form, mobo_form)),
            None,
        )
        combo_cost = combo_case.price if combo_case else float("inf")

        if "PSU" in locked_by_cat:
            if sep_case is not None and sep_psu is not None:
                return sep_cost, sep_case, sep_psu
            return float("inf"), None, None

        if combo_cost <= sep_cost and combo_case is not None:
            return combo_cost, combo_case, None
        if sep_case is not None and sep_psu is not None:
            return sep_cost, sep_case, sep_psu
        return float("inf"), None, None

    gpu_candidates: list[_PartInfo | None] = gpus if "Ekran Kartı" in locked_by_cat else list(_pareto_prune(gpus, max_keep=18))
    if allow_igpu:
        gpu_candidates.append(None)

    platforms: list[tuple[str, str, list[_PartInfo], list[_PartInfo], list[_PartInfo]]] = []
    for (sock, ddr), mobos in mobos_by_sock_ddr.items():
        cpus = cpus_by_sock.get(sock) or []
        rams = rams_by_ddr.get(ddr) or []
        if not cpus or not rams:
            continue
        ram_pool = rams if "RAM" in locked_by_cat else ([r for r in rams if r.capacity_gb >= min_ram_gb] or rams)
        mobos_sorted = sorted(mobos, key=lambda x: x.price)
        mobo_pick = [mobos_sorted[0]]
        if len(mobos_sorted) > 1 and "Anakart" not in locked_by_cat:
            mid = next((m for m in mobos_sorted[1:] if m.score > mobos_sorted[0].score), None)
            if mid and mid.price <= budget * 0.22:
                mobo_pick.append(mid)
        platforms.append(
            (
                sock,
                ddr,
                cpus if "İşlemci" in locked_by_cat else _pareto_prune(cpus, max_keep=10),
                mobo_pick,
                _pareto_prune(ram_pool, max_keep=4),
            )
        )

    builds: list[dict[str, Any]] = []

    for gpu in gpu_candidates:
        gpu_price = gpu.price if gpu else 0.0
        if "Ekran Kartı" not in locked_by_cat and gpu_price > budget * 0.72:
            continue
        gpu_tdp = gpu.tdp if gpu else 0

        for sock, ddr, cpu_list, mobo_list, ram_list in platforms:
            for cpu in cpu_list:
                if gpu is None and not cpu.has_igpu:
                    continue
                if gpu_price + cpu.price >= budget:
                    continue

                req_watt = max(500 if gpu else 450, int((150 + gpu_tdp + cpu.tdp) * 1.25))
                req_watt = ((req_watt + 49) // 50) * 50

                for mobo in mobo_list:
                    case_psu_cost, case_part, psu_part = best_case_and_psu(req_watt, mobo.form)
                    if case_part is None:
                        continue
                    base_cost = gpu_price + cpu.price + mobo.price + case_psu_cost
                    if base_cost >= budget:
                        continue

                    for ram in ram_list:
                        if base_cost + ram.price >= budget:
                            continue
                        for ssd in ssd_candidates:
                            total_price = base_cost + ram.price + ssd.price
                            if total_price > budget:
                                continue

                            gpu_sc = gpu.score if gpu else (19.0 if "8700g" in cpu.label.lower() else 12.0)
                            platform_bonus = 2.0 if ddr == "DDR5" else 0.0
                            active_parts = [pt for pt in (gpu, cpu, mobo, ram, ssd, case_part, psu_part) if pt]
                            weighted_drop = (
                                sum(float(pt.product.drop_pct) * pt.price for pt in active_parts)
                                / max(total_price, 1.0)
                            )
                            gpu_vram_gb = _parse_gb(gpu.product.specs.get("vram")) if gpu else 0

                            score, breakdown, warnings = _compute_composite_score(
                                gpu_score=gpu_sc,
                                cpu_score=cpu.score,
                                ram_score=ram.score,
                                ssd_score=ssd.score,
                                price=total_price,
                                budget=budget,
                                profile_key=profile,
                                deal_drop_pct=weighted_drop,
                                extra_bonus=platform_bonus,
                                ddr=ddr,
                                vram_gb=gpu_vram_gb,
                                is_laptop=False,
                                is_discrete_gpu=(gpu is not None),
                            )

                            def _mk(part_obj: _PartInfo, role_name: str) -> dict[str, Any]:
                                card = _product_card(part_obj.product, role=role_name)
                                card["locked"] = part_obj.product.product_key in locked_set
                                return card

                            parts_list: list[dict[str, Any]] = []
                            if gpu:
                                parts_list.append(_mk(gpu, "Ekran Kartı"))
                            parts_list.append(_mk(cpu, "İşlemci"))
                            parts_list.append(_mk(mobo, "Anakart"))
                            parts_list.append(_mk(ram, "RAM"))
                            parts_list.append(_mk(ssd, "SSD"))
                            if psu_part is not None:
                                parts_list.append(_mk(psu_part, "PSU"))
                                parts_list.append(_mk(case_part, "Kasa"))
                                actual_watt = psu_part.watt
                            else:
                                parts_list.append(_mk(case_part, "Kasa + PSU"))
                                actual_watt = case_part.watt

                            compat_tags = [sock, ddr, f"{actual_watt}W PSU"]
                            if psu_part is None:
                                compat_tags.append("PSU'lu Kasa")

                            highlights = [
                                gpu.label if gpu else "Dahili GPU (APU)",
                                cpu.label,
                                ram.label,
                                ssd.label,
                            ]

                            builds.append(
                                {
                                    "mode": "custom",
                                    "score": score,
                                    "total_price": round(total_price, 2),
                                    "remaining_budget": round(budget - total_price, 2),
                                    "breakdown": breakdown,
                                    "warnings": warnings,
                                    "highlights": highlights,
                                    "compat_tags": compat_tags,
                                    "parts": parts_list,
                                    "_sig": (gpu.label if gpu else "iGPU", cpu.label, sock, ram.label, ssd.label),
                                }
                            )

    builds.sort(key=lambda x: (-x["score"], x["total_price"]))

    picked: list[dict[str, Any]] = []
    seen_sigs: set[tuple[str, ...]] = set()
    for b in builds:
        sig = b.pop("_sig")
        # If user locked both GPU and CPU, differentiate alternatives by RAM/SSD/socket
        dedup_sig = sig if ("Ekran Kartı" in locked_by_cat and "İşlemci" in locked_by_cat) else sig[:3]
        if dedup_sig in seen_sigs:
            continue
        seen_sigs.add(dedup_sig)
        picked.append(b)
        if len(picked) >= top_n:
            break

    warn = None
    if not picked and locked_by_cat:
        warn = "Kilitli parçalarla uyumlu tam sistem bu bütçeye sığmadı. Bütçeyi artırmayı veya +%5 esnetmeyi deneyebilirsin."
    return picked, locked_meta, warn


# ---------------------------------------------------------------------------
# Public Entry Point
# ---------------------------------------------------------------------------

def recommend_pcs(
    products: list[Any],
    budget: float,
    profile: str = "balanced",
    flex_pct: float = 0.0,
    top_n: int = 3,
    cpu_brand: str = "any",
    gpu_brand: str = "any",
    locked_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Find the best Custom PC, Prebuilt System, and Laptop for a given TL budget."""
    t0 = time.perf_counter()
    profile_key = profile if profile in PROFILES else "balanced"
    c_brand = cpu_brand.strip().lower() if cpu_brand else "any"
    if c_brand not in ("any", "amd", "intel"):
        c_brand = "any"
    g_brand = gpu_brand.strip().lower() if gpu_brand else "any"
    if g_brand not in ("any", "nvidia", "amd", "intel"):
        g_brand = "any"

    safe_budget = max(5000.0, min(2_000_000.0, float(budget)))
    safe_flex = max(0.0, min(10.0, float(flex_pct)))
    effective_budget = round(safe_budget * (1.0 + safe_flex / 100.0), 2)

    pc_products = [p for p in products if p.domain == "pc" and p.in_stock]

    custom, locked_parts, lock_warning = _recommend_custom_builds(
        pc_products,
        effective_budget,
        profile_key,
        top_n=top_n,
        cpu_brand=c_brand,
        gpu_brand=g_brand,
        locked_keys=locked_keys,
    )
    prebuilt = _recommend_single_systems(
        pc_products,
        "Hazır Sistem",
        effective_budget,
        profile_key,
        top_n=top_n,
        is_laptop=False,
        cpu_brand=c_brand,
        gpu_brand=g_brand,
    )
    laptop = _recommend_single_systems(
        pc_products,
        "Laptop",
        effective_budget,
        profile_key,
        top_n=top_n,
        is_laptop=True,
        cpu_brand=c_brand,
        gpu_brand=g_brand,
    )

    best_mode: str | None = None
    best_score = -1.0
    for m_name, m_list in (("custom", custom), ("prebuilt", prebuilt), ("laptop", laptop)):
        if m_list and m_list[0]["score"] > best_score:
            best_score = m_list[0]["score"]
            best_mode = m_name

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "budget": round(safe_budget, 2),
        "effective_budget": effective_budget,
        "flex_pct": safe_flex,
        "profile": profile_key,
        "profile_label": PROFILES[profile_key]["label"],
        "profile_desc": PROFILES[profile_key]["desc"],
        "cpu_brand": c_brand,
        "gpu_brand": g_brand,
        "locked_parts": locked_parts,
        "lock_warning": lock_warning,
        "best_overall_mode": best_mode,
        "custom": custom,
        "prebuilt": prebuilt,
        "laptop": laptop,
        "elapsed_ms": elapsed_ms,
    }


def search_pc_parts(
    products: list[Any],
    q: str = "",
    category: str = "",
    limit: int = 16,
) -> list[dict[str, Any]]:
    """Fast search over in-stock individual desktop PC parts for the Lock Part picker."""
    part_cats = {"Ekran Kartı", "İşlemci", "Anakart", "RAM", "SSD", "PSU", "Kasa"}
    tokens = [t for t in re.split(r"\s+", q.strip().lower()) if t]
    out: list[dict[str, Any]] = []
    for p in products:
        if p.domain != "pc" or not p.in_stock or p.category not in part_cats:
            continue
        if category and p.category != category:
            continue
        if p.category == "RAM" and _SODIMM_RE.search(p.title):
            continue
        if tokens and not all(tok in p.search_blob for tok in tokens):
            continue
        out.append(_product_card(p, role=p.category))
    out.sort(key=lambda x: x["price"])
    return out[: max(1, min(50, limit))]
