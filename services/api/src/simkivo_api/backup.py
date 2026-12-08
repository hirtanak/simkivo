"""Database backups: SQLite's online backup API, safe while the server runs.

    uv run simkivo-api backup [--dir DIR] [--keep N]

The API also takes one every SIMKIVO_BACKUP_INTERVAL_HOURS (24; 0 turns it off) and keeps the
newest SIMKIVO_BACKUP_KEEP (14). Files: <dir>/simkivo-YYYYmmdd-HHMMSS.db, owner-only. secret.key
is not included: keep it separately (without it sessions end; tokens are checked against the
database and keep working).
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)


def interval_hours() -> float:
    return float(os.environ.get("SIMKIVO_BACKUP_INTERVAL_HOURS", "24"))


def keep_default() -> int:
    return max(1, int(os.environ.get("SIMKIVO_BACKUP_KEEP", "14")))


def backup_dir(data_dir: Path) -> Path:
    return Path(os.environ.get("SIMKIVO_BACKUP_DIR") or data_dir / "backup")


def backup(db_file: Path, directory: Path, keep: int | None = None) -> Path:
    """Copy the database to a new file in `directory`; drop the oldest beyond `keep`."""
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    target = directory / f"simkivo-{stamp}.db"
    i = 1
    while target.exists():  # two in the same second
        target = directory / f"simkivo-{stamp}-{i}.db"
        i += 1
    tmp = target.with_suffix(".db.part")
    src = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.chmod(0o600)
    tmp.rename(target)
    prune(directory, keep or keep_default())
    return target


def prune(directory: Path, keep: int) -> list[Path]:
    files = sorted(directory.glob("simkivo-*.db"), key=lambda p: p.stat().st_mtime)
    gone = files[:-keep] if len(files) > keep else []
    for f in gone:
        f.unlink(missing_ok=True)
    return gone


async def periodic(db_file: Path, directory: Path, audit=None) -> None:
    """Background task of the API: a backup when the newest one is older than the interval."""
    hours = interval_hours()
    if hours <= 0:
        return
    while True:
        newest = max((f.stat().st_mtime for f in directory.glob("simkivo-*.db")), default=0.0)
        due = newest + hours * 3600 - datetime.now().timestamp()
        if due > 0:
            await asyncio.sleep(min(due, 3600))
            continue
        try:
            path = await asyncio.to_thread(backup, db_file, directory)
            log.info("database backup %s", path.name, extra={"event": "backup.done", "file": str(path)})
            if audit:
                audit.record("backup.create", actor="system", via="system", target_type="backup",
                             target_id=path.name)
        except Exception:
            log.exception("database backup failed", extra={"event": "backup.failed"})
            await asyncio.sleep(3600)
