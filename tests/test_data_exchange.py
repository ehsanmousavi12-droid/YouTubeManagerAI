"""Tests for safe data export/import validation."""
import json
import unittest

from app.core.data_exchange import (
    DATA_FORMAT,
    DATA_SCHEMA_VERSION,
    DataExchangeError,
    build_export_payload,
    export_to_json,
    validate_import_payload,
)


class DataExchangeTests(unittest.TestCase):
    def sample(self):
        uploads = [{
            "id": 3,
            "title": "sample",
            "description": "desc",
            "file_path": "D:/private/clip.mp4",
            "channel_id": "channel",
            "privacy": "private",
            "status": "uploading",
            "progress": 30,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "queue_job_id": 8,
        }]
        jobs = [{
            "id": 8,
            "video_file": "D:/private/clip.mp4",
            "title": "sample",
            "description": "desc",
            "category_id": "22",
            "privacy": "private",
            "tags": '["tag"]',
            "status": "uploading",
            "result": '{"id":"yt-id","access_token":"sensitive"}',
            "error": None,
            "owner_id": "worker-secret",
            "lease_expires_at": "future",
            "resumable_session_uri": "https://sensitive-upload-session",
            "file_signature": "secret-signature",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }]
        return uploads, jobs

    def test_export_redacts_session_and_worker_secrets(self):
        uploads, jobs = self.sample()
        payload = build_export_payload(uploads, jobs)
        job = payload["queue_jobs"][0]
        self.assertNotIn("owner_id", job)
        self.assertNotIn("lease_expires_at", job)
        self.assertNotIn("resumable_session_uri", job)
        self.assertNotIn("file_signature", job)
        self.assertEqual(job["result"], {"video_id": "yt-id"})
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(payload["upload_history"][0]["status"], "interrupted")

    def test_path_redacted_export_serializes_and_validates(self):
        uploads, jobs = self.sample()
        payload = build_export_payload(uploads, jobs, include_file_paths=False)
        text = export_to_json(payload)
        restored = validate_import_payload(json.loads(text))
        self.assertNotIn("file_path", restored["upload_history"][0])
        self.assertNotIn("video_file", restored["queue_jobs"][0])

    def test_payload_schema_fields_are_present(self):
        uploads, jobs = self.sample()
        payload = build_export_payload(uploads, jobs)
        self.assertEqual(payload["format"], DATA_FORMAT)
        self.assertEqual(payload["schema_version"], DATA_SCHEMA_VERSION)
        self.assertIn("exported_at", payload)

    def test_unknown_format_rejected(self):
        with self.assertRaisesRegex(DataExchangeError, "Unrecognized"):
            validate_import_payload({"format": "other", "schema_version": 1})

    def test_unsupported_schema_rejected(self):
        with self.assertRaisesRegex(DataExchangeError, "Unsupported"):
            validate_import_payload({
                "format": DATA_FORMAT,
                "schema_version": DATA_SCHEMA_VERSION + 1,
                "upload_history": [],
                "queue_jobs": [],
            })

    def test_active_uploading_job_rejected_on_import(self):
        with self.assertRaisesRegex(DataExchangeError, "active uploading"):
            validate_import_payload({
                "format": DATA_FORMAT,
                "schema_version": DATA_SCHEMA_VERSION,
                "upload_history": [],
                "queue_jobs": [{
                    "title": "active",
                    "video_file": "clip.mp4",
                    "privacy": "private",
                    "status": "uploading",
                }],
            })

    def test_invalid_privacy_rejected(self):
        with self.assertRaisesRegex(DataExchangeError, "privacy"):
            validate_import_payload({
                "format": DATA_FORMAT,
                "schema_version": DATA_SCHEMA_VERSION,
                "upload_history": [],
                "queue_jobs": [{
                    "title": "sample",
                    "video_file": "clip.mp4",
                    "privacy": "secret",
                    "status": "queued",
                }],
            })

    def test_malformed_json_encoded_tags_rejected(self):
        uploads, jobs = self.sample()
        jobs[0]["tags"] = "{invalid"
        with self.assertRaisesRegex(DataExchangeError, "tags"):
            build_export_payload(uploads, jobs)

    def test_upload_history_invalid_status_rejected(self):
        with self.assertRaisesRegex(DataExchangeError, "status"):
            validate_import_payload({
                "format": DATA_FORMAT,
                "schema_version": DATA_SCHEMA_VERSION,
                "upload_history": [{"title": "sample", "status": "uploading"}],
                "queue_jobs": [],
            })

    def test_upload_history_invalid_progress_rejected(self):
        with self.assertRaisesRegex(DataExchangeError, "progress"):
            validate_import_payload({
                "format": DATA_FORMAT,
                "schema_version": DATA_SCHEMA_VERSION,
                "upload_history": [{"title": "sample", "progress": 101}],
                "queue_jobs": [],
            })

    def test_queue_result_is_reduced_to_video_id(self):
        payload = {
            "format": DATA_FORMAT,
            "schema_version": DATA_SCHEMA_VERSION,
            "upload_history": [],
            "queue_jobs": [{
                "title": "sample",
                "tags": [],
                "result": {"video_id": "abc", "access_token": "must-not-import"},
            }],
        }
        validated = validate_import_payload(payload)
        self.assertEqual(validated["queue_jobs"][0]["result"], {"video_id": "abc"})

    def test_non_string_tags_rejected(self):
        payload = {
            "format": DATA_FORMAT,
            "schema_version": DATA_SCHEMA_VERSION,
            "upload_history": [],
            "queue_jobs": [{"title": "sample", "tags": [1, 2]}],
        }
        with self.assertRaisesRegex(DataExchangeError, "strings"):
            validate_import_payload(payload)


if __name__ == "__main__":
    unittest.main()
