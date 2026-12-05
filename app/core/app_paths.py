r"""Centralized writable application-data paths.

Development preserves the existing G:\YouTubeManagerAI\development layout
when it exists. Packaged Windows builds use %LOCALAPPDATA%\YouTubeManagerAI.
YOUTUBE_MANAGER_DATA_DIR can explicitly override either location.
"""
from __future__ import annotations

import os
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
    directory = get_data_directory() / "database"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "youtube_manager.db"


def get_oauth_token_path() -> Path:
    return get_data_directory() / "oauth_token.json"
