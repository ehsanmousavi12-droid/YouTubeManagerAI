"""Tests for development and packaged application-data path selection."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.app_paths import (
    get_data_directory,
    get_database_path,
    get_oauth_token_path,
)


class AppPathsTests(unittest.TestCase):
    def test_explicit_environment_override_wins(self):
        with tempfile.TemporaryDirectory() as temp:
            override = Path(temp) / "custom-data"
            with patch.dict(os.environ, {"YOUTUBE_MANAGER_DATA_DIR": str(override)}):
                self.assertEqual(get_data_directory(), override.resolve())
                self.assertTrue(override.is_dir())

    def test_packaged_windows_uses_local_app_data(self):
        with tempfile.TemporaryDirectory() as temp:
            local = Path(temp) / "LocalAppData"
            with patch.dict(os.environ, {
                "LOCALAPPDATA": str(local),
                "YOUTUBE_MANAGER_DATA_DIR": "",
            }, clear=False):
                with patch.object(sys, "frozen", True, create=True):
                    self.assertEqual(
                        get_data_directory(),
                        (local / "YouTubeManagerAI").resolve(),
                    )

    def test_database_and_oauth_paths_share_data_root(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"YOUTUBE_MANAGER_DATA_DIR": temp}):
                self.assertEqual(
                    get_database_path().parent.parent,
                    Path(temp).resolve(),
                )
                self.assertEqual(
                    get_oauth_token_path().parent,
                    Path(temp).resolve(),
                )


if __name__ == "__main__":
    unittest.main()
