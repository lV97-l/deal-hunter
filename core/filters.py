"""Shared PC catalog hygiene filter to exclude unwanted accessories & peripherals."""

from __future__ import annotations

import re

_TR_LOWER_MAP = str.maketrans({"İ": "i", "I": "ı", "Ş": "ş", "Ğ": "ğ", "Ü": "ü", "Ö": "ö", "Ç": "ç"})


def _tr_lower(text: str) -> str:
    return text.translate(_TR_LOWER_MAP).lower()


_ALWAYS_UNWANTED_RE = re.compile(
    r"(?:riser\s*kablo|riser\s*cable|şarj\s*kablosu|sarj\s*kablosu|"
    r"type-c\s*to\s*type-c|usb\s*3\.?0.*(?:vga|hdmi)|harici\s*ekran\s*kart|"
    r"monitör\s*stand|monitor\s*stand|sırt\s*çantası|sirt\s*cantasi|"
    r"notebook\s*çantası|laptop\s*çantası|termal\s*macun|ekran\s*kartı\s*tutucu|"
    r"gpu\s*tutucu|mousepad|mouse\s*pad)",
    re.I,
)

_STANDALONE_COOLER_RE = re.compile(
    r"(?:işlemci\s*soğutucu|islemci\s*sogutucu|sıvı\s*soğut|sivi\s*sogut|"
    r"hava\s*soğutucu|kule\s*tipi\s*soğutucu|cpu\s*cooler)",
    re.I,
)

_PERIPHERAL_RE = re.compile(
    r"\b(?:klavye|keyboard|mouse|fare|kulaklık|kulaklik|headset|mikrofon|"
    r"hoparlör|hoparlor|kablo|cable|adaptör|adaptor|webcam|koltuk|sandalye|"
    r"atx\s*kasa|mid\s*tower|oyuncu\s*kasası|usb\s*hub|dönüştürücü|donusturucu|"
    r"powerbank|priz|uzatma|standı|standi)\b",
    re.I,
)

_CORE_PC_HARDWARE_RE = re.compile(
    r"(?:\brtx\s*\d{3,4}\b|\brx\s*\d{3,4}\b|\bgt\s*\d{3,4}\b|\barc\s*[ab]\d{3}\b|"
    r"\bryzen\b|\bathlon\b|\bxeon\b|\bcore\s*(?:i[3579]|ultra)\b|\bi[3579][\s\-]*\d{4,5}\b|"
    r"\bfreedos\b|\boem\s*paket\b|\bsistem\s*tavsiyesi\b|\bhazır\s*sistem\b)",
    re.I,
)


def is_pc_category(category: str) -> bool:
    norm = _tr_lower(category)
    return any(
        k in norm
        for k in ("ekran kart", "işlemci", "islemci", "notebook", "laptop", "hazır sistem", "hazir sistem", "oem")
    )


def is_unwanted_pc_accessory(title: str, category: str = "") -> bool:
    """Return True if a PC-category product is an unwanted peripheral/cable/accessory."""
    if category and not is_pc_category(category):
        return False

    low = _tr_lower(title or "")
    if not low:
        return False

    # 1. Unmistakable cables, riser cables, USB-to-VGA adapters, backpacks, monitor stands
    if _ALWAYS_UNWANTED_RE.search(low):
        return True

    has_core_hw = bool(_CORE_PC_HARDWARE_RE.search(low))

    # 2. Standalone CPU coolers (real CPUs with bundled coolers mention Ryzen/Intel/Athlon)
    if _STANDALONE_COOLER_RE.search(low) and not has_core_hw:
        return True

    # 3. Standalone peripherals / empty PC cases (keyboards, mice, headsets, ATX cases, cables)
    if _PERIPHERAL_RE.search(low) and not has_core_hw:
        return True

    return False
