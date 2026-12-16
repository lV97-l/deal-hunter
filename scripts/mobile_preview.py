"""Side-by-side standalone mobile preview: iPhone 15 Pro + Pixel 7 (Android).

Launches two frameless Chromium `--app` windows (no tab bar, no address bar,
zero side gutter) sized to exact logical mobile widths (393px iPhone 15 Pro,
412px Pixel 7) with native Windows HiDPI sharpness and touch emulation.

Usage:
    .\\.venv\\Scripts\\python.exe scripts\\mobile_preview.py
    .\\.venv\\Scripts\\python.exe scripts\\mobile_preview.py --local
    .\\.venv\\Scripts\\python.exe scripts\\mobile_preview.py --url https://example.com
    .\\.venv\\Scripts\\python.exe scripts\\mobile_preview.py --check
"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

LIVE_URL = "https://deal-hunter-444296039462.europe-west3.run.app"
LOCAL_URL = "http://127.0.0.1:8765"

DEFAULT_IPHONE_DEVICE = "iPhone 15 Pro"
DEFAULT_ANDROID_DEVICE = "Pixel 7"


def _title_prefix_script(prefix: str) -> str:
    """Prefix document.title and enable desktop mouse drag-to-swipe on horizontal scrollers."""
    safe_prefix = prefix.replace("\\", "\\\\").replace("'", "\\'")
    return f"""
