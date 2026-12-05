
import os
import tempfile

from app.database.database import Database
from app.core.upload_service import UploadService


CHANNEL_ID = "TEST_CHANNEL_ID"


class FakeYouTubeUploader:

    def get_channel(self):
        return {
            "id": CHANNEL_ID,
            "title": "Test Channel"
        }


class FakeResumableUploader:

    def __init__(self, result=None, error=None, callback=None):
        self.result = result
        self.error = error
        self.callback = callback

    def upload(
        self,
        job_id,
        video_file,
        title,
        description,
        category_id,
        privacy,
        tags,
        progress_callback,
        owner_id
    ):
        if self.callback:
            self.callback(job_id, owner_id)

        if progress_callback:
            progress_callback(50)

        if self.error:
            raise self.error

        return self.result


def create_test_job(db, title):
    created = db.create_queue_job_with_history(
        video_file="TEST_ONLY_NOT_UPLOADED.mp4",
        title=title,
        description="Integration test",
        category_id="22",
        privacy="private",
        tags=[],
        channel_id=CHANNEL_ID
    )

    job_id = created["job_id"]
    upload_id = created["upload_id"]

    assert db.claim_queue_job(job_id, "test-worker") is True

    return job_id, upload_id


def test_successful_upload():
    with tempfile.TemporaryDirectory() as temp:
        db = Database(os.path.join(temp, "success.db"))

        job_id, upload_id = create_test_job(
            db,
            "Successful Upload Test"
        )

        fake_resumable = FakeResumableUploader(
            result={"id": "TEST_VIDEO_SUCCESS"}
        )

        service = UploadService(
            uploader=FakeYouTubeUploader(),
            database=db,
            resumable_uploader=fake_resumable
        )

        progress = []

        result = service.upload(
            video_file="TEST_ONLY_NOT_UPLOADED.mp4",
            title="Successful Upload Test",
            job_id=job_id,
            owner_id="test-worker",
            progress_callback=progress.append
        )

        history = db.get_upload(upload_id)

        assert result["video_id"] == "TEST_VIDEO_SUCCESS"
        assert result["upload_id"] == upload_id
        assert result["channel_id"] == CHANNEL_ID
        assert result["job_id"] == job_id

        assert history["status"] == "completed"
        assert history["progress"] == 100
        assert history["video_id"] == "TEST_VIDEO_SUCCESS"

        assert progress == [50]

        print("PASS: Successful upload result processed")
        print("PASS: Upload history marked completed")
        print("PASS: Upload metadata returned correctly")
        print("PASS: Progress callback received updates")


def test_failed_upload():
    with tempfile.TemporaryDirectory() as temp:
        db = Database(os.path.join(temp, "failure.db"))

        job_id, upload_id = create_test_job(
            db,
            "Failed Upload Test"
        )

        fake_resumable = FakeResumableUploader(
            error=RuntimeError("SIMULATED_UPLOAD_FAILURE")
        )

        service = UploadService(
            uploader=FakeYouTubeUploader(),
            database=db,
            resumable_uploader=fake_resumable
        )

        try:
            service.upload(
                video_file="TEST_ONLY_NOT_UPLOADED.mp4",
                title="Failed Upload Test",
                job_id=job_id,
                owner_id="test-worker"
            )
        except RuntimeError as error:
            assert str(error) == "SIMULATED_UPLOAD_FAILURE"
        else:
            raise AssertionError("Expected upload failure")

        history = db.get_upload(upload_id)

        assert history["status"] == "failed"
        assert "SIMULATED_UPLOAD_FAILURE" in history["error"]

        queue_job = db.get_queue_job(job_id)

        assert queue_job["status"] == "uploading"
        assert queue_job["owner_id"] == "test-worker"

        print("PASS: Upload exception propagated")
        print("PASS: Upload history marked failed")
        print("PASS: Queue ownership remained unchanged")


def test_lost_ownership():
    with tempfile.TemporaryDirectory() as temp:
        db = Database(os.path.join(temp, "ownership.db"))

        job_id, upload_id = create_test_job(
            db,
            "Ownership Loss Test"
        )

        def replace_worker(current_job_id, current_owner_id):
            with db.connect() as connection:
                connection.execute("""
                    UPDATE queue_jobs
                    SET owner_id = ?
                    WHERE id = ?
                    AND owner_id = ?
                """, (
                    "replacement-worker",
                    current_job_id,
                    current_owner_id
                ))

        fake_resumable = FakeResumableUploader(
            error=RuntimeError("SIMULATED_OWNERSHIP_TEST_FAILURE"),
            callback=replace_worker
        )

        service = UploadService(
            uploader=FakeYouTubeUploader(),
            database=db,
            resumable_uploader=fake_resumable
        )

        try:
            service.upload(
                video_file="TEST_ONLY_NOT_UPLOADED.mp4",
                title="Ownership Loss Test",
                job_id=job_id,
                owner_id="test-worker"
            )
        except RuntimeError as error:
            assert str(error) == "SIMULATED_OWNERSHIP_TEST_FAILURE"
        else:
            raise AssertionError("Expected upload failure")

        history = db.get_upload(upload_id)
        queue_job = db.get_queue_job(job_id)

        assert queue_job["status"] == "uploading"
        assert queue_job["owner_id"] == "replacement-worker"

        assert history["status"] == "uploading"

        print("PASS: Original upload exception preserved")
        print("PASS: Replacement worker ownership preserved")
        print("PASS: Old worker did not mark history failed")


def run_tests():
    test_successful_upload()
    test_failed_upload()
    test_lost_ownership()

    print("")
    print("ALL UPLOAD SERVICE INTEGRATION TESTS PASSED")


if __name__ == "__main__":
    run_tests()
