
import os
import tempfile
from datetime import datetime, timezone, timedelta

from app.database.database import Database


def run_test():
    with tempfile.TemporaryDirectory() as temp:
        db_path = os.path.join(temp, "worker_failure_test.db")
        db = Database(db_path)

        # Test 1: Create a queue job and linked history record
        created = db.create_queue_job_with_history(
            video_file="TEST_ONLY_NOT_UPLOADED.mp4",
            title="Worker Failure Test",
            description="Database test only",
            privacy="private"
        )

        job_id = created["job_id"]
        upload_id = created["upload_id"]

        assert db.claim_queue_job(job_id, "worker-A") is True

        db.update_upload(upload_id, status="uploading")

        print("PASS: Test job created and claimed by worker A")

        # Test 2: Correct worker can fail its job
        assert db.fail_queue_job(
            job_id,
            "worker-A",
            "Simulated upload failure"
        ) is True

        job = db.get_queue_job(job_id)
        history = db.get_upload(upload_id)

        assert job["status"] == "failed"
        assert job["error"] == "Simulated upload failure"
        assert history["status"] == "failed"
        assert history["error"] == "Simulated upload failure"
        assert job["owner_id"] is None
        assert job["lease_expires_at"] is None

        print("PASS: Correct worker marks queue job as failed")
        print("PASS: Linked upload history also marked failed")
        print("PASS: Worker ownership and lease cleared")

        # Test 3: Create another job for the ownership-loss test
        created = db.create_queue_job_with_history(
            video_file="TEST_ONLY_NOT_UPLOADED_2.mp4",
            title="Worker Ownership Loss Test",
            description="Database test only",
            privacy="private"
        )

        second_job_id = created["job_id"]
        second_upload_id = created["upload_id"]

        assert db.claim_queue_job(
            second_job_id,
            "old-worker"
        ) is True

        db.update_upload(
            second_upload_id,
            status="uploading"
        )

        # Simulate the old worker's lease expiring
        expired_time = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
        ).isoformat()

        with db.connect() as connection:
            connection.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
            """, (expired_time, second_job_id))

        # A new worker takes ownership
        assert db.claim_queue_job(
            second_job_id,
            "new-worker"
        ) is True

        print("PASS: New worker takes over expired job")

        # Test 4: Old worker must not be allowed to fail the job
        try:
            db.fail_queue_job(
                second_job_id,
                "old-worker",
                "Failure from old worker"
            )
        except RuntimeError:
            print("PASS: Old worker rejected after losing ownership")
        else:
            raise AssertionError(
                "Old worker incorrectly failed the job"
            )

        job = db.get_queue_job(second_job_id)
        history = db.get_upload(second_upload_id)

        assert job["status"] == "uploading"
        assert job["owner_id"] == "new-worker"
        assert job["lease_expires_at"] is not None
        assert history["status"] == "uploading"

        print("PASS: New worker ownership remains intact")
        print("PASS: Upload history remains unchanged")

        # Verify the current owner can still fail the job
        assert db.fail_queue_job(
            second_job_id,
            "new-worker",
            "Simulated failure from current worker"
        ) is True

        job = db.get_queue_job(second_job_id)
        history = db.get_upload(second_upload_id)

        assert job["status"] == "failed"
        assert history["status"] == "failed"
        assert job["owner_id"] is None
        assert job["lease_expires_at"] is None

        print("PASS: Current worker can still fail the job")
        print("ALL WORKER FAILURE TESTS PASSED")


if __name__ == "__main__":
    run_test()
