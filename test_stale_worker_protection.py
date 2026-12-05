
import os
from datetime import datetime, timezone

from app.database.database import Database
from app.core.persistent_upload_queue import PersistentUploadQueue


TEST_DB = "test_stale_worker_protection.db"


class SimulatedUploadService:

    def __init__(self, database, replacement_worker):
        self.database = database
        self.replacement_worker = replacement_worker
        self.replacement_claimed = False

    def upload(self, **kwargs):

        job_id = kwargs["job_id"]

        print("PASS: First worker entered upload operation.")

        # Simulate the first worker's lease expiring
        # while its upload operation is still running.
        expired_time = (
            datetime(2000, 1, 1, tzinfo=timezone.utc)
            .isoformat()
        )

        with self.database.connect() as db:
            db.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
            """, (expired_time, job_id))

        print("PASS: First worker's lease expired.")

        # A second worker takes ownership of the job.
        self.replacement_claimed = (
            self.replacement_worker.database.claim_queue_job(
                job_id=job_id,
                owner_id=self.replacement_worker.owner_id,
                lease_seconds=120
            )
        )

        assert self.replacement_claimed is True

        print("PASS: Second worker acquired the expired job.")

        # The first worker now returns as if its upload
        # operation had completed successfully.
        return {
            "video_id": "STALE_WORKER_TEST_VIDEO_ID",
            "title": "Stale Worker Test"
        }


def clean_old_files():

    for suffix in ("", "-wal", "-shm"):

        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)


def run_test():

    clean_old_files()

    database_a = Database(db_path=TEST_DB)
    database_b = Database(db_path=TEST_DB)

    # Create worker B first so its identity is available
    # to the simulated upload service.
    worker_b = PersistentUploadQueue(
        database=database_b,
        lease_seconds=120,
        heartbeat_interval=30
    )

    fake_service = SimulatedUploadService(
        database=database_a,
        replacement_worker=worker_b
    )

    worker_a = PersistentUploadQueue(
        upload_service=fake_service,
        database=database_a,
        lease_seconds=6,
        heartbeat_interval=2
    )

    job_id = database_a.create_queue_job(
        video_file="stale_worker_test.mp4",
        title="Stale Worker Protection Test",
        privacy="private"
    )

    print("PASS: Test queue job created.")

    job = database_a.get_queue_job(job_id)

    # Run worker A. During its upload operation,
    # worker B will acquire the expired job.
    try:

        worker_a._process_job(job)

    except RuntimeError as error:

        assert "no longer owns the queue job" in str(error)

        print("PASS: First worker detected lost ownership.")

    else:

        raise AssertionError(
            "Stale worker incorrectly completed the job."
        )

    assert fake_service.replacement_claimed is True

    # Verify that worker B still owns the job.
    final_job = database_a.get_queue_job(job_id)

    assert final_job["status"] == "uploading"

    assert final_job["owner_id"] == worker_b.owner_id

    assert final_job["lease_expires_at"] is not None

    print("PASS: Second worker's ownership remains intact.")

    # The stale worker must not save its returned video ID.
    assert final_job["result"] is None

    print("PASS: Stale worker did not overwrite the result.")

    # It must not mark the job failed either.
    assert final_job["error"] is None

    print("PASS: Stale worker did not mark the job failed.")

    print("\nSTALE WORKER PROTECTION TEST PASSED")


if __name__ == "__main__":
    run_test()
