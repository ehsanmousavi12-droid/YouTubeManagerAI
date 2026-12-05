import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core import paths


def test_frozen_application_uses_local_app_data():
    original_override = os.environ.get("YOUTUBE_MANAGER_AI_DATA_DIR")
    original_local_app_data = os.environ.get("LOCALAPPDATA")

    try:
        with tempfile.TemporaryDirectory() as temporary_directory:
            os.environ.pop("YOUTUBE_MANAGER_AI_DATA_DIR", None)
            os.environ["LOCALAPPDATA"] = temporary_directory

            with patch.object(paths.sys, "frozen", True, create=True):
                expected_root = Path(temporary_directory) / "YouTubeManagerAI"
                assert paths.get_data_dir() == expected_root
                assert Path(paths.get_token_path()) == (
                    expected_root / "oauth_token.json"
                )
                assert Path(paths.get_database_path()) == (
                    expected_root / "database" / "youtube_manager.db"
                )
    finally:
        if original_override is None:
            os.environ.pop("YOUTUBE_MANAGER_AI_DATA_DIR", None)
        else:
            os.environ["YOUTUBE_MANAGER_AI_DATA_DIR"] = original_override

        if original_local_app_data is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = original_local_app_data


if __name__ == "__main__":
    test_frozen_application_uses_local_app_data()
    print("PASS: Packaged application data and OAuth token paths use LOCALAPPDATA.")
