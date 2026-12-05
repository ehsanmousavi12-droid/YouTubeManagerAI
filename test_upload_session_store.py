import os

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore


TEST_DB = "test_upload_session_store.db"
TEST_VIDEO = "test_session_video.mp4"


def run_tests():

    for suffix in ("", "-wal", "-shm"):
        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    with open(TEST_VIDEO, "wb") as file:
        file.write(b"TEST VIDEO CONTENT" * 100)

    try:
        db = Database(db_path=TEST_DB)

        store = UploadSessionStore(database=db)

        job_id = db.create_queue_job(
            video_file=os.path.abspath(TEST_VIDEO),
            title="Resumable Session Test"
        )

        owner_id = "session-store-test-owner"
        assert db.claim_queue_job(job_id, owner_id)

        print("PASS: Test job created.")

        fake_uri = (
            "https://upload.youtube.test/session/test123"
        )

        store.save_session(
            job_id=job_id,
            session_uri=fake_uri,
            file_path=TEST_VIDEO,
            owner_id=owner_id
        )

        print("PASS: Session URI saved.")

        store.update_progress(
            job_id,
            1024,
            owner_id=owner_id
        )

        print("PASS: Upload progress saved.")

        # Reopen the store to simulate application restart.
        restarted_store = UploadSessionStore(
            database=Database(db_path=TEST_DB)
        )

        session = restarted_store.get_session(job_id)

        assert session["resumable_session_uri"] == fake_uri
        assert session["uploaded_bytes"] == 1024
        assert session["upload_file_size"] > 0

        print("PASS: Session survived simulated restart.")

        assert restarted_store.verify_file(job_id) is True

        print("PASS: Original video file verified.")

        restarted_store.clear_session(job_id, owner_id=owner_id)

        session = restarted_store.get_session(job_id)

        assert session["resumable_session_uri"] is None
        assert session["uploaded_bytes"] == 0

        print("PASS: Session cleared successfully.")

        print("\nALL UPLOAD SESSION STORAGE TESTS PASSED")

    finally:
        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_tests()