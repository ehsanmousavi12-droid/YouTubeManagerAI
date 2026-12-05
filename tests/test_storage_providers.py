"""Policy tests for the storage-provider catalog."""
import unittest

from app.core.storage_providers import (
    ProviderStatus,
    StorageProviderRegistry,
)


class StorageProviderRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = StorageProviderRegistry()

    def test_shortlist_contains_expected_candidates(self):
        keys = {spec.key for spec in self.registry.list_providers()}
        self.assertEqual(
            keys,
            {"oracle_cloud", "cloudflare_r2", "google_cloud", "backblaze_b2", "mega", "telegram"},
        )

    def test_youtube_storage_is_prohibited(self):
        for key in ("youtube", "youtube_private", "youtube_channel"):
            with self.assertRaisesRegex(ValueError, "prohibited"):
                self.registry.get(key)

    def test_telegram_is_experimental_and_temporary_only(self):
        spec = self.registry.get("telegram")
        self.assertEqual(spec.status, ProviderStatus.EXPERIMENTAL)
        self.assertTrue(spec.supports_temporary_transfer)
        with self.assertRaisesRegex(ValueError, "experimental"):
            self.registry.assert_can_use_for_persistent_storage("telegram")
        self.assertEqual(
            self.registry.assert_can_use_for_temporary_transfer("telegram"),
            spec,
        )

    def test_s3_compatible_providers_are_available(self):
        for key in ("oracle_cloud", "cloudflare_r2", "google_cloud", "backblaze_b2"):
            spec = self.registry.assert_can_use_for_persistent_storage(key)
            self.assertEqual(spec.status, ProviderStatus.AVAILABLE)

    def test_mega_remains_planned(self):
        with self.assertRaisesRegex(RuntimeError, "planned, not implemented"):
            self.registry.assert_can_use_for_persistent_storage("mega")

    def test_experimental_can_be_hidden_from_default_ui_listing(self):
        keys = {spec.key for spec in self.registry.list_providers(include_experimental=False)}
        self.assertNotIn("telegram", keys)

    def test_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown storage provider"):
            self.registry.get("made_up")


if __name__ == "__main__":
    unittest.main()
