"""Unit tests for FFmpeg command construction and processor safeguards."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.ffmpeg_processing import FFmpegProcessor, MediaProcessingError
from app.core.media_validation import MediaValidator


class FFmpegCommandTests(unittest.TestCase):
    def setUp(self):
        self.processor = FFmpegProcessor(
            ffmpeg_path="ffmpeg-test",
            validator=MediaValidator(ffprobe_path="ffprobe-test"),
        )

    def test_builds_downscale_command_without_upscaling(self):
        validation = MediaValidator.validate_resolution(3840, 2160)
        command = self.processor.build_command(
            "input.mov", "output.mp4", validation
        )
        self.assertIn("scale=2560:1440:flags=lanczos", command)
        self.assertIn("libx264", command)
        self.assertIn("aac", command)
        self.assertIn("-n", command)

    def test_no_scale_filter_for_720p_source(self):
        validation = MediaValidator.validate_resolution(1280, 720)
        command = self.processor.build_command(
            "input.mov", "output.mp4", validation
        )
        self.assertNotIn("-vf", command)

    def test_rejects_below_minimum_validation(self):
        validation = MediaValidator.validate_resolution(640, 360)
        with self.assertRaises(MediaProcessingError):
            self.processor.build_command("input.mov", "output.mp4", validation)

    def test_rejects_same_input_and_output_path(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "source.mp4"
            video.write_bytes(b"test")
            with self.assertRaises(MediaProcessingError):
                self.processor.process(video, video)

    def test_requires_mp4_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mov"
            source.write_bytes(b"test")
            output = Path(directory) / "output.mkv"
            with self.assertRaises(MediaProcessingError):
                self.processor.process(source, output)


if __name__ == "__main__":
    unittest.main()
