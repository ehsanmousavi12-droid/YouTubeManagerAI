
import os
import time
import logging

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError


BASE_DIR = r"G:\YouTubeManagerAI\development"
TOKEN_FILE = os.path.join(BASE_DIR, "oauth_token.json")

logger = logging.getLogger(__name__)


class YouTubeUploader:

    def __init__(self, token_file=None):
        self.token_file = str(token_file or get_oauth_token_path())
        self.youtube = None

    def authenticate(self):
        if not os.path.exists(self.token_file):
            raise FileNotFoundError("OAuth token not found.")

        credentials = Credentials.from_authorized_user_file(
            self.token_file
        )

        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())

            with open(self.token_file, "w", encoding="utf-8") as file:
                file.write(credentials.to_json())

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
