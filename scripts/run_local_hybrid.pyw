"""Silent Windows background runner for Deal Hunter local-only sites with System Tray icon.

Launched via `.venv\\Scripts\\pythonw.exe scripts\\run_local_hybrid.pyw` (no console window).
Runs `main.py --runner local --db-path data/deal_hunter_local.db` with CREATE_NO_WINDOW,
shows a live System Tray icon (with status, Open Log, Restart, and Quit actions),
writes rotating logs to `data/local_hybrid.log`, enforces a single running instance via a
Windows named mutex, and auto-restarts on unexpected exit.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

try:
    import pystray
    from PIL import Image, ImageDraw

    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
DATA_DIR = REPO_ROOT / "data"
TRAY_LOGO_PATH = REPO_ROOT / "web" / "static" / "icons" / "logo.png"
LOG_FILE = DATA_DIR / "local_hybrid.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB
MUTEX_NAME = "Local\\DealHunterLocalHybridRunner"
CREATE_NO_WINDOW = 0x08000000
SEARCH_HOST = "127.0.0.1"
SEARCH_PORT = 8765
SEARCH_URL = f"http://{SEARCH_HOST}:{SEARCH_PORT}"


def _acquire_single_instance_mutex():
    """Return mutex handle if this is the only running instance, else None."""
    if sys.platform != "win32":
        return object()
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    ERROR_ALREADY_EXISTS = 183
    if not handle or kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def _rotate_log_if_needed() -> None:
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size >= MAX_LOG_BYTES:
            backup = LOG_FILE.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            LOG_FILE.rename(backup)
    except OSError:
        pass


def _log(msg: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] [supervisor] {msg}\n")
    except OSError:
        pass


def _create_tray_image(active: bool = True) -> "Image.Image":
    """Load the custom Deal Hunter logo as a crisp 64x64 RGBA system tray icon.

    When `active` is False (restarting/backoff), the green indicator jewel in
    the logo is recolored to warm amber while preserving its shading.
    """
    size = 64
    if TRAY_LOGO_PATH.is_file():
        try:
            img = Image.open(TRAY_LOGO_PATH).convert("RGBA")
            if not active:
                px = img.load()
                w, h = img.size
                for y in range(h):
                    for x in range(w):
                        r, g, b, a = px[x, y]
                        if a > 128 and g > r + 28 and g > b + 20:
                            px[x, y] = (min(255, g), int(g * 0.72), int(b * 0.25), a)
            return img.resize((size, size), Image.Resampling.LANCZOS)
        except Exception as exc:
            _log(f"Failed to load custom tray logo, falling back to drawn icon: {exc}")

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = (18, 18, 21, 255)
    accent = (34, 197, 94, 255) if active else (234, 179, 8, 255)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=bg, outline=(180, 180, 188, 255), width=3)
    draw.line([(16, 20), (28, 20), (28, 32), (40, 32), (40, 44), (48, 44)], fill=(244, 244, 245, 255), width=4)
    draw.ellipse([44, 40, 52, 48], fill=accent)
    return img


class HybridSupervisor:
    """Supervises the local `main.py --runner local` child process."""

    def __init__(self, cmd: list[str]) -> None:
        self.cmd = cmd
        self.stop_event = threading.Event()
        self.restart_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self.status_text = "Başlatılıyor..."
        self.tray_icon: "pystray.Icon | None" = None

    def _update_tray(self, status: str, active: bool = True) -> None:
        self.status_text = status
        icon = self.tray_icon
        if icon is not None:
            try:
                icon.title = f"Deal Hunter — {status}"
                icon.icon = _create_tray_image(active=active)
            except Exception:
                pass

    def _terminate_child(self) -> None:
        with self._proc_lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def request_restart(self) -> None:
        _log("Manual restart requested from system tray.")
        self.restart_event.set()
        self._terminate_child()

    def request_stop(self) -> None:
        _log("Stop requested from system tray.")
        self.stop_event.set()
        self._terminate_child()

    def run_loop(self) -> None:
        _log(f"Starting local hybrid runner: {' '.join(self.cmd)}")
        backoff_seconds = 15

        while not self.stop_event.is_set():
            self.restart_event.clear()
            _rotate_log_if_needed()
            start_time = time.monotonic()
            self._update_tray("Aktif (Yerel + Web)", active=True)

            try:
                with LOG_FILE.open("a", encoding="utf-8") as log_fh:
                    proc = subprocess.Popen(
                        self.cmd,
                        cwd=str(REPO_ROOT),
                        stdout=log_fh,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    )
                    with self._proc_lock:
                        self._proc = proc
                    exit_code = proc.wait()
            except Exception as exc:
                _log(f"Failed to spawn main.py: {exc}")
                exit_code = -1
            finally:
                with self._proc_lock:
                    self._proc = None

            if self.stop_event.is_set():
                break

            if self.restart_event.is_set():
                backoff_seconds = 15
                continue

            runtime = time.monotonic() - start_time
            if exit_code == 0:
                _log("main.py exited cleanly (code 0); stopping supervisor.")
                break

            if runtime > 300:
                backoff_seconds = 15
            else:
                backoff_seconds = min(backoff_seconds * 2, 300)

            _log(
                f"main.py exited with code {exit_code} after {runtime:.1f}s; "
                f"restarting in {backoff_seconds}s."
            )
            self._update_tray(f"Yeniden başlıyor ({backoff_seconds}s)", active=False)
            if self.stop_event.wait(backoff_seconds):
                break

        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass


def _open_log_file() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not LOG_FILE.exists():
        LOG_FILE.touch()
    try:
        os.startfile(str(LOG_FILE))
    except OSError:
        pass


def _open_search_engine() -> None:
    try:
        webbrowser.open(SEARCH_URL)
    except Exception:
        pass


class SearchServerThread:
    """Runs the local Deal Hunter FastAPI search engine in a background thread."""

    def __init__(self, host: str = SEARCH_HOST, port: int = SEARCH_PORT) -> None:
        self.host = host
        self.port = port
        self._server = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        try:
            import uvicorn
            from web.app import create_app

            app = create_app(enable_background_sync=True)
            config = uvicorn.Config(
                app,
                host=self.host,
                port=self.port,
                log_config=None,
                access_log=False,
            )
            self._server = uvicorn.Server(config)
            self._server.install_signal_handlers = lambda: None

            def _run() -> None:
                try:
                    _log(f"Search engine web server starting at {SEARCH_URL}")
                    self._server.run()
                except Exception as exc:
                    _log(f"Search engine web server stopped with error: {exc}")

            self._thread = threading.Thread(target=_run, name="SearchWebServer", daemon=True)
            self._thread.start()
        except Exception as exc:
            _log(f"Could not start search engine web server: {exc}")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True


class LocalDbCloudPublisher:
    """Periodically pushes compressed `deal_hunter_local.db` to `db-state-local` for the cloud site."""

    def __init__(self, interval_seconds: int = 900) -> None:
        self.interval_seconds = interval_seconds
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_mtime: float = 0.0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="LocalDbCloudPublisher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _loop(self) -> None:
        from scripts.sync_local_db import LOCAL_DB, push_local_db_snapshot

        # Wait briefly on startup so initial local scrape / server boot isn't contended
        if self.stop_event.wait(30):
            return
        while not self.stop_event.is_set():
            try:
                if LOCAL_DB.exists():
                    mtime = LOCAL_DB.stat().st_mtime
                    if mtime != self._last_mtime:
                        ok, msg = push_local_db_snapshot()
                        if ok:
                            self._last_mtime = mtime
                        _log(f"[cloud-sync] {msg}")
            except Exception as exc:
                _log(f"[cloud-sync] Hata: {exc}")
            if self.stop_event.wait(self.interval_seconds):
                break


def main() -> int:
    os.chdir(REPO_ROOT)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        _log("Another DealHunterLocalHybridRunner instance is already active; exiting.")
        return 0

    venv_python = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    python_exe = str(venv_python if venv_python.exists() else Path(sys.executable))
    cmd = [
        python_exe,
        str(REPO_ROOT / "main.py"),
        "--runner",
        "local",
        "--db-path",
        "data/deal_hunter_local.db",
    ]

    supervisor = HybridSupervisor(cmd)
    search_server = SearchServerThread()
    search_server.start()
    cloud_publisher = LocalDbCloudPublisher()
    cloud_publisher.start()

    if not HAS_TRAY:
        try:
            supervisor.run_loop()
        finally:
            cloud_publisher.stop()
            search_server.stop()
        return 0

    menu = pystray.Menu(
        pystray.MenuItem(
            "Arama Motorunu Aç",
            lambda _icon, _item: _open_search_engine(),
            default=True,
        ),
        pystray.MenuItem(lambda _item: f"Durum: {supervisor.status_text}", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Log Dosyasını Aç", lambda _icon, _item: _open_log_file()),
        pystray.MenuItem("Yeniden Başlat", lambda _icon, _item: supervisor.request_restart()),
        pystray.MenuItem("Durdur ve Çık", lambda _icon, _item: supervisor.request_stop()),
    )

    icon = pystray.Icon(
        "DealHunterLocalHybrid",
        _create_tray_image(active=True),
        "Deal Hunter — Aktif (9 yerel mağaza + Arama Motoru)",
        menu,
    )
    supervisor.tray_icon = icon

    worker = threading.Thread(target=supervisor.run_loop, name="HybridSupervisor", daemon=True)
    worker.start()

    try:
        icon.run()
    finally:
        supervisor.request_stop()
        cloud_publisher.stop()
        search_server.stop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
