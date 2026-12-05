"""Tests for the upload preflight gate."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.core.media_validation import MediaInfo, MediaValidator
from app.core.upload_preflight import UploadPreflight


class UploadPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.source = Path(self.tempdir.name) / "clip.mp4"
        self.source.write_bytes(b"sample video payload")
        self.validator = Mock()
        self.checker = Mock()
        self.preflight = UploadPreflight(self.validator, self.checker)
        self.info = MediaInfo(
            path=str(self.source), width=1280, height=720,
            duration_seconds=25.0, video_codec="h264", format_name="mp4"
        )
        self.accepted = MediaValidator.validate_resolution(1280, 720)
        self.validator.validate_file.return_value = (self.info, self.accepted)
        self.checker.find_matches.return_value = []

    def tearDown(self):
        self.tempdir.cleanup()

    def test_accepts_valid_file_without_duplicates(self):
        report = self.preflight.evaluate(self.source)
        self.assertTrue(report.accepted)
        self.assertFalse(report.is_duplicate)
        self.assertEqual(report.media_info, self.info)
        self.assertEqual(report.errors, ())

    def test_rejects_missing_file_before_probing(self):
        report = self.preflight.evaluate(self.source.parent / "missing.mp4")
        self.assertFalse(report.accepted)
        self.assertIsNone(report.media_info)
        self.validator.validate_file.assert_not_called()

    def test_rejects_below_resolution_policy(self):
        rejected = MediaValidator.validate_resolution(640, 360)
        self.validator.validate_file.return_value = (self.info, rejected)
        report = self.preflight.evaluate(self.source)
        self.assertFalse(report.accepted)
        self.assertIn("below 480p", report.errors[0])

    def test_rejects_duplicate_when_configured(self):
        match = Mock()
        self.checker.find_matches.return_value = [match]
        report = self.preflight.evaluate(self.source, reject_duplicates=True)
        self.assertFalse(report.accepted)
        self.assertTrue(report.is_duplicate)
        self.assertIn("Duplicate detected", report.errors[0])

    def test_duplicate_can_be_reported_without_rejection(self):
        self.checker.find_matches.return_value = [Mock()]
        report = self.preflight.evaluate(self.source, reject_duplicates=False)
        self.assertTrue(report.accepted)
        self.assertTrue(report.is_duplicate)
        self.assertEqual(report.errors, ())

    def test_inspection_failure_returns_failure_report(self):
        self.validator.validate_file.side_effect = RuntimeError("ffprobe unavailable")
        report = self.preflight.evaluate(self.source)
        self.assertFalse(report.accepted)
        self.assertIn("Media inspection failed", report.errors[0])


if __name__ == "__main__":
    unittest.main()
