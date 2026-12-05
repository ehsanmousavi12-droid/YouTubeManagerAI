
import logging
import mimetypes
import os
import time
from urllib.parse import urlencode

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from requests.exceptions import RequestException

from app.database.upload_session_store import UploadSessionStore
from app.core.app_paths import get_oauth_token_path


logger = logging.getLogger(__name__)


class ResumableYouTubeUploader:

    API_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

    CHUNK_SIZE = 8 * 1024 * 1024
    MAX_RETRIES = 5

    def __init__(
        self,
        token_file=None,
        session_store=None,
        http_session=None
    ):
        self.token_file = str(token_file or get_oauth_token_path())
        self.session_store = session_store or UploadSessionStore()
        self.credentials = None
        self.last_saved_token = None

        if http_session is not None:
            self.http = http_session
        else:
            if not os.path.isfile(self.token_file):
                raise FileNotFoundError("OAuth token not found.")

            self.credentials = Credentials.from_authorized_user_file(
                self.token_file
            )

            if (
                not self.credentials.valid
                and not self.credentials.refresh_token
            ):
                raise RuntimeError("YouTube credentials are invalid.")

            self.last_saved_token = self.credentials.token
            self.http = AuthorizedSession(self.credentials)

    def _persist_credentials(self):
        if self.credentials is None:
            return

        current_token = self.credentials.token

        if not current_token or current_token == self.last_saved_token:
            return

        temporary_file = self.token_file + ".tmp"

        try:
            token_data = self.credentials.to_json()

            with open(
                temporary_file,
                "w",
                encoding="utf-8"
            ) as token_file:
                token_file.write(token_data)
                token_file.flush()
                os.fsync(token_file.fileno())

            os.replace(temporary_file, self.token_file)
            self.last_saved_token = current_token

            logger.info("Refreshed OAuth credentials saved.")

        except Exception:
            logger.exception(
                "Could not persist refreshed OAuth credentials."
            )

            if os.path.exists(temporary_file):
                try:
                    os.remove(temporary_file)
                except OSError:
                    pass

    def _send(self, method, *args, **kwargs):
        try:
            request_method = getattr(self.http, method)
            return request_method(*args, **kwargs)
        finally:
            self._persist_credentials()

    def _request_options(self):
        return {
            "timeout": 120,
            "allow_redirects": False
        }

    def _save_completed_result(
        self,
        job_id,
        result,
        owner_id,
        progress_callback=None
    ):
        video_id = (
            result.get("id")
            or result.get("video_id")
        ) if isinstance(result, dict) else None

        if not video_id:
            raise RuntimeError(
                "YouTube reported completion without a valid video ID. "
                "The session has been preserved for manual review."
            )

        # Persist the result BEFORE clearing the resumable session.
        self.session_store.save_completed_result(
            job_id=job_id,
            result=result,
            owner_id=owner_id
        )

        logger.info(
            "Completed YouTube result saved for queue job %s, "
            "video ID %s",
            job_id,
            video_id
        )

        # Only clear the session after the result is durable.
        self.session_store.clear_session(
            job_id=job_id,
            owner_id=owner_id
        )

        if progress_callback:
            progress_callback(100)

        return result

    def _start_session(
        self,
        job_id,
        video_file,
        metadata,
        owner_id
    ):
        file_size = os.path.getsize(video_file)

        mime_type = (
            mimetypes.guess_type(video_file)[0]
            or "application/octet-stream"
        )

        url = self.API_URL + "?" + urlencode({
            "uploadType": "resumable",
            "part": "snippet,status"
        })

        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": mime_type
        }

        response = self._send(
            "post",
            url,
            headers=headers,
            json=metadata,
            **self._request_options()
        )

        if response.status_code != 200:
            raise RuntimeError(
                f"Could not start upload session: "
                f"HTTP {response.status_code}: {response.text}"
            )

        session_uri = response.headers.get("Location")

        if not session_uri:
            raise RuntimeError(
                "YouTube did not return a resumable session URI."
            )

        self.session_store.save_session(
            job_id=job_id,
            session_uri=session_uri,
            file_path=video_file,
            owner_id=owner_id
        )

        logger.info(
            "Resumable session created for job %s",
            job_id
        )

        return session_uri

    def _query_session(self, session_uri, file_size):
        response = self._send(
            "put",
            session_uri,
            data=b"",
            headers={
                "Content-Length": "0",
                "Content-Range": f"bytes */{file_size}"
            },
            **self._request_options()
        )

        if response.status_code in (200, 201):
            return {
                "complete": True,
                "result": response.json()
            }

        if response.status_code == 404:
            raise RuntimeError(
                "The YouTube upload session has expired. "
                "Manual review is required."
            )

        if response.status_code in (500, 502, 503, 504):
            raise ConnectionError(
                f"Temporary YouTube session-query error: "
                f"HTTP {response.status_code}"
            )

        if response.status_code != 308:
            raise RuntimeError(
                f"Could not query upload session: "
                f"HTTP {response.status_code}"
            )

        return {
            "complete": False,
            "offset": self._get_server_offset(response)
        }

    def _query_session_with_retries(
        self, session_uri, file_size, cancel_event=None
    ):
        retry_count = 0

        while True:
            self._check_cancelled(cancel_event)
            try:
                return self._query_session(
                    session_uri,
                    file_size
                )

            except (
                RequestException,
                ConnectionError,
                OSError
            ) as error:
                self._check_cancelled(cancel_event)
                retry_count += 1

                if retry_count > self.MAX_RETRIES:
                    raise RuntimeError(
                        "Could not check the YouTube upload session "
                        "after maximum retries. The saved session "
                        "has been preserved for later recovery."
                    ) from error

                delay = min(2 ** retry_count, 30)

                logger.warning(
                    "Session query failed. Retrying in %s seconds. "
                    "Attempt %s/%s",
                    delay,
                    retry_count,
                    self.MAX_RETRIES
                )

                time.sleep(delay)
                self._check_cancelled(cancel_event)

    @staticmethod
    def _get_server_offset(response):
        range_header = response.headers.get("Range")

        if not range_header:
            return 0

        try:
            last_byte = int(range_header.split("-")[-1])
            return last_byte + 1
        except (ValueError, IndexError):
            raise RuntimeError(
                f"Invalid upload Range header: {range_header}"
            )

    @staticmethod
    def _check_cancelled(cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError(
                "Upload cancelled by user; resumable session preserved."
            )

    def upload(
        self,
        job_id,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        progress_callback=None,
        owner_id=None,
        cancel_event=None
    ):
        if not owner_id:
            raise ValueError(
                "A queue worker owner ID is required."
            )
        self._check_cancelled(cancel_event)

        if not os.path.isfile(video_file):
            raise FileNotFoundError(video_file)

        if not title or not title.strip():
            raise ValueError("Video title cannot be empty.")

        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        if category_id is None:
            raise ValueError("Category ID cannot be empty.")

        metadata = {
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

        file_size = os.path.getsize(video_file)

        if file_size <= 0:
            raise ValueError("Video file is empty.")

        saved = self.session_store.get_session(job_id)

        # A previous process may have completed the upload and saved
        # its result before it had a chance to update upload history.
        if saved and saved.get("result"):
            saved_result = saved["result"]

            if (
                isinstance(saved_result, dict)
                and (
                    saved_result.get("id")
                    or saved_result.get("video_id")
                )
            ):
                self.session_store.clear_session(
                    job_id=job_id,
                    owner_id=owner_id
                )
                return saved_result

        if saved and saved["resumable_session_uri"]:
            if not self.session_store.verify_file(job_id):
                raise RuntimeError(
                    "The original video file has changed. "
                    "The saved upload session cannot be reused."
                )

            session_uri = saved["resumable_session_uri"]

            logger.info(
                "Reusing saved upload session for job %s",
                job_id
            )
        else:
            session_uri = self._start_session(
                job_id,
                video_file,
                metadata,
                owner_id
            )

        self._check_cancelled(cancel_event)
        status = self._query_session_with_retries(
            session_uri,
            file_size,
            cancel_event=cancel_event,
        )
        self._check_cancelled(cancel_event)

        if status["complete"]:
            return self._save_completed_result(
                job_id,
                status["result"],
                owner_id,
                progress_callback
            )

        offset = status["offset"]

        if offset > file_size:
            raise RuntimeError(
                "YouTube reported an invalid upload position."
            )

        self.session_store.update_progress(
            job_id,
            offset,
            owner_id=owner_id
        )

        if progress_callback:
            progress_callback(offset / file_size * 100)

        mime_type = (
            mimetypes.guess_type(video_file)[0]
            or "application/octet-stream"
        )

        retry_count = 0

        with open(video_file, "rb") as video:
            while offset < file_size:
                self._check_cancelled(cancel_event)
                video.seek(offset)

                chunk = video.read(
                    min(self.CHUNK_SIZE, file_size - offset)
                )

                if not chunk:
                    raise RuntimeError(
                        "Could not read the next video chunk."
                    )

                last_byte = offset + len(chunk) - 1

                headers = {
                    "Content-Type": mime_type,
                    "Content-Length": str(len(chunk)),
                    "Content-Range": (
                        f"bytes {offset}-{last_byte}/{file_size}"
                    )
                }

                try:
                    response = self._send(
                        "put",
                        session_uri,
                        data=chunk,
                        headers=headers,
                        **self._request_options()
                    )

                    if response.status_code in (200, 201):
                        return self._save_completed_result(
                            job_id,
                            response.json(),
                            owner_id,
                            progress_callback
                        )

                    if response.status_code == 308:
                        new_offset = self._get_server_offset(
                            response
                        )

                        if new_offset <= offset:
                            raise RuntimeError(
                                "YouTube did not accept the next "
                                "upload chunk."
                            )

                        if new_offset > file_size:
                            raise RuntimeError(
                                "YouTube reported an invalid "
                                "upload position."
                            )

                        offset = new_offset

                        self.session_store.update_progress(
                            job_id,
                            offset,
                            owner_id=owner_id
                        )

                        if progress_callback:
                            progress_callback(
                                offset / file_size * 100
                            )

                        retry_count = 0
                        continue

                    if response.status_code == 404:
                        raise RuntimeError(
                            "Upload session expired. "
                            "Manual review is required."
                        )

                    if response.status_code in (
                        500, 502, 503, 504
                    ):
                        raise ConnectionError(
                            f"YouTube temporary error: "
                            f"HTTP {response.status_code}"
                        )

                    raise RuntimeError(
                        f"YouTube upload failed: "
                        f"HTTP {response.status_code}: "
                        f"{response.text}"
                    )

                except (
                    RequestException,
                    ConnectionError,
                    OSError
                ) as error:
                    self._check_cancelled(cancel_event)
                    retry_count += 1

                    if retry_count > self.MAX_RETRIES:
                        raise RuntimeError(
                            "Upload interrupted after maximum "
                            "retries. The saved session can be "
                            "used for recovery."
                        ) from error

                    delay = min(2 ** retry_count, 30)

                    logger.warning(
                        "Upload interrupted. Checking server "
                        "position in %s seconds. Attempt %s/%s",
                        delay,
                        retry_count,
                        self.MAX_RETRIES
                    )

                    time.sleep(delay)
                    self._check_cancelled(cancel_event)

                    status = self._query_session_with_retries(
                        session_uri,
                        file_size,
                        cancel_event=cancel_event,
                    )

                    self._check_cancelled(cancel_event)
                    if status["complete"]:
                        return self._save_completed_result(
                            job_id,
                            status["result"],
                            owner_id,
                            progress_callback
                        )

                    new_offset = status["offset"]

                    if new_offset > file_size:
                        raise RuntimeError(
                            "YouTube reported an invalid "
                            "upload position."
                        )

                    offset = new_offset

                    self.session_store.update_progress(
                        job_id,
                        offset,
                        owner_id=owner_id
                    )

                    if progress_callback:
                        progress_callback(
                            offset / file_size * 100
                        )

        raise RuntimeError(
            "Upload ended without a completion response."
        )
