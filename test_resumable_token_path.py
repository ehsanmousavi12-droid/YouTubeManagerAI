import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


class FakeCredentials:
    valid = True
    refresh_token = None
    token = "test-access-token"


def test_default_token_path_is_used_for_authentication():
    with tempfile.TemporaryDirectory() as temporary_directory:
        expected_token_path = Path(temporary_directory) / "oauth_token.json"
        expected_token_path.write_text("{}", encoding="utf-8")

        with patch.dict(
            os.environ,
            {"YOUTUBE_MANAGER_AI_DATA_DIR": temporary_directory}
        ):
            with patch(
                "app.core.resumable_youtube_uploader.Credentials.from_authorized_user_file",
                return_value=FakeCredentials()
            ) as load_credentials:
                with patch(
                    "app.core.resumable_youtube_uploader.AuthorizedSession",
                    return_value=object()
                ):
                    uploader = ResumableYouTubeUploader(
                        session_store=object()
                    )

            assert uploader.token_file == str(expected_token_path)
            load_credentials.assert_called_once_with(
                str(expected_token_path)
            )


if __name__ == "__main__":
    test_default_token_path_is_used_for_authentication()
    print("PASS: Resumable uploader authenticates with its resolved token path.")
