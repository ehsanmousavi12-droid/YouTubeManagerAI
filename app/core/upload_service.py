
import logging

from app.core.youtube_uploader import YouTubeUploader
from app.database.database import Database


logger = logging.getLogger(__name__)


class UploadService:

    def __init__(
        self,
        uploader=None,
        database=None,
        resumable_uploader=None
    ):
        self.uploader = uploader or YouTubeUploader()
        self.database = database or Database()
        self.resumable_uploader = resumable_uploader

    def _get_resumable_uploader(self):

        if self.resumable_uploader is None:

            from app.core.resumable_youtube_uploader import (
                ResumableYouTubeUploader
            )

            self.resumable_uploader = ResumableYouTubeUploader()

        return self.resumable_uploader

    def upload(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        progress_callback=None,
        job_id=None
    ):

        # Identify the YouTube channel.
        channel = self.uploader.get_channel()

        # Create an upload-history record.
        upload_id = self.database.create_upload(
            title=title,
            file_path=video_file,
            channel_id=channel["id"],
            description=description,
            privacy=privacy
        )

        logger.info("Created upload record: %s", upload_id)

        try:

            self.database.update_upload(
                upload_id,
                status="uploading",
                progress=0
            )

            # Update database and optional UI callback.
            def report_progress(percentage):

                self.database.update_upload(
                    upload_id,
                    progress=percentage
                )

                if progress_callback:
                    progress_callback(percentage)

            if job_id is not None:

                # Persistent queue jobs use resumable uploads.
                resumable_uploader = self._get_resumable_uploader()

                result = resumable_uploader.upload(
                    job_id=job_id,
                    video_file=video_file,
                    title=title,
                    description=description,
                    category_id=category_id,
                    privacy=privacy,
                    tags=tags,
                    progress_callback=report_progress
                )

                # YouTube's resumable API returns a video resource
                # whose ID is stored in the "id" field.
                video_id = (
                    result.get("id")
                    or result.get("video_id")
                )

            else:

                # Ordinary uploads retain the existing uploader.
                result = self.uploader.upload_video(
                    video_file=video_file,
                    title=title,
                    description=description,
                    category_id=category_id,
                    privacy=privacy,
                    tags=tags,
                    progress_callback=report_progress
                )

                video_id = result.get("video_id")

            if not video_id:
                raise RuntimeError(
                    "YouTube upload completed without returning "
                    "a video ID."
                )

            self.database.update_upload(
                upload_id,
                status="completed",
                progress=100,
                video_id=video_id
            )

            # Return a separate result dictionary.
            result = dict(result)
            result["video_id"] = video_id
            result["upload_id"] = upload_id
            result["channel_id"] = channel["id"]

            logger.info(
                "Upload completed. Database ID: %s, Video ID: %s",
                upload_id,
                video_id
            )

            return result

        except Exception as error:

            # Record failure without hiding the original exception.
            try:
                self.database.update_upload(
                    upload_id,
                    status="failed",
                    error=str(error)
                )

            except Exception:
                logger.exception(
                    "Could not update failed upload record: %s",
                    upload_id
                )

            logger.exception("Upload failed: %s", upload_id)
            raise
