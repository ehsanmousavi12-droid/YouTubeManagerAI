
import threading

from app.core.upload_service import UploadService


class UploadQueueManager:

    def __init__(self, upload_service=None):
        self.upload_service = upload_service or UploadService()
        self.jobs = []
        self.next_job_id = 1
        self.processing = False
        self.lock = threading.Lock()

    def add_to_queue(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None
    ):
        if not title or not title.strip():
            raise ValueError("Video title cannot be empty.")

        job = {
            "job_id": self.next_job_id,
            "video_file": video_file,
            "title": title,
            "description": description,
            "category_id": category_id,
            "privacy": privacy,
            "tags": tags or [],
            "status": "queued",
            "result": None,
            "error": None
        }

        self.jobs.append(job)
        self.next_job_id += 1

        return job["job_id"]

    def get_queue(self):
        return [job.copy() for job in self.jobs]

    def process_queue(self):

        with self.lock:
            if self.processing:
                raise RuntimeError("The upload queue is already running.")

            self.processing = True

        try:
            for job in self.jobs:

                if job["status"] != "queued":
                    continue

                job["status"] = "uploading"

                try:
                    result = self.upload_service.upload(
                        video_file=job["video_file"],
                        title=job["title"],
                        description=job["description"],
                        category_id=job["category_id"],
                        privacy=job["privacy"],
                        tags=job["tags"]
                    )

                    job["result"] = result
                    job["status"] = "completed"

                except Exception as error:
                    job["error"] = str(error)
                    job["status"] = "failed"

        finally:
            with self.lock:
                self.processing = False

        return self.get_queue()
