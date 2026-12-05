"""Tests for the unified channel profile/workspace/rules registry."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_registry import ChannelRegistry


class ChannelRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.tempdir.name) / "manager.db"
        self.registry = ChannelRegistry(self.database_path)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_register_channel_creates_profile_workspace_and_rules(self):
        channel = self.registry.register_channel(
            "Funny Animals",
            "UC_funny_animals",
            "tokens/funny-animals.json",
            category_key="funny_animals",
        )
        self.assertEqual(channel.profile.display_name, "Funny Animals")
        self.assertEqual(channel.workspace.category_key, "funny_animals")
        self.assertEqual(channel.rules.category_key, "funny_animals")
        self.assertTrue(channel.rules.reject_duplicates)
        self.assertTrue(channel.rules.require_monetization_review)

    def test_each_channel_has_independent_rule_configuration(self):
        animals = self.registry.register_channel(
            "Funny Animals",
            "UC_animals",
            "tokens/animals.json",
            category_key="funny_animals",
        )
        scenes = self.registry.register_channel(
            "Movie Scenes",
            "UC_scenes",
            "tokens/scenes.json",
            category_key="movie_scenes",
        )
        self.registry.update_rules(
            animals.profile.profile_id,
            {"require_subtitles": True, "scheduling_enabled": False},
        )

        refreshed_animals = self.registry.get_channel(animals.profile.profile_id)
        refreshed_scenes = self.registry.get_channel(scenes.profile.profile_id)
        self.assertTrue(refreshed_animals.rules.require_subtitles)
        self.assertFalse(refreshed_animals.rules.scheduling_enabled)
        self.assertFalse(refreshed_scenes.rules.require_subtitles)
        self.assertTrue(refreshed_scenes.rules.scheduling_enabled)

    def test_rules_persist_across_registry_reopen(self):
        channel = self.registry.register_channel(
            "Soccer",
            "UC_soccer",
            "tokens/soccer.json",
            category_key="soccer",
            rule_overrides={"content_format": "shorts"},
        )
        reopened = ChannelRegistry(self.database_path)
        restored = reopened.get_channel(channel.profile.profile_id)
        self.assertEqual(restored.rules.content_format, "shorts")

    def test_lookup_by_youtube_channel_id(self):
        channel = self.registry.register_channel(
            "Talk Shows",
            "UC_talk_shows",
            "tokens/talk-shows.json",
            category_key="talk_shows",
        )
        self.assertEqual(
            self.registry.get_by_youtube_channel_id("UC_talk_shows"),
            channel,
        )

    def test_enabled_filter_and_toggle(self):
        channel = self.registry.register_channel(
            "Breaking News",
            "UC_news",
            "tokens/news.json",
            category_key="breaking_news",
        )
        self.assertEqual(len(self.registry.list_channels(enabled_only=True)), 1)
        disabled = self.registry.set_enabled(channel.profile.profile_id, False)
        self.assertFalse(disabled.profile.enabled)
        self.assertEqual(self.registry.list_channels(enabled_only=True), [])

    def test_category_update_synchronizes_workspace_and_rules(self):
        channel = self.registry.register_channel(
            "Channel",
            "UC_channel",
            "tokens/channel.json",
            category_key="funny_animals",
        )
        updated = self.registry.update_workspace(
            channel.profile.profile_id,
            category_key="movie_scenes",
            workspace_dir="",
        )
        self.assertEqual(updated.workspace.category_key, "movie_scenes")
        self.assertEqual(updated.rules.category_key, "movie_scenes")

    def test_remove_channel_removes_registry_records(self):
        channel = self.registry.register_channel(
            "Channel",
            "UC_remove",
            "tokens/channel.json",
            category_key="memes",
        )
        self.assertTrue(self.registry.remove_channel(channel.profile.profile_id))
        self.assertIsNone(self.registry.get_channel(channel.profile.profile_id))
        self.assertFalse(self.registry.remove_channel(channel.profile.profile_id))

    def test_invalid_rules_are_rejected(self):
        channel = self.registry.register_channel(
            "Channel",
            "UC_invalid_rules",
            "tokens/channel.json",
            category_key="memes",
        )
        with self.assertRaisesRegex(ValueError, "content_format"):
            self.registry.update_rules(
                channel.profile.profile_id,
                {"content_format": "unsupported"},
            )


if __name__ == "__main__":
    unittest.main()
