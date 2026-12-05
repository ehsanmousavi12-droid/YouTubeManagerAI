import os

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_resumable_uploader.db"
TEST_VIDEO = "test_resumable_video.mp4"


class FakeResponse:

    def __init__(self, status_code, headers=None, data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.data = data or {}
        self.text = str(self.data)

    def json(self):
        return self.data


class FakeHTTP:

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return self.responses.pop(0)


def clean_old_files():

    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    if os.path.exists(TEST_VIDEO):
        os.remove(TEST_VIDEO)


def test_new_upload():

    print("\nTEST 1: New resumable upload")

    db = Database(db_path=TEST_DB)
    store = UploadSessionStore(database=db)

    job_id = db.create_queue_job(
        video_file=os.path.abspath(TEST_VIDEO),
        title="New Upload Test",
        owner_id=owner_id
    )

    owner_id = "new-upload-test-owner"
    assert db.claim_queue_job(job_id, owner_id)

    fake_http = FakeHTTP([
        FakeResponse(
            200,
            headers={
                "Location": (
                    "https://upload.youtube.test/session/new"
                )
            }
        ),
        FakeResponse(308),
        FakeResponse(
            201,
            data={"id": "TEST_VIDEO_001"}
        )
    ])

    uploader = ResumableYouTubeUploader(
        session_store=store,
        http_session=fake_http
    )

    result = uploader.upload(
        job_id=job_id,
        video_file=TEST_VIDEO,
        title="New Upload Test"
    )

    assert result["id"] == "TEST_VIDEO_001"
    assert len(fake_http.calls) == 3
    assert fake_http.calls[0][0] == "POST"
    assert fake_http.calls[1][0] == "PUT"
    assert fake_http.calls[2][0] == "PUT"

    session = store.get_session(job_id)

    assert session["resumable_session_uri"] is None

    print("PASS: Session created.")
    print("PASS: Upload completed.")
    print("PASS: Session cleared.")


def test_resume_upload():

    print("\nTEST 2: Resume existing upload")

    db = Database(db_path=TEST_DB)
    store = UploadSessionStore(database=db)

    job_id = db.create_queue_job(
        video_file=os.path.abspath(TEST_VIDEO),
        title="Resume Upload Test",
        owner_id=owner_id
    )

    owner_id = "resume-upload-test-owner"
    assert db.claim_queue_job(job_id, owner_id)

    session_uri = (
        "https://upload.youtube.test/session/resume"
    )

    store.save_session(
        job_id,
        session_uri,
        TEST_VIDEO,
        owner_id=owner_id
    )

    store.update_progress(job_id, 5, owner_id=owner_id)

    fake_http = FakeHTTP([
        FakeResponse(
            308,
            headers={"Range": "bytes=0-4"}
        ),
        FakeResponse(
            201,
            data={"id": "TEST_VIDEO_002"}
        )
    ])

    uploader = ResumableYouTubeUploader(
        session_store=store,
        http_session=fake_http
    )

    result = uploader.upload(
        job_id=job_id,
        video_file=TEST_VIDEO,
        title="Resume Upload Test"
    )

    assert result["id"] == "TEST_VIDEO_002"
    assert len(fake_http.calls) == 2

    assert all(
        call[0] == "PUT"
        for call in fake_http.calls
    )

    upload_headers = fake_http.calls[1][2]["headers"]

    assert upload_headers["Content-Range"].startswith(
        "bytes 5-"
    )

    session = store.get_session(job_id)

    assert session["resumable_session_uri"] is None

    print("PASS: Existing session reused.")
    print("PASS: Server upload position respected.")
    print("PASS: No new upload session created.")
    print("PASS: Resumed upload completed.")


def run_tests():

    clean_old_files()

    try:

        with open(TEST_VIDEO, "wb") as file:
            file.write(b"0123456789ABCDEFGHIJ")

        test_new_upload()
        test_resume_upload()

        print("\nALL RESUMABLE UPLOADER TESTS PASSED")

    finally:

        # Leave SQLite test databases in place.
        # They will be cleaned at the beginning of the next run.
        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_tests()