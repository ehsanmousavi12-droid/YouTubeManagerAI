from app.core.upload_service import UploadService
from app.database.database import Database


class FakeUploader:

    def __init__(self, should_fail=False):
        self.should_fail = should_fail

    def get_channel(self):
        return {
            "id": "TEST_CHANNEL_ID",
            "name": "Test Channel"
        }


class FakeResumableUploader:

    def __init__(self, should_fail=False):
        self.should_fail = should_fail

    def upload(
        self,
        job_id,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        progress_callback=None,
        owner_id=None
    ):
        if self.should_fail:
            raise RuntimeError("Simulated YouTube upload failure")

        if progress_callback:
            progress_callback(25)
            progress_callback(75)

        return {
            "video_id": "TEST_VIDEO_ID",
            "title": title,
            "privacy": privacy,
            "status": "uploaded"
        }


def test_success(database):

    print("\nTEST 1: Successful upload")

    service = UploadService(
        uploader=FakeUploader(),
        database=database,
        resumable_uploader=FakeResumableUploader()
    )

    progress_updates = []

    result = service.upload(
        video_file="test_video.mp4",
        title="Successful Upload Test",
        privacy="private",
        progress_callback=progress_updates.append
    )

    record = database.get_upload(result["upload_id"])

    assert record["status"] == "completed"
    assert record["progress"] == 100
    assert record["video_id"] == "TEST_VIDEO_ID"
    assert record["channel_id"] == "TEST_CHANNEL_ID"
    assert progress_updates == [25, 75]

    print("PASS: Successful upload recorded correctly")


def test_failure(database):

    print("\nTEST 2: Failed upload")

    service = UploadService(
        uploader=FakeUploader(should_fail=True),
        database=database,
        resumable_uploader=FakeResumableUploader(should_fail=True)
    )

    try:
        service.upload(
            video_file="test_video.mp4",
            title="Failed Upload Test",
            privacy="private"
        )

    except RuntimeError as error:
        print("Expected error:", error)

    else:
        raise AssertionError("Expected upload failure did not occur")

    records = database.get_all_uploads()

    record = next(
        item for item in records
        if item["title"] == "Failed Upload Test"
    )

    assert record["status"] == "failed"
    assert record["error"] == "Simulated YouTube upload failure"

    print("PASS: Failed upload recorded correctly")
    print("DATABASE STATUS:", record["status"])
    print("DATABASE ERROR:", record["error"])


def test_prequeued_history_gets_channel_id(database):

    print("\nTEST 3: Pre-queued history receives channel ID")

    created = database.create_queue_job_with_history(
        video_file="queued_video.mp4",
        title="Queue UI Channel Test",
        privacy="private"
    )
    job_id = created["job_id"]
    upload_id = created["upload_id"]
    owner_id = "queue-ui-test-owner"

    assert database.get_upload(upload_id)["channel_id"] is None
    assert database.claim_queue_job(job_id, owner_id)

    service = UploadService(
        uploader=FakeUploader(),
        database=database,
        resumable_uploader=FakeResumableUploader()
    )

    result = service.upload(
        video_file="queued_video.mp4",
        title="Queue UI Channel Test",
        privacy="private",
        job_id=job_id,
        owner_id=owner_id
    )

    record = database.get_upload(upload_id)

    assert result["video_id"] == "TEST_VIDEO_ID"
    assert record["channel_id"] == "TEST_CHANNEL_ID"
    assert record["status"] == "completed"

    database.complete_queue_job(
        job_id=job_id,
        owner_id=owner_id,
        result=result
    )

    print("PASS: Queue-created history receives the authorized channel ID")


def main():

    database = Database(
        db_path="test_upload_service.db"
    )

    test_success(database)
    test_failure(database)
    test_prequeued_history_gets_channel_id(database)

    print("\nALL UPLOAD SERVICE TESTS PASSED")


if __name__ == "__main__":
    main()
