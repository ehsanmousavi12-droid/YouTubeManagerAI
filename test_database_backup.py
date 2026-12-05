import os
import sqlite3
import tempfile
from contextlib import closing
from unittest.mock import patch

from app.database.database import Database


def test_database_backup_is_consistent_and_non_destructive():
    with tempfile.TemporaryDirectory() as temporary_directory:
        live_path = os.path.join(
            temporary_directory,
            "live",
            "youtube_manager.db"
        )
        database = Database(db_path=live_path)

        job_id = database.create_queue_job(
            video_file="sample.mp4",
            title="Backup regression test"
        )

        explicit_backup = os.path.join(
            temporary_directory,
            "manual-backup.sqlite3"
        )
        created_path = database.backup_database(explicit_backup)

        assert created_path == explicit_backup
        assert os.path.isfile(explicit_backup)

        with closing(sqlite3.connect(explicit_backup)) as backup_connection:
            integrity = backup_connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]
            assert integrity == "ok"

        restored_view = Database(db_path=explicit_backup)
        copied_job = restored_view.get_queue_job(job_id)
        assert copied_job is not None
        assert copied_job["title"] == "Backup regression test"

        # The live database remains usable and unchanged.
        live_job = database.get_queue_job(job_id)
        assert live_job is not None
        assert live_job["title"] == "Backup regression test"

        try:
            database.backup_database(explicit_backup)
        except FileExistsError:
            pass
        else:
            raise AssertionError("Existing backup was unexpectedly overwritten.")

        automatic_backup = database.backup_database()
        assert os.path.isfile(automatic_backup)
        assert os.path.basename(os.path.dirname(automatic_backup)) == "backups"



def test_database_backup_never_overwrites_a_racing_destination():
    with tempfile.TemporaryDirectory() as temporary_directory:
        live_path = os.path.join(temporary_directory, "live.db")
        database = Database(db_path=live_path)
        database.create_queue_job(
            video_file="sample.mp4",
            title="No-overwrite race test"
        )

        destination = os.path.join(
            temporary_directory,
            "backup-that-appears-during-write.sqlite3"
        )
        real_link = os.link

        def create_competing_file_then_link(source, target):
            with open(target, "wb") as competing_file:
                competing_file.write(b"existing backup must survive")
            return real_link(source, target)

        with patch(
            "app.database.database.os.link",
            side_effect=create_competing_file_then_link
        ):
            try:
                database.backup_database(destination)
            except FileExistsError:
                pass
            else:
                raise AssertionError(
                    "A backup created concurrently was overwritten."
                )

        with open(destination, "rb") as competing_file:
            assert competing_file.read() == b"existing backup must survive"



def test_restore_validates_backup_and_creates_safety_copy():
    with tempfile.TemporaryDirectory() as temporary_directory:
        live_path = os.path.join(temporary_directory, "live.db")
        source_path = os.path.join(temporary_directory, "source-backup.sqlite3")

        live_database = Database(db_path=live_path)
        old_job_id = live_database.create_queue_job(
            video_file="old.mp4",
            title="Existing live record"
        )

        source_database = Database(db_path=source_path)
        new_job_id = source_database.create_queue_job(
            video_file="new.mp4",
            title="Restored record"
        )

        safety_backup = live_database.restore_database(source_path)

        assert os.path.isfile(safety_backup)
        safety_database = Database(db_path=safety_backup)
        assert safety_database.get_queue_job(old_job_id)["title"] == (
            "Existing live record"
        )

        restored_job = live_database.get_queue_job(new_job_id)
        assert restored_job is not None
        assert restored_job["title"] == "Restored record"
        live_jobs = live_database.get_all_queue_jobs()
        assert len(live_jobs) == 1
        assert live_jobs[0]["title"] == "Restored record"

        # The selected source backup is never changed or deleted.
        assert os.path.isfile(source_path)
        source_copy = Database(db_path=source_path)
        assert source_copy.get_queue_job(new_job_id)["title"] == (
            "Restored record"
        )


def test_restore_rejects_invalid_database_without_changing_live_data():
    with tempfile.TemporaryDirectory() as temporary_directory:
        live_path = os.path.join(temporary_directory, "live.db")
        invalid_path = os.path.join(temporary_directory, "not-a-backup.sqlite3")

        database = Database(db_path=live_path)
        job_id = database.create_queue_job(
            video_file="keep.mp4",
            title="Must remain"
        )

        with open(invalid_path, "wb") as invalid_file:
            invalid_file.write(b"not a sqlite database")

        try:
            database.restore_database(invalid_path)
        except Exception:
            pass
        else:
            raise AssertionError("Invalid database was accepted for restore.")

        assert database.get_queue_job(job_id)["title"] == "Must remain"



def test_restore_migrates_legacy_database_schema():
    with tempfile.TemporaryDirectory() as temporary_directory:
        live_path = os.path.join(temporary_directory, "live.db")
        legacy_path = os.path.join(temporary_directory, "legacy.db")

        live_database = Database(db_path=live_path)
        live_database.create_queue_job(
            video_file="current.mp4",
            title="Current database record"
        )

        legacy_connection = sqlite3.connect(legacy_path)
        legacy_connection.executescript("""
            CREATE TABLE upload_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_id TEXT,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                file_path TEXT NOT NULL,
                channel_id TEXT,
                privacy TEXT NOT NULL DEFAULT 'private',
                status TEXT NOT NULL DEFAULT 'queued',
                progress REAL DEFAULT 0,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE queue_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_file TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                category_id TEXT DEFAULT '22',
                privacy TEXT NOT NULL DEFAULT 'private',
                tags TEXT DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'queued',
                result TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            INSERT INTO queue_jobs (
                video_file, title, description, category_id,
                privacy, tags, status, created_at, updated_at
            )
            VALUES (
                'legacy.mp4', 'Legacy database record', '',
                '22', 'private', '[]', 'queued',
                '2026-01-01T00:00:00+00:00',
                '2026-01-01T00:00:00+00:00'
            );
        """)
        legacy_connection.commit()
        legacy_connection.close()

        live_database.restore_database(legacy_path)

        restored = live_database.get_all_queue_jobs()
        assert len(restored) == 1
        assert restored[0]["title"] == "Legacy database record"

        with live_database.connect() as connection:
            queue_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(queue_jobs)"
                ).fetchall()
            }
            history_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(upload_history)"
                ).fetchall()
            }

        assert {
            "owner_id",
            "lease_expires_at",
            "resumable_session_uri",
            "upload_file_size",
            "uploaded_bytes",
            "file_signature",
        }.issubset(queue_columns)
        assert "queue_job_id" in history_columns


if __name__ == "__main__":
    test_database_backup_is_consistent_and_non_destructive()
    test_database_backup_never_overwrites_a_racing_destination()
    test_restore_validates_backup_and_creates_safety_copy()
    test_restore_rejects_invalid_database_without_changing_live_data()
    test_restore_migrates_legacy_database_schema()
    print("PASS: SQLite backup and restore are validated, safe, and non-destructive.")
