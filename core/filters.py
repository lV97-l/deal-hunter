"""Shared PC catalog hygiene filter to exclude unwanted accessories & peripherals."""

from __future__ import annotations

import re

_TR_LOWER_MAP = str.maketrans({"İ": "i", "I": "ı", "Ş": "ş", "Ğ": "ğ", "Ü": "ü", "Ö": "ö", "Ç": "ç"})


def _tr_lower(text: str) -> str:
    return text.translate(_TR_LOWER_MAP).lower()


_ALWAYS_UNWANTED_RE = re.compile(
    r"(?:riser\s*kablo|riser\s*cable|şarj\s*kablosu|sarj\s*kablosu|"
    r"şarj\s*adaptör|sarj\s*adaptor|notebook\s*adaptör|notebook\s*adaptor|"
    r"laptop\s*adaptör|laptop\s*adaptor|güç\s*adaptör|guc\s*adaptor|"
    r"notebook\s*batarya|laptop\s*batarya|notebook\s*pil\b|laptop\s*pil\b|"
    r"type-c\s*to\s*type-c|usb\s*3\.?0.*(?:vga|hdmi)|harici\s*ekran\s*kart|"
    r"monitör\s*stand|monitor\s*stand|sırt\s*çantası|sirt\s*cantasi|"
    r"notebook\s*çantası|laptop\s*çantası|termal\s*macun|ekran\s*kartı\s*tutucu|"
    r"gpu\s*tutucu|mousepad|mouse\s*pad|usb\s*bellek|flash\s*bellek|data\s*traveler|datatraveler|"
    r"kesintisiz\s*güç|kesintisiz\s*guc|\bups\b|kasa\s*fanı|kasa\s*fani|"
    r"kasa\s*aksesuar|taşınabilir\s*güç\s*kaynağı|tasinabilir\s*guc\s*kaynagi|"
    r"taşınabilir\s*ssd|tasinabilir\s*ssd|harici\s*ssd|harici\s*disk|"
    r"portable\s*ssd|\bportable\b[^,;|]{0,40}\bssd\b|\bcanvio\b|"
    r"argb\s*sata\s*konnektör|fan\s*merkezi|fan\s*kontrolcü|"
    r"optik\s*okuyucu|optik\s*sürücü|optik\s*surucu|dvd\s*yazıcı|dvd\s*yazici|"
    r"yayıncı\s*ekranı|yayinci\s*ekrani|temalı\s*lcd\s*ekran|temali\s*lcd\s*ekran|"
    r"aydınlatma\s*kit|aydinlatma\s*kit|"
    r"\bgamepad\b|oyun\s*kolu?|\bjoystick\b|\bdualsense\b|\bdualshock\b|direksiyon\s*seti?)",
    re.I,
)

_STANDALONE_LED_STRIP_RE = re.compile(
    r"(?:led\s*şerit|led\s*serit|rgb\s*şerit|rgb\s*serit|şerit\s*led|serit\s*led)",
    re.I,
)

_REAL_CASE_SIGNAL_RE = re.compile(
    r"\b(?:kasa|kasası|kasasi|tower|chassis|atx|matx|micro-?atx|mini-?itx|itx)\b",
    re.I,
)

_STANDALONE_ENCLOSURE_RE = re.compile(
    r"(?:ssd\s*kutusu|disk\s*kutusu|hdd\s*kutusu|nvme\s*kutusu|ssd\s*enclosure)",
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
    r"usb\s*hub|dönüştürücü|donusturucu|monitör|monitor|"
    r"powerbank|priz|uzatma|standı|standi)\b",
    re.I,
)

_STANDALONE_PART_RE = re.compile(
    r"(?:\bnvme\b|\bm\.?2\s*ssd\b|\bssd\b|\bharddisk\b|\bhdd\b|"
    r"\b(?:ddr[45]|lpddr\d|udimm|sodimm)\b|\bcl\d{2}\b|\b\d+x\d+gb\b|"
    r"\banakart\b|\bmotherboard\b|\bgüç\s*kaynağı\b|\bguc\s*kaynagi\b|"
    r"\bpower\s*supply\b|\bpsu\b|\batx\s*kasa\b|\bmid\s*tower\b|\boyuncu\s*kasası\b|"
    r"\bgaming\s*\(oyuncu\)\s*ram\b|\bmasaüstü\s*ram\b|\bmasaustu\s*ram\b)",
    re.I,
)

