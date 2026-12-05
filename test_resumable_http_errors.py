
import os
from unittest.mock import patch

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_http_errors.db"
TEST_VIDEO = "test_http_errors.mp4"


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


def run_test():

    clean_old_files()

    try:

        with open(TEST_VIDEO, "wb") as file:
            file.write(b"0123456789ABCDEFGHIJ")

        database = Database(db_path=TEST_DB)
        store = UploadSessionStore(database=database)

        job_id = database.create_queue_job(
            video_file=os.path.abspath(TEST_VIDEO),
            title="HTTP Error Recovery Test"
        )

        owner_id = "http-errors-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        session_uri = (
            "https://upload.youtube.test/session/http-errors"
        )

        fake_http = FakeHTTP([
            # Create upload session.
            FakeResponse(
                200,
                headers={"Location": session_uri}
            ),

            # Initial position query.
            FakeResponse(308),

            # Server temporarily returns HTTP 503.
            FakeResponse(503),

            # Query confirms no bytes were accepted.
            FakeResponse(308),

            # Retry succeeds.
            FakeResponse(
                201,
                data={"id": "HTTP_TEST_001"}
            )
        ])

        uploader = ResumableYouTubeUploader(
            session_store=store,
            http_session=fake_http
        )

        with patch(
            "app.core.resumable_youtube_uploader.time.sleep",
            return_value=None
        ):

            result = uploader.upload(
                job_id=job_id,
                video_file=TEST_VIDEO,
                title="HTTP Error Recovery Test",
                owner_id=owner_id
            )

        assert result["id"] == "HTTP_TEST_001"

        put_calls = [
            call for call in fake_http.calls
            if call[0] == "PUT"
        ]

        assert len(put_calls) == 4

        original_headers = put_calls[1][2]["headers"]
        retry_headers = put_calls[3][2]["headers"]

        assert (
            original_headers["Content-Range"]
            == retry_headers["Content-Range"]
        )

        session = store.get_session(job_id)

        assert session["resumable_session_uri"] is None

        print("PASS: Upload session created.")
        print("PASS: HTTP 503 detected as temporary.")
        print("PASS: Server position checked.")
        print("PASS: Retry used the correct byte range.")
        print("PASS: Upload completed successfully.")
        print("PASS: Session cleared.")

        print("\nHTTP ERROR RECOVERY TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
