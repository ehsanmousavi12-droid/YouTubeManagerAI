
import logging

from app.database.database import Database


logger = logging.getLogger(__name__)


class UploadService:

    def __init__(
        self,
        uploader=None,
        database=None,
        resumable_uploader=None,
        preflight=None
    ):
        if uploader is None:
            from app.core.youtube_uploader import YouTubeUploader
            uploader = YouTubeUploader()
        self.uploader = uploader
        self.database = database or Database()
        self.resumable_uploader = resumable_uploader
        self.preflight = preflight

    def enqueue(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
    ):
        """Create a durable queue job and history record without uploading."""
        import os

        if not video_file or not os.path.isfile(video_file):
            raise FileNotFoundError(video_file or "Video file is required.")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Video title cannot be empty.")
        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        channel = self.uploader.get_channel()
        return self.database.create_queue_job_with_history(
            video_file=video_file,
            title=title.strip(),
            description=description,
            category_id=category_id,
            privacy=privacy,
            tags=tags,
            channel_id=channel["id"],
        )

    def _run_upload_preflight(self, video_file):
        """Validate media and compare it with previously completed uploads."""
        if self.preflight is None:
            from app.core.upload_preflight import UploadPreflight
            self.preflight = UploadPreflight()

        records = self.database.get_all_uploads(limit=1000)
        completed_records = [
            record for record in records
            if record.get("status") == "completed"
        ]
        report = self.preflight.evaluate(
            video_file,
            upload_records=completed_records,
            reject_duplicates=True,
        )
        if not report.accepted:
            details = "; ".join(report.errors) or "Preflight validation failed."
            raise ValueError(f"Upload preflight rejected this video: {details}")
        logger.info(
            "Upload preflight accepted '%s': %s",
            video_file,
            report.resolution.message if report.resolution else "resolution accepted",
        )
        return report

    def _get_resumable_uploader(self):
        if self.resumable_uploader is None:
            from app.core.resumable_youtube_uploader import (
                ResumableYouTubeUploader
            )

            self.resumable_uploader = ResumableYouTubeUploader()

        return self.resumable_uploader

    @staticmethod
    def _get_video_id(result):
        if not isinstance(result, dict):
            return None

        return result.get("id") or result.get("video_id")

    def _prepare_result(
        self,
        result,
        upload_id,
        channel_id,
        job_id
    ):
        result = dict(result)

        video_id = self._get_video_id(result)

        if not video_id:
            raise RuntimeError(
                "Upload result does not contain a YouTube video ID."
            )

        result["video_id"] = video_id
        result["upload_id"] = upload_id
        result["channel_id"] = channel_id
        result["job_id"] = job_id

        return result

    def upload(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        progress_callback=None,
        job_id=None,
        owner_id=None
    ):

        if job_id is None:
            channel = self.uploader.get_channel()

            created = self.database.create_queue_job_with_history(
                video_file=video_file,
                title=title,
                description=description,
                category_id=category_id,
                privacy=privacy,
                tags=tags,
                channel_id=channel["id"]
            )

            job_id = created["job_id"]

            logger.info(
                "Created persistent upload job %s and history record %s",
                job_id,
                created["upload_id"]
            )

            from app.core.persistent_upload_queue import (
                PersistentUploadQueue
            )

            queue = PersistentUploadQueue(
                upload_service=self,
                database=self.database
            )

            return queue.process_job(
                job_id,
                progress_callback=progress_callback
            )

        if not owner_id:
            raise ValueError(
                "A queue worker owner ID is required."
            )

        channel = self.uploader.get_channel()
        channel_id = channel["id"]

        queue_job = self.database.get_queue_job(job_id)

        if queue_job is None:
            raise ValueError("Queue job not found.")

        if (
            queue_job["status"] != "uploading"
            or queue_job["owner_id"] != owner_id
        ):
            raise RuntimeError(
                "This worker does not own the queue job."
            )

        upload_record = self.database.get_upload_for_queue_job(
            job_id
        )

        if upload_record is None:
            upload_id = self.database.create_upload(
                title=title,
                file_path=video_file,
                channel_id=channel_id,
                description=description,
                privacy=privacy,
                queue_job_id=job_id
            )
        else:
            upload_id = upload_record["id"]

        logger.info(
            "Processing queue job %s using history record %s",
            job_id,
            upload_id
        )

        # Recover a result saved by a previous process.
        # This prevents uploading the same video again after a crash.
        saved_result = queue_job.get("result")
        saved_video_id = self._get_video_id(saved_result)

        if saved_video_id:
            logger.info(
                "Recovering previously completed YouTube upload "
                "for job %s, video ID %s",
                job_id,
                saved_video_id
            )

            result = self._prepare_result(
                saved_result,
                upload_id,
                channel_id,
                job_id
            )

            self.database.update_upload(
                upload_id,
                status="completed",
                progress=100,
                video_id=saved_video_id
            )

            return result

        try:
            self.database.update_upload(
                upload_id,
                status="uploading",
                progress=0,
                clear_error=True
            )

            self._run_upload_preflight(video_file)

            def report_progress(percentage):
                self.database.update_upload(
                    upload_id,
                    progress=percentage
                )

                if progress_callback:
                    progress_callback(percentage)

            resumable_uploader = self._get_resumable_uploader()

            result = resumable_uploader.upload(
                job_id=job_id,
                video_file=video_file,
                title=title,
                description=description,
                category_id=category_id,
                privacy=privacy,
                tags=tags,
                progress_callback=report_progress,
                owner_id=owner_id
            )

            video_id = self._get_video_id(result)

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

            result = self._prepare_result(
                result,
                upload_id,
                channel_id,
                job_id
            )

            logger.info(
                "Upload completed. Job ID: %s, Video ID: %s",
                job_id,
                video_id
            )

            return result

        except Exception as error:
            # Do not mark the history as failed if this worker
            # has lost ownership of the queue job.
            try:
                current_job = self.database.get_queue_job(job_id)

                if (
                    current_job is not None
                    and current_job["owner_id"] == owner_id
                    and current_job["status"] == "uploading"
                ):
                    self.database.update_upload(
                        upload_id,
                        status="failed",
                        error=str(error)
                    )

            except Exception:
                logger.exception(
                    "Could not safely update upload history "
                    "for job %s",
                    job_id
                )

            logger.exception(
                "Upload failed for queue job %s",
                job_id
            )

            raise
