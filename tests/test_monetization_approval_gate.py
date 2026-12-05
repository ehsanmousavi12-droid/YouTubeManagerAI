"""Persistence and enforcement tests for monetization manual approval."""
import tempfile
import unittest
from pathlib import Path

from app.core.monetization_risk_checker import MonetizationRiskChecker
from app.core.persistent_upload_queue import PersistentUploadQueue
from app.database.database import Database


class MonetizationApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.database = Database(self.root / "app.sqlite3")
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"test-video")

    def tearDown(self):
        self.tempdir.cleanup()

    def create_job(self):
        return self.database.create_queue_job_with_history(
            video_file=str(self.video),
            title="Monetization gate test",
            channel_id="UC-test",
        )["job_id"]

    def save_review(self, job_id, risk_level, review_status):
        inputs = {
            "footage_source": {
                "low": "original",
                "medium": "original",
                "high": "third_party",
                "unknown": "unknown",
            }[risk_level],
            "has_transformative_commentary": False,
            "music_rights_confirmed": risk_level != "medium",
            "reused_content": False,
            "synthetic_media_disclosure_needed": False,
            "known_policy_sensitive_topic": False,
        }
        report = MonetizationRiskChecker().evaluate(
            title="Monetization gate test",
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
        return self.database.save_monetization_review(
            job_id=job_id,
            risk_level=risk_level,
            report=report_data,
            inputs=inputs,
            review_status=review_status,
            notes="Reviewed in test.",
        )

    def test_new_jobs_require_review_before_claim(self):
        job_id = self.create_job()
        job = self.database.get_queue_job(job_id)

        self.assertEqual(job["monetization_risk_level"], "unknown")
        self.assertEqual(job["monetization_review_status"], "pending")
        self.assertFalse(
            self.database.claim_queue_job(job_id, "worker-1", lease_seconds=30)
        )

    def test_high_and_unknown_risk_cannot_be_cleared_without_approval(self):
        for risk_level in ("high", "unknown"):
            with self.subTest(risk_level=risk_level):
                job_id = self.create_job()
                with self.assertRaisesRegex(ValueError, "explicit approval"):
                    self.save_review(job_id, risk_level, "cleared")
                self.assertFalse(
                    self.database.claim_queue_job(
                        job_id, f"worker-{risk_level}", lease_seconds=30
                    )
                )

    def test_high_risk_can_be_claimed_only_after_explicit_approval(self):
        job_id = self.create_job()
        reviewed = self.save_review(job_id, "high", "approved")

        self.assertEqual(reviewed["monetization_review_status"], "approved")
        self.assertIsNotNone(reviewed["monetization_approved_at"])
        self.assertEqual(
            reviewed["monetization_risk_report"]["overall_level"], "high"
        )
        self.assertTrue(
            self.database.claim_queue_job(job_id, "worker-1", lease_seconds=30)
        )

    def test_low_and_medium_risk_can_be_cleared_after_review(self):
        for risk_level in ("low", "medium"):
            with self.subTest(risk_level=risk_level):
                job_id = self.create_job()
                reviewed = self.save_review(job_id, risk_level, "cleared")
                self.assertEqual(reviewed["monetization_review_status"], "cleared")
                self.assertTrue(
                    self.database.claim_queue_job(
                        job_id, f"worker-{risk_level}", lease_seconds=30
                    )
                )

    def test_rejected_video_cannot_be_claimed(self):
        job_id = self.create_job()
        reviewed = self.save_review(job_id, "high", "rejected")

        self.assertEqual(reviewed["monetization_review_status"], "rejected")
        self.assertFalse(
            self.database.claim_queue_job(job_id, "worker-1", lease_seconds=30)
        )

    def test_tampered_low_risk_report_is_rejected(self):
        job_id = self.create_job()
        inputs = {
            "footage_source": "third_party",
            "has_transformative_commentary": False,
            "music_rights_confirmed": True,
            "reused_content": False,
            "synthetic_media_disclosure_needed": False,
            "known_policy_sensitive_topic": False,
        }
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.database.save_monetization_review(
                job_id=job_id,
                risk_level="low",
                report={
                    "overall_level": "low",
                    "findings": [],
                    "disclaimer": "Forged report.",
                },
                inputs=inputs,
                review_status="cleared",
            )
        self.assertFalse(
            self.database.claim_queue_job(job_id, "worker-forged", lease_seconds=30)
        )

    def test_source_file_change_invalidates_prior_approval(self):
        job_id = self.create_job()
        self.save_review(job_id, "low", "cleared")
        self.video.write_bytes(b"changed-source-video-content")

        self.assertFalse(
            self.database.claim_queue_job(job_id, "worker-after-change", lease_seconds=30)
        )
        job = self.database.get_queue_job(job_id)
        self.assertEqual(job["monetization_review_status"], "pending")
        self.assertEqual(job["monetization_risk_level"], "unknown")
        self.assertIsNone(job["monetization_approved_at"])

    def test_queue_service_refuses_pending_review_before_upload(self):
        job_id = self.create_job()
        queue = PersistentUploadQueue(
            database=self.database,
            lease_seconds=30,
            heartbeat_interval=5,
        )

        with self.assertRaisesRegex(PermissionError, "Monetization review is required"):
            queue.process_job(job_id)

        job = self.database.get_queue_job(job_id)
        self.assertEqual(job["status"], "queued")
        self.assertIsNone(job["owner_id"])


if __name__ == "__main__":
    unittest.main()
