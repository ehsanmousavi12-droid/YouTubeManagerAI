import os
import tempfile

from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


class FakeResponse:

    def __init__(self, status_code, headers=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text


class FakeHTTP:

    def __init__(self, response):
        self.response = response
        self.post_calls = 0

    def post(self, url, **kwargs):
        self.post_calls += 1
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


def create_metadata(title):
    return {
        "snippet": {
            "title": title,
            "description": "Session response error test",
            "categoryId": "22",
            "tags": []
        },
        "status": {
            "privacyStatus": "private"
        }
    }


def run_test(test_name, response, expected_error):

    print(f"\n{test_name}")

    with tempfile.NamedTemporaryFile(
        suffix=".mp4",
        delete=False
    ) as video:

        video.write(b"test video data")
        video_path = video.name

    try:
        session_store = FakeSessionStore()
        fake_http = FakeHTTP(response)

        uploader = ResumableYouTubeUploader(
            session_store=session_store,
            http_session=fake_http
        )

        try:
            uploader._start_session(
                1,
                video_path,
                create_metadata(test_name),
                "session-response-test-owner"
            )

        except RuntimeError as error:
            assert expected_error in str(error)
            print("PASS: Expected error detected.")

        else:
            raise AssertionError(
                "Expected RuntimeError was not raised."
            )

        assert fake_http.post_calls == 1
        print("PASS: Exactly one POST request sent.")

        assert len(session_store.saved_sessions) == 0
        print("PASS: No invalid session was saved.")

    finally:
        os.remove(video_path)


def main():

    print("TEST 1: HTTP 500 response")

    run_test(
        test_name="HTTP 500 Test",
        response=FakeResponse(
            status_code=500,
            text="Simulated YouTube server error"
        ),
        expected_error="HTTP 500"
    )

    print("\nTEST 2: Missing Location header")

    run_test(
        test_name="Missing Location Test",
        response=FakeResponse(
            status_code=200,
            headers={}
        ),
        expected_error="did not return a resumable session URI"
    )

    print("\nALL SESSION RESPONSE ERROR TESTS PASSED")


if __name__ == "__main__":
    main()