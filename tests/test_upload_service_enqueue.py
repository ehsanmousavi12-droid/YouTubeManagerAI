"""Tests for enqueueing jobs without starting YouTube uploads."""
import tempfile
import unittest
from pathlib import Path

from app.core.upload_service import UploadService
from app.core.channel_profiles import ChannelProfileRegistry


class FakeUploader:
    def get_channel(self):
        return {"id": "channel-123", "name": "Test Channel"}


class FakeDatabase:
    def __init__(self):
        self.created = None

    def create_queue_job_with_history(self, **kwargs):
        self.created = kwargs
        return {"job_id": 41, "upload_id": 52}


class UploadServiceEnqueueTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"test-video")
        self.database = FakeDatabase()
        self.database.db_path = self.root / "app.sqlite3"
        self.service = UploadService(
            uploader=FakeUploader(),
            database=self.database,
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_enqueue_creates_job_and_history_without_uploading(self):
        result = self.service.enqueue(
            video_file=str(self.video),
            title="  Test title  ",
            description="Description",
            category_id="22",
            privacy="private",
            tags=["test"],
        )
        self.assertEqual(result, {"job_id": 41, "upload_id": 52})
        self.assertEqual(self.database.created["title"], "Test title")
        self.assertEqual(self.database.created["channel_id"], "channel-123")
        self.assertEqual(self.database.created["tags"], ["test"])


    def test_enqueue_uses_selected_registered_channel_without_default_account_lookup(self):
        registry = ChannelProfileRegistry(self.database.db_path)
        token_path = self.root / "channel-two.json"
        token_path.write_text('{"refresh_token":"test"}', encoding="utf-8")
        registry.register(
            "Channel Two",
            "UC-channel-two",
            token_path,
        )
        result = self.service.enqueue(
            video_file=str(self.video),
            title="Channel two upload",
            channel_id="UC-channel-two",
        )
        self.assertEqual(result["job_id"], 41)
        self.assertEqual(self.database.created["channel_id"], "UC-channel-two")

    def test_enqueue_rejects_disabled_channel_profile(self):
        registry = ChannelProfileRegistry(self.database.db_path)
        profile = registry.register(
            "Disabled Channel",
            "UC-disabled",
            self.root / "disabled.json",
        )
        registry.set_enabled(profile.profile_id, False)
        with self.assertRaisesRegex(ValueError, "not connected or enabled"):
            self.service.enqueue(
                video_file=str(self.video),
                title="Disabled channel upload",
                channel_id="UC-disabled",
            )

    def test_missing_video_rejected(self):
        with self.assertRaises(FileNotFoundError):
            self.service.enqueue(str(self.video) + ".missing", "Title")

    def test_empty_title_rejected(self):
        with self.assertRaises(ValueError):
            self.service.enqueue(str(self.video), " ")

    def test_invalid_privacy_rejected(self):
        with self.assertRaises(ValueError):
            self.service.enqueue(str(self.video), "Title", privacy="world")


if __name__ == "__main__":
    unittest.main()
