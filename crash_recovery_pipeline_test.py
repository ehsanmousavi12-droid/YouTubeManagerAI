
import os
import tempfile
from datetime import datetime, timedelta, timezone

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.persistent_upload_queue import PersistentUploadQueue
from app.core.upload_service import UploadService
from app.core.resumable_youtube_uploader import (
    ResumableYouTubeUploader
)


CHANNEL_ID = "TEST_CHANNEL_ID"
VIDEO_ID = "CRASH_RECOVERY_VIDEO_ID"
SESSION_URL = "https://upload.example.test/session/crash-recovery"


class SimulatedProcessCrash(BaseException):
    pass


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
    db = Database(os.path.join(temp, "crash_recovery.db"))

    video_path = os.path.join(temp, "crash_recovery_video.mp4")

    with open(video_path, "wb") as video:
        video.write(b"CRASH_RECOVERY_TEST_VIDEO_" * 10)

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

    first_queue = PersistentUploadQueue(
        upload_service=service,
        database=db,
        lease_seconds=15,
        heartbeat_interval=5
    )

    return db, store, service, first_queue, video_path


def test_crash_recovery_without_duplicate_upload():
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
                result={"id": VIDEO_ID}
            )
        ])

        db, store, service, first_queue, video_path = (
            create_pipeline(temp, http)
        )

        job_id = first_queue.add_to_queue(
            video_file=video_path,
            title="Crash Recovery Test",
            description="Simulated process interruption",
            category_id="22",
            privacy="private",
            tags=["test", "recovery"]
        )

        original_update_upload = db.update_upload

        def simulate_crash_before_history_completion(
            upload_id,
            **kwargs
        ):
            if kwargs.get("status") == "completed":
                raise SimulatedProcessCrash(
                    "SIMULATED_PROCESS_CRASH"
                )

            return original_update_upload(
                upload_id,
                **kwargs
            )

        db.update_upload = simulate_crash_before_history_completion

        try:
            first_queue.process_job(job_id)

        except SimulatedProcessCrash as error:
            assert str(error) == "SIMULATED_PROCESS_CRASH"

        else:
            raise AssertionError(
                "The simulated process crash did not occur."
            )

        db.update_upload = original_update_upload

        # Verify that YouTube completion was saved before the crash.
        interrupted_job = db.get_queue_job(job_id)
        interrupted_history = db.get_upload_for_queue_job(job_id)
        saved_session = store.get_session(job_id)

        assert interrupted_job["status"] == "uploading"
        assert interrupted_job["owner_id"] == first_queue.owner_id

        assert interrupted_job["result"]["id"] == VIDEO_ID

        assert interrupted_history is not None
        assert interrupted_history["status"] == "uploading"

        assert saved_session["result"]["id"] == VIDEO_ID
        assert saved_session["resumable_session_uri"] is None

        original_http_call_count = len(http.calls)

        assert original_http_call_count == 3

        print("PASS: YouTube completion result saved before crash")
        print("PASS: Crash occurred before history completion")
        print("PASS: Queue retained the saved YouTube video ID")
        print("PASS: Resumable session cleanup completed")

        # Simulate the old worker's lease expiring.
        expired_at = (
            datetime.now(timezone.utc) - timedelta(seconds=30)
        ).isoformat()

        with db.connect() as connection:
            connection.execute(
                """
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
                """,
                (expired_at, job_id)
            )

        # A new worker takes over the expired job.
        second_queue = PersistentUploadQueue(
            upload_service=service,
            database=db,
            lease_seconds=15,
            heartbeat_interval=5
        )

        stale_job = db.get_queue_job(job_id)

        result = second_queue._process_job(stale_job)

        # Verify the job and history were recovered.
        recovered_job = db.get_queue_job(job_id)
        recovered_history = db.get_upload_for_queue_job(job_id)

        assert result["video_id"] == VIDEO_ID
        assert result["job_id"] == job_id

        assert recovered_job["status"] == "completed"
        assert recovered_job["result"]["id"] == VIDEO_ID
        assert recovered_job["owner_id"] is None
        assert recovered_job["lease_expires_at"] is None

        assert recovered_history["status"] == "completed"
        assert recovered_history["progress"] == 100
        assert recovered_history["video_id"] == VIDEO_ID

        # The second worker must not contact YouTube again.
        assert len(http.calls) == original_http_call_count

        recovered_session = store.get_session(job_id)

        assert recovered_session["result"]["id"] == VIDEO_ID
        assert recovered_session["resumable_session_uri"] is None

        print("PASS: Expired job claimed by replacement worker")
        print("PASS: Saved YouTube result recovered")
        print("PASS: Upload history marked completed")
        print("PASS: Queue job marked completed")
        print("PASS: Worker ownership and lease cleared")
        print("PASS: No additional HTTP requests were sent")
        print("PASS: No duplicate YouTube upload occurred")


def run_tests():
    test_crash_recovery_without_duplicate_upload()

    print("")
    print("ALL CRASH RECOVERY PIPELINE TESTS PASSED")


if __name__ == "__main__":
    run_tests()
