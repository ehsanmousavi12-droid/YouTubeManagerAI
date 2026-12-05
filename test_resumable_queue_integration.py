
import os

from app.database.database import Database
from app.core.upload_service import UploadService
from app.core.persistent_upload_queue import PersistentUploadQueue


TEST_DB = "test_resumable_queue_integration.db"


class FakeLegacyUploader:

    def get_channel(self):
        return {
            "id": "TEST_CHANNEL_ID"
        }


class FakeResumableUploader:

    def __init__(self):
        self.received_job_id = None

    def upload(self, job_id, video_file, title, **kwargs):

        self.received_job_id = job_id

        print("Resumable uploader received job:", job_id)
        print("Processing video:", title)

        return {
            "id": "TEST_VIDEO_ID",
            "snippet": {
                "title": title
            }
        }


def main():

    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    database = Database(db_path=TEST_DB)

    fake_resumable = FakeResumableUploader()

    upload_service = UploadService(
        uploader=FakeLegacyUploader(),
        database=database,
        resumable_uploader=fake_resumable
    )

    queue = PersistentUploadQueue(
        upload_service=upload_service,
        database=database
    )

    job_id = queue.add_to_queue(
        video_file="integration_test.mp4",
        title="Resumable Integration Test",
        privacy="private"
    )

    print("\nCreated queue job:", job_id)

    results = queue.process_queue()

    job = database.get_queue_job(job_id)

    print("\nFINAL RESULT")
    print("Queue status:", job["status"])
    print("Returned video ID:", job["result"]["video_id"])
    print("Received job ID:", fake_resumable.received_job_id)

    assert fake_resumable.received_job_id == job_id
    print("PASS: Correct job ID reached resumable uploader")

    assert job["status"] == "completed"
    print("PASS: Queue job completed")

    assert job["result"]["video_id"] == "TEST_VIDEO_ID"
    print("PASS: Video ID saved in queue")

    assert job["result"]["channel_id"] == "TEST_CHANNEL_ID"
    print("PASS: Channel ID saved")

    assert len(results) == 1

    print("\nRESUMABLE QUEUE INTEGRATION TEST PASSED")


if __name__ == "__main__":
    main()
