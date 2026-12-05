import os
import tempfile

from app.core.upload_history import UploadHistory
from app.database.database import Database


def main():
    with tempfile.TemporaryDirectory() as temp_dir:
        database = Database(
            db_path=os.path.join(temp_dir, "upload_history_test.db")
        )

        completed_id = database.create_upload(
            title="Completed History Test",
            file_path=os.path.join(temp_dir, "completed.mp4"),
            privacy="private"
        )
        database.update_upload(
            completed_id,
            status="completed",
            progress=100,
            video_id="TEST_COMPLETED_VIDEO"
        )

        failed_id = database.create_upload(
            title="Failed History Test",
            file_path=os.path.join(temp_dir, "failed.mp4"),
            privacy="private"
        )
        database.update_upload(
            failed_id,
            status="failed",
            error="Simulated failure"
        )

        history = UploadHistory(database=database)
        uploads = history.list_uploads()
        completed = history.get_completed_uploads()
        failed = history.get_failed_uploads()

        assert len(uploads) == 2
        assert len(completed) == 1
        assert completed[0]["id"] == completed_id
        assert len(failed) == 1
        assert failed[0]["id"] == failed_id

        first_upload = history.get_upload(uploads[0]["id"])
        assert first_upload["id"] == uploads[0]["id"]

    print("ALL ISOLATED UPLOAD HISTORY TESTS PASSED")


if __name__ == "__main__":
    main()
