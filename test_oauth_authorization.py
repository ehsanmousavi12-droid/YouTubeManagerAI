import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import urlopen

from app.core.youtube_uploader import YouTubeUploader


class FakeCredentials:
    valid = True

    def to_json(self):
        return '{"token": "test-token"}'


class FakeFlow:
    def __init__(self, credentials):
        self.credentials = credentials
        self.redirect_uri = None
        self.authorization_response = None

    def authorization_url(self, **kwargs):
        assert kwargs["prompt"] == "consent"
        assert kwargs["access_type"] == "offline"
        return (
            "https://accounts.google.com/o/oauth2/auth?redirect_uri="
            + self.redirect_uri,
            "test-state"
        )

    def fetch_token(self, authorization_response):
        self.authorization_response = authorization_response


def test_interactive_authorization_saves_credentials_safely():
    with tempfile.TemporaryDirectory() as temporary_directory:
        secret_file = Path(temporary_directory) / "client_secret.json"
        secret_file.write_text('{"installed": {}}', encoding="utf-8")
        token_file = Path(temporary_directory) / "data" / "oauth_token.json"

        uploader = YouTubeUploader(token_file=str(token_file))
        credentials = FakeCredentials()
        flow = FakeFlow(credentials)
        callback_thread = None

        def open_browser(authorization_url, **kwargs):
            nonlocal callback_thread
            parsed = urlparse(authorization_url)
            redirect_uri = parse_qs(parsed.query)["redirect_uri"][0]

            def send_callback():
                with urlopen(
                    redirect_uri + "?code=fake-authorization-code&state=test-state",
                    timeout=5
                ) as response:
                    assert response.status == 200

            callback_thread = threading.Thread(
                target=send_callback,
                daemon=True
            )
            callback_thread.start()
            return True

        with patch(
            "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
            return_value=flow
        ) as create_flow, patch(
            "app.core.youtube_uploader.open_google_authorization_browser",
            side_effect=open_browser
        ), patch(
            "app.core.youtube_uploader.build",
            return_value=object()
        ):
            assert uploader.authorize_interactively(
                str(secret_file),
                timeout=5
            ) is True

        if callback_thread is not None:
            callback_thread.join(timeout=5)

        create_flow.assert_called_once_with(
            str(secret_file),
            scopes=YouTubeUploader.SCOPES
        )
        assert flow.authorization_response is not None
        assert token_file.is_file()
        assert token_file.read_text(encoding="utf-8") == credentials.to_json()
        assert uploader.youtube is not None

        temporary_files = list(token_file.parent.glob(".oauth-token-*.tmp"))
        assert temporary_files == []


def test_interactive_authorization_can_be_cancelled_without_saving_token():
    with tempfile.TemporaryDirectory() as temporary_directory:
        secret_file = Path(temporary_directory) / "client_secret.json"
        secret_file.write_text('{"installed": {}}', encoding="utf-8")
        token_file = Path(temporary_directory) / "data" / "oauth_token.json"

        uploader = YouTubeUploader(token_file=str(token_file))
        flow = FakeFlow(FakeCredentials())
        cancel_event = threading.Event()

        def open_browser(*args, **kwargs):
            cancel_event.set()
            return True

        with patch(
            "google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
            return_value=flow
        ), patch(
            "app.core.youtube_uploader.open_google_authorization_browser",
            side_effect=open_browser
        ):
            try:
                uploader.authorize_interactively(
                    str(secret_file),
                    timeout=5,
                    cancel_event=cancel_event
                )
            except RuntimeError as error:
                assert str(error) == "Google authorization was cancelled."
            else:
                raise AssertionError("Expected OAuth cancellation.")

        assert not token_file.exists()


if __name__ == "__main__":
    test_interactive_authorization_saves_credentials_safely()
    test_interactive_authorization_can_be_cancelled_without_saving_token()
    print("PASS: Interactive OAuth stores credentials atomically.")
    print("PASS: OAuth cancellation stops the callback wait and saves no token.")
