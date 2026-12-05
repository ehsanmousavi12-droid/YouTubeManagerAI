
import os
import time
import logging
import tempfile

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError


from app.core.paths import get_token_path


logger = logging.getLogger(__name__)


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

    def authorize_interactively(self, client_secret_file, port=0, timeout=120):
        if not client_secret_file or not os.path.isfile(client_secret_file):
            raise FileNotFoundError(
                "Select a valid Google OAuth desktop client JSON file."
            )

        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_secrets_file(
            client_secret_file,
            scopes=self.SCOPES
        )

        credentials = flow.run_local_server(
            host="localhost",
            port=port,
            prompt="consent",
            access_type="offline",
            include_granted_scopes="true",
            authorization_prompt_message=(
                "Complete Google authorization in your browser. "
                "If the browser does not open, visit: {url}"
            ),
            success_message=(
                "YouTube Manager AI is connected. You may close this tab."
            ),
            timeout=timeout
        )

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
