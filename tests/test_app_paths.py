"""Tests for development and packaged application-data path selection."""
import os
import sys
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app.core.app_paths as app_paths

from app.core.app_paths import (
    get_data_directory,
    get_database_path,
    get_oauth_token_path,
    get_ffmpeg_executable,
    get_google_client_secret_path,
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




    def test_ffmpeg_override_directory_is_used(self):
        with tempfile.TemporaryDirectory() as temp:
            executable = Path(temp) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            executable.write_bytes(b"binary")
            with patch.dict(os.environ, {"YOUTUBE_MANAGER_FFMPEG_DIR": temp}):
                self.assertEqual(
                    get_ffmpeg_executable("ffmpeg"),
                    str(executable.resolve()),
                )

    def test_existing_development_ffmpeg_install_is_found(self):
        with tempfile.TemporaryDirectory() as temp:
            legacy = Path(temp) / "development"
            ffmpeg_bin = (
                legacy / "ffmpeg" / "ffmpeg-9.1-essentials_build" / "bin"
            )
            ffmpeg_bin.mkdir(parents=True)
            executable = ffmpeg_bin / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            executable.write_bytes(b"binary")
            with patch.object(app_paths, "LEGACY_DEVELOPMENT_DIR", legacy):
                with patch.dict(os.environ, {"YOUTUBE_MANAGER_FFMPEG_DIR": ""}, clear=False):
                    self.assertEqual(
                        get_ffmpeg_executable("ffprobe"),
                        str(executable.resolve()),
                    )

    def test_development_mode_preserves_legacy_database_location(self):
        with tempfile.TemporaryDirectory() as temp:
            legacy = Path(temp) / "development"
            legacy.mkdir()
            with patch.object(app_paths, "LEGACY_DEVELOPMENT_DIR", legacy):
                with patch.dict(os.environ, {"YOUTUBE_MANAGER_DATA_DIR": ""}, clear=False):
                    with patch.object(sys, "frozen", False, create=True):
                        expected = legacy / "app" / "database"
                        actual = get_database_path()
                        self.assertTrue(
                            os.path.samefile(actual.parent, expected),
                            f"Expected database directory {expected}, got {actual.parent}",
                        )

    def test_packaged_first_run_migrates_existing_database_and_token(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            legacy = root / "legacy"
            local = root / "LocalAppData"
            legacy_db = legacy / "app" / "database" / "youtube_manager.db"
            legacy_db.parent.mkdir(parents=True)
            with closing(sqlite3.connect(legacy_db)) as db:
                db.execute("CREATE TABLE sample (value TEXT)")
                db.execute("INSERT INTO sample(value) VALUES ('preserved')")
                db.commit()
            legacy_token = legacy / "oauth_token.json"
            legacy_token.write_text('{"refresh_token":"test"}', encoding="utf-8")
            legacy_secret = legacy / "client_secret.json"
            legacy_secret.write_text('{"installed":{}}', encoding="utf-8")

            with patch.object(app_paths, "LEGACY_DEVELOPMENT_DIR", legacy):
                with patch.dict(os.environ, {
                    "LOCALAPPDATA": str(local),
                    "YOUTUBE_MANAGER_DATA_DIR": "",
                }, clear=False):
                    with patch.object(sys, "frozen", True, create=True):
                        migrated_db = get_database_path()
                        migrated_token = get_oauth_token_path()
                        migrated_secret = get_google_client_secret_path()

            self.assertTrue(migrated_db.is_file())
            self.assertEqual(
                migrated_secret.read_text(encoding="utf-8"),
                '{"installed":{}}',
            )
            self.assertEqual(
                migrated_token.read_text(encoding="utf-8"),
                '{"refresh_token":"test"}',
            )
            with closing(sqlite3.connect(migrated_db)) as db:
                value = db.execute("SELECT value FROM sample").fetchone()[0]
            self.assertEqual(value, "preserved")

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
