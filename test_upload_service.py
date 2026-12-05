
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

    def upload_video(self, **kwargs):

        if self.should_fail:
            raise RuntimeError("Simulated YouTube upload failure")

        callback = kwargs.get("progress_callback")

        if callback:
            callback(25)
            callback(75)

        return {
            "video_id": "TEST_VIDEO_ID",
            "title": kwargs["title"],
            "privacy": kwargs["privacy"],
            "status": "uploaded"
        }


def test_success(database):

    print("\nTEST 1: Successful upload")

    service = UploadService(
        uploader=FakeUploader(),
        database=database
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
    assert progress_updates == [25, 75]

    print("PASS: Successful upload recorded correctly")


def test_failure(database):

    print("\nTEST 2: Failed upload")

    service = UploadService(
        uploader=FakeUploader(should_fail=True),
        database=database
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


def main():

    database = Database(
        db_path="test_upload_service.db"
    )

    test_success(database)
    test_failure(database)

    print("\nALL UPLOAD SERVICE TESTS PASSED")


if __name__ == "__main__":
    main()
