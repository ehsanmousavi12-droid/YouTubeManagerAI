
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

        while not self.stop_heartbeat.wait(
            self.heartbeat_interval
        ):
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

    def _process_job(self, job):

        claimed = self.database.claim_queue_job(
            job_id=job["id"],
            owner_id=self.owner_id,
            lease_seconds=self.lease_seconds
        )

        if not claimed:
            return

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
                job_id=job["id"]
            )

            self.stop_heartbeat.set()
            heartbeat_thread.join()

            current_job = self.database.get_queue_job(job["id"])

            if (
                current_job is None
                or current_job["owner_id"] != self.owner_id
                or current_job["status"] != "uploading"
            ):
                raise RuntimeError(
                    "Upload finished, but this manager no longer "
                    "owns the queue job. Manual review is required."
                )

            self.database.update_queue_job(
                job["id"],
                status="completed",
                result=result
            )

        except Exception as error:

            self.stop_heartbeat.set()
            heartbeat_thread.join()

            current_job = self.database.get_queue_job(job["id"])

            if (
                current_job is not None
                and current_job["owner_id"] == self.owner_id
                and current_job["status"] == "uploading"
            ):
                self.database.update_queue_job(
                    job["id"],
                    status="failed",
                    error=str(error)
                )

            raise

        finally:
            self.stop_heartbeat.set()

            if heartbeat_thread.is_alive():
                heartbeat_thread.join()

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

        with self.lock:
            if self.processing:
                raise RuntimeError(
                    "Cannot retry while queue is running."
                )

        job = self.database.get_queue_job(job_id)

        if job is None:
            raise ValueError("Queue job not found.")

        if job["status"] not in ("failed", "interrupted"):
            raise ValueError(
                "Only failed or interrupted jobs can be retried."
            )

        self.database.update_queue_job(
            job_id,
            status="queued"
        )

        return self.database.get_queue_job(job_id)

    def recover_expired_jobs(self):
        return self.database.recover_expired_queue_jobs()
