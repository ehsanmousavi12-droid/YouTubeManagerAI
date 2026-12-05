
import os

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_process_restart.db"
TEST_VIDEO = "test_process_restart.mp4"

SESSION_URI = "https://upload.youtube.test/session/restart"


class FakeResponse:

    def __init__(self, status_code, headers=None, data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.data = data or {}
        self.text = str(self.data)

    def json(self):
        return self.data


class FakeHTTP:

    def __init__(self, post_responses=None, put_responses=None):
        self.post_responses = list(post_responses or [])
        self.put_responses = list(put_responses or [])
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.post_responses.pop(0)

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return self.put_responses.pop(0)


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

        # First application instance.
        database1 = Database(db_path=TEST_DB)
        store1 = UploadSessionStore(database=database1)

        job_id = database1.create_queue_job(
            video_file=os.path.abspath(TEST_VIDEO),
            title="Process Restart Recovery Test"
        )

        owner_id = "process-restart-test-owner"
        assert database1.claim_queue_job(job_id, owner_id)

        first_http = FakeHTTP(
            post_responses=[
                FakeResponse(
                    200,
                    headers={"Location": SESSION_URI}
                )
            ]
        )

        first_uploader = ResumableYouTubeUploader(
            session_store=store1,
            http_session=first_http
        )

        metadata = {
            "snippet": {
                "title": "Process Restart Recovery Test",
                "description": "",
                "categoryId": "22",
                "tags": []
            },
            "status": {
                "privacyStatus": "private"
            }
        }

        # Create and persist the session.
        first_uploader._start_session(
            job_id,
            TEST_VIDEO,
            metadata,
            owner_id
        )

        saved_before_restart = store1.get_session(job_id)

        assert (
            saved_before_restart["resumable_session_uri"]
            == SESSION_URI
        )

        assert len(first_http.calls) == 1
        assert first_http.calls[0][0] == "POST"

        print("PASS: First instance created upload session.")
        print("PASS: Session URI saved in SQLite.")

        # Simulate application shutdown.
        # A completely new database connection and uploader
        # are created below.

        # Second application instance.
        database2 = Database(db_path=TEST_DB)
        store2 = UploadSessionStore(database=database2)

        second_http = FakeHTTP(
            put_responses=[
                # YouTube confirms bytes 0-4 were accepted.
                FakeResponse(
                    308,
                    headers={"Range": "bytes=0-4"}
                ),

                # Remaining bytes complete the upload.
                FakeResponse(
                    201,
                    data={"id": "RESTART_TEST_001"}
                )
            ]
        )

        second_uploader = ResumableYouTubeUploader(
            session_store=store2,
            http_session=second_http
        )

        result = second_uploader.upload(
            job_id=job_id,
            video_file=TEST_VIDEO,
            title="Process Restart Recovery Test",
            owner_id=owner_id
        )

        assert result["id"] == "RESTART_TEST_001"

        # The second instance must reuse the existing session.
        assert not any(
            call[0] == "POST"
            for call in second_http.calls
        )

        put_calls = [
            call for call in second_http.calls
            if call[0] == "PUT"
        ]

        assert len(put_calls) == 2

        query_headers = put_calls[0][2]["headers"]
        resumed_headers = put_calls[1][2]["headers"]

        assert query_headers["Content-Range"] == "bytes */20"

        assert resumed_headers["Content-Range"] == (
            "bytes 5-19/20"
        )

        saved_after_upload = store2.get_session(job_id)

        assert saved_after_upload["resumable_session_uri"] is None

        print("PASS: New instance loaded saved session.")
        print("PASS: Server upload position was checked.")
        print("PASS: First five accepted bytes were not retransmitted.")
        print("PASS: No duplicate session was created.")
        print("PASS: Remaining bytes uploaded successfully.")
        print("PASS: Session cleared after completion.")

        print("\nPROCESS RESTART RECOVERY TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
