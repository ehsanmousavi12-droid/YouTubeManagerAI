import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core.youtube_uploader import YouTubeUploader


class FakeCredentials:
    valid = True
    expired = False
    refresh_token = None


def test_token_path_is_resolved_when_uploader_is_created():
    with tempfile.TemporaryDirectory() as temporary_directory:
        expected_path = Path(temporary_directory) / "oauth_token.json"
        expected_path.write_text("{}", encoding="utf-8")

        with patch.dict(
            os.environ,
            {"YOUTUBE_MANAGER_AI_DATA_DIR": temporary_directory}
        ):
            uploader = YouTubeUploader()

            with patch(
                "app.core.youtube_uploader.Credentials.from_authorized_user_file",
                return_value=FakeCredentials()
            ) as load_credentials:
                with patch(
                    "app.core.youtube_uploader.build",
                    return_value=object()
                ):
                    assert uploader.authenticate() is True

            assert uploader.token_file == str(expected_path)
            load_credentials.assert_called_once_with(
                str(expected_path),
                scopes=YouTubeUploader.SCOPES
            )


if __name__ == "__main__":
    test_token_path_is_resolved_when_uploader_is_created()
    print("PASS: YouTube uploader resolves the current OAuth token path.")
