"""Workflow tests proving channel rules are enforced at upload and schedule dispatch."""
import tempfile
import unittest

try:
    import PySide6  # noqa: F401
except ImportError:
    PySide6 = None
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core.rules_engine import ChannelRules, RulesEngine
from app.core.upload_service import UploadService


class ChannelRulesUploadWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.source = Path(self.tempdir.name) / "clip.mp4"
        self.source.write_bytes(b"video")
        self.registry = Mock()
        self.rules = ChannelRules(
            category_key="breaking_news",
            content_format="shorts",
            require_subtitles=True,
        )
        self.registry.get_by_youtube_channel_id.return_value = SimpleNamespace(
            rules=self.rules
        )
        self.database = Mock()
        self.database.db_path = str(Path(self.tempdir.name) / "db.sqlite")
        self.database.get_all_uploads.return_value = []
        self.service = UploadService(
            database=self.database,
            rules_engine=RulesEngine(),
            channel_registry=self.registry,
        )
        self.job = {
            "id": 9,
            "channel_id": "UC-news",
            "category_key": "breaking_news",
            "monetization_review_status": "cleared",
        }
        self.report = SimpleNamespace(
            media_info=SimpleNamespace(
                width=1080,
                height=1920,
                is_shorts_candidate=True,
            ),
            resolution=SimpleNamespace(
                accepted=True,
                source_width=1080,
                source_height=1920,
                requires_downscale=False,
            ),
            duplicate_matches=(),
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_channel_subtitle_requirement_blocks_upload_until_valid_sidecar_exists(self):
        with self.assertRaisesRegex(ValueError, "requires subtitles"):
            self.service._enforce_channel_rules(
                self.job, self.report, str(self.source)
            )

        self.source.with_suffix(".srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nCaption\n",
            encoding="utf-8",
        )
        result = self.service._enforce_channel_rules(
            self.job, self.report, str(self.source)
        )
        self.assertTrue(result.accepted)
        self.registry.get_by_youtube_channel_id.assert_called_with("UC-news")

    def test_shorts_only_channel_rejects_landscape_long_form_media(self):
        landscape_report = SimpleNamespace(
            media_info=SimpleNamespace(
                width=1920,
                height=1080,
                is_shorts_candidate=False,
            ),
            resolution=SimpleNamespace(
                accepted=True,
                source_width=1920,
                source_height=1080,
                requires_downscale=False,
            ),
            duplicate_matches=(),
        )
        self.rules = ChannelRules(
            category_key="breaking_news",
            content_format="shorts",
            require_subtitles=False,
        )
        self.registry.get_by_youtube_channel_id.return_value = SimpleNamespace(
            rules=self.rules
        )
        with self.assertRaisesRegex(ValueError, "only permits shorts"):
            self.service._enforce_channel_rules(
                self.job, landscape_report, str(self.source)
            )

    def test_channel_duplicate_override_is_passed_to_preflight(self):
        self.rules = ChannelRules(
            category_key="breaking_news",
            reject_duplicates=False,
            require_subtitles=False,
        )
        self.registry.get_by_youtube_channel_id.return_value = SimpleNamespace(
            rules=self.rules
        )
        self.service.preflight = Mock()
        self.service.preflight.evaluate.return_value = SimpleNamespace(
            accepted=True,
            errors=(),
            resolution=None,
        )
        self.service._run_upload_preflight(str(self.source), queue_job=self.job)
        self.assertFalse(
            self.service.preflight.evaluate.call_args.kwargs["reject_duplicates"]
        )


    def test_subtitle_sidecar_is_passed_to_media_processor_for_embedding(self):
        subtitle = self.source.with_suffix(".srt")
        subtitle.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\\nCaption\\n",
            encoding="utf-8",
        )
        self.service.media_processor = Mock()
        result_path = self.service._prepare_media_for_upload(
            str(self.source),
            self.report,
            job_id=9,
            owner_id="worker-1",
            subtitle_file=subtitle,
        )
        self.assertNotEqual(result_path, str(self.source))
        self.service.media_processor.process.assert_called_once_with(
            self.source.resolve(),
            Path(result_path),
            overwrite=False,
            subtitle_path=subtitle,
        )
        self.database.update_queue_job_media_path.assert_called_once_with(
            9, "worker-1", result_path
        )


@unittest.skipIf(PySide6 is None, "PySide6 is required for the desktop dispatch test")
class ChannelScheduleDispatchWorkflowTests(unittest.TestCase):
    def test_disabled_channel_schedule_is_skipped_without_dispatch_or_transition(self):
        from app.ui.main_window import QueueProcessingWorker

        database = Mock()
        database.get_queue_job.return_value = {
            "id": 7,
            "channel_id": "UC-disabled-schedule",
            "status": "queued",
            "monetization_review_status": "cleared",
        }
        channel_registry = Mock()
        channel_registry.get_by_youtube_channel_id.return_value = SimpleNamespace(
            rules=SimpleNamespace(scheduling_enabled=False)
        )
        upload_queue = Mock()
        schedule_repository = Mock()
        outcomes = []

        with (
            patch("app.ui.main_window.Database", return_value=database),
            patch("app.ui.main_window.UploadService", return_value=Mock()),
            patch("app.ui.main_window.PersistentUploadQueue", return_value=upload_queue),
            patch("app.ui.main_window.ScheduledPublicationRepository", return_value=schedule_repository),
            patch("app.ui.main_window.ChannelRegistry", return_value=channel_registry),
        ):
            worker = QueueProcessingWorker(
                str(Path(tempfile.gettempdir()) / "test-db.sqlite"),
                [{"queue_job_id": 7, "schedule_id": 88}],
            )
            worker.batch_finished.connect(lambda result: outcomes.extend(result))
            worker.run()

        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["skipped"])
        self.assertIn("scheduling is disabled", outcomes[0]["error"].lower())
        upload_queue.process_job.assert_not_called()
        schedule_repository.set_status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
