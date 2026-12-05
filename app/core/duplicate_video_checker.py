"""Local file fingerprinting and upload-history duplicate detection.

Uses SHA-256 in streaming chunks; this is a local check and does not query
YouTube or remote storage.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from dataclasses import dataclass
from typing import Iterable, Mapping, Any


@dataclass(frozen=True)
class DuplicateMatch:
    file_path: str
    upload_id: int | None
    title: str
    status: str
    video_id: str | None
    fingerprint: str


class DuplicateVideoChecker:
    def __init__(self, chunk_size: int = 1024 * 1024):
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive.")
        self.chunk_size = chunk_size

    def fingerprint(self, file_path: str | Path) -> str:
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise FileNotFoundError(str(path))

        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(self.chunk_size):
                digest.update(chunk)
        return digest.hexdigest()

    def find_matches(
        self,
        file_path: str | Path,
        upload_records: Iterable[Mapping[str, Any]],
    ) -> list[DuplicateMatch]:
        source = Path(file_path).expanduser().resolve()
        target_fingerprint = self.fingerprint(source)
        matches: list[DuplicateMatch] = []

        for record in upload_records:
            recorded_path = record.get("file_path")
            if not recorded_path:
                continue
            candidate = Path(str(recorded_path)).expanduser()
            try:
                if not candidate.is_file():
                    continue
                candidate_resolved = candidate.resolve()
                if candidate_resolved == source:
                    matches.append(self._match(record, target_fingerprint))
                    continue
                if self.fingerprint(candidate_resolved) == target_fingerprint:
                    matches.append(self._match(record, target_fingerprint))
            except OSError:
                # A stale or inaccessible history path should not stop checks.
                continue

        return matches

    @staticmethod
    def _match(
        record: Mapping[str, Any],
        fingerprint: str,
    ) -> DuplicateMatch:
        upload_id = record.get("id")
        video_id = record.get("video_id")
        return DuplicateMatch(
            file_path=str(record.get("file_path") or ""),
            upload_id=int(upload_id) if upload_id is not None else None,
            title=str(record.get("title") or ""),
            status=str(record.get("status") or ""),
            video_id=str(video_id) if video_id else None,
            fingerprint=fingerprint,
        )
