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
            "Movie Scenes Channel",
            "UC-movie-scenes-channel",
            self.token_file,
        )
        self.workspaces = ChannelWorkspaceRegistry(self.database.db_path)
        self.workspaces.update_workspace(
            self.profile.profile_id,
            category_key="movie_scenes",
            workspace_dir=self.root / "movie-scenes",
        )
        self.video_file = self.root / "movie-scenes-video.mp4"
        self.video_file.write_bytes(b"test")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_queue_and_history_store_category_snapshot(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video_file),
            title="A movie scene short",
            channel_id="UC-movie-scenes-channel",
            category_key="movie_scenes",
        )
        job = self.database.get_queue_job(created["job_id"])
        upload = self.database.get_upload(created["upload_id"])
        self.assertEqual(job["category_key"], "movie_scenes")
        self.assertEqual(upload["category_key"], "movie_scenes")
        self.assertEqual(job["channel_id"], "UC-movie-scenes-channel")
        self.assertEqual(upload["channel_id"], "UC-movie-scenes-channel")

    def test_upload_service_uses_registered_channel_category(self):
        from app.core.upload_service import UploadService

        created = UploadService(database=self.database).enqueue(
            video_file=str(self.video_file),
            title="Queued movie scene short",
            channel_id="UC-movie-scenes-channel",
        )
        self.assertEqual(
            self.database.get_queue_job(created["job_id"])["category_key"],
            "movie_scenes",
        )
        self.assertEqual(
            self.database.get_upload(created["upload_id"])["category_key"],
            "movie_scenes",
        )

    def test_category_snapshot_does_not_change_when_workspace_changes(self):
        created = self.database.create_queue_job_with_history(
            video_file=str(self.video_file),
            title="A movie scene short",
            channel_id="UC-movie-scenes-channel",
            category_key="movie_scenes",
        )
        self.workspaces.update_workspace(
            self.profile.profile_id,
            category_key="breaking_news",
            workspace_dir=self.root / "news",
        )
        self.assertEqual(
            self.database.get_queue_job(created["job_id"])["category_key"],
            "movie_scenes",
        )
        self.assertEqual(
            self.database.get_upload(created["upload_id"])["category_key"],
            "movie_scenes",
        )


if __name__ == "__main__":
    unittest.main()
