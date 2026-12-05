"""Tests for optional sidecar subtitle validation and mux commands."""
import tempfile
import unittest
from pathlib import Path

from app.core.subtitle_processing import SubtitleProcessingError, SubtitleProcessor


class SubtitleProcessorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.video = self.root / "video.mp4"
        self.video.write_bytes(b"video")
        self.srt = self.root / "captions.srt"
        self.srt.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
            encoding="utf-8",
        )
        self.processor = SubtitleProcessor(ffmpeg_path="ffmpeg-test")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_valid_srt_passes(self):
        self.assertEqual(SubtitleProcessor.validate_sidecar(self.srt), self.srt.resolve())

    def test_valid_vtt_passes(self):
        vtt = self.root / "captions.vtt"
        vtt.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n", encoding="utf-8")
        self.assertEqual(SubtitleProcessor.validate_sidecar(vtt), vtt.resolve())

    def test_invalid_vtt_header_rejected(self):
        vtt = self.root / "bad.vtt"
        vtt.write_text("not a header\n00:00:01.000 --> 00:00:02.000\n", encoding="utf-8")
        with self.assertRaisesRegex(SubtitleProcessingError, "WEBVTT"):
            SubtitleProcessor.validate_sidecar(vtt)

    def test_unsupported_extension_rejected(self):
        file = self.root / "captions.ass"
        file.write_text("content", encoding="utf-8")
        with self.assertRaisesRegex(SubtitleProcessingError, "must be .srt"):
            SubtitleProcessor.validate_sidecar(file)

    def test_empty_file_rejected(self):
        file = self.root / "empty.srt"
        file.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(SubtitleProcessingError, "empty"):
            SubtitleProcessor.validate_sidecar(file)

    def test_mux_command_sets_soft_subtitle_codec_and_metadata(self):
        command = self.processor.build_mux_command(
            self.video, self.srt, self.root / "output.mp4",
            language="eng", title="English", overwrite=False,
        )
        self.assertIn("mov_text", command)
        self.assertIn("language=eng", command)
        self.assertIn("title=English", command)
        self.assertIn("-n", command)

    def test_same_input_output_rejected(self):
        with self.assertRaisesRegex(SubtitleProcessingError, "different"):
            self.processor.build_mux_command(
                self.video, self.srt, self.video, overwrite=True
            )

    def test_non_mp4_output_rejected(self):
        with self.assertRaisesRegex(SubtitleProcessingError, ".mp4"):
            self.processor.build_mux_command(
                self.video, self.srt, self.root / "output.mkv"
            )


if __name__ == "__main__":
    unittest.main()
