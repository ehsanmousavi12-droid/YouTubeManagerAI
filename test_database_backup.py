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


if __name__ == "__main__":
    test_database_backup_is_consistent_and_non_destructive()
    test_database_backup_never_overwrites_a_racing_destination()
    print("PASS: SQLite backup is consistent, non-destructive, and race-safe.")