(() => {{
  const P = '{safe_prefix} ';
  const apply = () => {{
    if (document.title && !document.title.startsWith(P)) {{
      document.title = P + document.title;
    }}
  }};
  document.addEventListener('DOMContentLoaded', apply);
  window.addEventListener('load', apply);
  setTimeout(apply, 600);

  // Desktop mouse drag-to-swipe for horizontal mobile ribbons/tabs
  let activeEl = null, startX = 0, startScroll = 0, dragged = false, blockClickUntil = 0;
  const findHScroller = (node) => {{
    while (node && node !== document.body && node !== document.documentElement) {{
      if (node.scrollWidth > node.clientWidth + 4) {{
        const ov = getComputedStyle(node).overflowX;
        if (ov === 'auto' || ov === 'scroll') return node;
      }}
      node = node.parentElement;
    }}
    return null;
  }};
  document.addEventListener('mousedown', (e) => {{
    if (e.button !== 0) return;
    const sc = findHScroller(e.target);
    if (!sc) return;
    activeEl = sc;
    startX = e.clientX;
    startScroll = sc.scrollLeft;
    dragged = false;
  }}, true);
  window.addEventListener('mousemove', (e) => {{
    if (!activeEl) return;
    const dx = e.clientX - startX;
    if (Math.abs(dx) > 5) dragged = true;
    if (dragged) {{
      activeEl.scrollLeft = startScroll - dx;
      e.preventDefault();
    }}
  }}, {{ passive: false }});
  window.addEventListener('mouseup', () => {{
    if (activeEl && dragged) blockClickUntil = Date.now() + 120;
    activeEl = null;
    dragged = false;
  }});
  document.addEventListener('click', (e) => {{
    if (Date.now() < blockClickUntil) {{
      e.preventDefault();
      e.stopPropagation();
    }}
  }}, true);
  document.addEventListener('wheel', (e) => {{
    const sc = findHScroller(e.target);
    if (sc && Math.abs(e.deltaY) > Math.abs(e.deltaX) && sc.scrollHeight <= sc.clientHeight + 4) {{
      sc.scrollLeft += e.deltaY;
      e.preventDefault();
    }}
  }}, {{ passive: false }});
}})();
"""


def _screen_metrics_windows() -> tuple[int, int, float]:
    """Return (screen_w, screen_h, dpi_scale) on Windows."""
    if os.name != "nt":
        return (1920, 1080, 1.0)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        user32 = ctypes.windll.user32
        hdc = user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)
        user32.ReleaseDC(0, hdc)
        scale = max(1.0, round(dpi / 96.0, 2))
        return (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1), scale)
    except Exception:
        return (1920, 1080, 1.0)


def _position_windows_windows(iphone_marker: str, android_marker: str) -> None:
    """Center the two standalone mobile windows neatly side-by-side on Windows."""
    if os.name != "nt":
        return
    try:
        screen_w, _screen_h, scale = _screen_metrics_windows()
        user32 = ctypes.windll.user32
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004

        found: dict[str, int] = {}
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            if iphone_marker in title and "iphone" not in found:
                found["iphone"] = hwnd
            elif android_marker in title and "android" not in found:
                found["android"] = hwnd
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)

        gap = round(28 * scale)
        iphone_px_w = round(407 * scale)
        android_px_w = round(426 * scale)
        total_w = iphone_px_w + gap + android_px_w
        left_x = max(20, (screen_w - total_w) // 2)
        right_x = left_x + iphone_px_w + gap

        if "iphone" in found:
            user32.SetWindowPos(found["iphone"], 0, left_x, 12, 0, 0, SWP_NOSIZE | SWP_NOZORDER)
        if "android" in found:
            user32.SetWindowPos(found["android"], 0, right_x, 12, 0, 0, SWP_NOSIZE | SWP_NOZORDER)
    except Exception:
        pass


def run_preview(
    url: str,
    iphone_device: str = DEFAULT_IPHONE_DEVICE,
    android_device: str = DEFAULT_ANDROID_DEVICE,
    headless_check: bool = False,
) -> int:
    iphone_tag = f"[{iphone_device} · iOS]"
    android_tag = f"[{android_device} · Android]"

    with sync_playwright() as p:
        if iphone_device not in p.devices:
            print(f"Hata: '{iphone_device}' cihaz profili bulunamadı.", file=sys.stderr)
            return 2
        if android_device not in p.devices:
            print(f"Hata: '{android_device}' cihaz profili bulunamadı.", file=sys.stderr)
            return 2

        iphone_cfg = dict(p.devices[iphone_device])
        android_cfg = dict(p.devices[android_device])
        iphone_w = (iphone_cfg.get("viewport") or {}).get("width", 393)
        android_w = (android_cfg.get("viewport") or {}).get("width", 412)

        print(f"Hedef URL   : {url}")
        print(f"Sol Pencere : {iphone_device} ({iphone_w}px · iOS)")
        print(f"Sağ Pencere : {android_device} ({android_w}px · Android)")

        if headless_check:
            iphone_cfg.pop("default_browser_type", None)
            android_cfg.pop("default_browser_type", None)
            b = p.chromium.launch(headless=True)
            try:
                c1 = b.new_context(**iphone_cfg, locale="tr-TR", timezone_id="Europe/Istanbul")
                c2 = b.new_context(**android_cfg, locale="tr-TR", timezone_id="Europe/Istanbul")
                p1, p2 = c1.new_page(), c2.new_page()
                r1 = p1.goto(url, wait_until="domcontentloaded", timeout=30000)
                r2 = p2.goto(url, wait_until="domcontentloaded", timeout=30000)
                s1, s2 = (r1.status if r1 else 0), (r2.status if r2 else 0)
                print(f"CHECK OK | iPhone ({iphone_device}): HTTP {s1}, viewport={p1.viewport_size}")
                print(f"CHECK OK | Android ({android_device}): HTTP {s2}, viewport={p2.viewport_size}")
                return 0 if (s1 == 200 and s2 == 200) else 1
            finally:
                b.close()

        screen_w, screen_h, scale = _screen_metrics_windows()
        # Fit cleanly above Windows taskbar in logical DIPs (e.g. 680 DIPs * 1.5 = 1020px on 1080p)
        win_h = min(844, max(620, int((screen_h - 60) / scale)))
        # Add ~14 DIPs for Windows window borders so innerWidth matches exact phone CSS width
        iphone_win_w = iphone_w + 14
        android_win_w = android_w + 14

        with tempfile.TemporaryDirectory(prefix="dh_ios_") as tmp_ios, tempfile.TemporaryDirectory(
            prefix="dh_and_"
        ) as tmp_and:
            ios_ctx = p.chromium.launch_persistent_context(
                tmp_ios,
                headless=False,
                no_viewport=True,
                user_agent=iphone_cfg["user_agent"],
                has_touch=True,
                locale="tr-TR",
                timezone_id="Europe/Istanbul",
                args=[
                    f"--app={url}",
                    f"--window-size={iphone_win_w},{win_h}",
                    "--window-position=180,12",
                ],
            )
            and_ctx = p.chromium.launch_persistent_context(
                tmp_and,
                headless=False,
                no_viewport=True,
                user_agent=android_cfg["user_agent"],
                has_touch=True,
                locale="tr-TR",
                timezone_id="Europe/Istanbul",
                args=[
                    f"--app={url}",
                    f"--window-size={android_win_w},{win_h}",
                    f"--window-position={210 + iphone_win_w},12",
                ],
            )

            try:
                ios_ctx.add_init_script(_title_prefix_script(iphone_tag))
                and_ctx.add_init_script(_title_prefix_script(android_tag))

                ios_page = ios_ctx.pages[0] if ios_ctx.pages else ios_ctx.new_page()
                and_page = and_ctx.pages[0] if and_ctx.pages else and_ctx.new_page()

                # Apply title prefix cleanly once loaded
                for pg, tag in ((ios_page, iphone_tag), (and_page, android_tag)):
                    try:
                        pg.wait_for_load_state("domcontentloaded", timeout=15000)
                        pg.evaluate(
                            "(p) => { if (document.title && !document.title.startsWith(p)) document.title = p + ' ' + document.title; }",
                            tag,
                        )
                    except Exception:
                        pass

                time.sleep(0.5)
                _position_windows_windows(iphone_tag, android_tag)

                print("\nHer iki telefon penceresi de açıldı. Kapatmak için pencereleri kapatabilir veya Ctrl+C basabilirsin.")

                while True:
                    ios_alive = any(not pg.is_closed() for pg in ios_ctx.pages)
                    and_alive = any(not pg.is_closed() for pg in and_ctx.pages)
                    if not ios_alive and not and_alive:
                        break
                    time.sleep(0.35)
            except KeyboardInterrupt:
                print("\nÖnizleme kapatılıyor...")
            finally:
                for ctx in (ios_ctx, and_ctx):
                    try:
                        ctx.close()
                    except Exception:
                        pass
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Deal Hunter iPhone ve Android yan yana canlı önizleme aracı."
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help=f"Yerel sunucuyu aç ({LOCAL_URL})",
    )
    parser.add_argument(
        "--url",
        type=str,
        default="",
        help="Özel bir URL aç",
    )
    parser.add_argument(
        "--iphone",
        type=str,
        default=DEFAULT_IPHONE_DEVICE,
        help=f"iPhone cihaz profili (varsayılan: {DEFAULT_IPHONE_DEVICE})",
    )
    parser.add_argument(
        "--android",
        type=str,
        default=DEFAULT_ANDROID_DEVICE,
        help=f"Android cihaz profili (varsayılan: {DEFAULT_ANDROID_DEVICE})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Headless hızlı doğrulama yapıp çık",
    )
    args = parser.parse_args()

    target_url = args.url.strip() or (LOCAL_URL if args.local else LIVE_URL)
    return run_preview(
        url=target_url,
        iphone_device=args.iphone,
        android_device=args.android,
        headless_check=args.check,
    )


if __name__ == "__main__":
    raise SystemExit(main())
