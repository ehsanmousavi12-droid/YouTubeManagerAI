
import os
from datetime import datetime, timedelta, timezone

from app.database.database import Database
from app.database.upload_session_store import UploadSessionStore
from app.core.upload_service import UploadService
from app.core.persistent_upload_queue import PersistentUploadQueue
from app.core.resumable_youtube_uploader import ResumableYouTubeUploader


TEST_DB = "test_resumable_end_to_end_recovery.db"
TEST_VIDEO = "test_resumable_end_to_end_recovery.mp4"

SESSION_URI = "https://upload.youtube.test/session/end-to-end"


class SimulatedProcessCrash(BaseException):
    """Simulates abrupt worker termination."""


class FakeResponse:

    def __init__(self, status_code, headers=None, payload=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload or {}
        self.text = ""

    def json(self):
        return self._payload


class FakeYouTubeServer:

    def __init__(self, file_size):
        self.file_size = file_size
        self.offset = 0
        self.post_count = 0
        self.query_count = 0
        self.chunk_ranges = []
        self.crash_once = True

    def post(self, url, **kwargs):

        self.post_count += 1

        return FakeResponse(
            200,
            headers={"Location": SESSION_URI}
        )

    def put(self, url, data=None, headers=None, **kwargs):

        headers = headers or {}
        content_range = headers.get("Content-Range", "")

        # A zero-byte PUT queries the server's confirmed offset.
        if data == b"":

            self.query_count += 1

            if self.offset == 0:
                return FakeResponse(308)

            return FakeResponse(
                308,
                headers={
                    "Range": f"bytes=0-{self.offset - 1}"
                }
            )

        # A real upload chunk.
        self.chunk_ranges.append(content_range)

        if self.crash_once:

            self.crash_once = False

            # YouTube accepts 10 bytes, but the worker dies
            # before receiving or processing the response.
            self.offset = 10

            raise SimulatedProcessCrash(
                "Simulated abrupt worker termination."
            )

        expected_range = (
            f"bytes {self.offset}-"
            f"{self.file_size - 1}/{self.file_size}"
        )

        assert content_range == expected_range, (
            f"Expected {expected_range}, got {content_range}"
        )

        self.offset += len(data)

        assert self.offset == self.file_size

        return FakeResponse(
            201,
            payload={
                "id": "RECOVERED_TEST_VIDEO_ID",
                "snippet": {
                    "title": "End-to-End Recovery Test"
                }
            }
        )


class FakeHTTPSession:

    def __init__(self, server):
        self.server = server

    def post(self, url, **kwargs):
        return self.server.post(url, **kwargs)

    def put(self, url, **kwargs):
        return self.server.put(url, **kwargs)


class FakeLegacyUploader:

    def get_channel(self):
        return {"id": "TEST_CHANNEL_ID"}


def clean_old_files():

    for suffix in ("", "-wal", "-shm"):

        path = TEST_DB + suffix

        if os.path.exists(path):
            os.remove(path)

    if os.path.exists(TEST_VIDEO):
        os.remove(TEST_VIDEO)


def run_test():

    clean_old_files()

    try:

        # Create a small test video.
        video_content = bytes(range(100))

        with open(TEST_VIDEO, "wb") as file:
            file.write(video_content)

        file_size = len(video_content)

        database = Database(db_path=TEST_DB)
        store = UploadSessionStore(database=database)

        server = FakeYouTubeServer(file_size)

        def create_worker():

            uploader = ResumableYouTubeUploader(
                session_store=store,
                http_session=FakeHTTPSession(server)
            )

            service = UploadService(
                uploader=FakeLegacyUploader(),
                database=database,
                resumable_uploader=uploader
            )

            return PersistentUploadQueue(
                upload_service=service,
                database=database,
                lease_seconds=6,
                heartbeat_interval=2
            )

        # -------------------------------------------------
        # WORKER 1: Start upload and simulate process crash.
        # -------------------------------------------------

        worker_one = create_worker()

        job_id = worker_one.add_to_queue(
            video_file=os.path.abspath(TEST_VIDEO),
            title="End-to-End Recovery Test",
            privacy="private"
        )

        print("Created queue job:", job_id)

        try:
            worker_one.process_queue()

        except SimulatedProcessCrash:
            print("PASS: First worker terminated unexpectedly.")

        else:
            raise AssertionError(
                "The simulated worker crash did not occur."
            )

        interrupted_job = database.get_queue_job(job_id)

        assert interrupted_job["status"] == "uploading"
        assert interrupted_job["owner_id"] == worker_one.owner_id

        print("PASS: First worker left the job in uploading state.")

        saved_session = store.get_session(job_id)

        assert saved_session["resumable_session_uri"] == SESSION_URI
        assert store.verify_file(job_id) is True

        assert server.offset == 10
        assert saved_session["uploaded_bytes"] == 0

        print("PASS: Server accepted 10 bytes before termination.")
        print("PASS: Existing resumable session was preserved.")

        # -------------------------------------------------
        # RECOVERY: Expire the first worker's lease.
        # -------------------------------------------------

        expired_time = (
            datetime.now(timezone.utc)
            - timedelta(minutes=5)
        ).isoformat()

        with database.connect() as db:
            db.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?
                WHERE id = ?
            """, (expired_time, job_id))

        recovered_count = worker_one.recover_expired_jobs()

        assert recovered_count == 1

        recovered_job = database.get_queue_job(job_id)

        assert recovered_job["status"] == "interrupted"
        assert recovered_job["owner_id"] is None
        assert recovered_job["lease_expires_at"] is None

        print("PASS: Expired job recovered as interrupted.")

        # Retry the job without clearing its upload session.
        worker_one.retry_failed_job(job_id)

        print("PASS: Interrupted job returned to queued state.")

        # -------------------------------------------------
        # WORKER 2: Resume the same YouTube upload session.
        # -------------------------------------------------

        worker_two = create_worker()

        assert worker_two.owner_id != worker_one.owner_id

        results = worker_two.process_queue()

        completed_job = database.get_queue_job(job_id)

        assert completed_job["status"] == "completed"

        print("PASS: Second worker completed the queue job.")

        assert (
            completed_job["result"]["video_id"]
            == "RECOVERED_TEST_VIDEO_ID"
        )

        print("PASS: Completed video ID saved.")

        # -------------------------------------------------
        # VERIFY NO DUPLICATE SESSION OR BYTE RETRANSMISSION.
        # -------------------------------------------------

        assert server.post_count == 1

        print("PASS: No second resumable session was created.")

        assert server.query_count == 2

        print("PASS: Second worker queried the existing session.")

        assert server.chunk_ranges == [
            "bytes 0-99/100",
            "bytes 10-99/100"
        ]

        print("PASS: Second worker resumed from byte 10.")

        assert server.offset == file_size

        print("PASS: All video bytes uploaded exactly once.")

        assert store.get_session(job_id)["resumable_session_uri"] is None

        print("PASS: Completed upload session cleared.")

        assert len(results) == 1

        print("\nEND-TO-END RECOVERY TEST PASSED")

    finally:

        if os.path.exists(TEST_VIDEO):
            os.remove(TEST_VIDEO)


if __name__ == "__main__":
    run_test()
