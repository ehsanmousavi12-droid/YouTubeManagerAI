"""Tests for intake source validation, deduplication, and channel routing."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_registry import ChannelRegistry
from app.core.media_intake import MediaIntakeService


class MediaIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "manager.db"
        self.channels = ChannelRegistry(self.db_path)
        self.channel = self.channels.register_channel(
            "Animals", "UC_animals", "tokens/animals.json",
            category_key="funny_animals", workspace_dir=self.root / "animals",
        )
        self.service = MediaIntakeService(self.db_path, self.channels)

    def tearDown(self):
        self.temp.cleanup()

    def test_instagram_url_normalization_and_dedup(self):
        first = self.service.register_instagram_url(
            "https://www.instagram.com/reel/ABC123/?igsh=abc",
            profile_id=self.channel.profile.profile_id,
        )
        second = self.service.register_instagram_url(
            "https://instagram.com/reel/ABC123/",
            profile_id=self.channel.profile.profile_id,
        )
        self.assertEqual(first.intake_id, second.intake_id)
        self.assertEqual(first.status, "pending_download")
        self.assertEqual(first.category_key, "funny_animals")

    def test_same_source_is_independently_routed_per_channel(self):
        second_channel = self.channels.register_channel(
            "Memes", "UC_memes", "tokens/memes.json",
            category_key="memes", workspace_dir=self.root / "memes",
        )
        url_a = self.service.register_instagram_url(
            "https://instagram.com/reel/SHARED123/",
            profile_id=self.channel.profile.profile_id,
        )
        url_b = self.service.register_instagram_url(
            "https://instagram.com/reel/SHARED123/",
            profile_id=second_channel.profile.profile_id,
        )
        self.assertNotEqual(url_a.intake_id, url_b.intake_id)
        self.assertEqual(url_a.profile_id, self.channel.profile.profile_id)
        self.assertEqual(url_b.profile_id, second_channel.profile.profile_id)

        source = self.root / "shared.mp4"
        source.write_bytes(b"identical shared media")
        local_a = self.service.intake_local_file(
            source, profile_id=self.channel.profile.profile_id,
        )
        local_b = self.service.intake_local_file(
            source, profile_id=second_channel.profile.profile_id,
        )
        self.assertNotEqual(local_a.intake_id, local_b.intake_id)
        self.assertEqual(Path(local_a.media_path).parent.parent, self.root / "animals")
        self.assertEqual(Path(local_b.media_path).parent.parent, self.root / "memes")

    def test_rejects_non_instagram_and_unrecognized_paths(self):
        with self.assertRaisesRegex(ValueError, "Only Instagram"):
            self.service.register_instagram_url(
                "https://example.com/reel/ABC", profile_id=self.channel.profile.profile_id,
            )
        with self.assertRaisesRegex(ValueError, "recognized"):
            self.service.register_instagram_url(
                "https://instagram.com/accounts/login/", profile_id=self.channel.profile.profile_id,
            )

    def test_local_file_is_copied_into_channel_incoming(self):
        source = self.root / "clip.mp4"
        source.write_bytes(b"test media bytes")
        item = self.service.intake_local_file(source, profile_id=self.channel.profile.profile_id)
        self.assertEqual(item.status, "received")
        self.assertTrue(Path(item.media_path).is_file())
        self.assertEqual(Path(item.media_path).parent.name, "incoming")
        self.assertEqual(len(item.sha256), 64)

    def test_different_sources_with_same_content_are_flagged_as_duplicate(self):
        first_source = self.root / "first.mp4"
        second_source = self.root / "second.mp4"
        first_source.write_bytes(b"identical video payload")
        second_source.write_bytes(b"identical video payload")
        first = self.service.intake_local_file(
            first_source, profile_id=self.channel.profile.profile_id,
            source_reference="manual-import:first",
        )
        second = self.service.intake_local_file(
            second_source, profile_id=self.channel.profile.profile_id,
            source_reference="manual-import:second",
        )
        self.assertEqual(first.status, "received")
        self.assertEqual(second.status, "duplicate")
        self.assertEqual(second.duplicate_of_intake_id, first.intake_id)
        self.assertIsNone(second.media_path)

    def test_same_content_downloaded_from_different_urls_is_flagged(self):
        first = self.service.register_instagram_url(
            "https://instagram.com/reel/FIRST123/",
            profile_id=self.channel.profile.profile_id,
        )
        second = self.service.register_instagram_url(
            "https://instagram.com/reel/SECOND123/",
            profile_id=self.channel.profile.profile_id,
        )
        first_file = self.root / "first-download.mp4"
        second_file = self.root / "second-download.mp4"
        first_file.write_bytes(b"same downloaded video")
        second_file.write_bytes(b"same downloaded video")
        received = self.service.mark_downloaded(first.intake_id, first_file)
        duplicate = self.service.mark_downloaded(second.intake_id, second_file)
        self.assertEqual(received.status, "received")
        self.assertEqual(duplicate.status, "duplicate")
        self.assertEqual(duplicate.duplicate_of_intake_id, first.intake_id)
        self.assertIsNone(duplicate.media_path)

    def test_local_intake_same_hash_is_idempotent(self):
        source = self.root / "clip.mp4"
        source.write_bytes(b"same bytes")
        one = self.service.intake_local_file(source, profile_id=self.channel.profile.profile_id)
        two = self.service.intake_local_file(source, profile_id=self.channel.profile.profile_id)
        self.assertEqual(one.intake_id, two.intake_id)

    def test_rejects_uncategorized_and_bad_extension(self):
        uncategorized = self.channels.register_channel(
            "Unassigned", "UC_unassigned", "tokens/unassigned.json",
            category_key="uncategorized", workspace_dir=self.root / "unassigned",
        )
        source = self.root / "clip.mp4"
        source.write_bytes(b"bytes")
        with self.assertRaisesRegex(ValueError, "configured category"):
            self.service.intake_local_file(source, profile_id=uncategorized.profile.profile_id)
        bad = self.root / "notes.txt"
        bad.write_text("text", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "extension"):
            self.service.intake_local_file(bad, profile_id=self.channel.profile.profile_id)

    def test_mark_downloaded_attaches_media_to_registered_url(self):
        item = self.service.register_instagram_url(
            "https://instagram.com/p/ABC987/", profile_id=self.channel.profile.profile_id,
        )
        downloaded = self.root / "downloaded.mp4"
        downloaded.write_bytes(b"download result")
        updated = self.service.mark_downloaded(item.intake_id, downloaded)
        self.assertEqual(updated.status, "received")
        self.assertTrue(Path(updated.media_path).exists())
        self.assertEqual(updated.sha256, self.service._sha256_file(downloaded))

    def test_failed_download_is_persisted_and_can_be_retried(self):
        item = self.service.register_instagram_url(
            "https://instagram.com/reel/RETRY123/",
            profile_id=self.channel.profile.profile_id,
        )
        invalid = self.root / "bad.txt"
        invalid.write_text("not media", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsupported file type"):
            self.service.mark_downloaded(item.intake_id, invalid)

        failed = self.service.mark_download_failed(
            item.intake_id, "The current Instagram extractor cannot access this post."
        )
        self.assertEqual(failed.status, "download_failed")
        self.assertIn("cannot access", failed.error_message)
        persisted = next(
            record for record in self.service.list_items()
            if record.intake_id == item.intake_id
        )
        self.assertEqual(persisted.status, "download_failed")
        self.assertEqual(persisted.error_message, failed.error_message)

        valid = self.root / "retry.mp4"
        valid.write_bytes(b"retry success")
        recovered = self.service.mark_downloaded(item.intake_id, valid)
        self.assertEqual(recovered.status, "received")
        self.assertIsNone(recovered.error_message)
        self.assertTrue(Path(recovered.media_path).is_file())

    def test_local_intake_cannot_be_marked_as_instagram_download_failure(self):
        source = self.root / "local.mp4"
        source.write_bytes(b"local video")
        item = self.service.intake_local_file(
            source, profile_id=self.channel.profile.profile_id,
        )
        with self.assertRaisesRegex(ValueError, "Only Instagram"):
            self.service.mark_download_failed(item.intake_id, "not applicable")

    def test_category_must_match_channel_workspace(self):
        with self.assertRaisesRegex(ValueError, "match"):
            self.service.register_instagram_url(
                "https://instagram.com/p/XYZ/", profile_id=self.channel.profile.profile_id,
                category_key="memes",
            )


if __name__ == "__main__":
    unittest.main()
