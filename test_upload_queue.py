
from app.core.upload_queue import UploadQueueManager


class FakeUploadService:

    def upload(self, video_file, title, **kwargs):

        print(f"Processing: {title}")

        if title == "Video 2 - Failure Test":
            raise RuntimeError("Simulated upload failure")

        return {
            "video_id": f"TEST_{title.replace(' ', '_')}",
            "title": title,
            "status": "uploaded"
        }


def main():

    queue = UploadQueueManager(
        upload_service=FakeUploadService()
    )

    # Add three videos
    id1 = queue.add_to_queue(
        video_file="video1.mp4",
        title="Video 1 - Success"
    )

    id2 = queue.add_to_queue(
        video_file="video2.mp4",
        title="Video 2 - Failure Test"
    )

    id3 = queue.add_to_queue(
        video_file="video3.mp4",
        title="Video 3 - Success"
    )

    print("QUEUED JOB IDS:", id1, id2, id3)

    # Check initial queue
    initial_queue = queue.get_queue()

    assert len(initial_queue) == 3
    assert all(job["status"] == "queued" for job in initial_queue)

    # Process queue
    results = queue.process_queue()

    print("\nFINAL QUEUE RESULTS:")

    for job in results:
        print(
            f"ID: {job['job_id']} | "
            f"Title: {job['title']} | "
            f"Status: {job['status']}"
        )

    # Verify results
    assert results[0]["status"] == "completed"
    assert results[1]["status"] == "failed"
    assert results[2]["status"] == "completed"

    assert results[1]["error"] == "Simulated upload failure"

    print("\nALL UPLOAD QUEUE TESTS PASSED")


if __name__ == "__main__":
    main()
