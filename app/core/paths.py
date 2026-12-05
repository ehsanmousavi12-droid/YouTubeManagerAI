import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def get_data_dir():
    """Return a writable directory for application data and credentials."""
    override = os.environ.get("YOUTUBE_MANAGER_AI_DATA_DIR")
    if override:
        path = Path(override).expanduser()
    elif getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA")
        path = (
            Path(base) / "YouTubeManagerAI"
            if base
            else Path.home() / "AppData" / "Local" / "YouTubeManagerAI"
        )
    else:
        path = PROJECT_ROOT

    path.mkdir(parents=True, exist_ok=True)
    return path


def get_database_path():
    if getattr(sys, "frozen", False) or os.environ.get(
        "YOUTUBE_MANAGER_AI_DATA_DIR"
    ):
        directory = get_data_dir() / "database"
    else:
        # Preserve the existing source-checkout database location.
        directory = PROJECT_ROOT / "app" / "database"

    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / "youtube_manager.db")


def get_token_path():
    return str(get_data_dir() / "oauth_token.json")
