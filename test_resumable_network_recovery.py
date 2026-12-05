
import os
from unittest.mock import patch

from requests.exceptions import ConnectionError as RequestsConnectionError

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_network_recovery.db"
TEST_VIDEO = "test_network_recovery.mp4"


class FakeResponse:

    def __init__(self, status_code, headers=None, data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.data = data or {}
        self.text = str(self.data)

    def json(self):
        return self.data


class FakeHTTP:

    def __init__(self, post_response, put_responses):
        self.post_response = post_response
        self.put_responses = list(put_responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.post_response

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))

        response = self.put_responses.pop(0)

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
            title="Network Recovery Test"
        )

        owner_id = "network-recovery-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        session_uri = (
            "https://upload.youtube.test/session/network"
        )

        fake_http = FakeHTTP(
            post_response=FakeResponse(
                200,
                headers={"Location": session_uri}
            ),
            put_responses=[
                # Initial session-position query.
                FakeResponse(308),

                # YouTube accepted bytes 0-4, but the
                # application lost the connection.
                RequestsConnectionError(
                    "Simulated connection drop"
                ),

                # The recovery query confirms bytes 0-4.
                FakeResponse(
                    308,
                    headers={"Range": "bytes=0-4"}
                ),

                # The remaining bytes are accepted.
                FakeResponse(
                    201,
                    data={"id": "NETWORK_TEST_001"}
                )
            ]
        )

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
                title="Network Recovery Test",
                owner_id=owner_id
            )

        assert result["id"] == "NETWORK_TEST_001"

        put_calls = [
            call for call in fake_http.calls
            if call[0] == "PUT"
        ]

        assert len(put_calls) == 4

        first_chunk_headers = put_calls[1][2]["headers"]
        resumed_chunk_headers = put_calls[3][2]["headers"]

        assert first_chunk_headers["Content-Range"] == (
            "bytes 0-19/20"
        )

        assert resumed_chunk_headers["Content-Range"] == (
            "bytes 5-19/20"
        )

        saved_session = store.get_session(job_id)

        assert saved_session["resumable_session_uri"] is None

        print("PASS: Initial upload session created.")
        print("PASS: Simulated connection failure detected.")
        print("PASS: Server upload position queried.")
        print("PASS: Five accepted bytes were not retransmitted.")
        print("PASS: Remaining bytes uploaded successfully.")
        print("PASS: Upload session cleared.")

        print("\nNETWORK RECOVERY TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
