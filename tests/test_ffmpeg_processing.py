"""Unit tests for FFmpeg command construction and processor safeguards."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace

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

    def test_builds_command_with_validated_sidecar_subtitle_track(self):
        validation = MediaValidator.validate_resolution(1280, 720)
        command = self.processor.build_command(
            "input.mp4",
            "output.mp4",
            validation,
            subtitle_path="captions.srt",
            subtitle_language="eng",
            subtitle_title="English",
        )
        self.assertIn("captions.srt", command)
        self.assertIn("1:0", command)
        self.assertIn("mov_text", command)
        self.assertIn("language=eng", command)
        self.assertIn("title=English", command)
        self.assertNotIn("-sn", command)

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


    def test_process_verifies_normalized_output_resolution(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            source.write_bytes(b"source")
            source_validation = MediaValidator.validate_resolution(3840, 2160)
            output_validation = MediaValidator.validate_resolution(2560, 1440)
            validator = Mock()
            validator.validate_file.side_effect = [
                (None, source_validation),
                (None, output_validation),
            ]
            processor = FFmpegProcessor(
                ffmpeg_path="ffmpeg-test",
                validator=validator,
            )

            def fake_run(command, **kwargs):
                output.write_bytes(b"normalized")
                return SimpleNamespace(returncode=0, stderr="")

            with patch("app.core.ffmpeg_processing.subprocess.run", side_effect=fake_run):
                result = processor.process(source, output)

            self.assertTrue(result.accepted)
            self.assertTrue(output.is_file())
            self.assertEqual(validator.validate_file.call_count, 2)

    def test_process_validates_and_embeds_external_subtitle_file(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            subtitle = Path(directory) / "captions.srt"
            output = Path(directory) / "output.mp4"
            source.write_bytes(b"source")
            subtitle.write_text(
                "1\\n00:00:01,000 --> 00:00:02,000\\nCaption\\n",
                encoding="utf-8",
            )
            validation = MediaValidator.validate_resolution(1280, 720)
            validator = Mock()
            validator.validate_file.side_effect = [
                (None, validation),
                (None, validation),
            ]
            processor = FFmpegProcessor(
                ffmpeg_path="ffmpeg-test",
                validator=validator,
            )

            def fake_run(command, **kwargs):
                output.write_bytes(b"processed")
                self.assertIn(str(subtitle.resolve()), command)
                self.assertIn("mov_text", command)
                self.assertIn("1:0", command)
                return SimpleNamespace(returncode=0, stderr="")

            with patch("app.core.ffmpeg_processing.subprocess.run", side_effect=fake_run):
                result = processor.process(
                    source,
                    output,
                    subtitle_path=subtitle,
                    subtitle_language="eng",
                    subtitle_title="English",
                )

            self.assertTrue(result.accepted)
            self.assertTrue(output.is_file())
            validator.validate_file.assert_any_call(source.resolve())
            validator.validate_file.assert_any_call(output.resolve())

    def test_process_rejects_output_that_still_exceeds_maximum(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            source.write_bytes(b"source")
            source_validation = MediaValidator.validate_resolution(3840, 2160)
            invalid_output = MediaValidator.validate_resolution(3840, 2160)
            validator = Mock()
            validator.validate_file.side_effect = [
                (None, source_validation),
                (None, invalid_output),
            ]
            processor = FFmpegProcessor(
                ffmpeg_path="ffmpeg-test",
                validator=validator,
            )

            def fake_run(command, **kwargs):
                output.write_bytes(b"not-normalized")
                return SimpleNamespace(returncode=0, stderr="")

            with patch("app.core.ffmpeg_processing.subprocess.run", side_effect=fake_run):
                with self.assertRaisesRegex(MediaProcessingError, "1440p"):
                    processor.process(source, output)

    def test_requires_mp4_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mov"
            source.write_bytes(b"test")
            output = Path(directory) / "output.mkv"
            with self.assertRaises(MediaProcessingError):
                self.processor.process(source, output)


if __name__ == "__main__":
    unittest.main()
