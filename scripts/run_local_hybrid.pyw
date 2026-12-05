"""Silent Windows background runner for Deal Hunter local-only sites.

Launched via `.venv\\Scripts\\pythonw.exe scripts\\run_local_hybrid.pyw` (no console window).
Runs `main.py --runner local --db-path data/deal_hunter_local.db` with CREATE_NO_WINDOW,
writes rotating logs to `data/local_hybrid.log`, enforces a single running instance via a
Windows named mutex, and auto-restarts on unexpected exit.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
LOG_FILE = DATA_DIR / "local_hybrid.log"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB
MUTEX_NAME = "Local\\DealHunterLocalHybridRunner"
CREATE_NO_WINDOW = 0x08000000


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

    _log(f"Starting local hybrid runner: {' '.join(cmd)}")
    backoff_seconds = 15

    while True:
        _rotate_log_if_needed()
        start_time = time.monotonic()
        try:
            with LOG_FILE.open("a", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(REPO_ROOT),
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                exit_code = proc.wait()
        except Exception as exc:
            _log(f"Failed to spawn main.py: {exc}")
            exit_code = -1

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
        time.sleep(backoff_seconds)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
