
import os
import tempfile

from app.database.database import Database


def run_test():
    with tempfile.TemporaryDirectory() as temp:
        db_path = os.path.join(temp, "queue_test.db")
        db = Database(db_path)

        job_id = db.create_queue_job(
            video_file="TEST_ONLY_NOT_UPLOADED.mp4",
            title="Queue Integration Test"
        )

        assert db.get_queue_job(job_id)["status"] == "queued"
        print("PASS: Job creation")

        assert db.claim_queue_job(job_id, "worker-A") is True
        print("PASS: First worker claims job")

        assert db.claim_queue_job(job_id, "worker-B") is False
        print("PASS: Second worker rejected")

        assert db.renew_queue_job_lease(job_id, "worker-A") is True
        assert db.renew_queue_job_lease(job_id, "worker-B") is False
        print("PASS: Lease renewal checks ownership")

        try:
            db.complete_queue_job(
                job_id,
                "worker-B",
                {"id": "TEST_VIDEO_ID"}
            )
        except RuntimeError:
            print("PASS: Wrong owner cannot complete job")
        else:
            raise AssertionError(
                "Wrong owner was allowed to complete job"
            )

        assert db.get_queue_job(job_id)["status"] == "uploading"

        db.complete_queue_job(
            job_id,
            "worker-A",
            {"id": "TEST_VIDEO_ID"}
        )

        final = db.get_queue_job(job_id)

        assert final["status"] == "completed"
        assert final["result"]["id"] == "TEST_VIDEO_ID"
        assert final["owner_id"] is None
        assert final["lease_expires_at"] is None

        print("PASS: Correct owner completes job")
        print("PASS: Completion clears worker ownership")
        print("ALL QUEUE DATABASE TESTS PASSED")


if __name__ == "__main__":
    run_test()
