import os
from datetime import datetime, timezone

from app.database.database import Database


class UploadSessionStore:

    def __init__(self, database=None):
        self.database = database or Database()
        self.initialize()

    def initialize(self):

        with self.database.connect() as db:

            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(queue_jobs)"
                ).fetchall()
            }

            required_columns = {
                "resumable_session_uri": "TEXT",
                "upload_file_size": "INTEGER",
                "uploaded_bytes": "INTEGER DEFAULT 0",
                "file_signature": "TEXT"
            }

            for column, definition in required_columns.items():

                if column not in columns:
                    db.execute(
                        f"""
                        ALTER TABLE queue_jobs
                        ADD COLUMN {column} {definition}
                        """
                    )

    def save_session(
        self,
        job_id,
        session_uri,
        file_path
    ):

        if not session_uri or not session_uri.startswith("https://"):
            raise ValueError("Invalid resumable session URI.")

        if not os.path.isfile(file_path):
            raise FileNotFoundError(file_path)

        absolute_path = os.path.abspath(file_path)
        file_info = os.stat(absolute_path)

        file_size = file_info.st_size

        file_signature = (
            f"{absolute_path}|"
            f"{file_info.st_size}|"
            f"{file_info.st_mtime_ns}"
        )

        now = datetime.now(timezone.utc).isoformat()

        with self.database.connect() as db:

            cursor = db.execute("""
                UPDATE queue_jobs
                SET resumable_session_uri = ?,
                    upload_file_size = ?,
                    uploaded_bytes = 0,
                    file_signature = ?,
                    updated_at = ?
                WHERE id = ?
            """, (
                session_uri,
                file_size,
                file_signature,
                now,
                job_id
            ))

            if cursor.rowcount == 0:
                raise ValueError("Queue job not found.")

    def update_progress(self, job_id, uploaded_bytes):

        if uploaded_bytes < 0:
            raise ValueError("Uploaded bytes cannot be negative.")

        now = datetime.now(timezone.utc).isoformat()

        with self.database.connect() as db:

            cursor = db.execute("""
                UPDATE queue_jobs
                SET uploaded_bytes = ?,
                    updated_at = ?
                WHERE id = ?
                AND resumable_session_uri IS NOT NULL
            """, (
                uploaded_bytes,
                now,
                job_id
            ))

            if cursor.rowcount == 0:
                raise ValueError(
                    "Upload session not found for this job."
                )

    def get_session(self, job_id):

        with self.database.connect() as db:

            record = db.execute("""
                SELECT
                    id,
                    video_file,
                    resumable_session_uri,
                    upload_file_size,
                    uploaded_bytes,
                    file_signature,
                    status
                FROM queue_jobs
                WHERE id = ?
            """, (job_id,)).fetchone()

            return dict(record) if record else None

    def verify_file(self, job_id):

        session = self.get_session(job_id)

        if not session:
            raise ValueError("Queue job not found.")

        if not session["resumable_session_uri"]:
            raise ValueError("No saved upload session.")

        file_path = session["video_file"]

        if not os.path.isfile(file_path):
            return False

        file_info = os.stat(file_path)

        current_signature = (
            f"{os.path.abspath(file_path)}|"
            f"{file_info.st_size}|"
            f"{file_info.st_mtime_ns}"
        )

        return (
            current_signature == session["file_signature"]
            and file_info.st_size == session["upload_file_size"]
        )

    def clear_session(self, job_id):

        now = datetime.now(timezone.utc).isoformat()

        with self.database.connect() as db:

            cursor = db.execute("""
                UPDATE queue_jobs
                SET resumable_session_uri = NULL,
                    upload_file_size = NULL,
                    uploaded_bytes = 0,
                    file_signature = NULL,
                    updated_at = ?
                WHERE id = ?
            """, (now, job_id))

            if cursor.rowcount == 0:
                raise ValueError("Queue job not found.")