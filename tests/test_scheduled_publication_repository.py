"""Unit tests for persistent scheduled publication records."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.scheduled_publication_repository import (
    ScheduledPublicationError,
    ScheduledPublicationRepository,
)


class ScheduledPublicationRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.repo = ScheduledPublicationRepository(
            Path(self.tempdir.name) / "app.sqlite3"
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_schedule_normalizes_datetime_to_utc(self):
        local = datetime(2026, 12, 6, 12, tzinfo=timezone(timedelta(hours=3)))
        record = self.repo.schedule(1, local, "Europe/Moscow")
        self.assertEqual(record["publish_at_utc"], "2026-12-06T09:00:00+00:00")
        self.assertEqual(record["status"], "pending")

    def test_due_listing_uses_utc_order(self):
        now = datetime(2026, 12, 6, 9, tzinfo=timezone.utc)
        self.repo.schedule(1, now - timedelta(minutes=5), "UTC")
        self.repo.schedule(2, now + timedelta(minutes=5), "UTC")
        self.assertEqual([x["queue_job_id"] for x in self.repo.list_due(now)], [1])

    def test_duplicate_queue_job_schedule_rejected(self):
        publish_at = datetime.now(timezone.utc)
        self.repo.schedule(7, publish_at, "UTC")
        with self.assertRaises(ScheduledPublicationError):
            self.repo.schedule(7, publish_at, "UTC")

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ScheduledPublicationError):
            self.repo.schedule(1, datetime(2026, 12, 6, 9), "UTC")

    def test_status_transition_and_no_retransition(self):
        record = self.repo.schedule(1, datetime.now(timezone.utc), "UTC")
        changed = self.repo.set_status(record["schedule_id"], "cancelled")
        self.assertEqual(changed["status"], "cancelled")
        with self.assertRaises(ScheduledPublicationError):
            self.repo.set_status(record["schedule_id"], "dispatched")

    def test_invalid_status_rejected(self):
        record = self.repo.schedule(1, datetime.now(timezone.utc), "UTC")
        with self.assertRaises(ScheduledPublicationError):
            self.repo.set_status(record["schedule_id"], "upload_now")

    def test_failed_schedule_is_terminal(self):
        record = self.repo.schedule(1, datetime.now(timezone.utc), "UTC")
        failed = self.repo.set_status(record["schedule_id"], "failed")
        self.assertEqual(failed["status"], "failed")
        with self.assertRaises(ScheduledPublicationError):
            self.repo.set_status(record["schedule_id"], "dispatched")

    def test_failed_schedule_can_be_rescheduled(self):
        first = self.repo.schedule(1, datetime.now(timezone.utc), "UTC")
        self.repo.set_status(first["schedule_id"], "failed")
        second = self.repo.schedule(
            1,
            datetime.now(timezone.utc) + timedelta(hours=2),
            "Europe/Berlin",
        )
        self.assertEqual(second["schedule_id"], first["schedule_id"])
        self.assertEqual(second["status"], "pending")
        self.assertEqual(second["timezone_name"], "Europe/Berlin")

    def test_list_all_includes_failed_and_cancelled_schedules(self):
        first = self.repo.schedule(1, datetime.now(timezone.utc), "UTC")
        second = self.repo.schedule(2, datetime.now(timezone.utc), "UTC")
        self.repo.set_status(first["schedule_id"], "failed")
        self.repo.set_status(second["schedule_id"], "cancelled")
        self.assertEqual(
            {item["status"] for item in self.repo.list_all()},
            {"failed", "cancelled"},
        )

    def test_invalid_job_id_and_timezone_rejected(self):
        with self.assertRaises(ScheduledPublicationError):
            self.repo.schedule(0, datetime.now(timezone.utc), "UTC")
        with self.assertRaises(ScheduledPublicationError):
            self.repo.schedule(1, datetime.now(timezone.utc), "")


if __name__ == "__main__":
    unittest.main()
