"""Tests for transactional merge importing main-data payloads."""
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from app.core.data_exchange import DATA_FORMAT, DATA_SCHEMA_VERSION
from app.core.main_data_importer import MainDataImporter, MainDataImportError


class MainDataImporterTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "db.sqlite3"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE queue_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_file TEXT NOT NULL, source_video_file TEXT, channel_id TEXT, title TEXT NOT NULL,
                    description TEXT DEFAULT '', category_id TEXT DEFAULT '22',
                    privacy TEXT NOT NULL DEFAULT 'private', tags TEXT DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'queued', result TEXT, error TEXT,
                    owner_id TEXT, lease_expires_at TEXT, resumable_session_uri TEXT,
                    upload_file_size INTEGER, uploaded_bytes INTEGER DEFAULT 0,
                    file_signature TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    category_key TEXT NOT NULL DEFAULT 'uncategorized',
                    monetization_risk_level TEXT NOT NULL DEFAULT 'unknown',
                    monetization_risk_report TEXT NOT NULL DEFAULT '{}',
                    monetization_inputs TEXT NOT NULL DEFAULT '{}',
                    monetization_review_status TEXT NOT NULL DEFAULT 'pending',
                    monetization_reviewed_at TEXT,
                    monetization_approved_at TEXT,
                    monetization_review_notes TEXT
                );
                CREATE TABLE upload_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT,
                    title TEXT NOT NULL, description TEXT DEFAULT '',
                    file_path TEXT NOT NULL, channel_id TEXT,
                    privacy TEXT NOT NULL DEFAULT 'private', status TEXT NOT NULL DEFAULT 'queued',
                    progress REAL DEFAULT 0, error TEXT, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, queue_job_id INTEGER,
                    category_key TEXT NOT NULL DEFAULT 'uncategorized'
                );
            """)
        self.importer = MainDataImporter(self.path)
        self.payload = {
            "format": DATA_FORMAT,
            "schema_version": DATA_SCHEMA_VERSION,
            "exported_at": "2026-12-05T00:00:00+00:00",
            "upload_history": [{
                "id": 44, "video_id": "vid-a", "title": "Title A",
                "description": "Desc", "file_path": "A.mp4", "channel_id": "chan",
                "privacy": "private", "status": "completed", "progress": 100,
                "error": None, "created_at": "2026-12-01", "updated_at": "2026-12-02",
                "queue_job_id": 12, "category_key": "history", "owner_id": "SECRET",
            }],
            "queue_jobs": [{
                "id": 12, "video_file": "A.mp4", "source_video_file": "A.mp4", "channel_id": "chan", "title": "Title A",
                "description": "Desc", "category_id": "22", "privacy": "private",
                "tags": ["test"], "status": "completed", "result": {"video_id": "vid-a"},
                "error": None, "created_at": "2026-12-01", "updated_at": "2026-12-02",
                "category_key": "history", "owner_id": "SECRET", "resumable_session_uri": "SECRET",
            }],
        }

    def tearDown(self):
        self.tempdir.cleanup()

    def test_import_adds_queue_and_history_with_remapped_link(self):
        result = self.importer.import_payload(self.payload)
        self.assertEqual(result["queue_jobs_inserted"], 1)
        self.assertEqual(result["upload_history_inserted"], 1)
        with closing(sqlite3.connect(self.path)) as db:
            job_id = db.execute("SELECT id FROM queue_jobs").fetchone()[0]
            linked_id = db.execute("SELECT queue_job_id FROM upload_history").fetchone()[0]
            self.assertEqual(job_id, linked_id)
            self.assertEqual(
                db.execute("SELECT channel_id FROM queue_jobs").fetchone()[0],
                "chan",
            )
            self.assertEqual(
                db.execute("SELECT category_key FROM queue_jobs").fetchone()[0],
                "history",
            )
            self.assertEqual(
                db.execute("SELECT category_key FROM upload_history").fetchone()[0],
                "history",
            )

    def test_imported_manual_approval_is_reset_to_pending(self):
        payload = dict(self.payload)
        payload["queue_jobs"] = [dict(
            self.payload["queue_jobs"][0],
            monetization_risk_level="high",
            monetization_risk_report={
                "overall_level": "high",
                "findings": [],
                "disclaimer": "Heuristic only.",
            },
            monetization_inputs={"footage_source": "third_party"},
            monetization_review_status="approved",
            monetization_reviewed_at="2026-12-03T00:00:00+00:00",
            monetization_approved_at="2026-12-03T00:01:00+00:00",
            monetization_review_notes="Approved on source installation.",
        )]
        self.importer.import_payload(payload)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""
                SELECT monetization_risk_level, monetization_review_status,
                       monetization_approved_at, monetization_risk_report
                FROM queue_jobs
            """).fetchone()
            self.assertEqual(row[0], "high")
            self.assertEqual(row[1], "pending")
            self.assertIsNone(row[2])
            self.assertIn('"overall_level": "high"', row[3])

    def test_repeated_import_is_idempotent(self):
        self.importer.import_payload(self.payload)
        result = self.importer.import_payload(self.payload)
        self.assertEqual(result["queue_jobs_inserted"], 0)
        self.assertEqual(result["queue_jobs_skipped"], 1)
        self.assertEqual(result["upload_history_inserted"], 0)
        self.assertEqual(result["upload_history_skipped"], 1)

    def test_active_uploading_queue_job_is_rejected(self):
        payload = dict(self.payload)
        payload["queue_jobs"] = [dict(self.payload["queue_jobs"][0], status="uploading")]
        with self.assertRaises(ValueError):
            self.importer.import_payload(payload)

    def test_import_rolls_back_on_database_error(self):
        payload = dict(self.payload)
        payload["queue_jobs"] = [dict(self.payload["queue_jobs"][0], privacy="not-valid")]
        with self.assertRaises(ValueError):
            self.importer.import_payload(payload)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM queue_jobs").fetchone()[0], 0)

    def test_nonexistent_database_rejected(self):
        with self.assertRaises(FileNotFoundError):
            MainDataImporter(Path(self.tempdir.name) / "missing.sqlite3")


if __name__ == "__main__":
    unittest.main()
