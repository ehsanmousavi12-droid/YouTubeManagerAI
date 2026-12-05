
import os
from datetime import datetime, timedelta, timezone

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.persistent_upload_queue import PersistentUploadQueue


TEST_DB = "test_interruption_recovery.db"
TEST_VIDEO = "test_interruption_recovery.mp4"

SESSION_URI = (
    "https://upload.youtube.test/session/interruption"
)


def clean_old_files():

    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    if os.path.exists(TEST_VIDEO):
        os.remove(TEST_VIDEO)


def run_test():

    clean_old_files()

    try:

        # Create a test video.
        with open(TEST_VIDEO, "wb") as file:
            file.write(b"INTERRUPTION_RECOVERY_TEST_VIDEO")

        database = Database(db_path=TEST_DB)
        store = UploadSessionStore(database=database)

        queue = PersistentUploadQueue(
            database=database
        )

        job_id = database.create_queue_job(
            video_file=os.path.abspath(TEST_VIDEO),
            title="Interruption Recovery Test",
            privacy="private"
        )

        # Simulate a queue worker claiming the job.
        owner_id = "interruption-test-owner"

        claimed = database.claim_queue_job(
            job_id=job_id,
            owner_id=owner_id,
            lease_seconds=120
        )

        assert claimed is True
        print("PASS: Queue job claimed.")

        # Save a resumable session.
        store.save_session(
            job_id=job_id,
            session_uri=SESSION_URI,
            file_path=TEST_VIDEO,
            owner_id=owner_id
        )

        # Simulate YouTube having accepted some bytes.
        store.update_progress(
            job_id=job_id,
            uploaded_bytes=12,
            owner_id=owner_id
        )

        print("PASS: Resumable session and progress saved.")

        # Simulate application termination by expiring the lease.
        expired_time = (
            datetime.now(timezone.utc)
            - timedelta(minutes=5)
        ).isoformat()

        with database.connect() as db:
            db.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
            """, (expired_time, job_id))

        # Recover jobs whose leases have expired.
        recovered_count = queue.recover_expired_jobs()

        assert recovered_count == 1
        print("PASS: Expired queue job recovered.")

        recovered_job = database.get_queue_job(job_id)

        assert recovered_job["status"] == "interrupted"
        assert recovered_job["owner_id"] is None
        assert recovered_job["lease_expires_at"] is None

        print("PASS: Job marked interrupted.")
        print("PASS: Previous worker ownership cleared.")

        # The resumable session must survive interruption.
        recovered_session = store.get_session(job_id)

        assert (
            recovered_session["resumable_session_uri"]
            == SESSION_URI
        )

        assert recovered_session["uploaded_bytes"] == 12

        assert store.verify_file(job_id) is True

        print("PASS: Resumable session preserved.")
        print("PASS: Accepted-byte position preserved.")
        print("PASS: Original video still verified.")

        # Retry the interrupted job.
        retried_job = queue.retry_failed_job(job_id)

        assert retried_job["status"] == "queued"

        print("PASS: Interrupted job can be retried.")

        # Retrying must not erase the saved upload session.
        retry_session = store.get_session(job_id)

        assert retry_session["resumable_session_uri"] == SESSION_URI
        assert retry_session["uploaded_bytes"] == 12
        assert store.verify_file(job_id) is True

        print("PASS: Session preserved after retry.")
        print("PASS: Upload progress preserved after retry.")

        print("\nINTERRUPTION RECOVERY TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
