
import os
import sqlite3
import tempfile
from datetime import datetime, timezone, timedelta

from app.database.database import Database


def run_test():
    with tempfile.TemporaryDirectory() as temp:
        db_path = os.path.join(temp, "history_test.db")
        db = Database(db_path)

        # Test 1: Atomic creation and record linking
        created = db.create_queue_job_with_history(
            video_file="TEST_ONLY_NOT_UPLOADED.mp4",
            title="History Integration Test",
            description="Test only",
            privacy="private",
            channel_id="TEST_CHANNEL"
        )

        job_id = created["job_id"]
        upload_id = created["upload_id"]

        job = db.get_queue_job(job_id)
        history = db.get_upload(upload_id)
        linked_history = db.get_upload_for_queue_job(job_id)

        assert job is not None
        assert history is not None
        assert linked_history is not None
        assert history["queue_job_id"] == job_id
        assert linked_history["id"] == upload_id
        assert job["status"] == "queued"
        assert history["status"] == "queued"

        print("PASS: Queue and history created together")
        print("PASS: Queue and history records linked")

        # Test 2: Interrupted-job recovery synchronizes history
        assert db.claim_queue_job(job_id, "history-test-worker")
        db.update_upload(upload_id, status="uploading")

        expired_time = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
        ).isoformat()

        with db.connect() as connection:
            connection.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
            """, (expired_time, job_id))

        recovered = db.recover_expired_queue_jobs()

        assert recovered == 1

        job = db.get_queue_job(job_id)
        history = db.get_upload(upload_id)

        assert job["status"] == "interrupted"
        assert job["owner_id"] is None
        assert job["lease_expires_at"] is None
        assert history["status"] == "interrupted"

        print("PASS: Expired queue job recovered")
        print("PASS: Linked history marked interrupted")
        print("PASS: Expired worker ownership cleared")

        # Test 3: Failed history insertion rolls back queue creation
        with db.connect() as connection:
            connection.execute("""
                CREATE TRIGGER reject_test_history
                BEFORE INSERT ON upload_history
                WHEN NEW.title = 'FORCED_ROLLBACK_TEST'
                BEGIN
                    SELECT RAISE(ABORT, 'Intentional test failure');
                END
            """)

        jobs_before = len(db.get_all_queue_jobs())

        try:
            db.create_queue_job_with_history(
                video_file="TEST_ONLY_NOT_UPLOADED.mp4",
                title="FORCED_ROLLBACK_TEST",
                privacy="private"
            )
        except sqlite3.IntegrityError:
            print("PASS: Intentional history insertion failure caught")
        else:
            raise AssertionError(
                "Expected history insertion to fail"
            )

        jobs_after = len(db.get_all_queue_jobs())

        assert jobs_after == jobs_before

        print("PASS: Failed history creation rolled back queue job")

        print("ALL HISTORY INTEGRATION TESTS PASSED")


if __name__ == "__main__":
    run_test()
