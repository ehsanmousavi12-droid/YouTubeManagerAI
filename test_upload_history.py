
from app.core.upload_history import UploadHistory
from app.database.database import Database


def main():

    database = Database(
        db_path="test_upload_service.db"
    )

    history = UploadHistory(database=database)

    # Retrieve all uploads
    uploads = history.list_uploads()

    print("TOTAL UPLOADS:", len(uploads))

    # Retrieve completed uploads
    completed = history.get_completed_uploads()

    print("\nCOMPLETED UPLOADS:", len(completed))

    # Retrieve failed uploads
    failed = history.get_failed_uploads()

    print("\nFAILED UPLOADS:", len(failed))

    # Display upload details
    for upload in uploads:
        print(
            f"\nID: {upload['id']}"
            f"\nTitle: {upload['title']}"
            f"\nStatus: {upload['status']}"
            f"\nProgress: {upload['progress']}%"
            f"\nVideo ID: {upload['video_id']}"
        )

    # Verify expected test records
    assert len(completed) >= 1
    assert len(failed) >= 1

    # Retrieve one specific record
    first_upload = history.get_upload(uploads[0]["id"])

    assert first_upload["id"] == uploads[0]["id"]

    print("\nALL UPLOAD HISTORY TESTS PASSED")


if __name__ == "__main__":
    main()
