"""FFmpeg-based video normalization with enforced media resolution policy.

The processor refuses sources below 480p and never upscales. Sources exceeding
the configured 1440p bounds are downscaled with aspect ratio preserved.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from app.core.media_validation import MediaValidator, ResolutionValidation
from app.core.app_paths import get_ffmpeg_executable


class MediaProcessingError(RuntimeError):
    """Raised when FFmpeg processing cannot be completed."""


class FFmpegProcessor:
    """Normalize videos to MP4/H.264/AAC while applying resolution limits."""

    def __init__(
        self,
        ffmpeg_path: str | None = None,
        validator: MediaValidator | None = None,
        timeout_seconds: int = 4 * 60 * 60,
    ) -> None:
        configured = ffmpeg_path or get_ffmpeg_executable("ffmpeg")
        if not configured:
            raise FileNotFoundError(
                "FFmpeg was not found. Configure its executable path or add "
                "FFmpeg's bin directory to PATH."
            )
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self.ffmpeg_path = configured
        self.validator = validator or MediaValidator()
        self.timeout_seconds = timeout_seconds

    def build_command(
        self,
        input_path: str | Path,
        output_path: str | Path,
        validation: ResolutionValidation,
        overwrite: bool = False,
    ) -> list[str]:
        source = Path(input_path)
        destination = Path(output_path)
        if not validation.accepted or validation.output_dimensions is None:
            raise MediaProcessingError(validation.message)

        command = [
            self.ffmpeg_path,
            "-hide_banner",
            "-nostdin",
            "-loglevel", "error",
            "-y" if overwrite else "-n",
            "-i", str(source),
            "-map", "0:v:0",
            "-map", "0:a?",
            "-sn",
            "-dn",
        ]
        if validation.requires_downscale:
            width, height = validation.output_dimensions
            command.extend([
                "-vf", f"scale={width}:{height}:flags=lanczos",
            ])
        command.extend([
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(destination),
        ])
        return command

    def process(
        self,
        input_path: str | Path,
        output_path: str | Path,
        overwrite: bool = False,
    ) -> ResolutionValidation:
        source = Path(input_path).expanduser().resolve()
        destination = Path(output_path).expanduser().resolve()

        if not source.is_file():
            raise FileNotFoundError(str(source))
        if source == destination:
            raise MediaProcessingError("Input and output paths must be different.")
        if destination.suffix.lower() != ".mp4":
            raise MediaProcessingError("Output filename must use the .mp4 extension.")
        if destination.exists() and not overwrite:
            raise FileExistsError(str(destination))

        try:
            _, validation = self.validator.validate_file(source)
        except (FileNotFoundError, RuntimeError, ValueError) as error:
            raise MediaProcessingError(f"Media preflight failed: {error}") from error

        if not validation.accepted:
            raise MediaProcessingError(validation.message)

        destination.parent.mkdir(parents=True, exist_ok=True)
        command = self.build_command(source, destination, validation, overwrite)
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired as error:
            raise MediaProcessingError(
                f"FFmpeg exceeded the {self.timeout_seconds}-second timeout."
            ) from error
        except OSError as error:
            raise MediaProcessingError(f"Could not launch FFmpeg: {error}") from error

        if completed.returncode != 0:
            details = completed.stderr.strip() or "Unknown FFmpeg error."
            raise MediaProcessingError(f"FFmpeg failed: {details}")
        if not destination.is_file() or destination.stat().st_size == 0:
            raise MediaProcessingError(
                "FFmpeg reported success but the output file is missing or empty."
            )
        try:
            _, output_validation = self.validator.validate_file(destination)
        except (FileNotFoundError, RuntimeError, ValueError) as error:
            raise MediaProcessingError(
                f"Could not verify normalized output media: {error}"
            ) from error
        if not output_validation.accepted or output_validation.requires_downscale:
            raise MediaProcessingError(
                "Normalized output did not satisfy the 1440p resolution policy: "
                f"{output_validation.message}"
            )
        return validation
