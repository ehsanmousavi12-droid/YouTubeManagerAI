
import json
import threading
import uuid
from datetime import datetime, timezone

from app.database.database import Database
from app.core.upload_service import UploadService


class PersistentUploadQueue:

    def __init__(
        self,
        upload_service=None,
        database=None,
        lease_seconds=120,
        heartbeat_interval=30
    ):
        if lease_seconds < 3:
            raise ValueError("Lease duration must be at least 3 seconds.")

        if heartbeat_interval <= 0:
            raise ValueError("Heartbeat interval must be positive.")

        if heartbeat_interval >= lease_seconds:
            raise ValueError(
                "Heartbeat interval must be shorter than the lease."
            )

        self.database = database or Database()

        self.upload_service = upload_service or UploadService(
            database=self.database
        )

        self.owner_id = str(uuid.uuid4())
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = heartbeat_interval

        self.lock = threading.Lock()
        self.processing = False
        self.stop_heartbeat = threading.Event()

    def add_to_queue(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None
    ):
        return self.database.create_queue_job(
            video_file=video_file,
            title=title,
            description=description,
            category_id=category_id,
            privacy=privacy,
            tags=tags
        )

    def get_queue(self):
        return self.database.get_all_queue_jobs()

    def _heartbeat(self, job_id):
        while not self.stop_heartbeat.wait(self.heartbeat_interval):
            try:
                renewed = self.database.renew_queue_job_lease(
                    job_id=job_id,
                    owner_id=self.owner_id,
                    lease_seconds=self.lease_seconds
                )

                if not renewed:
                    break

            except Exception:
                break

    def _process_job(self, job, progress_callback=None):
        claimed = self.database.claim_queue_job(
            job_id=job["id"],
            owner_id=self.owner_id,
            lease_seconds=self.lease_seconds
        )

        if not claimed:
            return None

        self.stop_heartbeat.clear()

        heartbeat_thread = threading.Thread(
            target=self._heartbeat,
            args=(job["id"],),
            daemon=True
        )

        heartbeat_thread.start()

        try:
            result = self.upload_service.upload(
                video_file=job["video_file"],
                title=job["title"],
                description=job["description"],
                category_id=job["category_id"],
                privacy=job["privacy"],
                tags=job["tags"],
                job_id=job["id"],
                owner_id=self.owner_id,
                progress_callback=progress_callback
            )

            self.stop_heartbeat.set()
            heartbeat_thread.join()

            self.database.complete_queue_job(
                job_id=job["id"],
                owner_id=self.owner_id,
                result=result
            )

            return result

        except Exception as error:
            self.stop_heartbeat.set()
            heartbeat_thread.join()

            try:
                self.database.fail_queue_job(
                    job_id=job["id"],
                    owner_id=self.owner_id,
                    error=str(error)
                )

            except Exception as failure_update_error:
                error.add_note(
                    "The queue failure status could not be updated: "
                    f"{failure_update_error}"
                )

            raise

        finally:
            self.stop_heartbeat.set()

            if heartbeat_thread.is_alive():
                heartbeat_thread.join()

    def process_job(self, job_id, progress_callback=None):
        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "The upload queue is already running."
                )

            self.processing = True

        try:
            job = self.database.get_queue_job(job_id)

            if job is None:
                raise ValueError("Queue job not found.")

            if job["status"] != "queued":
                raise ValueError(
                    "Only queued jobs can be processed directly."
                )

            result = self._process_job(
                job,
                progress_callback=progress_callback
            )

            if result is None:
                raise RuntimeError(
                    "Could not claim the queue job. "
                    "Another manager may own it."
                )

            return result

        finally:
            with self.lock:
                self.processing = False

    def process_queue(self):
        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "The upload queue is already running."
                )

            self.processing = True

        try:
            jobs = self.get_queue()

            for job in jobs:
                if job["status"] != "queued":
                    continue

                try:
                    self._process_job(job)
                except Exception:
                    continue

        finally:
            with self.lock:
                self.processing = False

        return self.get_queue()

    def retry_failed_job(self, job_id):
        """
        Safely requeue a failed/interrupted job only when a durable
        resumable session or a completed YouTube result exists.

        Jobs without either record remain blocked because starting a new
        upload could create a duplicate after an ambiguous network failure.
        """
        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "Cannot retry while queue is running."
                )

            now = datetime.now(timezone.utc).isoformat()

            with self.database.connect() as db:
                db.execute("BEGIN IMMEDIATE")

                record = db.execute("""
                    SELECT *
                    FROM queue_jobs
                    WHERE id = ?
                """, (job_id,)).fetchone()

                if record is None:
                    raise ValueError("Queue job not found.")

                job = dict(record)

                if job["status"] not in ("failed", "interrupted"):
                    raise ValueError(
                        "Only failed or interrupted jobs can be retried."
                    )

                saved_result = None
                if job.get("result"):
                    try:
                        saved_result = json.loads(job["result"])
                    except (TypeError, json.JSONDecodeError):
                        saved_result = None

                has_completed_result = (
                    isinstance(saved_result, dict)
                    and bool(
                        saved_result.get("id")
                        or saved_result.get("video_id")
                    )
                )
                has_resumable_session = bool(
                    job.get("resumable_session_uri")
                )

                if not (
                    has_completed_result or has_resumable_session
                ):
                    raise RuntimeError(
                        "This job cannot be retried safely because it has "
                        "neither a saved resumable session nor a completed "
                        "YouTube result. Reconcile the upload manually first "
                        "to prevent duplicate uploads."
                    )

                cursor = db.execute("""
                    UPDATE queue_jobs
                    SET status = 'queued',
                        error = NULL,
                        owner_id = NULL,
                        lease_expires_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    AND status IN ('failed', 'interrupted')
                """, (now, job_id))

                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "Could not safely requeue the job because its "
                        "status changed during recovery."
                    )

                db.execute("""
                    UPDATE upload_history
                    SET status = 'queued',
                        error = NULL,
                        updated_at = ?
                    WHERE queue_job_id = ?
                    AND status IN ('failed', 'interrupted')
                """, (now, job_id))

        return self.database.get_queue_job(job_id)

    def recover_expired_jobs(self):
        return self.database.recover_expired_queue_jobs()
