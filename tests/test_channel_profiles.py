"""Tests for the channel profile registry."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_profiles import ChannelProfileRegistry


class ChannelProfileRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.tempdir.name) / "profiles.db"
        self.registry = ChannelProfileRegistry(self.database_path)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_register_and_retrieve_profile(self):
        profile = self.registry.register(
            "Channel One", "UC_example_001", "tokens/channel_one.json"
        )
        self.assertEqual(profile.display_name, "Channel One")
        self.assertTrue(profile.enabled)
        self.assertEqual(
            self.registry.get_by_channel_id("UC_example_001"), profile
        )

    def test_duplicate_channel_id_is_rejected_by_database(self):
        self.registry.register("First", "UC_unique", "token-one.json")
        with self.assertRaises(Exception):
            self.registry.register("Duplicate", "UC_unique", "token-two.json")

    def test_disable_and_filter_profiles(self):
        profile = self.registry.register("First", "UC_first", "token.json")
        updated = self.registry.set_enabled(profile.profile_id, False)
        self.assertFalse(updated.enabled)
        self.assertEqual(self.registry.list_profiles(enabled_only=True), [])
        self.assertEqual(len(self.registry.list_profiles()), 1)


    def test_update_token_file_preserves_profile_identity(self):
        profile = self.registry.register(
            "Channel One", "UC_example_001", "old-token.json"
        )
        updated = self.registry.update_token_file(
            profile.profile_id,
            "new-token.json",
            display_name="Renamed Channel",
        )
        self.assertEqual(updated.profile_id, profile.profile_id)
        self.assertEqual(updated.token_file, "new-token.json")
        self.assertEqual(updated.display_name, "Renamed Channel")

    def test_remove_profile(self):
        profile = self.registry.register("First", "UC_first", "token.json")
        self.assertTrue(self.registry.remove(profile.profile_id))
        self.assertIsNone(self.registry.get(profile.profile_id))
        self.assertFalse(self.registry.remove(profile.profile_id))

    def test_requires_channel_name_and_id(self):
        with self.assertRaises(ValueError):
            self.registry.register("", "UC_id", "token.json")
        with self.assertRaises(ValueError):
            self.registry.register("Channel", "", "token.json")


if __name__ == "__main__":
    unittest.main()
