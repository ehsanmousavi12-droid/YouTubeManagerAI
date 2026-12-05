
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.database.database import Database


TEST_DB = "test_concurrent_queue_workers.db"


def clean_old_files():

    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)


def run_test():

    clean_old_files()

    database_a = Database(db_path=TEST_DB)
    database_b = Database(db_path=TEST_DB)

    job_id = database_a.create_queue_job(
        video_file="concurrent_test_video.mp4",
        title="Concurrent Worker Ownership Test",
        privacy="private"
    )

    print("PASS: Test queue job created.")

    owner_a = "concurrent-worker-A"
    owner_b = "concurrent-worker-B"

    # Both workers wait here, then attempt to claim
    # the same job concurrently.
    barrier = Barrier(2)

    def attempt_claim(database, owner_id):

        barrier.wait()

        return database.claim_queue_job(
            job_id=job_id,
            owner_id=owner_id,
            lease_seconds=120
        )

    with ThreadPoolExecutor(max_workers=2) as executor:

        future_a = executor.submit(
            attempt_claim,
            database_a,
            owner_a
        )

        future_b = executor.submit(
            attempt_claim,
            database_b,
            owner_b
        )

        claimed_a = future_a.result()
        claimed_b = future_b.result()

    # Exactly one worker must acquire ownership.
    assert claimed_a != claimed_b, (
        "Concurrency failure: both workers had the same result."
    )

    print("PASS: Exactly one worker acquired the job.")

    job = database_a.get_queue_job(job_id)

    assert job["status"] == "uploading"
    assert job["owner_id"] in (owner_a, owner_b)
    assert job["lease_expires_at"] is not None

    winning_owner = job["owner_id"]

    losing_owner = (
        owner_b if winning_owner == owner_a else owner_a
    )

    print("Winning worker:", winning_owner)
    print("Rejected worker:", losing_owner)

    print("PASS: Database contains the correct owner.")

    # The losing worker must not be able to claim
    # the job again while the lease remains active.
    loser_database = (
        database_b if losing_owner == owner_b else database_a
    )

    second_claim = loser_database.claim_queue_job(
        job_id=job_id,
        owner_id=losing_owner,
        lease_seconds=120
    )

    assert second_claim is False

    print("PASS: Losing worker cannot claim the active job.")

    # The losing worker must not be able to renew
    # the winning worker's lease.
    wrong_renewal = loser_database.renew_queue_job_lease(
        job_id=job_id,
        owner_id=losing_owner,
        lease_seconds=120
    )

    assert wrong_renewal is False

    print("PASS: Losing worker cannot renew another owner's lease.")

    # The actual owner must still be able to renew.
    winner_database = (
        database_a if winning_owner == owner_a else database_b
    )

    correct_renewal = winner_database.renew_queue_job_lease(
        job_id=job_id,
        owner_id=winning_owner,
        lease_seconds=120
    )

    assert correct_renewal is True

    print("PASS: Winning worker can renew its own lease.")

    # Confirm ownership remains unchanged.
    final_job = database_a.get_queue_job(job_id)

    assert final_job["status"] == "uploading"
    assert final_job["owner_id"] == winning_owner
    assert final_job["lease_expires_at"] is not None

    print("PASS: Job ownership remained consistent.")

    print("\nCONCURRENT QUEUE WORKER TEST PASSED")


if __name__ == "__main__":
    run_test()
