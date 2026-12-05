"""Integration tests for persistent normalized media paths."""
import tempfile
import unittest
from pathlib import Path

from app.core.monetization_risk_checker import MonetizationRiskChecker
from app.database.database import Database


class DatabaseMediaPathTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.database = Database(self.root / "app.sqlite3")

    def tearDown(self):
        self.tempdir.cleanup()

    def approve_low_risk_job(self, job_id):
        inputs = {
            "footage_source": "original",
            "has_transformative_commentary": False,
            "music_rights_confirmed": True,
            "reused_content": False,
            "synthetic_media_disclosure_needed": False,
            "known_policy_sensitive_topic": False,
        }
        report = MonetizationRiskChecker().evaluate(
            title="Test video",
            description="",
            **inputs,
        )
        report_data = {
            "overall_level": report.overall_level.value,
            "findings": [
                {
                    "key": item.key,
                    "level": item.level.value,
                    "message": item.message,
                    "recommendation": item.recommendation,
                }
                for item in report.findings
            ],
            "disclaimer": report.disclaimer,
        }
        self.database.save_monetization_review(
            job_id=job_id,
            risk_level=report.overall_level.value,
            report=report_data,
            inputs=inputs,
            review_status="cleared",
        )

    def test_normalized_path_is_persisted_and_original_is_retained(self):
        original_path = self.root / "original_4k.mp4"
        original_path.write_bytes(b"original-source")
        original = str(original_path)
        processed = str(self.root / "processed_1440p.mp4")
        created = self.database.create_queue_job_with_history(
            video_file=original,
            title="Test video",
            channel_id="channel-1",
        )
        job_id = created["job_id"]
        self.approve_low_risk_job(job_id)
        self.assertTrue(self.database.claim_queue_job(job_id, "worker-1"))

        self.database.update_queue_job_media_path(
            job_id,
            "worker-1",
            processed,
        )

        job = self.database.get_queue_job(job_id)
        history = self.database.get_upload_for_queue_job(job_id)
        self.assertEqual(job["video_file"], processed)
        self.assertEqual(job["source_video_file"], original)
        self.assertEqual(job["channel_id"], "channel-1")
        self.assertEqual(history["file_path"], original)
        self.assertEqual(history["channel_id"], "channel-1")

    def test_media_path_update_requires_current_worker_owner(self):
        created = self.database.create_queue_job_with_history(
            video_file="source.mp4",
            title="Test video",
        )
        job_id = created["job_id"]
        with self.assertRaises(RuntimeError):
            self.database.update_queue_job_media_path(
                job_id,
                "not-the-owner",
                "processed.mp4",
            )


if __name__ == "__main__":
    unittest.main()
