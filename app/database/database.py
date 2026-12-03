import os
import json
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta


BASE_DIR = r"G:\YouTubeManagerAI\development"
DB_DIR = os.path.join(BASE_DIR, "app", "database")
DB_PATH = os.path.join(DB_DIR, "youtube_manager.db")


class Database:

    def __init__(self, db_path=DB_PATH):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.initialize()

    def connect(self):
        connection = sqlite3.connect(
            self.db_path,
            timeout=30
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def initialize(self):
        with self.connect() as db:

            db.execute("PRAGMA journal_mode=WAL")

            db.execute("""
                CREATE TABLE IF NOT EXISTS upload_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    file_path TEXT NOT NULL,
                    channel_id TEXT,
                    privacy TEXT NOT NULL DEFAULT 'private',
                    status TEXT NOT NULL DEFAULT 'queued',
                    progress REAL DEFAULT 0,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_upload_status
                ON upload_history(status)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_upload_video_id
                ON upload_history(video_id)
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS queue_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_file TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    category_id TEXT DEFAULT '22',
                    privacy TEXT NOT NULL DEFAULT 'private',
                    tags TEXT DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'queued',
                    result TEXT,
                    error TEXT,
                    owner_id TEXT,
                    lease_expires_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            # Add lease columns to existing databases if necessary.
            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(queue_jobs)"
                ).fetchall()
            }

            if "owner_id" not in columns:
                db.execute("""
                    ALTER TABLE queue_jobs
                    ADD COLUMN owner_id TEXT
                """)

            if "lease_expires_at" not in columns:
                db.execute("""
                    ALTER TABLE queue_jobs
                    ADD COLUMN lease_expires_at TEXT
                """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_queue_status
                ON queue_jobs(status)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_queue_lease
                ON queue_jobs(status, lease_expires_at)
            """)

    # ----------------------------------
    # Upload history
    # ----------------------------------

    def create_upload(
        self,
        title,
        file_path,
        channel_id=None,
        description="",
        privacy="private"
    ):
        if not title or not title.strip():
            raise ValueError("Title cannot be empty.")

        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        now = datetime.now(timezone.utc).isoformat()

        with self.connect() as db:
            cursor = db.execute("""
                INSERT INTO upload_history (
                    title, description, file_path, channel_id,
                    privacy, status, progress, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?)
            """, (
                title, description, file_path, channel_id,
                privacy, now, now
            ))

            return cursor.lastrowid

    def update_upload(
        self,
        upload_id,
        status=None,
        progress=None,
        video_id=None,
        error=None
    ):
        allowed_statuses = (
            "queued", "uploading", "completed", "failed"
        )

        if status is not None and status not in allowed_statuses:
            raise ValueError("Invalid upload status.")

        fields = []
        values = []

        if status is not None:
            fields.append("status = ?")
            values.append(status)

        if progress is not None:
            if not 0 <= progress <= 100:
                raise ValueError("Progress must be between 0 and 100.")
            fields.append("progress = ?")
            values.append(progress)

        if video_id is not None:
            fields.append("video_id = ?")
            values.append(video_id)

        if error is not None:
            fields.append("error = ?")
            values.append(error)

        if not fields:
            return

        fields.append("updated_at = ?")
        values.append(datetime.now(timezone.utc).isoformat())
        values.append(upload_id)

        with self.connect() as db:
            cursor = db.execute(
                f"""
                UPDATE upload_history
                SET {", ".join(fields)}
                WHERE id = ?
                """,
                values
            )

            if cursor.rowcount == 0:
                raise ValueError("Upload record not found.")

    def get_upload(self, upload_id):
        with self.connect() as db:
            record = db.execute(
                "SELECT * FROM upload_history WHERE id = ?",
                (upload_id,)
            ).fetchone()

            return dict(record) if record else None

    def get_all_uploads(self, limit=100):
        with self.connect() as db:
            records = db.execute("""
                SELECT *
                FROM upload_history
                ORDER BY id DESC
                LIMIT ?
            """, (limit,)).fetchall()

            return [dict(record) for record in records]

    # ----------------------------------
    # Persistent queue
    # ----------------------------------

    def create_queue_job(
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

        if not video_file:
            raise ValueError("Video file cannot be empty.")

        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        now = datetime.now(timezone.utc).isoformat()

        with self.connect() as db:
            cursor = db.execute("""
                INSERT INTO queue_jobs (
                    video_file, title, description, category_id,
                    privacy, tags, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)
            """, (
                video_file,
                title,
                description,
                category_id,
                privacy,
                json.dumps(tags or []),
                now,
                now
            ))

            return cursor.lastrowid

    def get_queue_job(self, job_id):
        with self.connect() as db:
            record = db.execute(
                "SELECT * FROM queue_jobs WHERE id = ?",
                (job_id,)
            ).fetchone()

            if not record:
                return None

            job = dict(record)
            job["tags"] = json.loads(job["tags"])
            job["result"] = (
                json.loads(job["result"])
                if job["result"] else None
            )

            return job

    def get_all_queue_jobs(self, limit=100):
        with self.connect() as db:
            records = db.execute("""
                SELECT *
                FROM queue_jobs
                ORDER BY id ASC
                LIMIT ?
            """, (limit,)).fetchall()

            jobs = []

            for record in records:
                job = dict(record)
                job["tags"] = json.loads(job["tags"])
                job["result"] = (
                    json.loads(job["result"])
                    if job["result"] else None
                )
                jobs.append(job)

            return jobs

    def update_queue_job(
        self,
        job_id,
        status=None,
        result=None,
        error=None
    ):
        allowed_statuses = (
            "queued", "uploading", "completed",
            "failed", "interrupted"
        )

        if status is not None and status not in allowed_statuses:
            raise ValueError("Invalid queue status.")

        fields = []
        values = []

        if status is not None:
            fields.append("status = ?")
            values.append(status)

        if result is not None:
            fields.append("result = ?")
            values.append(json.dumps(result))

        if error is not None:
            fields.append("error = ?")
            values.append(error)

        if status in ("completed", "failed", "interrupted", "queued"):
            fields.extend([
                "owner_id = NULL",
                "lease_expires_at = NULL"
            ])

        if not fields:
            return

        fields.append("updated_at = ?")
        values.append(datetime.now(timezone.utc).isoformat())
        values.append(job_id)

        with self.connect() as db:
            cursor = db.execute(
                f"""
                UPDATE queue_jobs
                SET {", ".join(fields)}
                WHERE id = ?
                """,
                values
            )

            if cursor.rowcount == 0:
                raise ValueError("Queue job not found.")

    # ----------------------------------
    # Job ownership and leases
    # ----------------------------------

    def claim_queue_job(
        self,
        job_id,
        owner_id,
        lease_seconds=120
    ):
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        expires = (
            now + timedelta(seconds=lease_seconds)
        ).isoformat()

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")

            cursor = db.execute("""
                UPDATE queue_jobs
                SET status = 'uploading',
                    owner_id = ?,
                    lease_expires_at = ?,
                    error = NULL,
                    updated_at = ?
                WHERE id = ?
                AND (
                    status = 'queued'
                    OR (
                        status = 'uploading'
                        AND lease_expires_at IS NOT NULL
                        AND lease_expires_at < ?
                    )
                )
            """, (
                owner_id,
                expires,
                now_text,
                job_id,
                now_text
            ))

            return cursor.rowcount == 1

    def renew_queue_job_lease(
        self,
        job_id,
        owner_id,
        lease_seconds=120
    ):
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        expires = (
            now + timedelta(seconds=lease_seconds)
        ).isoformat()

        with self.connect() as db:
            cursor = db.execute("""
                UPDATE queue_jobs
                SET lease_expires_at = ?,
                    updated_at = ?
                WHERE id = ?
                AND status = 'uploading'
                AND owner_id = ?
            """, (
                expires,
                now_text,
                job_id,
                owner_id
            ))

            return cursor.rowcount == 1

    def recover_expired_queue_jobs(self):
        now = datetime.now(timezone.utc).isoformat()

        with self.connect() as db:
            cursor = db.execute("""
                UPDATE queue_jobs
                SET status = 'interrupted',
                    owner_id = NULL,
                    lease_expires_at = NULL,
                    error = 'Upload lease expired. Manual review required.',
                    updated_at = ?
                WHERE status = 'uploading'
                AND lease_expires_at IS NOT NULL
                AND lease_expires_at < ?
            """, (now, now))

            return cursor.rowcount