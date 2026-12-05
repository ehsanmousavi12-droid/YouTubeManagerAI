
import logging
import hashlib
from pathlib import Path

from app.database.database import Database


logger = logging.getLogger(__name__)


class UploadService:

    def __init__(
        self,
        uploader=None,
        database=None,
        resumable_uploader=None,
        preflight=None,
        media_processor=None,
        rules_engine=None,
        channel_registry=None,
    ):
        # Defer the Google API import until a YouTube account operation is
        # actually required. Queueing for a registered channel does not need it.
        self.uploader = uploader
        self.default_uploader = uploader
        self.database = database or Database()
        self.resumable_uploader = resumable_uploader
        self.default_resumable_uploader = resumable_uploader
        self.preflight = preflight
        self.media_processor = media_processor
        self.rules_engine = rules_engine
        self.channel_registry = channel_registry

    def _get_default_uploader(self):
        if self.default_uploader is None:
            from app.core.youtube_uploader import YouTubeUploader
            self.default_uploader = YouTubeUploader()
        self.uploader = self.default_uploader
        return self.default_uploader

    def _get_channel_category(self, channel_id):
        if not channel_id:
            return "uncategorized"
        try:
            with self.database.connect() as db:
                row = db.execute(
                    """
                    SELECT category_key
                    FROM channel_workspaces
                    WHERE profile_id = (
                        SELECT profile_id FROM channel_profiles
                        WHERE youtube_channel_id = ?
                    )
                    """,
                    (channel_id,),
                ).fetchone()
            return row["category_key"] if row else "uncategorized"
        except Exception:
            logger.debug(
                "Channel workspace category is not available for %s",
                channel_id,
                exc_info=True,
            )
            return "uncategorized"

    def enqueue(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        channel_id=None,
    ):
        """Create a durable queue job and history record without uploading."""
        import os

        if not video_file or not os.path.isfile(video_file):
            raise FileNotFoundError(video_file or "Video file is required.")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Video title cannot be empty.")
        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        selected_channel_id = channel_id
        if selected_channel_id:
            from app.core.channel_profiles import ChannelProfileRegistry
            profile = ChannelProfileRegistry(
                self.database.db_path
            ).get_by_channel_id(selected_channel_id)
            if profile is None or not profile.enabled:
                raise ValueError("Selected YouTube channel is not connected or enabled.")
            if not Path(profile.token_file).is_file():
                raise FileNotFoundError(
                    f"OAuth token file for channel {selected_channel_id} is missing."
                )
        else:
            channel = self._get_default_uploader().get_channel()
            selected_channel_id = channel["id"]

        return self.database.create_queue_job_with_history(
            video_file=video_file,
            title=title.strip(),
            description=description,
            category_id=category_id,
            privacy=privacy,
            tags=tags,
            channel_id=selected_channel_id,
            category_key=self._get_channel_category(selected_channel_id),
        )

    def _get_rules_for_queue_job(self, queue_job):
        """Resolve persisted channel rules, with category defaults for legacy channels."""
        from app.core.rules_engine import RulesEngine

        if self.rules_engine is None:
            self.rules_engine = RulesEngine()
        channel_id = queue_job.get("channel_id")
        if channel_id:
            if self.channel_registry is None:
                from app.core.channel_registry import ChannelRegistry
                self.channel_registry = ChannelRegistry(self.database.db_path)
            managed_channel = self.channel_registry.get_by_youtube_channel_id(
                channel_id
            )
            if managed_channel is not None:
                return managed_channel.rules
        category_key = queue_job.get("category_key") or "uncategorized"
        return self.rules_engine.default_rules(category_key)

    @staticmethod
    def _get_sidecar_subtitle(video_file):
        """Return a validated same-basename SRT/VTT subtitle file, if present."""
        source = Path(video_file).expanduser()
        from app.core.subtitle_processing import SubtitleProcessor

        for suffix in (".srt", ".vtt"):
            candidate = source.with_suffix(suffix)
            if candidate.is_file():
                return SubtitleProcessor.validate_sidecar(candidate)
        return None

    @classmethod
    def _has_sidecar_subtitles(cls, video_file):
        return cls._get_sidecar_subtitle(video_file) is not None

    def _enforce_channel_rules(self, queue_job, preflight_report, source_file):
        """Apply the selected channel's rules at the upload execution boundary."""
        from app.core.rules_engine import RulesEngine

        rules = self._get_rules_for_queue_job(queue_job)
        media_info = getattr(preflight_report, "media_info", None)
        if media_info is not None:
            width, height = media_info.width, media_info.height
            content_format = (
                "shorts" if media_info.is_shorts_candidate else "long_form"
            )
        else:
            resolution = getattr(preflight_report, "resolution", None)
            width = getattr(resolution, "source_width", None)
            height = getattr(resolution, "source_height", None)
            if not width or not height:
                raise ValueError(
                    "Channel rules cannot be evaluated because media dimensions "
                    "were not returned by preflight."
                )
            content_format = "long_form"

        engine = self.rules_engine or RulesEngine()
        evaluation = engine.evaluate_candidate(
            rules,
            width=int(width),
            height=int(height),
            duplicate_found=bool(
                getattr(preflight_report, "duplicate_matches", ())
            ),
            monetization_review_status=queue_job.get(
                "monetization_review_status", "pending"
            ),
            subtitles_present=self._has_sidecar_subtitles(source_file),
            content_format=content_format,
        )
        if not evaluation.accepted:
            details = "; ".join(evaluation.errors)
            raise ValueError(
                f"Channel rules rejected this video for category "
                f"'{rules.category_key}': {details}"
            )
        logger.info(
            "Channel rules accepted queue job %s for category %s",
            queue_job.get("id"),
            rules.category_key,
        )
        return evaluation

    def _run_upload_preflight(self, video_file, queue_job=None):
        """Validate media and compare it with previously completed uploads."""
        if self.preflight is None:
            from app.core.upload_preflight import UploadPreflight
            self.preflight = UploadPreflight()

        records = self.database.get_all_uploads(limit=1000)
        completed_records = [
            record for record in records
            if record.get("status") == "completed"
        ]
        reject_duplicates = True
        if queue_job is not None:
            reject_duplicates = self._get_rules_for_queue_job(
                queue_job
            ).reject_duplicates
        report = self.preflight.evaluate(
            video_file,
            upload_records=completed_records,
            reject_duplicates=reject_duplicates,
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

    def _prepare_media_for_upload(
        self,
        video_file,
        report,
        job_id,
        owner_id,
        subtitle_file=None,
    ):
        resolution = getattr(report, "resolution", None)
        requires_downscale = bool(
            resolution and resolution.requires_downscale
        )
        if not requires_downscale and subtitle_file is None:
            return video_file

        source = Path(video_file).expanduser().resolve()
        source_stat = source.stat()
        signature_parts = [
            str(source),
            str(source_stat.st_size),
            str(source_stat.st_mtime_ns),
        ]
        if subtitle_file is not None:
            subtitle = Path(subtitle_file).expanduser().resolve()
            subtitle_stat = subtitle.stat()
            signature_parts.extend([
                str(subtitle),
                str(subtitle_stat.st_size),
                str(subtitle_stat.st_mtime_ns),
            ])
        signature = hashlib.sha256(
            "|".join(signature_parts).encode("utf-8")
        ).hexdigest()
        output_directory = source.parent / ".youtube_manager_ai" / "processed"
        try:
            output_directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            from app.core.app_paths import get_data_directory
            output_directory = get_data_directory() / "processed"
            output_directory.mkdir(parents=True, exist_ok=True)
        output_path = output_directory / f"{signature}_normalized.mp4"

        if self.media_processor is None:
            from app.core.ffmpeg_processing import FFmpegProcessor
            self.media_processor = FFmpegProcessor()

        if subtitle_file is not None:
            self.media_processor.process(
                source,
                output_path,
                overwrite=output_path.exists(),
                subtitle_path=subtitle_file,
            )
        else:
            self.media_processor.process(
                source,
                output_path,
                overwrite=output_path.exists(),
            )
        self.database.update_queue_job_media_path(
            job_id,
            owner_id,
            str(output_path),
        )
        logger.info(
            "Prepared normalized upload media for queue job %s: %s",
            job_id,
            output_path,
        )
        return str(output_path)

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
        owner_id=None,
        channel_id=None,
        cancel_event=None
    ):

        if job_id is None:
            selected_channel_id = channel_id
            if selected_channel_id:
                from app.core.channel_profiles import ChannelProfileRegistry
                from app.core.youtube_uploader import YouTubeUploader
                profile = ChannelProfileRegistry(
                    self.database.db_path
                ).get_by_channel_id(selected_channel_id)
                if profile is None or not profile.enabled:
                    raise ValueError("Selected YouTube channel is not connected or enabled.")
                self.uploader = YouTubeUploader(token_file=profile.token_file)
                channel = self.uploader.get_channel()
                if channel["id"] != selected_channel_id:
                    raise RuntimeError("OAuth token does not match the selected YouTube channel.")
            else:
                channel = self._get_default_uploader().get_channel()
                selected_channel_id = channel["id"]

            created = self.database.create_queue_job_with_history(
                video_file=video_file,
                title=title,
                description=description,
                category_id=category_id,
                privacy=privacy,
                tags=tags,
                channel_id=selected_channel_id,
                category_key=self._get_channel_category(selected_channel_id),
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
                progress_callback=progress_callback,
                cancel_event=cancel_event,
            )

        if not owner_id:
            raise ValueError(
                "A queue worker owner ID is required."
            )

        queue_job = self.database.get_queue_job(job_id)

        if queue_job is None:
            raise ValueError("Queue job not found.")

        review_status = queue_job.get("monetization_review_status", "pending")
        if review_status not in {"cleared", "approved"}:
            if review_status == "rejected":
                raise PermissionError(
                    "This video was rejected during monetization review."
                )
            raise PermissionError(
                "Monetization review is required before this video can upload."
            )

        selected_channel_id = queue_job.get("channel_id")
        self.uploader = self.default_uploader
        self.resumable_uploader = self.default_resumable_uploader
        if selected_channel_id:
            from app.core.channel_profiles import ChannelProfileRegistry
            profile = ChannelProfileRegistry(
                self.database.db_path
            ).get_by_channel_id(selected_channel_id)
            if profile is not None:
                if not profile.enabled:
                    raise RuntimeError("The YouTube channel profile is disabled.")
                from app.core.youtube_uploader import YouTubeUploader
                from app.core.resumable_youtube_uploader import ResumableYouTubeUploader
                from app.database.upload_session_store import UploadSessionStore
                self.uploader = YouTubeUploader(token_file=profile.token_file)
                self.resumable_uploader = ResumableYouTubeUploader(
                    token_file=profile.token_file,
                    session_store=UploadSessionStore(database=self.database),
                )

        if self.uploader is None:
            self._get_default_uploader()

        channel = self.uploader.get_channel()
        channel_id = channel["id"]
        if selected_channel_id and channel_id != selected_channel_id:
            raise RuntimeError(
                "The connected OAuth token does not match the queue job's channel."
            )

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
                queue_job_id=job_id,
                category_key=queue_job.get("category_key", "uncategorized"),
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
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError(
                    "Upload cancelled by user; resumable session preserved."
                )
            self.database.update_upload(
                upload_id,
                status="uploading",
                progress=0,
                clear_error=True
            )

            source_candidate = queue_job.get("source_video_file") or video_file
            if not Path(source_candidate).expanduser().is_file():
                source_candidate = video_file
            preflight_report = self._run_upload_preflight(
                source_candidate, queue_job=queue_job
            )
            self._enforce_channel_rules(
                queue_job, preflight_report, source_candidate
            )
            subtitle_file = self._get_sidecar_subtitle(source_candidate)
            video_file = self._prepare_media_for_upload(
                source_candidate,
                preflight_report,
                job_id,
                owner_id,
                subtitle_file=subtitle_file,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError(
                    "Upload cancelled by user; resumable session preserved."
                )

            def report_progress(percentage):
                self.database.update_upload(
                    upload_id,
                    progress=percentage
                )

                if progress_callback:
                    progress_callback(percentage)

            resumable_uploader = self._get_resumable_uploader()

            upload_arguments = {
                "job_id": job_id,
                "video_file": video_file,
                "title": title,
                "description": description,
                "category_id": category_id,
                "privacy": privacy,
                "tags": tags,
                "progress_callback": report_progress,
                "owner_id": owner_id,
            }
            if cancel_event is not None:
                upload_arguments["cancel_event"] = cancel_event
            result = resumable_uploader.upload(**upload_arguments)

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
                        status=(
                            "interrupted"
                            if isinstance(error, InterruptedError)
                            else "failed"
                        ),
                        error=str(error)
                    )

            except Exception:
                logger.exception(
                    "Could not safely update upload history "
                    "for job %s",
                    job_id
                )

            if isinstance(error, InterruptedError):
                logger.info(
                    "Upload cancelled for queue job %s: %s",
                    job_id,
                    error,
                )
            else:
                logger.exception(
                    "Upload failed for queue job %s",
                    job_id,
                )

            raise
