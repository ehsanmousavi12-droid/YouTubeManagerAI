
import os
import time

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore


DB_FILE = "test_file_integrity.db"
VIDEO_FILE = "test_file_integrity.mp4"
SESSION_URI = "https://upload.youtube.test/session/integrity"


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
        # Create a test video file.
        with open(VIDEO_FILE, "wb") as video:
            video.write(b"ORIGINAL_VIDEO_CONTENT")

        database = Database(db_path=DB_FILE)

        job_id = database.create_queue_job(
            video_file=os.path.abspath(VIDEO_FILE),
            title="File Integrity Test",
            privacy="private",
        )

        store = UploadSessionStore(database=database)
        owner_id = "file-integrity-test-owner"
        assert database.claim_queue_job(job_id, owner_id)

        # Save a resumable session for the original file.
        store.save_session(
            job_id=job_id,
            session_uri=SESSION_URI,
            file_path=VIDEO_FILE,
            owner_id=owner_id
        )

        # The unchanged file must pass verification.
        assert store.verify_file(job_id) is True
        print("PASS: Original file integrity verified.")

        original_session = store.get_session(job_id)

        assert original_session["resumable_session_uri"] == SESSION_URI
        print("PASS: Resumable session was saved.")

        # Modify the file while preserving its path.
        time.sleep(0.02)

        with open(VIDEO_FILE, "wb") as video:
            video.write(b"MODIFIED_VIDEO_CONTENT_WITH_DIFFERENT_SIZE")

        # The modified file must fail verification.
        assert store.verify_file(job_id) is False
        print("PASS: Modified file rejected.")

        # The session must remain available for diagnosis.
        modified_session = store.get_session(job_id)

        assert modified_session["resumable_session_uri"] == SESSION_URI
        print("PASS: Existing session was not silently cleared.")

        print("\nFILE INTEGRITY TEST PASSED")

    finally:
        if os.path.exists(VIDEO_FILE):
            os.remove(VIDEO_FILE)


if __name__ == "__main__":
    run_test()
