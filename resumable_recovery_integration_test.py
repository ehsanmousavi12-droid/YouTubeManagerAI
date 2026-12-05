
import os
import tempfile

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import (
    ResumableYouTubeUploader
)


OWNER = "test-worker"
SESSION_URL = "https://upload.example.test/session/123"


class FakeResponse:

    def __init__(self, status_code, headers=None, result=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._result = result or {}
        self.text = "Simulated response"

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


def setup_job(temp):
    db = Database(os.path.join(temp, "test.db"))

    video_path = os.path.join(temp, "video.mp4")

    with open(video_path, "wb") as video:
        video.write(b"A" * 100)

    created = db.create_queue_job_with_history(
        video_file=video_path,
        title="Resumable Recovery Test",
        description="Test only",
        category_id="22",
        privacy="private",
        tags=[],
        channel_id="TEST_CHANNEL"
    )

    job_id = created["job_id"]

    assert db.claim_queue_job(job_id, OWNER)

    store = UploadSessionStore(database=db)

    return db, store, job_id, video_path


def make_uploader(store, http):
    return ResumableYouTubeUploader(
        session_store=store,
        http_session=http
    )


def test_saved_result_recovery():
    with tempfile.TemporaryDirectory() as temp:
        db, store, job_id, video_path = setup_job(temp)

        store.save_completed_result(
            job_id,
            {"id": "RECOVERED_VIDEO_ID"},
            owner_id=OWNER
        )

        http = FakeHTTP([])
        uploader = make_uploader(store, http)

        result = uploader.upload(
            job_id=job_id,
            video_file=video_path,
            title="Recovery Test",
            owner_id=OWNER
        )

        assert result["id"] == "RECOVERED_VIDEO_ID"
        assert len(http.calls) == 0

        saved = store.get_session(job_id)

        assert saved["result"]["id"] == "RECOVERED_VIDEO_ID"
        assert saved["resumable_session_uri"] is None

        print("PASS: Saved result recovered without HTTP upload")
        print("PASS: Completed result retained after session cleanup")


def test_resume_existing_session():
    with tempfile.TemporaryDirectory() as temp:
        db, store, job_id, video_path = setup_job(temp)

        store.save_session(
            job_id,
            SESSION_URL,
            video_path,
            owner_id=OWNER
        )

        http = FakeHTTP([
            FakeResponse(308, headers={"Range": "bytes=0-49"}),
            FakeResponse(201, result={"id": "RESUMED_VIDEO_ID"})
        ])

        uploader = make_uploader(store, http)
        progress = []

        result = uploader.upload(
            job_id=job_id,
            video_file=video_path,
            title="Resume Test",
            owner_id=OWNER,
            progress_callback=progress.append
        )

        assert result["id"] == "RESUMED_VIDEO_ID"
        assert len(http.calls) == 2

        second_request = http.calls[1][2]

        assert second_request["headers"]["Content-Range"] == (
            "bytes 50-99/100"
        )
        assert second_request["data"] == b"A" * 50

        saved = store.get_session(job_id)

        assert saved["result"]["id"] == "RESUMED_VIDEO_ID"
        assert saved["resumable_session_uri"] is None
        assert progress[-1] == 100

        print("PASS: Existing resumable session reused")
        print("PASS: Upload resumed from server byte offset")
        print("PASS: Completed result saved before session cleared")


def test_modified_file_rejected():
    with tempfile.TemporaryDirectory() as temp:
        db, store, job_id, video_path = setup_job(temp)

        store.save_session(
            job_id,
            SESSION_URL,
            video_path,
            owner_id=OWNER
        )

        with open(video_path, "wb") as video:
            video.write(b"B" * 100)

        http = FakeHTTP([])
        uploader = make_uploader(store, http)

        try:
            uploader.upload(
                job_id=job_id,
                video_file=video_path,
                title="Modified File Test",
                owner_id=OWNER
            )
        except RuntimeError as error:
            assert "file has changed" in str(error).lower()
        else:
            raise AssertionError("Modified video file was accepted")

        assert len(http.calls) == 0

        saved = store.get_session(job_id)

        assert saved["resumable_session_uri"] == SESSION_URL

        print("PASS: Modified video file rejected")
        print("PASS: Existing session preserved for review")
        print("PASS: No HTTP request sent")


def test_expired_session_preserved():
    with tempfile.TemporaryDirectory() as temp:
        db, store, job_id, video_path = setup_job(temp)

        store.save_session(
            job_id,
            SESSION_URL,
            video_path,
            owner_id=OWNER
        )

        http = FakeHTTP([FakeResponse(404)])
        uploader = make_uploader(store, http)

        try:
            uploader.upload(
                job_id=job_id,
                video_file=video_path,
                title="Expired Session Test",
                owner_id=OWNER
            )
        except RuntimeError as error:
            assert "expired" in str(error).lower()
            assert "manual review" in str(error).lower()
        else:
            raise AssertionError("Expired session was not rejected")

        assert len(http.calls) == 1

        saved = store.get_session(job_id)

        assert saved["resumable_session_uri"] == SESSION_URL
        assert saved["result"] is None

        print("PASS: Expired session detected")
        print("PASS: Manual review required")
        print("PASS: Session preserved; no replacement session created")


def test_result_saved_before_session_clear():
    with tempfile.TemporaryDirectory() as temp:
        db, store, job_id, video_path = setup_job(temp)

        store.save_session(
            job_id,
            SESSION_URL,
            video_path,
            owner_id=OWNER
        )

        original_clear = store.clear_session
        observed = {"result_saved": False}

        def checked_clear(*, job_id, owner_id=None):
            saved = store.get_session(job_id)

            assert saved["result"]["id"] == "DURABLE_VIDEO_ID"
            observed["result_saved"] = True

            return original_clear(
                job_id=job_id,
                owner_id=owner_id
            )

        store.clear_session = checked_clear

        http = FakeHTTP([
            FakeResponse(308),
            FakeResponse(201, result={"id": "DURABLE_VIDEO_ID"})
        ])

        uploader = make_uploader(store, http)

        result = uploader.upload(
            job_id=job_id,
            video_file=video_path,
            title="Durable Result Test",
            owner_id=OWNER
        )

        assert result["id"] == "DURABLE_VIDEO_ID"
        assert observed["result_saved"] is True

        saved = store.get_session(job_id)

        assert saved["result"]["id"] == "DURABLE_VIDEO_ID"
        assert saved["resumable_session_uri"] is None

        print("PASS: Result persisted before session cleanup")
        print("PASS: Completed result remains recoverable")


def run_tests():
    test_saved_result_recovery()
    test_resume_existing_session()
    test_modified_file_rejected()
    test_expired_session_preserved()
    test_result_saved_before_session_clear()

    print("")
    print("ALL RESUMABLE RECOVERY TESTS PASSED")


if __name__ == "__main__":
    run_tests()
