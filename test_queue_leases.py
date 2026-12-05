import os

from app.database.database import Database


TEST_DB = "test_queue_leases.db"

for suffix in ("", "-wal", "-shm"):
    path = TEST_DB + suffix
    if os.path.exists(path):
        os.remove(path)


def run_tests():

    print("Initializing test database...")

    db = Database(db_path=TEST_DB)

    job_id = db.create_queue_job(
        video_file="test_video.mp4",
        title="Queue Lease Test",
        privacy="private"
    )

    print("PASS: Queue job created.")

    owner_a = "manager-A"
    owner_b = "manager-B"

    # Manager A claims the job.
    claimed_a = db.claim_queue_job(
        job_id,
        owner_a,
        lease_seconds=120
    )

    assert claimed_a is True
    print("PASS: Manager A claimed the job.")

    # Manager B cannot claim an active job.
    claimed_b = db.claim_queue_job(
        job_id,
        owner_b,
        lease_seconds=120
    )

    assert claimed_b is False
    print("PASS: Manager B cannot claim an active job.")

    # Manager A renews its lease.
    renewed = db.renew_queue_job_lease(
        job_id,
        owner_a,
        lease_seconds=120
    )

    assert renewed is True
    print("PASS: Manager A renewed its lease.")

    # Simulate lease expiration.
    with db.connect() as connection:
        connection.execute("""
            UPDATE queue_jobs
            SET lease_expires_at = '2000-01-01T00:00:00+00:00'
            WHERE id = ?
        """, (job_id,))

    recovered = db.recover_expired_queue_jobs()

    assert recovered == 1

    job = db.get_queue_job(job_id)

    assert job["status"] == "interrupted"
    assert job["owner_id"] is None
    assert job["lease_expires_at"] is None

    print("PASS: Expired lease recovered safely.")

    # Explicitly retry the interrupted job.
    db.update_queue_job(
        job_id,
        status="queued"
    )

    job = db.get_queue_job(job_id)

    assert job["status"] == "queued"

    print("PASS: Interrupted job returned to the queue.")

    # Manager B can now claim the retried job.
    claimed_b = db.claim_queue_job(
        job_id,
        owner_b,
        lease_seconds=120
    )

    assert claimed_b is True

    job = db.get_queue_job(job_id)

    assert job["owner_id"] == owner_b
    assert job["status"] == "uploading"

    print("PASS: Manager B claimed the retried job.")

    # Complete the job.
    db.update_queue_job(
        job_id,
        status="completed",
        result={"test": True}
    )

    job = db.get_queue_job(job_id)

    assert job["status"] == "completed"
    assert job["owner_id"] is None
    assert job["lease_expires_at"] is None

    print("PASS: Completed job released its lease.")

    print("\nALL QUEUE LEASE TESTS PASSED")


if __name__ == "__main__":
    run_tests()