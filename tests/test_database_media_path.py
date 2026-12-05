"""Integration tests for persistent normalized media paths."""
import tempfile
import unittest
from pathlib import Path

from app.database.database import Database


class DatabaseMediaPathTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.database = Database(self.root / "app.sqlite3")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_normalized_path_is_persisted_and_original_is_retained(self):
        original = str(self.root / "original_4k.mp4")
        processed = str(self.root / "processed_1440p.mp4")
        created = self.database.create_queue_job_with_history(
            video_file=original,
            title="Test video",
            channel_id="channel-1",
        )
        job_id = created["job_id"]
        self.assertTrue(self.database.claim_queue_job(job_id, "worker-1"))

        self.database.update_queue_job_media_path(
            job_id,
            "worker-1",
            processed,
        )

        job = self.database.get_queue_job(job_id)
        history = self.database.get_upload_for_queue_job(job_id)
        self.assertEqual(job["video_file"], processed)
        self.assertEqual(job["source_video_file"], original)
        self.assertEqual(job["channel_id"], "channel-1")
        self.assertEqual(history["file_path"], original)
        self.assertEqual(history["channel_id"], "channel-1")

    def test_media_path_update_requires_current_worker_owner(self):
        created = self.database.create_queue_job_with_history(
            video_file="source.mp4",
            title="Test video",
        )
        job_id = created["job_id"]
        with self.assertRaises(RuntimeError):
            self.database.update_queue_job_media_path(
                job_id,
                "not-the-owner",
                "processed.mp4",
            )


if __name__ == "__main__":
    unittest.main()
