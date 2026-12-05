"""Versioned main-data export/import payloads with secret-field redaction.

This utility only serializes and validates portable application data. Remote
GitHub synchronization is intentionally separate and must use a private
repository; never place OAuth tokens or resumable session URLs in exports.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence


DATA_FORMAT = "youtube-manager-ai-main-data"
DATA_SCHEMA_VERSION = 1

UPLOAD_FIELDS = (
    "id", "video_id", "title", "description", "file_path", "channel_id",
    "privacy", "status", "progress", "error", "created_at", "updated_at",
    "queue_job_id", "category_key",
)
QUEUE_FIELDS = (
    "id", "video_file", "source_video_file", "channel_id", "title", "description", "category_id", "privacy",
    "tags", "status", "result", "error", "created_at", "updated_at",
    "category_key", "monetization_risk_level", "monetization_risk_report",
    "monetization_inputs", "monetization_review_status",
    "monetization_reviewed_at", "monetization_approved_at",
    "monetization_review_notes",
)


class DataExchangeError(ValueError):
    """Raised when an export/import payload is malformed or unsupported."""


def _select_fields(record: Mapping[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    return {field: record[field] for field in fields if field in record}


def build_export_payload(
    upload_history: Sequence[Mapping[str, Any]],
    queue_jobs: Sequence[Mapping[str, Any]],
    *,
    include_file_paths: bool = True,
) -> dict[str, Any]:
    """Build portable main-data JSON while excluding session and lease secrets."""
    upload_fields = UPLOAD_FIELDS if include_file_paths else tuple(
        field for field in UPLOAD_FIELDS if field != "file_path"
    )
    queue_fields = QUEUE_FIELDS if include_file_paths else tuple(
        field for field in QUEUE_FIELDS if field != "video_file"
    )

    uploads = [_select_fields(record, upload_fields) for record in upload_history]
    jobs = [_select_fields(record, queue_fields) for record in queue_jobs]
    for upload in uploads:
        if upload.get("status") == "uploading":
            upload["status"] = "interrupted"
    for job in jobs:
        if job.get("status") == "uploading":
            job["status"] = "interrupted"

    # Normalize JSON-encoded DB fields and redact arbitrary API response bodies.
    for job in jobs:
        tags = job.get("tags", [])
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except json.JSONDecodeError as error:
                raise DataExchangeError("Queue job tags contain invalid JSON.") from error
        if not isinstance(tags, list):
            raise DataExchangeError("Queue job tags must be a list.")
        job["tags"] = tags

        risk_report = job.get("monetization_risk_report", {})
        if isinstance(risk_report, str):
            try:
                risk_report = json.loads(risk_report)
            except json.JSONDecodeError as error:
                raise DataExchangeError(
                    "Monetization risk report contains invalid JSON."
                ) from error
        if not isinstance(risk_report, dict):
            raise DataExchangeError("Monetization risk report must be an object.")
        job["monetization_risk_report"] = risk_report

        risk_inputs = job.get("monetization_inputs", {})
        if isinstance(risk_inputs, str):
            try:
                risk_inputs = json.loads(risk_inputs)
            except json.JSONDecodeError as error:
                raise DataExchangeError(
                    "Monetization review inputs contain invalid JSON."
                ) from error
        if not isinstance(risk_inputs, dict):
            raise DataExchangeError("Monetization review inputs must be an object.")
        job["monetization_inputs"] = risk_inputs

        if job.get("monetization_risk_level", "unknown") not in {
            "low", "medium", "high", "unknown"
        }:
            raise DataExchangeError("Queue job contains an invalid monetization risk level.")
        if job.get("monetization_review_status", "pending") not in {
            "pending", "cleared", "approved", "rejected"
        }:
            raise DataExchangeError("Queue job contains an invalid monetization review status.")

        result = job.get("result")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError as error:
                raise DataExchangeError("Queue job result contains invalid JSON.") from error
        if result is not None:
            if not isinstance(result, dict):
                raise DataExchangeError("Queue job result must be an object.")
            video_id = result.get("id") or result.get("video_id")
            job["result"] = {"video_id": video_id} if video_id else None

    return {
        "format": DATA_FORMAT,
        "schema_version": DATA_SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "upload_history": uploads,
        "queue_jobs": jobs,
    }


def validate_import_payload(payload: Any) -> dict[str, Any]:
    """Validate schema and normalize import data without writing to the database."""
    if not isinstance(payload, dict):
        raise DataExchangeError("Import payload must be a JSON object.")
    if payload.get("format") != DATA_FORMAT:
        raise DataExchangeError("Unrecognized data export format.")
    if payload.get("schema_version") != DATA_SCHEMA_VERSION:
        raise DataExchangeError(
            f"Unsupported data schema version: {payload.get('schema_version')!r}."
        )

    uploads = payload.get("upload_history")
    jobs = payload.get("queue_jobs")
    if not isinstance(uploads, list) or not isinstance(jobs, list):
        raise DataExchangeError("Upload history and queue jobs must be arrays.")

    valid_privacy = {"private", "unlisted", "public"}
    valid_upload_status = {"queued", "completed", "failed", "interrupted"}
    valid_queue_status = {"queued", "completed", "failed", "interrupted"}

    validated_uploads = []
    for record in uploads:
        if not isinstance(record, dict):
            raise DataExchangeError("Every upload history item must be an object.")
        if not isinstance(record.get("title"), str) or not record["title"].strip():
            raise DataExchangeError("Upload history items require a non-empty title.")
        if record.get("privacy", "private") not in valid_privacy:
            raise DataExchangeError("Upload history contains invalid privacy setting.")
        if record.get("status", "queued") not in valid_upload_status:
            raise DataExchangeError("Upload history contains an unsupported status.")
        progress = record.get("progress", 0)
        if isinstance(progress, bool) or not isinstance(progress, (int, float)):
            raise DataExchangeError("Upload progress must be numeric.")
        if not 0 <= progress <= 100:
            raise DataExchangeError("Upload progress must be between 0 and 100.")
        validated_uploads.append(_select_fields(record, UPLOAD_FIELDS))

    validated_jobs = []
    for record in jobs:
        if not isinstance(record, dict):
            raise DataExchangeError("Every queue job item must be an object.")
        if not isinstance(record.get("title"), str) or not record["title"].strip():
            raise DataExchangeError("Queue jobs require a non-empty title.")
        if record.get("privacy", "private") not in valid_privacy:
            raise DataExchangeError("Queue job contains invalid privacy setting.")
        if record.get("status", "queued") not in valid_queue_status:
            raise DataExchangeError("Import may not contain active uploading jobs.")
        tags = record.get("tags", [])
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except json.JSONDecodeError as error:
                raise DataExchangeError("Queue job tags contain invalid JSON.") from error
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise DataExchangeError("Queue job tags must be an array of strings.")
        result = record.get("result")
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except json.JSONDecodeError as error:
                raise DataExchangeError("Queue job result contains invalid JSON.") from error
        if result is not None and not isinstance(result, dict):
            raise DataExchangeError("Queue job result must be an object.")
        video_id = (result or {}).get("id") or (result or {}).get("video_id")

        risk_level = record.get("monetization_risk_level", "unknown")
        if risk_level not in {"low", "medium", "high", "unknown"}:
            raise DataExchangeError("Queue job contains an invalid monetization risk level.")

        review_status = record.get("monetization_review_status", "pending")
        if review_status not in {"pending", "cleared", "approved", "rejected"}:
            raise DataExchangeError("Queue job contains an invalid monetization review status.")

        risk_report = record.get("monetization_risk_report", {})
        if isinstance(risk_report, str):
            try:
                risk_report = json.loads(risk_report)
            except json.JSONDecodeError as error:
                raise DataExchangeError(
                    "Monetization risk report contains invalid JSON."
                ) from error
        if not isinstance(risk_report, dict):
            raise DataExchangeError("Monetization risk report must be an object.")

        risk_inputs = record.get("monetization_inputs", {})
        if isinstance(risk_inputs, str):
            try:
                risk_inputs = json.loads(risk_inputs)
            except json.JSONDecodeError as error:
                raise DataExchangeError(
                    "Monetization review inputs contain invalid JSON."
                ) from error
        if not isinstance(risk_inputs, dict):
            raise DataExchangeError("Monetization review inputs must be an object.")

        normalized = _select_fields(record, QUEUE_FIELDS)
        normalized["tags"] = tags
        normalized["result"] = {"video_id": video_id} if video_id else None
        normalized["monetization_risk_level"] = risk_level
        normalized["monetization_review_status"] = review_status
        normalized["monetization_risk_report"] = risk_report
        normalized["monetization_inputs"] = risk_inputs
        validated_jobs.append(normalized)

    return {
        "format": DATA_FORMAT,
        "schema_version": DATA_SCHEMA_VERSION,
        "upload_history": validated_uploads,
        "queue_jobs": validated_jobs,
    }


def export_to_json(payload: Mapping[str, Any], *, indent: int = 2) -> str:
    """Encode an export payload as UTF-8-compatible JSON text."""
    validated = validate_import_payload(payload)
    return json.dumps(validated, ensure_ascii=False, indent=indent)