_CORE_PC_HARDWARE_RE = re.compile(
    r"(?:\brtx\s*\d{3,4}[a-z]*\b|\brx\s*\d{3,4}[a-z]*\b|\bgt\s*\d{3,4}[a-z]*\b|\bgtx\s*\d{3,4}[a-z]*\b|"
    r"\br[79]\s*\d{3}x?\b|\barc\s*[abg]\d+\b|\bekran\s*kartı\b|\bekran\s*karti\b|"
    r"\bryzen\b|\bathlon\b|\bxeon\b|\bcore\s*(?:i[3579]|ultra|\d)\b|\bc?i[3579][\s\-]*\d{4,5}[a-z0-9]*\b|"
    r"\br[3579][\s\-]*\d{4}[a-z0-9]*\b|\bultra\s*[579]\b|\bintel\s*(?:n\d{3}|u[579])\b|"
    r"\bceleron\b|\bpentium\b|\bnirvana\b|\bxps\b|\bwin(?:10|11)\b|"
    r"\blaptop\b|\bnotebook\b|\bmacbook\b|\bthinkpad\b|\bideapad\b|\bvivobook\b|"
    r"\bzenbook\b|\blatitude\b|\bgemibook\b|\bfreedos\b|\boem\s*paket\b|"
    r"\bsistem\s*tavsiyesi\b|\bhazır\s*sistem\b|\bhazir\s*sistem\b|\bmsi\s*nb\b|\bmsi\s*claw\b)",
    re.I,
)

_STANDALONE_CPU_SIGNAL_RE = re.compile(
    r"(?:\bsoket\s*(?:am[45]|1700|1851|1200)\b|\blga\s*(?:1700|1851|1200)\b|"
    r"\btray\s*(?:işlemci|islemci|kutusuz)?\b|\bbox\s*(?:işlemci|islemci)\b|"
    r"\b(?:işlemci|islemci)\b.*\b(?:önbellek|onbellek|çekirdek|cekirdek)\b|"
    r"\b(?:çekirdek|cekirdek)\b.*\b(?:önbellek|onbellek)\b|"
    r"\barrow\s*lake\b|\braptor\s*lake\b)",
    re.I,
)

_SYSTEM_OR_LAPTOP_SIGNAL_RE = re.compile(
    r"(?:\blaptop\b|\bnotebook\b|\bmsi\s*nb\b|\bfreedos\b|\bw11\b|\bwindows\b|"
    r"\boem\s*paket\b|\bhazır\s*sistem\b|\bhazir\s*sistem\b|\bsistem\s*tavsiyesi\b|"
    r"\bssd\b|\bram\b|\bddr[45]\b|\blpddr\d\b|\b\d{2}(?:\.\d)?\s*(?:inç|inc|\")\b|"
    r"\bfhd\b|\bqhd\b|\bwuxga\b|\|)",
    re.I,
)

_STANDALONE_GPU_SIGNAL_RE = re.compile(
    r"(?:\bekran\s*kartı\b|\bekran\s*karti\b)",
    re.I,
)


def is_pc_category(category: str) -> bool:
    norm = _tr_lower(category)
    return any(
        k in norm
        for k in (
            "ekran kart",
            "işlemci",
            "islemci",
            "anakart",
            "ram",
            "bellek",
            "ssd",
            "solid state",
            "psu",
            "güç kaynağ",
            "guc kaynag",
            "power supply",
            "kasa",
            "notebook",
            "laptop",
            "hazır sistem",
            "hazir sistem",
            "oem",
            "masaüstü",
            "masaustu",
        )
    )


def _is_component_category(norm_category: str) -> bool:
    return any(
        k in norm_category
        for k in ("anakart", "ram", "bellek", "ssd", "solid state", "psu", "güç kaynağ", "guc kaynag", "power supply", "kasa")
    )


_CASE_CATEGORY_KEEP_RE = re.compile(
    r"\b(?:kasa|kasası|kasasi|tower|chassis|temperli\s*cam\w*|tempered\s*glass|panoramik|dual\s*chamber|mesh\s*ön\s*panel)\b",
    re.I,
)

