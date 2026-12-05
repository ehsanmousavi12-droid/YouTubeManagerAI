"""Optional sidecar subtitle validation and soft-subtitle mux command builder.

Subtitle muxing is a separate operation; video normalization does not silently
remove or alter a user's subtitle files.
"""
from __future__ import annotations

from pathlib import Path

from app.core.app_paths import get_ffmpeg_executable


class SubtitleProcessingError(ValueError):
    """Raised for invalid subtitle files or unsupported output configuration."""


class SubtitleProcessor:
    SUPPORTED_EXTENSIONS = {".srt", ".vtt"}

    def __init__(self, ffmpeg_path: str | None = None) -> None:
        self.ffmpeg_path = ffmpeg_path or get_ffmpeg_executable("ffmpeg")
        if not self.ffmpeg_path:
            raise FileNotFoundError(
                "FFmpeg was not found. Configure its executable path or add it to PATH."
            )

    @classmethod
    def validate_sidecar(cls, subtitle_path: str | Path) -> Path:
        path = Path(subtitle_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(str(path))
        if path.suffix.lower() not in cls.SUPPORTED_EXTENSIONS:
            raise SubtitleProcessingError(
                "Subtitle format must be .srt or .vtt."
            )
        try:
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as error:
            raise SubtitleProcessingError(
                "Subtitle file must be UTF-8 encoded."
            ) from error
        if not content.strip():
            raise SubtitleProcessingError("Subtitle file is empty.")

        normalized = content.lstrip()
        if path.suffix.lower() == ".vtt":
            if not normalized.startswith("WEBVTT"):
                raise SubtitleProcessingError(
                    "WebVTT file must begin with the WEBVTT header."
                )
            has_timing = "-->" in normalized
        else:
            has_timing = "-->" in normalized
            if not has_timing:
                raise SubtitleProcessingError(
                    "SRT file does not contain a subtitle timing line."
                )
        if not has_timing:
            raise SubtitleProcessingError(
                "Subtitle file does not contain a timing line."
            )
        return path

    def build_mux_command(
        self,
        video_path: str | Path,
        subtitle_path: str | Path,
        output_path: str | Path,
        *,
        language: str = "eng",
        title: str = "Subtitles",
        overwrite: bool = False,
    ) -> list[str]:
        video = Path(video_path).expanduser().resolve()
        subtitle = self.validate_sidecar(subtitle_path)
        output = Path(output_path).expanduser().resolve()

        if not video.is_file():
            raise FileNotFoundError(str(video))
        if output.suffix.lower() != ".mp4":
            raise SubtitleProcessingError("Subtitle mux output must be an .mp4 file.")
        if video == output:
            raise SubtitleProcessingError("Input and output paths must be different.")
        if output.exists() and not overwrite:
            raise FileExistsError(str(output))
        if not language.strip():
            raise SubtitleProcessingError("Subtitle language code is required.")
        if not title.strip():
            raise SubtitleProcessingError("Subtitle track title is required.")

        return [
            self.ffmpeg_path,
            "-hide_banner",
            "-nostdin",
            "-loglevel", "error",
            "-y" if overwrite else "-n",
            "-i", str(video),
            "-i", str(subtitle),
            "-map", "0",
            "-map", "1:0",
            "-c", "copy",
            "-c:s", "mov_text",
            "-metadata:s:s:0", f"language={language}",
            "-metadata:s:s:0", f"title={title}",
            "-movflags", "+faststart",
            str(output),
        ]
