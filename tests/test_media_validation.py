"""Unit tests for the media resolution policy (no FFmpeg installation required)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.media_validation import MediaProbeError, MediaValidator


class ResolutionPolicyTests(unittest.TestCase):
    def test_rejects_source_below_480p_without_upscaling(self):
        result = MediaValidator.validate_resolution(640, 360)
        self.assertFalse(result.accepted)
        self.assertIsNone(result.output_dimensions)
        self.assertIn("Upscaling is not allowed", result.message)

    def test_accepts_landscape_480p(self):
        result = MediaValidator.validate_resolution(854, 480)
        self.assertTrue(result.accepted)
        self.assertFalse(result.requires_downscale)
        self.assertEqual(result.output_dimensions, (854, 480))

    def test_accepts_portrait_480p(self):
        result = MediaValidator.validate_resolution(480, 854)
        self.assertTrue(result.accepted)
        self.assertEqual(result.output_dimensions, (480, 854))

    def test_downscales_4k_landscape_to_1440p_bounds(self):
        result = MediaValidator.validate_resolution(3840, 2160)
        self.assertTrue(result.accepted)
        self.assertTrue(result.requires_downscale)
        self.assertEqual(result.output_dimensions, (2560, 1440))

    def test_downscales_4k_portrait_to_portrait_bounds(self):
        result = MediaValidator.validate_resolution(2160, 3840)
        self.assertTrue(result.accepted)
        self.assertEqual(result.output_dimensions, (1440, 2560))

    def test_downscales_square_video(self):
        result = MediaValidator.validate_resolution(2160, 2160)
        self.assertEqual(result.output_dimensions, (1440, 1440))

    def test_does_not_upscale_720p(self):
        result = MediaValidator.validate_resolution(1280, 720)
        self.assertTrue(result.accepted)
        self.assertEqual(result.output_dimensions, (1280, 720))
        self.assertFalse(result.requires_downscale)

    def test_rejects_invalid_dimensions(self):
        result = MediaValidator.validate_resolution(0, 720)
        self.assertFalse(result.accepted)
        self.assertIn("Invalid", result.message)


class ProbeTests(unittest.TestCase):
    def test_reads_video_dimensions_and_duration_from_ffprobe_json(self):
        with tempfile.TemporaryDirectory() as directory:
            video_path = Path(directory) / "sample.mp4"
            video_path.write_bytes(b"placeholder")

            payload = {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1080,
                        "height": 1920,
                        "duration": "30.5",
                        "disposition": {"attached_pic": 0},
                    },
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
                "format": {"duration": "30.5", "format_name": "mov,mp4"},
            }
            completed = type(
                "CompletedProcessStub",
                (),
                {
                    "returncode": 0,
                    "stdout": json.dumps(payload),
                    "stderr": "",
                },
            )()

            validator = MediaValidator(ffprobe_path="ffprobe-test")
            with patch("app.core.media_validation.subprocess.run", return_value=completed):
                info = validator.probe(video_path)

            self.assertEqual(info.width, 1080)
            self.assertEqual(info.height, 1920)
            self.assertEqual(info.duration_seconds, 30.5)
            self.assertEqual(info.video_codec, "h264")
            self.assertEqual(info.orientation, "portrait")
            self.assertTrue(info.is_shorts_candidate)

    def test_raises_when_ffprobe_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            video_path = Path(directory) / "sample.mp4"
            video_path.write_bytes(b"placeholder")
            completed = type(
                "CompletedProcessStub",
                (),
                {"returncode": 1, "stdout": "", "stderr": "bad media"},
            )()
            validator = MediaValidator(ffprobe_path="ffprobe-test")
            with patch("app.core.media_validation.subprocess.run", return_value=completed):
                with self.assertRaises(MediaProbeError):
                    validator.probe(video_path)


if __name__ == "__main__":
    unittest.main()
