import os
import threading
import time

from app.database.database import Database
from app.core.persistent_upload_queue import PersistentUploadQueue


TEST_DB = "test_queue_safety.db"

# Remove the previous test database, if it exists.
for suffix in ("", "-wal", "-shm"):
    path = TEST_DB + suffix
    if os.path.exists(path):
        os.remove(path)


class FakeUploadService:

    def __init__(self):
        self.upload_count = 0
        self.lock = threading.Lock()

    def upload(self, **kwargs):
        with self.lock:
            self.upload_count += 1

        # Keep the upload active briefly so the other manager
        # has an opportunity to encounter the same job.
        time.sleep(1)

        return {
            "video_id": "TEST_VIDEO_123",
            "status": "uploaded"
        }


# Two independent database instances using the same SQLite file.
database1 = Database(db_path=TEST_DB)
database2 = Database(db_path=TEST_DB)

shared_service = FakeUploadService()

manager1 = PersistentUploadQueue(
    upload_service=shared_service,
    database=database1
)

manager2 = PersistentUploadQueue(
    upload_service=shared_service,
    database=database2
)

# Add exactly one job.
job_id = manager1.add_to_queue(
    video_file="fake_video.mp4",
    title="Concurrency Test",
    privacy="private"
)

barrier = threading.Barrier(2)
errors = []


def run_manager(manager):
    try:
        barrier.wait()
        manager.process_queue()
    except Exception as error:
        errors.append(str(error))


thread1 = threading.Thread(
    target=run_manager,
    args=(manager1,)
)

thread2 = threading.Thread(
    target=run_manager,
    args=(manager2,)
)

thread1.start()
thread2.start()

thread1.join()
thread2.join()

final_job = database1.get_queue_job(job_id)

print("Upload attempts:", shared_service.upload_count)
print("Final job status:", final_job["status"])
print("Thread errors:", errors)

assert shared_service.upload_count == 1, (
    "FAIL: The same job was uploaded more than once."
)

assert final_job["status"] == "completed", (
    "FAIL: The job did not complete."
)

assert not errors, (
    "FAIL: One or more threads encountered an error."
)

print("\nPASS: Only one manager processed the job.")
print("CONCURRENCY TEST PASSED")