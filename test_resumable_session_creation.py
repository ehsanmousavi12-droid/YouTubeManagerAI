import os
import tempfile

from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


class FakeResponse:

    def __init__(self, status_code, headers=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text


class FakeHTTP:

    def __init__(self, response=None, exception=None):
        self.response = response
        self.exception = exception
        self.post_calls = 0

    def post(self, url, **kwargs):
        self.post_calls += 1

        if self.exception:
            raise self.exception

        return self.response


class FakeSessionStore:

    def __init__(self):
        self.saved_sessions = []

    def save_session(self, job_id, session_uri, file_path, owner_id=None):
        self.saved_sessions.append({
            "job_id": job_id,
            "session_uri": session_uri,
            "file_path": file_path,
            "owner_id": owner_id
        })


def main():

    print("TEST 1: Successful session creation")

    with tempfile.NamedTemporaryFile(
        suffix=".mp4",
        delete=False
    ) as video:

        video.write(b"test video data")
        video_path = video.name

    try:
        session_store = FakeSessionStore()

        fake_http = FakeHTTP(
            response=FakeResponse(
                200,
                headers={
                    "Location": (
                        "https://upload.youtube.test/session/123"
                    )
                }
            )
        )

        uploader = ResumableYouTubeUploader(
            session_store=session_store,
            http_session=fake_http
        )

        metadata = {
            "snippet": {
                "title": "Session Creation Test",
                "description": "Test upload",
                "categoryId": "22",
                "tags": []
            },
            "status": {
                "privacyStatus": "private"
            }
        }

        session_uri = uploader._start_session(
            1,
            video_path,
            metadata,
            "session-creation-test-owner"
        )

        assert session_uri.endswith("/123")
        assert fake_http.post_calls == 1
        assert len(session_store.saved_sessions) == 1

        saved = session_store.saved_sessions[0]

        assert saved["job_id"] == 1
        assert saved["session_uri"] == session_uri
        assert saved["file_path"] == video_path

        print("PASS: Session created.")
        print("PASS: Session URI saved.")
        print("PASS: Correct job and file information saved.")
        print("PASS: Exactly one POST request sent.")

    finally:
        os.remove(video_path)

    print("\nTEST 2: Connection failure during session creation")

    with tempfile.NamedTemporaryFile(
        suffix=".mp4",
        delete=False
    ) as video:

        video.write(b"test video data")
        video_path = video.name

    try:
        session_store = FakeSessionStore()

        fake_http = FakeHTTP(
            exception=ConnectionError(
                "Simulated connection failure"
            )
        )

        uploader = ResumableYouTubeUploader(
            session_store=session_store,
            http_session=fake_http
        )

        metadata = {
            "snippet": {
                "title": "Session Failure Test",
                "description": "Test upload",
                "categoryId": "22",
                "tags": []
            },
            "status": {
                "privacyStatus": "private"
            }
        }

        try:
            uploader._start_session(
                2,
                video_path,
                metadata,
                "session-failure-test-owner"
            )

        except ConnectionError:
            print("PASS: Connection failure propagated.")

        else:
            raise AssertionError(
                "Expected ConnectionError."
            )

        assert fake_http.post_calls == 1
        assert len(session_store.saved_sessions) == 0

        print("PASS: No automatic duplicate POST.")
        print("PASS: No invalid session URI saved.")

    finally:
        os.remove(video_path)

    print("\nALL SESSION CREATION TESTS PASSED")


if __name__ == "__main__":
    main()