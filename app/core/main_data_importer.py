"""Atomic merge-import of portable main-data JSON into SQLite.

This importer never touches OAuth token files, lease owners, or resumable session
URIs. Existing records are deduplicated conservatively using stable metadata.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.core.data_exchange import validate_import_payload


class MainDataImportError(RuntimeError):
    """Raised when a data import cannot be safely applied."""


class MainDataImporter:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path).expanduser().resolve()
        if not self.database_path.is_file():
            raise FileNotFoundError(str(self.database_path))

    def import_payload(self, payload: Any) -> dict[str, int]:
        validated = validate_import_payload(payload)
        db = sqlite3.connect(str(self.database_path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        queue_id_map: dict[int, int] = {}
        inserted_jobs = 0
        inserted_uploads = 0
        skipped_jobs = 0
        skipped_uploads = 0

        try:
            db.execute("BEGIN IMMEDIATE")
            queue_records = validated["queue_jobs"]
            for record in queue_records:
                source_id = record.get("id")
                identity = (
                    record.get("title", ""),
                    record.get("video_file", ""),
                    record.get("created_at", ""),
                )
                existing = db.execute("""
                    SELECT id FROM queue_jobs
                    WHERE title = ? AND video_file = ? AND created_at = ?
                    LIMIT 1
                """, identity).fetchone()
                if existing:
                    if source_id is not None:
                        queue_id_map[source_id] = int(existing["id"])
                    skipped_jobs += 1
                    continue

                fields = (
                    "video_file", "source_video_file", "channel_id", "title", "description", "category_id",
                    "privacy", "tags", "status", "result", "error",
                    "created_at", "updated_at", "category_key",
                    "monetization_risk_level", "monetization_risk_report",
                    "monetization_inputs", "monetization_review_status",
                    "monetization_reviewed_at", "monetization_approved_at",
                    "monetization_review_notes",
                )
                values = []
                for field in fields:
                    value = record.get(field)
                    if field == "category_key" and not value:
                        value = "uncategorized"
                    elif field == "monetization_risk_level" and not value:
                        value = "unknown"
                    elif field in {"monetization_risk_report", "monetization_inputs"}:
                        value = json.dumps(value or {}, ensure_ascii=False)
                    elif field == "monetization_review_status":
                        # Approval from another installation is never portable.
                        value = "pending"
                    elif field == "monetization_approved_at":
                        value = None
                    if field in {"tags", "result"} and value is not None:
                        value = json.dumps(value, ensure_ascii=False)
                    values.append(value)
                placeholders = ", ".join("?" for _ in fields)
                cursor = db.execute(
                    f"INSERT INTO queue_jobs ({', '.join(fields)}) "
                    f"VALUES ({placeholders})",
                    values,
                )
                if source_id is not None:
                    queue_id_map[source_id] = int(cursor.lastrowid)
                inserted_jobs += 1

            upload_records = validated["upload_history"]
            for record in upload_records:
                identity = (
                    record.get("video_id"),
                    record.get("title", ""),
                    record.get("file_path", ""),
                    record.get("created_at", ""),
                    record.get("channel_id"),
                )
                existing = db.execute("""
                    SELECT id FROM upload_history
                    WHERE video_id IS ? AND title = ? AND file_path = ?
                      AND created_at = ? AND channel_id IS ?
                    LIMIT 1
                """, identity).fetchone()
                if existing:
                    skipped_uploads += 1
                    continue

                fields = (
                    "video_id", "title", "description", "file_path",
                    "channel_id", "privacy", "status", "progress", "error",
                    "created_at", "updated_at", "queue_job_id", "category_key",
                )
                values = [
                    record.get(field, "uncategorized")
                    if field == "category_key" else record.get(field)
                    for field in fields
                ]
                source_queue_id = record.get("queue_job_id")
                values[-2] = queue_id_map.get(source_queue_id)
                placeholders = ", ".join("?" for _ in fields)
                db.execute(
                    f"INSERT INTO upload_history ({', '.join(fields)}) "
                    f"VALUES ({placeholders})",
                    values,
                )
                inserted_uploads += 1

            db.commit()
        except Exception as error:
            db.rollback()
            raise MainDataImportError(f"Main-data import rolled back: {error}") from error
        finally:
            db.close()

        return {
            "queue_jobs_inserted": inserted_jobs,
            "queue_jobs_skipped": skipped_jobs,
            "upload_history_inserted": inserted_uploads,
            "upload_history_skipped": skipped_uploads,
        }
