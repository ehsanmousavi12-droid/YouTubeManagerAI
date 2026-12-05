
import os
from datetime import datetime, timezone, timedelta

from app.database.database import Database
from app.core.persistent_upload_queue import PersistentUploadQueue


TEST_DB = "test_persistent_queue.db"


class FakeUploadService:

    def upload(self, video_file, title, **kwargs):

        print("Processing:", title)

        if title == "Failure Test":
            raise RuntimeError("Simulated upload failure")

        return {
            "video_id": "TEST_" + title.replace(" ", "_"),
            "title": title,
            "status": "uploaded"
        }


def main():

    # Start with a clean test database.
    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    database = Database(db_path=TEST_DB)

    queue = PersistentUploadQueue(
        upload_service=FakeUploadService(),
        database=database
    )

    # Add three jobs.
    id1 = queue.add_to_queue(
        "video1.mp4",
        "Success Test 1"
    )

    id2 = queue.add_to_queue(
        "video2.mp4",
        "Failure Test"
    )

    id3 = queue.add_to_queue(
        "video3.mp4",
        "Success Test 2"
    )

    print("\nCREATED JOBS:", id1, id2, id3)

    assert len(queue.get_queue()) == 3

    # Process jobs.
    results = queue.process_queue()

    print("\nFIRST PROCESSING RESULTS:")

    for job in results:
        print(job["id"], job["title"], job["status"])

    assert results[0]["status"] == "completed"
    assert results[1]["status"] == "failed"
    assert results[2]["status"] == "completed"

    # Simulate application restart.
    print("\nSIMULATING APPLICATION RESTART")

    queue = PersistentUploadQueue(
        upload_service=FakeUploadService(),
        database=Database(db_path=TEST_DB)
    )

    restored_jobs = queue.get_queue()

    assert len(restored_jobs) == 3
    assert restored_jobs[0]["status"] == "completed"
    assert restored_jobs[1]["status"] == "failed"
    assert restored_jobs[2]["status"] == "completed"

    print("PASS: Jobs survived restart")

    # Automatic retry is intentionally disabled until the previous
    # YouTube upload has been reconciled, preventing duplicate uploads.
    print("\nTESTING FAILED JOB RETRY SAFETY")

    try:
        queue.retry_failed_job(id2)
    except RuntimeError as error:
        assert "cannot be retried safely" in str(error)
    else:
        raise AssertionError(
            "A failed job was retried without reconciliation."
        )

    retried_job = database.get_queue_job(id2)
    assert retried_job["status"] == "failed"

    print("PASS: Failed job remains blocked pending reconciliation")

    # Simulate a genuinely expired upload lease.
    print("\nTESTING EXPIRED JOB RECOVERY")

    interrupted_id = database.create_queue_job(
        video_file="interrupted.mp4",
        title="Interrupted Test"
    )

    old_time = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    ).isoformat()

    with database.connect() as db:
        db.execute("""
            UPDATE queue_jobs
            SET status = 'uploading',
                owner_id = ?,
                lease_expires_at = ?
            WHERE id = ?
        """, (
            "dead-manager",
            old_time,
            interrupted_id
        ))

    recovery_queue = PersistentUploadQueue(
        upload_service=FakeUploadService(),
        database=Database(db_path=TEST_DB)
    )

    recovered_count = recovery_queue.recover_expired_jobs()

    interrupted_job = database.get_queue_job(interrupted_id)

    assert recovered_count == 1
    assert interrupted_job["status"] == "interrupted"
    assert interrupted_job["owner_id"] is None
    assert interrupted_job["lease_expires_at"] is None

    print("PASS: Expired lease recovered safely")

    print("\nALL PERSISTENT QUEUE TESTS PASSED")


if __name__ == "__main__":
    main()
