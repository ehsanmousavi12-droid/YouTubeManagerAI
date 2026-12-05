
import threading
import uuid

from app.database.database import Database
from app.core.upload_service import UploadService


class PersistentUploadQueue:

    def __init__(
        self,
        upload_service=None,
        database=None,
        lease_seconds=120,
        heartbeat_interval=30,
        cancel_event=None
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
        self.cancel_event = cancel_event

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
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise InterruptedError(
                    "Upload cancelled by user; resumable session preserved."
                )
            upload_arguments = {
                "video_file": job["video_file"],
                "title": job["title"],
                "description": job["description"],
                "category_id": job["category_id"],
                "privacy": job["privacy"],
                "tags": job["tags"],
                "job_id": job["id"],
                "owner_id": self.owner_id,
                "progress_callback": progress_callback,
            }
            if self.cancel_event is not None:
                upload_arguments["cancel_event"] = self.cancel_event
            result = self.upload_service.upload(**upload_arguments)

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
                if isinstance(error, InterruptedError):
                    self.database.interrupt_queue_job(
                        job_id=job["id"],
                        owner_id=self.owner_id,
                        reason=str(error),
                    )
                else:
                    self.database.fail_queue_job(
                        job_id=job["id"],
                        owner_id=self.owner_id,
                        error=str(error)
                    )
            except Exception as failure_update_error:
                error.add_note(
                    "The queue status could not be updated: "
                    f"{failure_update_error}"
                )
            raise

        finally:
            self.stop_heartbeat.set()
            if heartbeat_thread.is_alive():
                heartbeat_thread.join()

    def process_job(self, job_id, progress_callback=None, cancel_event=None):
        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "The upload queue is already running."
                )
            self.processing = True

        if cancel_event is not None:
            self.cancel_event = cancel_event

        try:
            job = self.database.get_queue_job(job_id)
            if job is None:
                raise ValueError("Queue job not found.")
            if job["status"] != "queued":
                raise ValueError(
                    "Only queued jobs can be processed directly."
                )
            review_status = job.get("monetization_review_status", "pending")
            if review_status not in {"cleared", "approved"}:
                if review_status == "rejected":
                    raise PermissionError(
                        "This video was rejected during monetization review."
                    )
                raise PermissionError(
                    "Monetization review is required before this video can upload."
                )
            if not self.database.ensure_monetization_review_current(job_id):
                raise PermissionError(
                    "The source video changed or became unavailable after review. "
                    "Complete a new monetization review before uploading."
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
                if self.cancel_event is not None and self.cancel_event.is_set():
                    break
                if job["status"] != "queued":
                    continue
                try:
                    self._process_job(job)
                except Exception:
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        break
                    continue
        finally:
            with self.lock:
                self.processing = False

        return self.get_queue()

    def retry_failed_job(self, job_id):
        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "Cannot retry while queue is running."
                )

        job = self.database.get_queue_job(job_id)

        if job is None:
            raise ValueError("Queue job not found.")

        raise RuntimeError(
            "Automatic retry is temporarily disabled. "
            "The previous YouTube upload must be reconciled first "
            "to prevent duplicate uploads."
        )

    def recover_expired_jobs(self):
        return self.database.recover_expired_queue_jobs()
