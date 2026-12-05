"""Tests for independent per-channel workspace configuration."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_profiles import ChannelProfileRegistry
from app.core.channel_workspaces import (
    CHANNEL_CATEGORY_PRESETS,
    ChannelWorkspaceRegistry,
)


class ChannelWorkspaceRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.tempdir.name) / "manager.db"
        self.profiles = ChannelProfileRegistry(self.database_path)
        self.workspace_registry = ChannelWorkspaceRegistry(self.database_path)
        self.profile = self.profiles.register(
            "Funny Animals", "UC_funny_animals", "tokens/funny-animals.json"
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_category_presets_include_all_ten_planned_channels(self):
        self.assertEqual(len(CHANNEL_CATEGORY_PRESETS), 10)
        self.assertEqual(
            {key for key, _label in CHANNEL_CATEGORY_PRESETS},
            {
                "funny_animals", "memes", "funny_kids", "soccer",
                "gym_motivation", "stand_up_comedy", "movie_scenes",
                "breaking_news", "reaction_videos", "talk_shows",
            },
        )

    def test_ensure_workspace_creates_independent_default(self):
        workspace = self.workspace_registry.ensure_workspace(
            self.profile.profile_id
        )
        self.assertEqual(workspace.profile_id, self.profile.profile_id)
        self.assertEqual(workspace.category_key, "uncategorized")
        self.assertIsNone(workspace.storage_provider_key)
        self.assertEqual(
            self.workspace_registry.get_workspace(self.profile.profile_id),
            workspace,
        )

    def test_ensure_workspace_creates_and_persists_local_directory(self):
        self.workspace_registry.ensure_workspace(self.profile.profile_id)
        workspace_directory = (
            Path(self.tempdir.name) / "channels" / "funny-animals"
        )

        workspace = self.workspace_registry.ensure_workspace(
            self.profile.profile_id,
            workspace_dir=workspace_directory,
        )

        self.assertEqual(workspace.workspace_dir, str(workspace_directory))
        self.assertTrue(workspace_directory.is_dir())

    def test_update_workspace_assigns_category_and_cloud_storage(self):
        workspace = self.workspace_registry.update_workspace(
            self.profile.profile_id,
            category_key="funny_animals",
            workspace_dir=Path(self.tempdir.name) / "channels" / "funny-animals",
            storage_provider_key="cloudflare_r2",
            storage_bucket="channel-one",
            storage_prefix="media/source",
            storage_credential_ref="youtube-manager:storage:channel-one",
        )
        self.assertEqual(workspace.category_label, "Funny Animals")
        self.assertEqual(workspace.storage_provider_key, "cloudflare_r2")
        self.assertEqual(workspace.storage_bucket, "channel-one")
        self.assertEqual(workspace.storage_prefix, "media/source")
        self.assertEqual(
            workspace.storage_credential_ref,
            "youtube-manager:storage:channel-one",
        )

    def test_cloud_auto_sync_is_off_by_default_and_requires_explicit_opt_in(self):
        default_workspace = self.workspace_registry.ensure_workspace(
            self.profile.profile_id
        )
        self.assertFalse(default_workspace.auto_sync_enabled)
        enabled = self.workspace_registry.update_workspace(
            self.profile.profile_id,
            category_key="funny_animals",
            workspace_dir="channels/funny-animals",
            auto_sync_enabled=True,
        )
        self.assertTrue(enabled.auto_sync_enabled)
        self.assertTrue(
            self.workspace_registry.get_workspace(
                self.profile.profile_id
            ).auto_sync_enabled
        )

    def test_channels_can_have_different_storage_assignments(self):
        second = self.profiles.register(
            "Movie Scenes", "UC_movie_scenes", "tokens/movie-scenes.json"
        )
        first_workspace = self.workspace_registry.update_workspace(
            self.profile.profile_id,
            category_key="funny_animals",
            workspace_dir="channels/funny-animals",
            storage_provider_key="backblaze_b2",
            storage_bucket="animals",
        )
        second_workspace = self.workspace_registry.update_workspace(
            second.profile_id,
            category_key="movie_scenes",
            workspace_dir="channels/movie-scenes",
            storage_provider_key="oracle_cloud",
            storage_bucket="movie-scenes",
        )
        self.assertNotEqual(
            first_workspace.storage_provider_key,
            second_workspace.storage_provider_key,
        )
        self.assertEqual(len(self.workspace_registry.list_workspaces()), 2)

    def test_unknown_category_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown channel category"):
            self.workspace_registry.update_workspace(
                self.profile.profile_id,
                category_key="not_a_category",
                workspace_dir="channels/invalid",
            )

    def test_telegram_cannot_be_assigned_as_persistent_storage(self):
        with self.assertRaisesRegex(ValueError, "persistent storage"):
            self.workspace_registry.update_workspace(
                self.profile.profile_id,
                category_key="funny_animals",
                workspace_dir="channels/funny-animals",
                storage_provider_key="telegram",
                storage_bucket="temporary",
            )

    def test_storage_requires_bucket_and_provider_reference(self):
        with self.assertRaisesRegex(ValueError, "bucket or container"):
            self.workspace_registry.update_workspace(
                self.profile.profile_id,
                category_key="movie_scenes",
                workspace_dir="channels/movie-scenes",
                storage_provider_key="cloudflare_r2",
            )

    def test_unsafe_storage_prefix_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsafe path segment"):
            self.workspace_registry.update_workspace(
                self.profile.profile_id,
                category_key="movie_scenes",
                workspace_dir="channels/movie-scenes",
                storage_provider_key="cloudflare_r2",
                storage_bucket="movie-scenes",
                storage_prefix="media/../private",
            )


if __name__ == "__main__":
    unittest.main()
