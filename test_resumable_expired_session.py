
import os

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_expired_session.db"
TEST_VIDEO = "test_expired_session.mp4"

SESSION_URI = (
    "https://upload.youtube.test/session/expired"
)


class FakeResponse:

    def __init__(self, status_code, headers=None, data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.data = data or {}
        self.text = str(self.data)

    def json(self):
        return self.data


class FakeHTTP:

    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        raise AssertionError(
            "A new upload session must not be created."
        )

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))

        return FakeResponse(
            404,
            data={"error": "Upload session expired."}
        )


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
            file.write(b"EXPIRED_SESSION_TEST_VIDEO")

        database = Database(db_path=TEST_DB)
        store = UploadSessionStore(database=database)

        job_id = database.create_queue_job(
            video_file=os.path.abspath(TEST_VIDEO),
            title="Expired Session Test",
            privacy="private"
        )

        # Session operations require the current queue-job owner.
        owner_id = "expired-session-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        # Simulate an existing saved upload session.
        store.save_session(
            job_id=job_id,
            session_uri=SESSION_URI,
            file_path=TEST_VIDEO,
            owner_id=owner_id
        )

        fake_http = FakeHTTP()

        uploader = ResumableYouTubeUploader(
            session_store=store,
            http_session=fake_http
        )

        try:

            uploader.upload(
                job_id=job_id,
                video_file=TEST_VIDEO,
                title="Expired Session Test",
                privacy="private",
                owner_id=owner_id
            )

        except RuntimeError as error:

            expected_message = (
                "The YouTube upload session has expired. "
                "Manual review is required."
            )

            assert str(error) == expected_message

            print("PASS: Expired session detected.")
            print("PASS: Expected expiration error raised.")

        else:

            raise AssertionError(
                "Uploader accepted an expired session."
            )

        # Exactly one request: the session-position query.
        assert len(fake_http.calls) == 1

        assert fake_http.calls[0][0] == "PUT"
        print("PASS: Only the existing session was queried.")

        # No replacement upload session may be created.
        post_calls = [
            call for call in fake_http.calls
            if call[0] == "POST"
        ]

        assert len(post_calls) == 0
        print("PASS: No replacement session created.")

        # Preserve the session for manual review.
        saved = store.get_session(job_id)

        assert saved["resumable_session_uri"] == SESSION_URI
        print("PASS: Expired session record preserved.")

        print("\nEXPIRED SESSION TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
