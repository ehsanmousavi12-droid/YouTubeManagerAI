
import os
import tempfile

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.persistent_upload_queue import PersistentUploadQueue
from app.core.upload_service import UploadService
from app.core.resumable_youtube_uploader import (
    ResumableYouTubeUploader
)


CHANNEL_ID = "TEST_CHANNEL_ID"
SESSION_URL = "https://upload.example.test/session/full-pipeline"


class FakeResponse:

    def __init__(self, status_code, headers=None, result=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._result = result or {}
        self.text = "Simulated YouTube response"

    def json(self):
        return self._result


class FakeHTTP:

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))

        if not self.responses:
            raise AssertionError("Unexpected HTTP POST")

        return self.responses.pop(0)

    def put(self, url, **kwargs):
        self.calls.append(("put", url, kwargs))

        if not self.responses:
            raise AssertionError("Unexpected HTTP PUT")

        return self.responses.pop(0)


class FakeYouTubeUploader:

    def get_channel(self):
        return {
            "id": CHANNEL_ID,
            "title": "Test Channel"
        }


def create_pipeline(temp, http):
    db = Database(os.path.join(temp, "pipeline.db"))

    video_path = os.path.join(temp, "pipeline_video.mp4")

    with open(video_path, "wb") as video:
        video.write(b"TEST_VIDEO_DATA_" * 10)

    store = UploadSessionStore(database=db)

    resumable = ResumableYouTubeUploader(
        session_store=store,
        http_session=http
    )

    service = UploadService(
        uploader=FakeYouTubeUploader(),
        database=db,
        resumable_uploader=resumable
    )

    queue = PersistentUploadQueue(
        upload_service=service,
        database=db,
        lease_seconds=15,
        heartbeat_interval=5
    )

    return db, queue, video_path


def test_complete_successful_pipeline():
    with tempfile.TemporaryDirectory() as temp:
        http = FakeHTTP([
            FakeResponse(
                200,
                headers={"Location": SESSION_URL}
            ),
            FakeResponse(
                308,
                headers={}
            ),
            FakeResponse(
                201,
                result={"id": "FULL_PIPELINE_VIDEO_ID"}
            )
        ])

        db, queue, video_path = create_pipeline(temp, http)

        job_id = queue.add_to_queue(
            video_file=video_path,
            title="Full Pipeline Success Test",
            description="Integration test",
            category_id="22",
            privacy="private",
            tags=["test"]
        )

        progress = []

        result = queue.process_job(
            job_id,
            progress_callback=progress.append
        )

        job = db.get_queue_job(job_id)
        history = db.get_upload_for_queue_job(job_id)

        assert result["video_id"] == "FULL_PIPELINE_VIDEO_ID"
        assert result["job_id"] == job_id
        assert result["channel_id"] == CHANNEL_ID

        assert job["status"] == "completed"
        assert job["owner_id"] is None
        assert job["lease_expires_at"] is None
        assert job["result"]["id"] == "FULL_PIPELINE_VIDEO_ID"

        assert history is not None
        assert history["status"] == "completed"
        assert history["progress"] == 100
        assert history["video_id"] == "FULL_PIPELINE_VIDEO_ID"

        assert len(http.calls) == 3
        assert http.calls[0][0] == "post"
        assert http.calls[1][0] == "put"
        assert http.calls[2][0] == "put"

        assert progress[-1] == 100

        print("PASS: Queue job claimed and processed")
        print("PASS: Resumable session created")
        print("PASS: Mocked upload completed")
        print("PASS: Upload history marked completed")
        print("PASS: Queue job marked completed")
        print("PASS: Completed result saved in queue")
        print("PASS: Worker ownership and lease cleared")
        print("PASS: Progress callback reached 100%")


def test_complete_failed_pipeline():
    with tempfile.TemporaryDirectory() as temp:
        http = FakeHTTP([
            FakeResponse(
                500,
                result={}
            )
        ])

        db, queue, video_path = create_pipeline(temp, http)

        job_id = queue.add_to_queue(
            video_file=video_path,
            title="Full Pipeline Failure Test",
            description="Integration test",
            category_id="22",
            privacy="private",
            tags=["test"]
        )

        try:
            queue.process_job(job_id)
        except RuntimeError as error:
            assert "Could not start upload session" in str(error)
        else:
            raise AssertionError(
                "Expected the full pipeline to fail"
            )

        job = db.get_queue_job(job_id)
        history = db.get_upload_for_queue_job(job_id)

        assert job["status"] == "failed"
        assert job["owner_id"] is None
        assert job["lease_expires_at"] is None

        assert history is not None
        assert history["status"] == "failed"

        assert "HTTP 500" in job["error"]
        assert "HTTP 500" in history["error"]

        assert len(http.calls) == 1
        assert http.calls[0][0] == "post"

        print("PASS: Upload failure propagated through pipeline")
        print("PASS: Upload history marked failed")
        print("PASS: Queue job marked failed")
        print("PASS: Failure reason synchronized")
        print("PASS: Worker ownership and lease cleared")


def run_tests():
    test_complete_successful_pipeline()
    test_complete_failed_pipeline()

    print("")
    print("ALL FULL PIPELINE INTEGRATION TESTS PASSED")


if __name__ == "__main__":
    run_tests()
