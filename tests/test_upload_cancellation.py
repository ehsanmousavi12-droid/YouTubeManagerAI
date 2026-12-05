"""Tests for cooperative upload cancellation and durable state updates."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.core.persistent_upload_queue import PersistentUploadQueue
from app.core.upload_cancellation import check_upload_cancelled
from app.core.upload_service import UploadService
from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore


class UploadCancellationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.tempdir.name) / "manager.sqlite3")
        self.video = Path(self.tempdir.name) / "clip.mp4"
        self.video.write_bytes(b"test-video")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_cancelled_upload_marks_queue_and_history_interrupted(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video),
            title="Cancellation test",
            channel_id="UC-test",
        )
        owner_id = "test-worker"
        self.assertTrue(
            self.database.claim_queue_job(
                created["job_id"],
                owner_id,
                lease_seconds=120,
            )
        )
        self.database.interrupt_queue_job(
            created["job_id"],
            owner_id,
            "Upload cancelled by user; resumable session preserved.",
        )
        job = self.database.get_queue_job(created["job_id"])
        upload = self.database.get_upload(created["upload_id"])
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(upload["status"], "interrupted")
        self.assertIsNone(job["owner_id"])
        self.assertIn("resumable session preserved", job["error"])

    def test_resumable_uploader_honors_cancel_event(self):
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(InterruptedError, "cancelled by user"):
            check_upload_cancelled(event)

    def test_resumable_uploader_continues_when_not_cancelled(self):
        event = threading.Event()
        check_upload_cancelled(event)


    def test_queue_cancellation_preserves_resumable_session(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video),
            title="Resumable cancellation test",
            channel_id="UC-test",
        )
        cancel_event = threading.Event()
        session_uri = "https://uploads.example.test/resumable-session"

        class FakeUploader:
            def get_channel(self):
                return {"id": "UC-test", "name": "Test Channel"}

        class AcceptedPreflight:
            def evaluate(self, *args, **kwargs):
                return SimpleNamespace(
                    accepted=True,
                    errors=(),
                    resolution=SimpleNamespace(
                        requires_downscale=False,
                        message="720p accepted",
                    ),
                )

        class CancellingResumableUploader:
            def upload(self, **kwargs):
                UploadSessionStore(database=self.database).save_session(
                    job_id=kwargs["job_id"],
                    session_uri=session_uri,
                    file_path=kwargs["video_file"],
                    owner_id=kwargs["owner_id"],
                )
                kwargs["cancel_event"].set()
                raise InterruptedError(
                    "Upload cancelled by user; resumable session preserved."
                )

            def __init__(self, database):
                self.database = database

        service = UploadService(
            uploader=FakeUploader(),
            database=self.database,
            resumable_uploader=CancellingResumableUploader(self.database),
            preflight=AcceptedPreflight(),
        )
        queue = PersistentUploadQueue(
            upload_service=service,
            database=self.database,
            lease_seconds=3,
            heartbeat_interval=1,
            cancel_event=cancel_event,
        )

        with self.assertRaisesRegex(InterruptedError, "cancelled by user"):
            queue.process_job(created["job_id"])

        job = self.database.get_queue_job(created["job_id"])
        upload = self.database.get_upload(created["upload_id"])
        saved_session = UploadSessionStore(database=self.database).get_session(
            created["job_id"]
        )

        self.assertTrue(cancel_event.is_set())
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(upload["status"], "interrupted")
        self.assertIsNone(job["owner_id"])
        self.assertEqual(saved_session["resumable_session_uri"], session_uri)
        self.assertEqual(saved_session["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
