"""Tests for local duplicate video detection."""
import tempfile
import unittest
from pathlib import Path

from app.core.duplicate_video_checker import DuplicateVideoChecker


class DuplicateVideoCheckerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.checker = DuplicateVideoChecker(chunk_size=4)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_identifies_same_content_at_different_paths(self):
        source = self.root / "source.mp4"
        copy = self.root / "copy.mp4"
        source.write_bytes(b"same video content")
        copy.write_bytes(b"same video content")
        records = [{
            "id": 5, "file_path": str(copy), "title": "Already uploaded",
            "status": "completed", "video_id": "abc123",
        }]
        matches = self.checker.find_matches(source, records)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].upload_id, 5)
        self.assertEqual(matches[0].video_id, "abc123")

    def test_different_content_is_not_a_duplicate(self):
        source = self.root / "source.mp4"
        copy = self.root / "copy.mp4"
        source.write_bytes(b"source")
        copy.write_bytes(b"other")
        self.assertEqual(
            self.checker.find_matches(source, [{"file_path": str(copy)}]), []
        )

    def test_same_file_path_matches(self):
        source = self.root / "source.mp4"
        source.write_bytes(b"source")
        matches = self.checker.find_matches(
            source, [{"id": 1, "file_path": str(source)}]
        )
        self.assertEqual(len(matches), 1)

    def test_missing_history_file_is_skipped(self):
        source = self.root / "source.mp4"
        source.write_bytes(b"source")
        self.assertEqual(
            self.checker.find_matches(
                source, [{"file_path": str(self.root / "gone.mp4")}]
            ), []
        )

    def test_missing_source_raises(self):
        with self.assertRaises(FileNotFoundError):
            self.checker.fingerprint(self.root / "missing.mp4")


if __name__ == "__main__":
    unittest.main()
