
import os
from unittest.mock import patch

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_retry_exhaustion.db"
TEST_VIDEO = "test_retry_exhaustion.mp4"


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

        if not self.responses:
            raise AssertionError("Unexpected extra HTTP request.")

        response = self.responses.pop(0)

        if isinstance(response, Exception):
            raise response

        return response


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
            title="Retry Exhaustion Test"
        )

        owner_id = "retry-exhaustion-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        session_uri = (
            "https://upload.youtube.test/session/retry-exhaustion"
        )

        responses = [
            FakeResponse(
                200,
                headers={"Location": session_uri}
            ),
            FakeResponse(308)
        ]

        # Six failed upload attempts:
        # one initial attempt plus five retries.
        # The first five failures are followed by recovery queries.
        for attempt in range(6):

            responses.append(FakeResponse(503))

            if attempt < 5:
                responses.append(FakeResponse(308))

        fake_http = FakeHTTP(responses)

        uploader = ResumableYouTubeUploader(
            session_store=store,
            http_session=fake_http
        )

        caught_error = None

        with patch(
            "app.core.resumable_youtube_uploader.time.sleep",
            return_value=None
        ):

            try:
                uploader.upload(
                    job_id=job_id,
                    video_file=TEST_VIDEO,
                    title="Retry Exhaustion Test",
                    owner_id=owner_id
                )

            except RuntimeError as error:
                caught_error = error

        assert caught_error is not None

        assert "maximum retries" in str(caught_error).lower()

        put_calls = [
            call for call in fake_http.calls
            if call[0] == "PUT"
        ]

        # One initial query + six upload attempts
        # + five recovery queries = twelve PUT requests.
        assert len(put_calls) == 12

        saved_session = store.get_session(job_id)

        assert (
            saved_session["resumable_session_uri"]
            == session_uri
        )

        assert saved_session["uploaded_bytes"] == 0

        queue_job = database.get_queue_job(job_id)

        # The uploader does not own queue lifecycle transitions. The
        # persistent queue worker handles failure status after this error.
        assert queue_job["status"] == "uploading"
        assert queue_job["owner_id"] == owner_id

        print("PASS: Maximum retry limit enforced.")
        print("PASS: Six upload attempts made (one plus five retries).")
        print("PASS: Uploader stopped after retry exhaustion.")
        print("PASS: No false completion recorded.")
        print("PASS: Upload session preserved.")
        print("PASS: Server-confirmed progress preserved.")
        print("PASS: Queue ownership remains with the active worker.")

        print("\nRETRY EXHAUSTION TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
