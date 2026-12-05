"""Integration tests for the upload service's preflight enforcement."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app.core.upload_service import UploadService


class UploadPreflightIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.database = Mock()
        self.database.get_queue_job.return_value = {
            "status": "uploading",
            "owner_id": "worker-1",
            "result": None,
            "monetization_review_status": "cleared",
        }
        self.database.get_upload_for_queue_job.return_value = {"id": 44}
        self.database.get_all_uploads.return_value = [
            {"id": 1, "status": "completed", "file_path": "old.mp4"},
            {"id": 2, "status": "failed", "file_path": "failed.mp4"},
        ]
        self.uploader = Mock()
        self.uploader.get_channel.return_value = {"id": "channel-1"}
        self.resumable = Mock()
        self.preflight = Mock()
        self.service = UploadService(
            uploader=self.uploader,
            database=self.database,
            resumable_uploader=self.resumable,
            preflight=self.preflight,
        )

    def test_upload_service_refuses_unreviewed_queue_job(self):
        self.database.get_queue_job.return_value["monetization_review_status"] = "pending"

        with self.assertRaisesRegex(PermissionError, "Monetization review is required"):
            self.service.upload(
                video_file="candidate.mp4",
                title="test",
                job_id=7,
                owner_id="worker-1",
            )

        self.uploader.get_channel.assert_not_called()
        self.resumable.upload.assert_not_called()

    def test_preflight_rejection_prevents_resumable_upload(self):
        self.preflight.evaluate.return_value = SimpleNamespace(
            accepted=False,
            errors=("Rejected: source is below 480p minimum.",),
            resolution=None,
        )

        with self.assertRaisesRegex(ValueError, "below 480p"):
            self.service.upload(
                video_file="candidate.mp4",
                title="test",
                job_id=7,
                owner_id="worker-1",
            )

        self.resumable.upload.assert_not_called()
        self.database.update_upload.assert_any_call(
            44, status="uploading", progress=0, clear_error=True
        )
        self.database.update_upload.assert_any_call(
            44, status="failed",
            error="Upload preflight rejected this video: Rejected: source is below 480p minimum."
        )


    def test_4k_source_is_normalized_before_resumable_upload(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source_4k.mp4"
            source.write_bytes(b"source")
            self.preflight.evaluate.return_value = SimpleNamespace(
                accepted=True,
                errors=(),
                resolution=SimpleNamespace(
                    requires_downscale=True,
                    message="Downscale required",
                    source_width=3840,
                    source_height=2160,
                ),
                media_info=SimpleNamespace(
                    width=3840,
                    height=2160,
                    is_shorts_candidate=False,
                ),
                duplicate_matches=(),
            )

            def fake_process(input_path, output_path, overwrite=False):
                Path(output_path).write_bytes(b"normalized")
                return None

            processor = Mock()
            processor.process.side_effect = fake_process
            self.resumable.upload.return_value = {"id": "video-id"}
            service = UploadService(
                uploader=self.uploader,
                database=self.database,
                resumable_uploader=self.resumable,
                preflight=self.preflight,
                media_processor=processor,
            )

            with patch.dict(os.environ, {"YOUTUBE_MANAGER_DATA_DIR": temp}):
                service.upload(
                    video_file=str(source),
                    title="4K video",
                    job_id=7,
                    owner_id="worker-1",
                )

            uploaded_path = self.resumable.upload.call_args.kwargs["video_file"]
            self.assertNotEqual(uploaded_path, str(source))
            self.assertTrue(Path(uploaded_path).is_file())
            processor.process.assert_called_once()
            self.database.update_queue_job_media_path.assert_called_once_with(
                7,
                "worker-1",
                uploaded_path,
            )

    def test_preflight_compares_only_completed_history(self):
        self.preflight.evaluate.return_value = SimpleNamespace(
            accepted=False,
            errors=("duplicate",),
            resolution=None,
        )
        with self.assertRaises(ValueError):
            self.service.upload(
                video_file="candidate.mp4",
                title="test",
                job_id=7,
                owner_id="worker-1",
            )
        kwargs = self.preflight.evaluate.call_args.kwargs
        self.assertEqual(
            [record["id"] for record in kwargs["upload_records"]],
            [1],
        )
        self.assertTrue(kwargs["reject_duplicates"])


if __name__ == "__main__":
    unittest.main()
