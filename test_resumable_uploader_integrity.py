
import os

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


DB_FILE = "test_uploader_integrity.db"
VIDEO_FILE = "test_uploader_integrity.mp4"
SESSION_URI = "https://upload.youtube.test/session/integrity"


class FakeHTTP:

    def __init__(self):
        self.request_count = 0

    def post(self, *args, **kwargs):
        self.request_count += 1
        raise AssertionError("Unexpected HTTP POST request.")

    def put(self, *args, **kwargs):
        self.request_count += 1
        raise AssertionError("Unexpected HTTP PUT request.")


def clean_old_files():
    for path in (
        DB_FILE,
        DB_FILE + "-wal",
        DB_FILE + "-shm",
        VIDEO_FILE,
    ):
        if os.path.exists(path):
            os.remove(path)


def run_test():
    clean_old_files()

    try:
        # Create the original video file.
        with open(VIDEO_FILE, "wb") as video:
            video.write(b"ORIGINAL_VIDEO_CONTENT")

        database = Database(db_path=DB_FILE)

        job_id = database.create_queue_job(
            video_file=os.path.abspath(VIDEO_FILE),
            title="Uploader Integrity Test",
            privacy="private",
        )

        store = UploadSessionStore(database=database)
        owner_id = "uploader-integrity-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        # Save a resumable session for the original file.
        store.save_session(
            job_id=job_id,
            session_uri=SESSION_URI,
            file_path=VIDEO_FILE,
            owner_id=owner_id
        )

        assert store.verify_file(job_id) is True
        print("PASS: Original file verified.")

        # Modify the file after the session has been saved.
        with open(VIDEO_FILE, "wb") as video:
            video.write(b"MODIFIED_VIDEO_CONTENT_WITH_DIFFERENT_SIZE")

        assert store.verify_file(job_id) is False
        print("PASS: Modified file detected.")

        # Create a fresh uploader with an HTTP request counter.
        fake_http = FakeHTTP()

        uploader = ResumableYouTubeUploader(
            session_store=store,
            http_session=fake_http,
        )

        # The uploader must reject the modified file.
        try:
            uploader.upload(
                job_id=job_id,
                video_file=VIDEO_FILE,
                title="Uploader Integrity Test",
                privacy="private",
                owner_id=owner_id
            )

        except RuntimeError as error:
            expected_message = (
                "The original video file has changed. "
                "The saved upload session cannot be reused."
            )

            assert str(error) == expected_message
            print("PASS: Uploader rejected the modified file.")

        else:
            raise AssertionError(
                "Uploader accepted a modified video file."
            )

        # No request should have reached the HTTP layer.
        assert fake_http.request_count == 0
        print("PASS: No HTTP requests were sent.")

        # The saved session should remain available.
        saved = store.get_session(job_id)

        assert saved["resumable_session_uri"] == SESSION_URI
        print("PASS: Saved session was preserved.")

        print("\nUPLOADER INTEGRITY TEST PASSED")

    finally:
        if os.path.exists(VIDEO_FILE):
            os.remove(VIDEO_FILE)


if __name__ == "__main__":
    run_test()
