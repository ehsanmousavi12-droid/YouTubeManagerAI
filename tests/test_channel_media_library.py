"""Tests for channel media libraries and durable cloud sync."""
import hashlib
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from app.core.channel_media_library import ChannelMediaLibrary
from app.core.channel_profiles import ChannelProfileRegistry
from app.core.monetization_risk_checker import MonetizationRiskChecker
from app.database.database import Database


class FakeStorage:
    def __init__(self, fail=False, bad_checksum=False):
        self.fail = fail
        self.bad_checksum = bad_checksum
        self.uploads = []

    def upload_file(self, local_path, object_key):
        if self.fail:
            raise RuntimeError("temporary network failure")
        self.uploads.append((str(local_path), object_key))

    def verify_object(self, object_key, *, expected_sha256, expected_size):
        if self.bad_checksum:
            raise RuntimeError("remote checksum mismatch")
        return True


class FakeResumableStorage(FakeStorage):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail_once = True

    def upload_file_resumable(
        self, local_path, object_key, *, upload_id=None,
        completed_parts=None, checkpoint_callback=None,
    ):
        self.calls.append((upload_id, dict(completed_parts or {})))
        if self.fail_once:
            self.fail_once = False
            checkpoint_callback(
                "saved-upload-id",
                {"1": {"ETag": "part-one", "Size": 5 * 1024 * 1024}},
            )
            raise RuntimeError("simulated process interruption")
        self.assert_resume_state(upload_id, completed_parts)
        checkpoint_callback(None, {})
        self.uploads.append((str(local_path), object_key))

    @staticmethod
    def assert_resume_state(upload_id, completed_parts):
        if upload_id != "saved-upload-id" or "1" not in completed_parts:
            raise AssertionError("Persisted multipart checkpoint was not restored.")


class ChannelMediaLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database_path = self.root / "manager.db"
        self.database = Database(self.database_path)
        self.profiles = ChannelProfileRegistry(self.database_path)
        self.profile = self.profiles.register(
            "Test Channel", "UC_test_channel", "tokens/test.json"
        )
        self.library = ChannelMediaLibrary(
            self.database_path,
            self.root / "channels",
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_reviewed_item(self, source):
        job_id = self.database.create_queue_job(
            video_file=str(source),
            title="Reviewed source video",
            channel_id=self.profile.youtube_channel_id,
            category_key="funny_animals",
        )
        inputs = {"footage_source": "original"}
        report = MonetizationRiskChecker().evaluate(
            title="Reviewed source video",
            footage_source="original",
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
        review_status = (
            "approved"
            if report.overall_level.value in {"high", "unknown"}
            else "cleared"
        )
        self.database.save_monetization_review(
            job_id,
            report.overall_level.value,
            report_data,
            inputs,
            review_status,
        )
        return self.library.import_reviewed_queue_job(job_id)

    def make_source(self, name="clip.mp4", payload=b"video payload"):
        path = self.root / name
        path.write_bytes(payload)
        return path

    def test_workspace_has_independent_channel_library_folders(self):
        first = self.library.ensure_workspace(
            1, channel_id="UC_animals", display_name="Funny Animals"
        )
        second = self.library.ensure_workspace(
            2, channel_id="UC_memes", display_name="Meme Channel"
        )
        for name in (
            "videos", "thumbnails", "subtitles", "project_files",
            "incoming", "approved", "uploaded", "archive",
        ):
            self.assertTrue(Path(first[name]).is_dir())
            self.assertTrue(Path(second[name]).is_dir())
        self.assertNotEqual(first["root"], second["root"])

    def test_add_media_copies_and_verifies_content(self):
        source = self.make_source()
        item = self.library.add_media(
            1, source, channel_id="UC_animals"
        )
        stored = Path(item.library_path)
        self.assertTrue(stored.is_file())
        self.assertEqual(stored.read_bytes(), source.read_bytes())
        self.assertEqual(item.sha256, hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertFalse(item.sync_eligible)
        self.assertEqual(stored.parent.name, "videos")

    def test_existing_orphan_library_file_is_verified_and_repaired(self):
        source = self.make_source(payload=b"trusted source bytes")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        folders = self.library.ensure_workspace(
            1, channel_id="UC_test_channel", display_name="Test Channel"
        )
        orphan = Path(folders["videos"]) / f"{digest}_clip.mp4"
        orphan.write_bytes(b"corrupt orphan")
        item = self.library.add_media(
            1, source, channel_id="UC_test_channel", display_name="Test Channel"
        )
        self.assertEqual(Path(item.library_path).read_bytes(), source.read_bytes())

    def test_same_content_is_deduplicated_within_channel(self):
        first_source = self.make_source("first.mp4", b"same content")
        second_source = self.make_source("second.mp4", b"same content")
        first = self.library.add_media(1, first_source)
        second = self.library.add_media(1, second_source)
        self.assertEqual(first.item_id, second.item_id)
        self.assertEqual(len(self.library.list_items(1)), 1)

    def test_same_content_is_kept_separately_for_different_channels(self):
        source = self.make_source()
        first = self.library.add_media(1, source)
        second = self.library.add_media(2, source)
        self.assertNotEqual(first.item_id, second.item_id)
        self.assertNotEqual(first.library_path, second.library_path)

    def test_invalid_media_kind_and_missing_source_are_rejected(self):
        source = self.make_source()
        with self.assertRaisesRegex(ValueError, "Unsupported library"):
            self.library.add_media(1, source, media_kind="../escape")
        with self.assertRaises(FileNotFoundError):
            self.library.add_media(1, self.root / "missing.mp4")

    def test_import_requires_current_guardian_review(self):
        source = self.make_source()
        job_id = self.database.create_queue_job(
            video_file=str(source),
            title="Not reviewed",
            channel_id=self.profile.youtube_channel_id,
        )
        with self.assertRaisesRegex(PermissionError, "must pass Monetization Guardian"):
            self.library.import_reviewed_queue_job(job_id)

    def test_reviewed_file_cannot_be_changed_before_library_import(self):
        source = self.make_source()
        job_id = self.database.create_queue_job(
            video_file=str(source),
            title="Reviewed source video",
            channel_id=self.profile.youtube_channel_id,
        )
        inputs = {"footage_source": "original"}
        report = MonetizationRiskChecker().evaluate(
            title="Reviewed source video", footage_source="original"
        )
        report_data = {
            "overall_level": report.overall_level.value,
            "findings": [
                {"key": item.key, "level": item.level.value,
                 "message": item.message, "recommendation": item.recommendation}
                for item in report.findings
            ],
            "disclaimer": report.disclaimer,
        }
        status = "approved" if report.overall_level.value in {"high", "unknown"} else "cleared"
        self.database.save_monetization_review(
            job_id, report.overall_level.value, report_data, inputs, status
        )
        source.write_bytes(b"changed after review")
        with self.assertRaisesRegex(PermissionError, "changed after monetization review"):
            self.library.import_reviewed_queue_job(job_id)

    def test_review_revocation_blocks_sync_enqueue(self):
        import sqlite3
        source = self.make_source()
        item = self.make_reviewed_item(source)
        with closing(sqlite3.connect(self.database_path)) as db, db:
            db.execute(
                "UPDATE queue_jobs SET monetization_review_status='rejected' WHERE id=?",
                (item.guardian_job_id,),
            )
        with self.assertRaisesRegex(PermissionError, "no longer cleared or approved"):
            self.library.enqueue_sync(
                item.item_id,
                provider_key="cloudflare_r2",
                bucket="media",
                explicitly_requested=True,
            )
    def test_review_revocation_after_enqueue_blocks_transfer(self):
        import sqlite3
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            explicitly_requested=True,
        )
        with closing(sqlite3.connect(self.database_path)) as db, db:
            db.execute(
                "UPDATE queue_jobs SET monetization_review_status='rejected' WHERE id=?",
                (item.guardian_job_id,),
            )
        storage = FakeStorage()
        result = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(result.status, "failed")
        self.assertIn("no longer cleared or approved", result.error)
        self.assertEqual(storage.uploads, [])
        refreshed = next(
            row for row in self.library.list_items(item.profile_id)
            if row.item_id == item.item_id
        )
        self.assertFalse(refreshed.sync_eligible)

    def test_cloud_sync_requires_explicit_opt_in_or_manual_request(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        with self.assertRaisesRegex(PermissionError, "explicit sync request"):
            self.library.enqueue_sync(
                item.item_id,
                provider_key="cloudflare_r2",
                bucket="media",
            )
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            explicitly_requested=True,
        )
        self.assertEqual(job.status, "queued")

    def test_cloud_sync_requires_item_eligibility(self):
        source = self.make_source()
        item = self.library.add_media(1, source)
        with self.assertRaisesRegex(PermissionError, "not been approved"):
            self.library.enqueue_sync(
                item.item_id,
                provider_key="cloudflare_r2",
                bucket="media",
                explicitly_requested=True,
            )

    def test_telegram_and_youtube_are_rejected_for_persistent_sync(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        for provider in ("telegram", "youtube"):
            with self.assertRaisesRegex(ValueError, "not approved"):
                self.library.enqueue_sync(
                    item.item_id,
                    provider_key=provider,
                    bucket="media",
                    explicitly_requested=True,
                )

    def test_sync_job_rejects_mismatched_provider_client(self):
        from types import SimpleNamespace
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            explicitly_requested=True,
        )
        storage = FakeStorage()
        storage.config = SimpleNamespace(
            provider_key="backblaze_b2", bucket="another-bucket"
        )
        failed = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(failed.status, "failed")
        self.assertIn("does not match", failed.error)
        self.assertEqual(storage.uploads, [])

    def test_disabled_channel_cannot_enqueue_cloud_sync(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        self.profiles.set_enabled(self.profile.profile_id, False)
        with self.assertRaisesRegex(PermissionError, "Disabled or missing channel"):
            self.library.enqueue_sync(
                item.item_id,
                provider_key="cloudflare_r2",
                bucket="media",
                explicitly_requested=True,
            )

    def test_sync_job_uploads_and_marks_verified_success(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            object_prefix="production",
            explicitly_requested=True,
        )
        storage = FakeStorage()
        result = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(result.status, "synced")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(storage.uploads), 1)
        self.assertIn("production/channels/1/videos/", result.object_key)

    def test_failed_sync_is_persisted_and_can_be_retried(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="backblaze_b2",
            bucket="media",
            explicitly_requested=True,
        )
        failed = self.library.process_sync_job(job.job_id, FakeStorage(fail=True))
        self.assertEqual(failed.status, "failed")
        self.assertIn("temporary network failure", failed.error)
        queued = self.library.retry_failed_sync(job.job_id)
        self.assertEqual(queued.status, "queued")
        success = self.library.process_sync_job(job.job_id, FakeStorage())
        self.assertEqual(success.status, "synced")
        self.assertEqual(success.attempts, 2)

    def test_multipart_checkpoint_survives_failed_attempt_and_retry(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            explicitly_requested=True,
        )
        storage = FakeResumableStorage()
        failed = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(failed.status, "failed")
        self.library.retry_failed_sync(job.job_id)
        success = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(success.status, "synced")
        self.assertEqual(storage.calls[1][0], "saved-upload-id")
        self.assertIn("1", storage.calls[1][1])

    def test_interrupted_uploading_job_is_requeued_on_library_reopen(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="cloudflare_r2",
            bucket="media",
            explicitly_requested=True,
        )
        import json
        import sqlite3
        with closing(sqlite3.connect(self.database_path)) as db, db:
            db.execute("""
                UPDATE cloud_sync_jobs
                SET status='uploading', multipart_upload_id=?,
                    multipart_parts=?, error=NULL
                WHERE job_id=?
            """, (
                "restart-upload-id",
                json.dumps({"1": {"ETag": "saved-part", "Size": 123}}),
                job.job_id,
            ))
        reopened = ChannelMediaLibrary(
            self.database_path, self.root / "channels"
        )
        self.assertEqual(reopened.recover_interrupted_sync_jobs(), 1)
        recovered = next(
            row for row in reopened.list_sync_jobs(1)
            if row.job_id == job.job_id
        )
        self.assertEqual(recovered.status, "queued")
        with closing(sqlite3.connect(self.database_path)) as db, db:
            state = db.execute("""
                SELECT multipart_upload_id, multipart_parts
                FROM cloud_sync_jobs WHERE job_id=?
            """, (job.job_id,)).fetchone()
        self.assertEqual(state[0], "restart-upload-id")
        self.assertIn("saved-part", state[1])

    def test_sync_rejects_modified_library_file(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="oracle_cloud",
            bucket="media",
            explicitly_requested=True,
        )
        Path(item.library_path).write_bytes(b"tampered")
        storage = FakeStorage()
        failed = self.library.process_sync_job(job.job_id, storage)
        self.assertEqual(failed.status, "failed")
        self.assertIn("changed", failed.error)
        self.assertEqual(storage.uploads, [])

    def test_sync_rejects_remote_integrity_failure(self):
        source = self.make_source()
        item = self.make_reviewed_item(source)
        job = self.library.enqueue_sync(
            item.item_id,
            provider_key="google_cloud",
            bucket="media",
            explicitly_requested=True,
        )
        failed = self.library.process_sync_job(
            job.job_id, FakeStorage(bad_checksum=True)
        )
        self.assertEqual(failed.status, "failed")
        self.assertIn("checksum mismatch", failed.error)


if __name__ == "__main__":
    unittest.main()
