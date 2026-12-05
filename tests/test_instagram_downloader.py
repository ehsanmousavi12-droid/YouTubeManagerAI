"""Unit tests for the Instagram downloader adapter without network access."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.instagram_downloader import InstagramDownloader


class FakeYoutubeDL:
    captured_options = None
    captured_url = None

    def __init__(self, options):
        type(self).captured_options = options
        self.options = options
        self.filepath = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def extract_info(self, url, download):
        type(self).captured_url = url
        self.filepath = self.options["outtmpl"].replace("%(id)s", "fake_id").replace(
            "%(ext)s", "mp4"
        )
        Path(self.filepath).write_bytes(b"fake video")
        return {
            "id": "fake_id",
            "ext": "mp4",
            "filepath": self.filepath,
            "requested_downloads": [{"filepath": self.filepath}],
        }

    def prepare_filename(self, info):
        return self.filepath


class InstagramDownloaderTests(unittest.TestCase):
    def test_download_uses_normalized_url_and_no_authentication(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake_module = types.SimpleNamespace(YoutubeDL=FakeYoutubeDL)
            with patch.dict(sys.modules, {"yt_dlp": fake_module}):
                result = InstagramDownloader().download(
                    "https://instagram.com/reel/ABC123/?tracking=remove",
                    temp_dir,
                )
            self.assertTrue(result.is_file())
            self.assertEqual(
                FakeYoutubeDL.captured_url,
                "https://www.instagram.com/reel/ABC123",
            )
            options = FakeYoutubeDL.captured_options
            self.assertIsNone(options["cookiefile"])
            self.assertIsNone(options["cookiesfrombrowser"])
            self.assertIsNone(options["username"])
            self.assertIsNone(options["password"])
            self.assertEqual(result.parent, Path(temp_dir).resolve())

    def test_rejects_non_instagram_url_before_extractor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "Only Instagram"):
                InstagramDownloader().download("https://example.com/reel/ABC", temp_dir)


if __name__ == "__main__":
    unittest.main()
