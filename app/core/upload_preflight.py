"""Upload preflight gate combining media policy and local duplicate checks.

This module is intentionally side-effect free: it inspects a candidate file and
returns a report. It does not enqueue or upload files and never contacts YouTube.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from app.core.duplicate_video_checker import DuplicateMatch, DuplicateVideoChecker
from app.core.media_validation import MediaInfo, MediaValidator, ResolutionValidation


@dataclass(frozen=True)
class UploadPreflightReport:
    accepted: bool
    file_path: str
    media_info: MediaInfo | None
    resolution: ResolutionValidation | None
    duplicate_matches: tuple[DuplicateMatch, ...]
    errors: tuple[str, ...]

    @property
    def is_duplicate(self) -> bool:
        return bool(self.duplicate_matches)


class UploadPreflight:
    """Run resolution validation and SHA-256 upload-history duplicate checks."""

    def __init__(
        self,
        media_validator: MediaValidator | None = None,
        duplicate_checker: DuplicateVideoChecker | None = None,
    ) -> None:
        self.media_validator = media_validator or MediaValidator()
        self.duplicate_checker = duplicate_checker or DuplicateVideoChecker()

    def evaluate(
        self,
        file_path: str | Path,
        upload_records: Iterable[Mapping[str, Any]] = (),
        reject_duplicates: bool = True,
    ) -> UploadPreflightReport:
        source = Path(file_path).expanduser().resolve()
        errors: list[str] = []

        if not source.is_file():
            return UploadPreflightReport(
                accepted=False,
                file_path=str(source),
                media_info=None,
                resolution=None,
                duplicate_matches=(),
                errors=(f"Selected video file does not exist: {source}",),
            )

        try:
            media_info, resolution = self.media_validator.validate_file(source)
        except (OSError, RuntimeError, ValueError) as error:
            return UploadPreflightReport(
                accepted=False,
                file_path=str(source),
                media_info=None,
                resolution=None,
                duplicate_matches=(),
                errors=(f"Media inspection failed: {error}",),
            )

        if not resolution.accepted:
            errors.append(resolution.message)

        try:
            duplicates = tuple(
                self.duplicate_checker.find_matches(source, upload_records)
            )
        except (OSError, ValueError) as error:
            errors.append(f"Duplicate check failed: {error}")
            duplicates = ()

        if duplicates and reject_duplicates:
            errors.append(
                f"Duplicate detected: matched {len(duplicates)} prior upload-history record(s)."
            )

        return UploadPreflightReport(
            accepted=not errors,
            file_path=str(source),
            media_info=media_info,
            resolution=resolution,
            duplicate_matches=duplicates,
            errors=tuple(errors),
        )
