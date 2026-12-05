import os
import json
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta


from app.core.paths import get_database_path


DB_PATH = get_database_path()


class Database:

    def __init__(self, db_path=None):
        # Resolve the path at instance creation so runtime data-directory
        # overrides are honored even when this module was imported earlier.
        self.db_path = os.path.abspath(db_path or get_database_path())
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(
            self.db_path,
            timeout=30
        )
        connection.row_factory = sqlite3.Row

        try:
            connection.execute("PRAGMA busy_timeout=30000")
            yield connection
            connection.commit()

        except Exception:
            connection.rollback()
            raise

        finally:
            connection.close()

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

            upload_columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(upload_history)"
                ).fetchall()
            }

            if "queue_job_id" not in upload_columns:
                db.execute("""
                    ALTER TABLE upload_history
                    ADD COLUMN queue_job_id INTEGER
                """)

            queue_columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(queue_jobs)"
                ).fetchall()
            }

            migrations = {
                "owner_id": "TEXT",
                "lease_expires_at": "TEXT",
                "resumable_session_uri": "TEXT",
                "upload_file_size": "INTEGER",
                "uploaded_bytes": "INTEGER DEFAULT 0",
                "file_signature": "TEXT"
            }

            for column, definition in migrations.items():
                if column not in queue_columns:
                    db.execute(
                        f"ALTER TABLE queue_jobs "
                        f"ADD COLUMN {column} {definition}"
                    )

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_upload_status
                ON upload_history(status)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_upload_video_id
                ON upload_history(video_id)
            """)

            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_upload_queue_job
                ON upload_history(queue_job_id)
                WHERE queue_job_id IS NOT NULL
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
        privacy="private",
        queue_job_id=None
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
                    privacy, status, progress, created_at,
                    updated_at, queue_job_id
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
            """, (
                title, description, file_path, channel_id,
                privacy, now, now, queue_job_id
            ))

            return cursor.lastrowid

    def get_upload_for_queue_job(self, job_id):
        with self.connect() as db:
            record = db.execute("""
                SELECT *
                FROM upload_history
                WHERE queue_job_id = ?
                LIMIT 1
            """, (job_id,)).fetchone()

            return dict(record) if record else None

    def update_upload(
        self,
        upload_id,
        status=None,
        progress=None,
        video_id=None,
        channel_id=None,
        error=None,
        clear_error=False
    ):
        allowed_statuses = (
            "queued", "uploading", "completed",
            "failed", "interrupted"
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

        if channel_id is not None:
            fields.append("channel_id = ?")
            values.append(channel_id)

        if error is not None:
            fields.append("error = ?")
            values.append(error)
        elif clear_error:
            fields.append("error = NULL")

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

    def recover_unlinked_uploads(self):
        """
        Mark legacy uploads without a persistent queue job as interrupted.
        Call explicitly during application startup, not during initialization.
        """
        now = datetime.now(timezone.utc).isoformat()
        message = "Previous upload was interrupted. Manual review required."

        with self.connect() as db:
            cursor = db.execute("""
                UPDATE upload_history
                SET status = 'interrupted',
                    error = ?,
                    updated_at = ?
                WHERE status = 'uploading'
                AND queue_job_id IS NULL
            """, (message, now))

            return cursor.rowcount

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

    def create_queue_job_with_history(
        self,
        video_file,
        title,
        description="",
        category_id="22",
        privacy="private",
        tags=None,
        channel_id=None
    ):
        """
        Create a queue job and its upload-history record atomically.
        """
        if not title or not title.strip():
            raise ValueError("Video title cannot be empty.")

        if not video_file:
            raise ValueError("Video file cannot be empty.")

        if privacy not in ("private", "unlisted", "public"):
            raise ValueError("Invalid privacy setting.")

        now = datetime.now(timezone.utc).isoformat()
        serialized_tags = json.dumps(tags or [])

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")

            queue_cursor = db.execute("""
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
                serialized_tags,
                now,
                now
            ))

            job_id = queue_cursor.lastrowid

            history_cursor = db.execute("""
                INSERT INTO upload_history (
                    title, description, file_path, channel_id,
                    privacy, status, progress, created_at,
                    updated_at, queue_job_id
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
            """, (
                title,
                description,
                video_file,
                channel_id,
                privacy,
                now,
                now,
                job_id
            ))

            return {
                "job_id": job_id,
                "upload_id": history_cursor.lastrowid
            }

    def get_queue_job(self, job_id):
        with self.connect() as db:
            record = db.execute("""
                SELECT
                    queue_jobs.*,
                    CASE
                        WHEN queue_jobs.status = 'completed' THEN 100.0
                        WHEN upload_history.progress IS NOT NULL
                            THEN upload_history.progress
                        ELSE 0.0
                    END AS progress
                FROM queue_jobs
                LEFT JOIN upload_history
                    ON upload_history.queue_job_id = queue_jobs.id
                WHERE queue_jobs.id = ?
                LIMIT 1
            """, (job_id,)).fetchone()

            if not record:
                return None

            job = dict(record)
            job["tags"] = json.loads(job["tags"] or "[]")
            job["result"] = (
                json.loads(job["result"])
                if job["result"] else None
            )

            return job

    def get_all_queue_jobs(self, limit=100):
        with self.connect() as db:
            records = db.execute("""
                SELECT
                    queue_jobs.*,
                    CASE
                        WHEN queue_jobs.status = 'completed' THEN 100.0
                        WHEN upload_history.progress IS NOT NULL
                            THEN upload_history.progress
                        ELSE 0.0
                    END AS progress
                FROM queue_jobs
                LEFT JOIN upload_history
                    ON upload_history.queue_job_id = queue_jobs.id
                ORDER BY queue_jobs.id ASC
                LIMIT ?
            """, (limit,)).fetchall()

            jobs = []

            for record in records:
                job = dict(record)
                job["tags"] = json.loads(job["tags"] or "[]")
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

    def fail_queue_job(self, job_id, owner_id, error):
        """
        Atomically fail a job and its linked history record.
        Only the current owning worker may perform this operation.
        """
        if not owner_id:
            raise ValueError("Owner ID is required.")

        if not error or not str(error).strip():
            raise ValueError("A failure reason is required.")

        now = datetime.now(timezone.utc).isoformat()
        error_text = str(error)

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")

            cursor = db.execute("""
                UPDATE queue_jobs
                SET status = 'failed',
                    error = ?,
                    owner_id = NULL,
                    lease_expires_at = NULL,
                    updated_at = ?
                WHERE id = ?
                AND status = 'uploading'
                AND owner_id = ?
            """, (
                error_text,
                now,
                job_id,
                owner_id
            ))

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Could not fail queue job: "
                    "job is missing or ownership was lost."
                )

            db.execute("""
                UPDATE upload_history
                SET status = 'failed',
                    error = ?,
                    updated_at = ?
                WHERE queue_job_id = ?
                AND status = 'uploading'
            """, (
                error_text,
                now,
                job_id
            ))

        return True

    def complete_queue_job(self, job_id, owner_id, result):
        if not owner_id:
            raise ValueError("Owner ID is required.")

        if not isinstance(result, dict):
            raise ValueError("Result must be a dictionary.")

        video_id = result.get("id") or result.get("video_id")

        if not video_id:
            raise ValueError("Result must contain a YouTube video ID.")

        now = datetime.now(timezone.utc).isoformat()

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")

            job_record = db.execute("""
                SELECT *
                FROM queue_jobs
                WHERE id = ?
                AND status = 'uploading'
                AND owner_id = ?
            """, (job_id, owner_id)).fetchone()

            if job_record is None:
                raise RuntimeError(
                    "Could not complete queue job: "
                    "job is missing or this worker no longer owns "
                    "the queue job."
                )

            job = dict(job_record)

            cursor = db.execute("""
                UPDATE queue_jobs
                SET status = 'completed',
                    result = ?,
                    error = NULL,
                    owner_id = NULL,
                    lease_expires_at = NULL,
                    updated_at = ?
                WHERE id = ?
                AND status = 'uploading'
                AND owner_id = ?
            """, (
                json.dumps(result),
                now,
                job_id,
                owner_id
            ))

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Could not complete queue job: "
                    "job is missing or ownership was lost."
                )

            history = db.execute("""
                SELECT id
                FROM upload_history
                WHERE queue_job_id = ?
                LIMIT 1
            """, (job_id,)).fetchone()

            if history is None:
                db.execute("""
                    INSERT INTO upload_history (
                        video_id, title, description, file_path,
                        channel_id, privacy, status, progress,
                        error, created_at, updated_at, queue_job_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'completed', 100,
                            NULL, ?, ?, ?)
                """, (
                    video_id,
                    job["title"],
                    job["description"] or "",
                    job["video_file"],
                    result.get("channel_id"),
                    job["privacy"],
                    now,
                    now,
                    job_id
                ))
            else:
                db.execute("""
                    UPDATE upload_history
                    SET video_id = ?,
                        channel_id = COALESCE(?, channel_id),
                        status = 'completed',
                        progress = 100,
                        error = NULL,
                        updated_at = ?
                    WHERE queue_job_id = ?
                """, (
                    video_id,
                    result.get("channel_id"),
                    now,
                    job_id
                ))

        return True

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
        message = "Upload lease expired. Manual review required."

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")

            expired_ids = [
                row["id"]
                for row in db.execute("""
                    SELECT id
                    FROM queue_jobs
                    WHERE status = 'uploading'
                    AND lease_expires_at IS NOT NULL
                    AND lease_expires_at < ?
                """, (now,)).fetchall()
            ]

            if not expired_ids:
                return 0

            placeholders = ",".join("?" for _ in expired_ids)

            db.execute(f"""
                UPDATE queue_jobs
                SET status = 'interrupted',
                    owner_id = NULL,
                    lease_expires_at = NULL,
                    error = ?,
                    updated_at = ?
                WHERE id IN ({placeholders})
            """, [message, now] + expired_ids)

            db.execute(f"""
                UPDATE upload_history
                SET status = 'interrupted',
                    error = ?,
                    updated_at = ?
                WHERE queue_job_id IN ({placeholders})
                AND status = 'uploading'
            """, [message, now] + expired_ids)

            return len(expired_ids)

    # ----------------------------------
    # Database backup
    # ----------------------------------

    def backup_database(self, destination_path=None):
        """
        Create a consistent SQLite backup without modifying the live database.

        The SQLite backup API includes committed WAL data. A temporary file is
        verified before it is atomically moved to its final destination.
        Existing backup files are never overwritten.
        """
        if not os.path.isfile(self.db_path):
            raise FileNotFoundError(self.db_path)

        if destination_path is None:
            backup_directory = os.path.join(
                os.path.dirname(self.db_path),
                "backups"
            )
            os.makedirs(backup_directory, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime(
                "%Y%m%d_%H%M%S_%f"
            )
            destination_path = os.path.join(
                backup_directory,
                f"youtube_manager_{timestamp}.sqlite3"
            )
        else:
            destination_path = os.path.abspath(destination_path)
            os.makedirs(
                os.path.dirname(destination_path) or ".",
                exist_ok=True
            )

        destination_path = os.path.abspath(destination_path)
        source_real_path = os.path.normcase(os.path.realpath(self.db_path))
        destination_real_path = os.path.normcase(
            os.path.realpath(destination_path)
        )

        if destination_real_path == source_real_path:
            raise ValueError(
                "Backup destination cannot be the live database."
            )

        if os.path.exists(destination_path):
            raise FileExistsError(destination_path)

        backup_directory = os.path.dirname(destination_path)
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".youtube-manager-backup-",
            suffix=".tmp",
            dir=backup_directory
        )
        os.close(descriptor)

        source_connection = None
        backup_connection = None

        try:
            source_connection = sqlite3.connect(
                self.db_path,
                timeout=30
            )
            backup_connection = sqlite3.connect(
                temporary_path,
                timeout=30
            )

            source_connection.backup(backup_connection)
            integrity = backup_connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()

            if not integrity or integrity[0] != "ok":
                raise sqlite3.DatabaseError(
                    "Backup integrity check failed."
                )

            backup_connection.commit()
            backup_connection.close()
            backup_connection = None
            source_connection.close()
            source_connection = None

            # A hard link publishes the already-verified file atomically
            # and fails if another process created the destination meanwhile.
            # Both paths are in the same directory, so they are on one volume.
            os.link(temporary_path, destination_path)
            os.remove(temporary_path)
            return destination_path

        except Exception:
            if backup_connection is not None:
                backup_connection.close()
            if source_connection is not None:
                source_connection.close()
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    def restore_database(self, source_path):
        """
        Restore a SQLite backup after verifying it.

        The current database is backed up first. The incoming database is
        copied through SQLite's backup API into a temporary file, validated,
        and atomically installed. This method never overwrites the selected
        source backup.
        """
        if not source_path or not os.path.isfile(source_path):
            raise FileNotFoundError(source_path or "Backup file not selected.")

        source_path = os.path.abspath(source_path)
        live_real_path = os.path.normcase(os.path.realpath(self.db_path))
        source_real_path = os.path.normcase(os.path.realpath(source_path))

        if source_real_path == live_real_path:
            raise ValueError(
                "Restore source cannot be the live database."
            )

        destination_directory = os.path.dirname(self.db_path)
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".youtube-manager-restore-",
            suffix=".tmp",
            dir=destination_directory
        )
        os.close(descriptor)

        source_connection = None
        restore_connection = None

        try:
            source_connection = sqlite3.connect(
                source_path,
                timeout=30
            )
            restore_connection = sqlite3.connect(
                temporary_path,
                timeout=30
            )

            source_connection.backup(restore_connection)

            integrity = restore_connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()

            if not integrity or integrity[0] != "ok":
                raise sqlite3.DatabaseError(
                    "Selected restore file failed SQLite integrity verification."
                )

            tables = {
                row[0]
                for row in restore_connection.execute("""
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table'
                """).fetchall()
            }

            required_tables = {"upload_history", "queue_jobs"}
            if not required_tables.issubset(tables):
                raise sqlite3.DatabaseError(
                    "Selected file is not a YouTube Manager AI database backup."
                )

            restore_connection.commit()
            restore_connection.close()
            restore_connection = None
            source_connection.close()
            source_connection = None

            # Keep a verified copy of the current live database before
            # changing it. If this fails, the restore is aborted.
            safety_backup_path = self.backup_database()

            with self.connect() as live_connection:
                checkpoint = live_connection.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)"
                ).fetchone()

                if checkpoint and checkpoint[0] != 0:
                    raise sqlite3.OperationalError(
                        "Could not checkpoint the live database before restore."
                    )

            for suffix in ("-wal", "-shm"):
                sidecar = self.db_path + suffix
                if os.path.exists(sidecar):
                    os.remove(sidecar)

            os.replace(temporary_path, self.db_path)
            self.initialize()
            return safety_backup_path

        except Exception:
            if restore_connection is not None:
                restore_connection.close()
            if source_connection is not None:
                source_connection.close()
            if os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise
