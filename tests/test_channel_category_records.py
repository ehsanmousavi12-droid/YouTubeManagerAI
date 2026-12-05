"""Tests that queue and history records retain their channel category."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_profiles import ChannelProfileRegistry
from app.core.channel_workspaces import ChannelWorkspaceRegistry
from app.database.database import Database


class ChannelCategoryRecordTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.database = Database(self.root / "manager.sqlite3")
        self.profiles = ChannelProfileRegistry(self.database.db_path)
        self.token_file = self.root / "channel-token.json"
        self.token_file.write_text("{}", encoding="utf-8")
        self.profile = self.profiles.register(
            "History Channel",
            "UC-history-channel",
            self.token_file,
        )
        self.workspaces = ChannelWorkspaceRegistry(self.database.db_path)
        self.workspaces.update_workspace(
            self.profile.profile_id,
            category_key="history",
            workspace_dir=self.root / "history",
        )
        self.video_file = self.root / "history-video.mp4"
        self.video_file.write_bytes(b"test")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_queue_and_history_store_category_snapshot(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video_file),
            title="A history short",
            channel_id="UC-history-channel",
            category_key="history",
        )
        job = self.database.get_queue_job(created["job_id"])
        upload = self.database.get_upload(created["upload_id"])
        self.assertEqual(job["category_key"], "history")
        self.assertEqual(upload["category_key"], "history")
        self.assertEqual(job["channel_id"], "UC-history-channel")
        self.assertEqual(upload["channel_id"], "UC-history-channel")

    def test_upload_service_uses_registered_channel_category(self):
        from app.core.upload_service import UploadService

        created = UploadService(database=self.database).enqueue(
            video_file=str(self.video_file),
            title="Queued history short",
            channel_id="UC-history-channel",
        )
        self.assertEqual(
            self.database.get_queue_job(created["job_id"])["category_key"],
            "history",
        )
        self.assertEqual(
            self.database.get_upload(created["upload_id"])["category_key"],
            "history",
        )

    def test_category_snapshot_does_not_change_when_workspace_changes(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video_file),
            title="A history short",
            channel_id="UC-history-channel",
            category_key="history",
        )
        self.workspaces.update_workspace(
            self.profile.profile_id,
            category_key="breaking_news",
            workspace_dir=self.root / "news",
        )
        self.assertEqual(
            self.database.get_queue_job(created["job_id"])["category_key"],
            "history",
        )
        self.assertEqual(
            self.database.get_upload(created["upload_id"])["category_key"],
            "history",
        )


if __name__ == "__main__":
    unittest.main()
