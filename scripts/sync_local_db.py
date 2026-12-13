"""Push a compressed, consistent snapshot of `data/deal_hunter_local.db` to GitHub `db-state-local`."""

from __future__ import annotations

import gzip
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_DB = REPO_ROOT / "data" / "deal_hunter_local.db"
CREATE_NO_WINDOW = 0x08000000


def _find_git_exe() -> str:
    found = shutil.which("git")
    if found:
        return found
    win_default = Path(r"C:\Program Files\Git\cmd\git.exe")
    if win_default.exists():
        return str(win_default)
    raise RuntimeError("git.exe bulunamadı")


def _run_git(args: list[str], cwd: Path, timeout: int = 60) -> subprocess.CompletedProcess:
    git_exe = _find_git_exe()
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(
        [git_exe, *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=timeout,
        creationflags=flags,
    )


def _sqlite_backup(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=15)
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def push_local_db_snapshot(
    db_path: Path = LOCAL_DB,
    branch: str = "db-state-local",
) -> tuple[bool, str]:
    """Create a gzipped SQLite backup and force-push it to an orphan single-commit branch."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return False, "Yerel veritabanı bulunamadı"

    remote_res = _run_git(["remote", "get-url", "origin"], cwd=REPO_ROOT, timeout=15)
    if remote_res.returncode != 0:
        return False, "origin remote okunamadı"
    remote_url = remote_res.stdout.decode("utf-8", errors="ignore").strip()
    if not remote_url:
        return False, "origin remote boş"

    with tempfile.TemporaryDirectory(prefix="dh_local_sync_") as tmpdir:
        tmp_root = Path(tmpdir)
        backup_db = tmp_root / "snapshot.db"
        _sqlite_backup(db_path, backup_db)

        repo_dir = tmp_root / "repo"
        gz_path = repo_dir / "data" / "deal_hunter_local.db.gz"
        gz_path.parent.mkdir(parents=True, exist_ok=True)
        with backup_db.open("rb") as f_in, gzip.open(gz_path, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
        size_mb = gz_path.stat().st_size / (1024 * 1024)

        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        steps = [
            ["init", "-b", branch],
            ["config", "user.name", "deal-hunter-local"],
            ["config", "user.email", "local@deal-hunter.invalid"],
            ["add", "data/deal_hunter_local.db.gz"],
            ["commit", "-m", f"chore(db-local): snapshot ({ts})"],
            ["remote", "add", "origin", remote_url],
            ["push", "--force", "origin", branch],
        ]
        for args in steps:
            res = _run_git(args, cwd=repo_dir, timeout=90)
            if res.returncode != 0:
                err = res.stderr.decode("utf-8", errors="ignore").strip()
                return False, f"git {args[0]} hatası: {err or res.returncode}"

    return True, f"db-state-local güncellendi ({size_mb:.2f} MB)"


if __name__ == "__main__":
    ok, msg = push_local_db_snapshot()
    print(msg)
    sys.exit(0 if ok else 1)
