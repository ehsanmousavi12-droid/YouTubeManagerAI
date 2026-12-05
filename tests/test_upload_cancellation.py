"""Tests for cooperative upload cancellation and durable state updates."""
import tempfile
import threading
import unittest
from pathlib import Path

from app.core.resumable_youtube_uploader import ResumableYouTubeUploader
from app.database.database import Database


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
            ResumableYouTubeUploader._check_cancelled(event)

    def test_resumable_uploader_continues_when_not_cancelled(self):
        event = threading.Event()
        ResumableYouTubeUploader._check_cancelled(event)


if __name__ == "__main__":
    unittest.main()
