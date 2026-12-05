r"""Centralized writable application-data paths.

Development preserves the existing G:\YouTubeManagerAI\development layout
when it exists. Packaged Windows builds use %LOCALAPPDATA%\YouTubeManagerAI.
YOUTUBE_MANAGER_DATA_DIR can explicitly override either location.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

APP_NAME = "YouTubeManagerAI"
LEGACY_DEVELOPMENT_DIR = Path(r"G:\YouTubeManagerAI\development")


def get_data_directory() -> Path:
    override = os.environ.get("YOUTUBE_MANAGER_DATA_DIR")
    if override:
        root = Path(override).expanduser()
    elif getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA")
        root = (
            Path(local_app_data) / APP_NAME
            if local_app_data
            else Path.home() / "AppData" / "Local" / APP_NAME
        )
    elif LEGACY_DEVELOPMENT_DIR.is_dir():
        root = LEGACY_DEVELOPMENT_DIR
    else:
        root = Path(__file__).resolve().parents[2] / "data"

    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def get_database_path() -> Path:
    data_directory = get_data_directory()
    if (
        not getattr(sys, "frozen", False)
        and not os.environ.get("YOUTUBE_MANAGER_DATA_DIR")
        and LEGACY_DEVELOPMENT_DIR.is_dir()
    ):
        directory = LEGACY_DEVELOPMENT_DIR / "app" / "database"
    else:
        directory = data_directory / "database"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "youtube_manager.db"

    # Preserve the existing development database on the first packaged launch.
    legacy_database = (
        LEGACY_DEVELOPMENT_DIR / "app" / "database" / "youtube_manager.db"
    )
    if (
        getattr(sys, "frozen", False)
        and not destination.exists()
        and legacy_database.is_file()
    ):
        source_connection = sqlite3.connect(str(legacy_database), timeout=30)
        target_connection = sqlite3.connect(str(destination), timeout=30)
        try:
            source_connection.backup(target_connection)
        except Exception:
            target_connection.close()
            destination.unlink(missing_ok=True)
            raise
        finally:
            source_connection.close()
            target_connection.close()

    return destination


def get_oauth_token_path() -> Path:
    destination = get_data_directory() / "oauth_token.json"
    legacy_token = LEGACY_DEVELOPMENT_DIR / "oauth_token.json"
    if (
        getattr(sys, "frozen", False)
        and not destination.exists()
        and legacy_token.is_file()
    ):
        shutil.copy2(legacy_token, destination)
    return destination
