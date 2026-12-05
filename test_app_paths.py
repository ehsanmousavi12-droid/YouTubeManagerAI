import os
import tempfile
from pathlib import Path

from app.core import paths
from app.database.database import Database


def main():
    original = os.environ.get("YOUTUBE_MANAGER_AI_DATA_DIR")

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["YOUTUBE_MANAGER_AI_DATA_DIR"] = temp_dir

            data_dir = Path(paths.get_data_dir())
            database_path = Path(paths.get_database_path())
            token_path = Path(paths.get_token_path())

            assert data_dir == Path(temp_dir)
            assert database_path == Path(temp_dir) / "database" / "youtube_manager.db"
            assert token_path == Path(temp_dir) / "oauth_token.json"
            assert database_path.parent.is_dir()
            assert data_dir.is_dir()
            database = Database()
            assert Path(database.db_path) == database_path

        os.environ.pop("YOUTUBE_MANAGER_AI_DATA_DIR", None)
        source_database = Path(paths.get_database_path())
        source_token = Path(paths.get_token_path())

        assert source_database.name == "youtube_manager.db"
        assert source_database.parent.name == "database"
        assert source_token.name == "oauth_token.json"
        assert source_database.parent == paths.PROJECT_ROOT / "app" / "database"
        assert source_token.parent == paths.PROJECT_ROOT

    finally:
        if original is None:
            os.environ.pop("YOUTUBE_MANAGER_AI_DATA_DIR", None)
        else:
            os.environ["YOUTUBE_MANAGER_AI_DATA_DIR"] = original

    print("PASS: Override paths resolve into an isolated writable data directory.")
    print("PASS: Database instances honor runtime data-directory overrides.")
    print("PASS: Source-checkout paths preserve the existing database and token locations.")


if __name__ == "__main__":
    main()
