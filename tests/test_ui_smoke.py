"""Windows/offscreen smoke test for the PySide6 desktop shell."""
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ORIGINAL_DATA_DIR = os.environ.get("YOUTUBE_MANAGER_DATA_DIR")
_TEST_DATA = tempfile.TemporaryDirectory()
os.environ["YOUTUBE_MANAGER_DATA_DIR"] = _TEST_DATA.name

from PySide6.QtWidgets import QApplication

from app.ui.main_window import YouTubeManagerWindow
from app.core.channel_profiles import ChannelProfileRegistry


class DesktopUiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])
    
    @classmethod
    def tearDownClass(cls):
        for widget in cls.application.topLevelWidgets():
            widget.close()
            widget.deleteLater()
        cls.application.processEvents()
        _TEST_DATA.cleanup()
        if _ORIGINAL_DATA_DIR is None:
            os.environ.pop("YOUTUBE_MANAGER_DATA_DIR", None)
        else:
            os.environ["YOUTUBE_MANAGER_DATA_DIR"] = _ORIGINAL_DATA_DIR

    def test_main_window_builds_all_primary_pages(self):
        window = YouTubeManagerWindow()
        self.assertEqual(window.pages.count(), 8)
        self.assertEqual(window.windowTitle(), "YouTube Manager AI")
        self.assertIsNotNone(window.database)
        self.assertIsNotNone(window.queue_table)
        self.assertEqual(window.queue_table.columnCount(), 10)
        self.assertIsNotNone(window.review_monetization_button)
        self.assertIsNotNone(window.schedule_table)
        self.assertIsNotNone(window.github_repo_input)
        self.assertIsNotNone(window.github_status_label)
        self.assertIsNotNone(window.channel_combo)
        self.assertIsNotNone(window.channel_profiles_table)
        self.assertIsNotNone(window.storage_provider_combo)
        self.assertIsNotNone(window.storage_endpoint_input)
        self.assertIsNotNone(window.storage_status_label)
        self.assertIsNotNone(window.channel_rules_format_combo)
        self.assertIsNotNone(window.channel_rules_duplicates_checkbox)
        self.assertIsNotNone(window.channel_rules_monetization_checkbox)
        self.assertIsNotNone(window.channel_rules_subtitles_checkbox)
        self.assertIsNotNone(window.channel_rules_scheduling_checkbox)
        self.assertIsNotNone(window.workspace_auto_sync_checkbox)
        self.assertIsNotNone(window.channel_library_page)
        self.assertIsNotNone(window.channel_library_page.add_asset_button)
        registry = ChannelProfileRegistry(window.database.db_path)
        registry.register(
            "Smoke Test Channel",
            "UC-smoke-test",
            os.path.join(_TEST_DATA.name, "channel-token.json"),
        )
        window.refresh_channel_profiles()
        self.assertEqual(window.channel_combo.count(), 2)
        self.assertEqual(window.channel_combo.itemData(1), "UC-smoke-test")
        window.close()
        window.deleteLater()
        self.application.processEvents()


if __name__ == "__main__":
    unittest.main()
