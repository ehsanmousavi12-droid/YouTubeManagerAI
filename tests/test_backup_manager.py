"""Tests for SQLite backup and restore safety."""
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from app.core.backup_manager import BackupError, SQLiteBackupManager


class SQLiteBackupManagerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.database_path = self.root / "app.sqlite3"
        db = sqlite3.connect(self.database_path)
        try:
            db.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO sample(value) VALUES ('persisted')")
            db.commit()
        finally:
            db.close()
        self.manager = SQLiteBackupManager(
            self.database_path,
            self.root / "backups",
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_create_backup_and_verify_integrity(self):
        backup = self.manager.create_backup("unit test")
        self.assertTrue(backup.is_file())
        self.assertTrue(self.manager.verify_backup(backup))
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT value FROM sample").fetchone()[0], "persisted")

    def test_list_backups_returns_created_snapshot(self):
        backup = self.manager.create_backup()
        self.assertIn(backup, self.manager.list_backups())

    def test_prune_keeps_requested_count(self):
        for label in ("one", "two", "three"):
            self.manager.create_backup(label)
        removed = self.manager.prune_backups(keep=2)
        self.assertEqual(len(removed), 1)
        self.assertEqual(len(self.manager.list_backups()), 2)

    def test_invalid_prune_count_rejected(self):
        with self.assertRaises(ValueError):
            self.manager.prune_backups(keep=0)

    def test_restore_to_new_file_preserves_database(self):
        backup = self.manager.create_backup()
        restored = self.root / "restored.sqlite3"
        self.manager.restore_to_new_file(backup, restored)
        self.assertTrue(self.manager.verify_backup(restored))
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT value FROM sample").fetchone()[0], "persisted")

    def test_restore_refuses_to_overwrite(self):
        backup = self.manager.create_backup()
        destination = self.root / "already_exists.sqlite3"
        destination.write_bytes(b"keep existing")
        with self.assertRaises(FileExistsError):
            self.manager.restore_to_new_file(backup, destination)
        self.assertEqual(destination.read_bytes(), b"keep existing")

    def test_corrupt_backup_rejected(self):
        corrupt = self.root / "corrupt.sqlite3"
        corrupt.write_bytes(b"not sqlite")
        with self.assertRaises(BackupError):
            self.manager.verify_backup(corrupt)

    def test_missing_source_database_rejected(self):
        manager = SQLiteBackupManager(self.root / "missing.sqlite3", self.root / "backups")
        with self.assertRaises(FileNotFoundError):
            manager.create_backup()


if __name__ == "__main__":
    unittest.main()