_NON_CASE_PART_RE = re.compile(
    r"(?:\bnvme\b|\bm\.?2\s*ssd\b|\bssd\b|\bharddisk\b|\bhdd\b|"
    r"\b(?:ddr[45]|lpddr\d|udimm|sodimm)\b|\bcl\d{2}\b|\b\d+x\d+gb\b)",
    re.I,
)


def _category_mismatch(low_title: str, norm_category: str) -> bool:
    """Reject standalone parts that leak into Laptop/Prebuilt/GPU/CPU (or vice versa)."""
    is_laptop_or_system = any(
        k in norm_category
        for k in ("notebook", "laptop", "hazır sistem", "hazir sistem", "oem", "masaüstü", "masaustu")
    )
    if is_laptop_or_system:
        has_sys_or_laptop = bool(_SYSTEM_OR_LAPTOP_SIGNAL_RE.search(low_title))
        if not has_sys_or_laptop:
            has_discrete_gpu = bool(re.search(r"\b(?:rtx|rx|gtx|gt)\s*\d{3,4}\b", low_title))
            if _STANDALONE_CPU_SIGNAL_RE.search(low_title) and not has_discrete_gpu:
                return True
            if _STANDALONE_GPU_SIGNAL_RE.search(low_title):
                return True

    if "işlemci" in norm_category or "islemci" in norm_category:
        if _STANDALONE_GPU_SIGNAL_RE.search(low_title) and not _STANDALONE_CPU_SIGNAL_RE.search(low_title):
            return True

    if "ekran kart" in norm_category:
        if _STANDALONE_CPU_SIGNAL_RE.search(low_title) and not _STANDALONE_GPU_SIGNAL_RE.search(low_title):
            return True

    if "kasa" in norm_category and not _CASE_CATEGORY_KEEP_RE.search(low_title):
        if (
            _NON_CASE_PART_RE.search(low_title)
            or _STANDALONE_CPU_SIGNAL_RE.search(low_title)
            or _STANDALONE_GPU_SIGNAL_RE.search(low_title)
        ):
            return True

    return False


def is_unwanted_pc_accessory(title: str, category: str = "") -> bool:
    """Return True if a PC-category product is an unwanted peripheral or wrong-category leak."""
    norm_cat = _tr_lower(category) if category else ""
    if norm_cat and not is_pc_category(norm_cat):
        return False

    low = _tr_lower(title or "")
    if not low:
        return False

    # 1. Unmistakable cables, chargers, optical drives, mini LCDs, lighting kits, UPS, case fans, USB sticks
    if _ALWAYS_UNWANTED_RE.search(low):
        return True

    # 1b. Standalone LED/RGB strips (preserve real PC cases that mention built-in LED strips)
    if _STANDALONE_LED_STRIP_RE.search(low) and not _REAL_CASE_SIGNAL_RE.search(low):
        return True

    # 1c. Standalone empty SSD/disk enclosures (preserve real SSD/motherboard bundles containing '+' or 'bundle')
    if _STANDALONE_ENCLOSURE_RE.search(low) and "+" not in low and "bundle" not in low:
        return True

    has_core_hw = bool(_CORE_PC_HARDWARE_RE.search(low))
    in_component_cat = _is_component_category(norm_cat)

    # 2. Standalone CPU coolers (real CPUs with bundled coolers mention Ryzen/Intel/Athlon)
    if _STANDALONE_COOLER_RE.search(low) and not has_core_hw:
        return True

    # 3. Standalone peripherals (keyboards, mice, headsets, monitors, cables)
    if _PERIPHERAL_RE.search(low) and not has_core_hw:
        return True

    # 4. Standalone RAM/SSD/Anakart/PSU/Kasa leaking into Laptop/Hazır Sistem/GPU/CPU
    if not in_component_cat and _STANDALONE_PART_RE.search(low) and not has_core_hw:
        return True

    # 5. Category consistency (e.g., desktop CPU leaking into Gaming Notebook / OEM Hazır Sistemler)
    if norm_cat and _category_mismatch(low, norm_cat):
        return True

    return False
