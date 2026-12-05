
from app.database.database import Database


class UploadHistory:

    def __init__(self, database=None):
        self.database = database or Database()

    def list_uploads(self, limit=100):
        if limit < 1:
            raise ValueError("Limit must be greater than zero.")

        return self.database.get_all_uploads(limit=limit)

    def get_upload(self, upload_id):
        if upload_id < 1:
            raise ValueError("Upload ID must be greater than zero.")

        record = self.database.get_upload(upload_id)

        if record is None:
            raise ValueError("Upload record not found.")

        return record

    def get_failed_uploads(self, limit=100):
        uploads = self.list_uploads(limit=limit)

        return [
            upload for upload in uploads
            if upload["status"] == "failed"
        ]

    def get_completed_uploads(self, limit=100):
        uploads = self.list_uploads(limit=limit)

        return [
            upload for upload in uploads
            if upload["status"] == "completed"
        ]
