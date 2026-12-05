
import os
import time
import logging
import tempfile
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError


from app.core.paths import get_token_path


logger = logging.getLogger(__name__)


def find_chrome_executable():
    """Find the installed Google Chrome executable on this computer."""
    candidates = []

    for command in ("chrome.exe", "chrome"):
        executable = shutil.which(command)
        if executable:
            candidates.append(executable)

    install_roots = (
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("LOCALAPPDATA"),
    )
    for root in install_roots:
        if root:
            candidates.append(
                os.path.join(
                    root,
                    "Google",
                    "Chrome",
                    "Application",
                    "chrome.exe",
                )
            )

    if os.name == "nt":
        try:
            import winreg

            registry_locations = (
                r"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\chrome.exe",
                r"SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\App Paths\\chrome.exe",
            )
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for location in registry_locations:
                    try:
                        with winreg.OpenKey(hive, location) as key:
                            executable, _ = winreg.QueryValueEx(key, None)
                        candidates.append(executable)
                    except OSError:
                        continue
        except ImportError:
            pass

    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)

    raise FileNotFoundError(
        "Google Chrome was not found. Install Google Chrome and try again."
    )


def open_google_authorization_browser(authorization_url):
    """Open Google's OAuth page in a compact, ordinary Chrome window."""
    parsed_url = urlparse(authorization_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "accounts.google.com"
    ):
        raise ValueError("Refusing to open a non-Google authorization URL.")

    chrome_executable = find_chrome_executable()
    return subprocess.Popen(
        [
            chrome_executable,
            "--new-window",
            "--window-size=760,850",
            authorization_url,
        ],
        close_fds=True,
    )


class YouTubeUploader:

    def __init__(self, token_file=None):
        self.token_file = token_file or get_token_path()
        self.youtube = None

    SCOPES = [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.readonly",
    ]

    def _save_credentials(self, credentials):
        directory = os.path.dirname(os.path.abspath(self.token_file))
        os.makedirs(directory, exist_ok=True)

        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".oauth-token-",
            suffix=".tmp",
            dir=directory
        )

        try:
            with os.fdopen(
                descriptor,
                "w",
                encoding="utf-8"
            ) as token_file:
                token_file.write(credentials.to_json())
                token_file.flush()
                os.fsync(token_file.fileno())

            os.replace(temporary_path, self.token_file)

        except Exception:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    def authorize_interactively(
        self,
        client_secret_file,
        port=0,
        timeout=120,
        cancel_event=None
    ):
        if not client_secret_file or not os.path.isfile(client_secret_file):
            raise FileNotFoundError(
                "Select a valid Google OAuth desktop client JSON file."
            )

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Google authorization was cancelled.")

        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(
            client_secret_file,
            scopes=self.SCOPES
        )
        callback = {}

        class OAuthCallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                query = parse_qs(urlparse(self.path).query)
                if "code" not in query and "error" not in query:
                    self.send_response(404)
                    self.end_headers()
                    return

                callback["authorization_response"] = (
                    f"http://localhost:{self.server.server_port}{self.path}"
                )

                page = (
                    "<html><head><title>YouTube Manager AI</title></head>"
                    "<body><h2>Authorization response received</h2>"
                    "<p>Return to YouTube Manager AI to finish connecting.</p>"
                    "</body></html>"
                ).encode("utf-8")

                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, format_string, *args):
                # Do not log callback URLs, authorization codes, or tokens.
                return

        server = HTTPServer(("localhost", port), OAuthCallbackHandler)
        server.timeout = 0.25
        flow.redirect_uri = f"http://localhost:{server.server_port}/"

        try:
            authorization_url, _ = flow.authorization_url(
                prompt="consent",
                access_type="offline",
                include_granted_scopes="true"
            )

            open_google_authorization_browser(authorization_url)

            deadline = time.monotonic() + timeout
            while "authorization_response" not in callback:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError(
                        "Google authorization was cancelled."
                    )

                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "Google authorization timed out. Check your internet "
                        "connection and try again."
                    )

                server.handle_request()

            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Google authorization was cancelled.")

            flow.fetch_token(
                authorization_response=callback["authorization_response"]
            )
            credentials = flow.credentials

            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Google authorization was cancelled.")

            if not credentials.valid:
                raise RuntimeError(
                    "Google authorization completed but credentials are invalid."
                )

            self._save_credentials(credentials)
            self.youtube = build(
                "youtube",
                "v3",
                credentials=credentials
            )
            return True

        finally:
            server.server_close()

    def authenticate(self):
        if not os.path.exists(self.token_file):
            raise FileNotFoundError(
                "OAuth token not found. Connect your Google account first."
            )

        credentials = Credentials.from_authorized_user_file(
            self.token_file,
            scopes=self.SCOPES
        )

        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            self._save_credentials(credentials)

        if not credentials.valid:
            raise RuntimeError("YouTube authentication is invalid.")

        self.youtube = build(
            "youtube",
            "v3",
            credentials=credentials
        )

        return True

    def get_channel(self):
        if self.youtube is None:
            self.authenticate()

        response = self.youtube.channels().list(
            part="snippet",
            mine=True
        ).execute()

        channels = response.get("items", [])

        if not channels:
            raise RuntimeError("No authorized YouTube channel found.")

        return {
            "id": channels[0]["id"],
            "name": channels[0]["snippet"]["title"]
        }

    def upload_video(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        progress_callback=None,
        max_retries=5
    ):
        # Authenticate if necessary
        if self.youtube is None:
            self.authenticate()

        # Validate input
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Video title cannot be empty.")

        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        if not os.path.isfile(video_file):
            raise FileNotFoundError(video_file)

        # Prepare video metadata
        body = {
            "snippet": {
                "title": title,
                "description": description,
                "categoryId": category_id,
                "tags": tags or []
            },
            "status": {
                "privacyStatus": privacy
            }
        }

        # Prepare resumable upload
        media = MediaFileUpload(
            video_file,
            mimetype="video/mp4",
            chunksize=1024 * 1024,
            resumable=True
        )

        request = self.youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media
        )

        response = None
        retry_count = 0

        logger.info("Starting upload: %s", title)

        while response is None:
            try:
                status, response = request.next_chunk()

                if status and progress_callback:
                    progress_callback(status.progress() * 100)

            except (HttpError, OSError) as error:
                retry_count += 1

                if retry_count > max_retries:
                    logger.exception("Upload failed after retries.")
                    raise

                logger.warning(
                    "Upload interrupted. Retry %s/%s: %s",
                    retry_count,
                    max_retries,
                    error
                )

                time.sleep(min(2 ** retry_count, 30))

        logger.info("Upload completed: %s", response["id"])

        return {
            "video_id": response["id"],
            "title": title,
            "privacy": privacy,
            "status": "uploaded"
        }
