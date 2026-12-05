import os
import tempfile

from app.database.database import Database


def main():
    with tempfile.TemporaryDirectory() as temp_dir:
        database = Database(
            db_path=os.path.join(temp_dir, "queue_history_test.db")
        )

        # A queue-only job must still receive a history record on completion.
        job_id = database.create_queue_job(
            video_file=os.path.join(temp_dir, "legacy_video.mp4"),
            title="Legacy Queue Completion Test",
            description="Queue-only job",
            privacy="private",
        )

        owner_id = "queue-history-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        database.complete_queue_job(
            job_id,
            owner_id,
            {
                "video_id": "TEST_VIDEO_123",
                "channel_id": "TEST_CHANNEL_456",
            },
        )

        history = database.get_upload_for_queue_job(job_id)
        assert history is not None
        assert history["video_id"] == "TEST_VIDEO_123"
        assert history["status"] == "completed"
        assert history["progress"] == 100
        assert history["channel_id"] == "TEST_CHANNEL_456"

        job = database.get_queue_job(job_id)
        assert job["status"] == "completed"
        assert job["progress"] == 100

        # In-progress queue jobs expose progress from their linked history.
        linked = database.create_queue_job_with_history(
            video_file=os.path.join(temp_dir, "active_video.mp4"),
            title="Queue Progress Test",
            privacy="private",
        )
        database.update_upload(linked["upload_id"], progress=42.5)

        active_job = database.get_queue_job(linked["job_id"])
        assert active_job["progress"] == 42.5

        all_jobs = database.get_all_queue_jobs(limit=10)
        progress_by_id = {item["id"]: item["progress"] for item in all_jobs}
        assert progress_by_id[job_id] == 100
        assert progress_by_id[linked["job_id"]] == 42.5

        print("QUEUE HISTORY CONSISTENCY TEST PASSED")
        print("Completed queue-only job created linked history:", history["id"])
        print("Completed progress:", job["progress"])
        print("Active progress:", active_job["progress"])


if __name__ == "__main__":
    main()
