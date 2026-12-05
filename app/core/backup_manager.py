"""SQLite backup and restore verification utilities.

Backups use SQLite's online backup API so a consistent snapshot can be taken
while the application database is open. Restore is deliberately a separate
explicit operation and never overwrites the active database automatically.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


class BackupError(RuntimeError):
    """Raised when a backup operation fails validation."""


class SQLiteBackupManager:
    def __init__(self, database_path: str | Path, backup_directory: str | Path):
        self.database_path = Path(database_path).expanduser().resolve()
        self.backup_directory = Path(backup_directory).expanduser().resolve()
        self.backup_directory.mkdir(parents=True, exist_ok=True)

    def create_backup(self, label: str = "manual") -> Path:
        if not self.database_path.is_file():
            raise FileNotFoundError(str(self.database_path))
        safe_label = "".join(
            character if character.isalnum() or character in "-_" else "_"
            for character in (label or "manual")
        ).strip("_") or "manual"
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        destination = self.backup_directory / (
            f"{self.database_path.stem}_{safe_label}_{timestamp}.sqlite3"
        )

        try:
            with closing(sqlite3.connect(str(self.database_path), timeout=30)) as source:
                with closing(sqlite3.connect(str(destination), timeout=30)) as target:
                    source.backup(target)
            self.verify_backup(destination)
        except Exception as error:
            destination.unlink(missing_ok=True)
            raise BackupError(f"Could not create a verified SQLite backup: {error}") from error

        return destination

    @staticmethod
    def verify_backup(backup_path: str | Path) -> bool:
        path = Path(backup_path).expanduser().resolve()
        if not path.is_file() or path.stat().st_size == 0:
            raise BackupError(f"Backup file is missing or empty: {path}")
        try:
            with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as db:
                result = db.execute("PRAGMA integrity_check").fetchone()
                if not result or result[0] != "ok":
                    raise BackupError(f"SQLite integrity check failed: {result}")
                db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        except sqlite3.DatabaseError as error:
            raise BackupError(f"Backup is not a readable SQLite database: {error}") from error
        return True

    def list_backups(self) -> list[Path]:
        pattern = f"{self.database_path.stem}_*.sqlite3"
        return sorted(
            (path for path in self.backup_directory.glob(pattern) if path.is_file()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )

    def prune_backups(self, keep: int = 10) -> tuple[Path, ...]:
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
            raise ValueError("keep must be an integer of at least 1.")
        backups = self.list_backups()
        removed = []
        for path in backups[keep:]:
            path.unlink()
            removed.append(path)
        return tuple(removed)

    @staticmethod
    def restore_to_new_file(backup_path: str | Path, destination_path: str | Path) -> Path:
        """Restore snapshot into a new target; refuses to overwrite an existing file."""
        source = Path(backup_path).expanduser().resolve()
        destination = Path(destination_path).expanduser().resolve()
        SQLiteBackupManager.verify_backup(source)
        if destination.exists():
            raise FileExistsError(str(destination))
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as backup:
                with closing(sqlite3.connect(str(destination))) as restored:
                    backup.backup(restored)
            SQLiteBackupManager.verify_backup(destination)
        except Exception as error:
            destination.unlink(missing_ok=True)
            raise BackupError(f"Restore verification failed: {error}") from error
        return destination
