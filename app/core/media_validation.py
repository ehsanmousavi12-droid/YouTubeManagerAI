"""Video metadata probing and resolution-policy validation.

Resolution policy:
- Reject source media when its shorter edge is below 480 pixels.
- Accept sources at or above 480p.
- Never upscale.
- Downscale media exceeding the 1440p bounds, preserving aspect ratio:
  landscape <= 2560x1440, portrait <= 1440x2560, square <= 1440x1440.
- Detect likely YouTube Shorts candidates by aspect ratio and duration. This
  is a technical candidate flag, not a guarantee of YouTube classification.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.app_paths import get_ffmpeg_executable


MIN_SHORT_EDGE = 480
MAX_LANDSCAPE_WIDTH = 2560
MAX_LANDSCAPE_HEIGHT = 1440
MAX_PORTRAIT_WIDTH = 1440
MAX_PORTRAIT_HEIGHT = 2560
MAX_SQUARE_EDGE = 1440
SHORTS_MAX_DURATION_SECONDS = 180.0
SHORTS_MAX_ASPECT_RATIO = 1.0


@dataclass(frozen=True)
class MediaInfo:
    path: str
    width: int
    height: int
    duration_seconds: float
    video_codec: str = ""
    format_name: str = ""

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height

    @property
    def orientation(self) -> str:
        if self.width > self.height:
            return "landscape"
        if self.height > self.width:
            return "portrait"
        return "square"

    @property
    def is_shorts_candidate(self) -> bool:
        return (
            self.duration_seconds > 0
            and self.duration_seconds <= SHORTS_MAX_DURATION_SECONDS
            and self.aspect_ratio <= SHORTS_MAX_ASPECT_RATIO
        )


@dataclass(frozen=True)
class ResolutionValidation:
    accepted: bool
    message: str
    source_width: int
    source_height: int
    output_width: int | None = None
    output_height: int | None = None
    requires_downscale: bool = False

    @property
    def output_dimensions(self) -> tuple[int, int] | None:
        if self.output_width is None or self.output_height is None:
            return None
        return (self.output_width, self.output_height)


class MediaProbeError(RuntimeError):
    """Raised when FFprobe cannot inspect a media file."""


class MediaValidator:
    def __init__(self, ffprobe_path: str | None = None) -> None:
        configured = ffprobe_path or get_ffmpeg_executable("ffprobe")
        if not configured:
            raise FileNotFoundError(
                "FFprobe was not found. Configure its executable path or add "
                "FFmpeg's bin directory to PATH."
            )
        self.ffprobe_path = configured

    def probe(self, video_path: str | Path) -> MediaInfo:
        path = Path(video_path)
        if not path.is_file():
            raise FileNotFoundError(str(path))

        command = [
            self.ffprobe_path,
            "-v", "error",
            "-show_streams",
            "-show_format",
            "-of", "json",
            str(path),
        ]
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if completed.returncode != 0:
            details = completed.stderr.strip() or "Unknown FFprobe error."
            raise MediaProbeError(f"FFprobe failed for '{path}': {details}")

        try:
            payload: dict[str, Any] = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise MediaProbeError("FFprobe returned invalid JSON.") from error

        streams = payload.get("streams", [])
        video_stream = next(
            (
                stream for stream in streams
                if stream.get("codec_type") == "video"
                and not stream.get("disposition", {}).get("attached_pic", 0)
            ),
            None,
        )
        if video_stream is None:
            raise MediaProbeError("The selected file has no video stream.")

        try:
            width = int(video_stream["width"])
            height = int(video_stream["height"])
        except (KeyError, TypeError, ValueError) as error:
            raise MediaProbeError(
                "FFprobe did not return valid video dimensions."
            ) from error

        format_info = payload.get("format", {})
        duration_value = (
            video_stream.get("duration") or format_info.get("duration") or 0
        )
        try:
            duration = float(duration_value)
        except (TypeError, ValueError):
            duration = 0.0

        if width <= 0 or height <= 0:
            raise MediaProbeError("Video dimensions must be positive.")

        return MediaInfo(
            path=str(path),
            width=width,
            height=height,
            duration_seconds=max(duration, 0.0),
            video_codec=str(video_stream.get("codec_name", "")),
            format_name=str(format_info.get("format_name", "")),
        )

    @staticmethod
    def calculate_output_dimensions(
        width: int,
        height: int,
    ) -> tuple[int, int]:
        """Return bounded dimensions; never upscale and keep even pixel sizes."""
        if width <= 0 or height <= 0:
            raise ValueError("Width and height must be positive.")

        if width > height:
            max_width, max_height = (
                MAX_LANDSCAPE_WIDTH,
                MAX_LANDSCAPE_HEIGHT,
            )
        elif height > width:
            max_width, max_height = (
                MAX_PORTRAIT_WIDTH,
                MAX_PORTRAIT_HEIGHT,
            )
        else:
            max_width = max_height = MAX_SQUARE_EDGE

        scale = min(1.0, max_width / width, max_height / height)
        output_width = max(2, int(math.floor(width * scale / 2) * 2))
        output_height = max(2, int(math.floor(height * scale / 2) * 2))
        return output_width, output_height

    @classmethod
    def validate_resolution(
        cls,
        width: int,
        height: int,
    ) -> ResolutionValidation:
        if width <= 0 or height <= 0:
            return ResolutionValidation(
                accepted=False,
                message="Invalid video dimensions.",
                source_width=width,
                source_height=height,
            )

        if min(width, height) < MIN_SHORT_EDGE:
            return ResolutionValidation(
                accepted=False,
                message=(
                    f"Rejected: source is below 480p minimum "
                    f"({width}x{height}). Upscaling is not allowed."
                ),
                source_width=width,
                source_height=height,
            )

        output_width, output_height = cls.calculate_output_dimensions(
            width, height
        )
        requires_downscale = (
            output_width != width or output_height != height
        )

        if requires_downscale:
            message = (
                f"Accepted: downscale from {width}x{height} to "
                f"{output_width}x{output_height}, preserving aspect ratio."
            )
        else:
            message = f"Accepted: {width}x{height} is within policy bounds."

        return ResolutionValidation(
            accepted=True,
            message=message,
            source_width=width,
            source_height=height,
            output_width=output_width,
            output_height=output_height,
            requires_downscale=requires_downscale,
        )

    def validate_file(self, video_path: str | Path) -> tuple[MediaInfo, ResolutionValidation]:
        media_info = self.probe(video_path)
        result = self.validate_resolution(media_info.width, media_info.height)
        return media_info, result
