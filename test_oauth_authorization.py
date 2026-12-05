import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core.youtube_uploader import YouTubeUploader


class FakeCredentials:
    valid = True

    def to_json(self):
        return '{"token": "test-token"}'


def test_interactive_authorization_saves_credentials_safely():
    with tempfile.TemporaryDirectory() as temporary_directory:
        secret_file = Path(temporary_directory) / "client_secret.json"
        secret_file.write_text('{"installed": {}}', encoding="utf-8")
        token_file = Path(temporary_directory) / "data" / "oauth_token.json"

        uploader = YouTubeUploader(token_file=str(token_file))
        credentials = FakeCredentials()

        with patch(
            "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file"
        ) as create_flow:
            flow = create_flow.return_value
            flow.run_local_server.return_value = credentials

            with patch(
                "app.core.youtube_uploader.build",
                return_value=object()
            ):
                assert uploader.authorize_interactively(str(secret_file)) is True

        create_flow.assert_called_once_with(
            str(secret_file),
            scopes=YouTubeUploader.SCOPES
        )
        flow.run_local_server.assert_called_once()
        assert flow.run_local_server.call_args.kwargs["timeout"] == 120
        assert token_file.is_file()
        assert token_file.read_text(encoding="utf-8") == credentials.to_json()
        assert uploader.youtube is not None

        temporary_files = list(token_file.parent.glob(".oauth-token-*.tmp"))
        assert temporary_files == []


if __name__ == "__main__":
    test_interactive_authorization_saves_credentials_safely()
    print("PASS: Interactive OAuth stores credentials atomically in the data directory.")
