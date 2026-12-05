
import os
import json
import hashlib
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

from app.core.app_paths import get_database_path

DB_PATH = str(get_database_path())

class Database:

    def __init__(self, db_path=None):
        selected_path = db_path if db_path is not None else get_database_path()
        self.db_path = os.path.abspath(selected_path)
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
                "file_signature": "TEXT",
                "source_video_file": "TEXT",
                "channel_id": "TEXT",
                "category_key": "TEXT NOT NULL DEFAULT 'uncategorized'",
                "monetization_risk_level": "TEXT NOT NULL DEFAULT 'unknown'",
                "monetization_risk_report": "TEXT NOT NULL DEFAULT '{}'",
                "monetization_inputs": "TEXT NOT NULL DEFAULT '{}'",
                "monetization_review_status": "TEXT NOT NULL DEFAULT 'pending'",
                "monetization_reviewed_at": "TEXT",
                "monetization_approved_at": "TEXT",
                "monetization_review_notes": "TEXT",
                "monetization_review_file_signature": "TEXT"
            }

            for column, definition in migrations.items():
                if column not in queue_columns:
                    db.execute(
                        f"ALTER TABLE queue_jobs "
                        f"ADD COLUMN {column} {definition}"
                    )

            history_columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(upload_history)"
                ).fetchall()
            }
            if "category_key" not in history_columns:
                db.execute("""
                    ALTER TABLE upload_history
                    ADD COLUMN category_key TEXT NOT NULL DEFAULT 'uncategorized'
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
        queue_job_id=None,
        category_key="uncategorized"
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
                    updated_at, queue_job_id, category_key
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
            """, (
                title, description, file_path, channel_id,
                privacy, now, now, queue_job_id, category_key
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
        tags=None,
        channel_id=None,
        category_key="uncategorized"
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
                    video_file, source_video_file, channel_id, title, description, category_id,
                    privacy, tags, status, created_at, updated_at,
                    category_key
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)
            """, (
                video_file,
                video_file,
                channel_id,
                title,
                description,
                category_id,
                privacy,
                json.dumps(tags or []),
                now,
                now,
                category_key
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
        channel_id=None,
        category_key="uncategorized"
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
                    video_file, source_video_file, channel_id, title, description, category_id,
                    privacy, tags, status, created_at, updated_at,
                    category_key
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)
            """, (
                video_file,
                video_file,
                channel_id,
                title,
                description,
                category_id,
                privacy,
                serialized_tags,
                now,
                now,
                category_key
            ))

            job_id = queue_cursor.lastrowid

            history_cursor = db.execute("""
                INSERT INTO upload_history (
                    title, description, file_path, channel_id,
                    privacy, status, progress, created_at,
                    updated_at, queue_job_id, category_key
                )
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
            """, (
                title,
                description,
                video_file,
                channel_id,
                privacy,
                now,
                now,
                job_id,
                category_key
            ))

            return {
                "job_id": job_id,
                "upload_id": history_cursor.lastrowid
            }

    def get_queue_job(self, job_id):
        with self.connect() as db:
            record = db.execute(
                "SELECT * FROM queue_jobs WHERE id = ?",
                (job_id,)
            ).fetchone()

            if not record:
                return None

            job = dict(record)
            job["tags"] = json.loads(job["tags"] or "[]")
            job["result"] = (
                json.loads(job["result"])
                if job["result"] else None
            )
            job["monetization_risk_report"] = json.loads(
                job.get("monetization_risk_report") or "{}"
            )
            job["monetization_inputs"] = json.loads(
                job.get("monetization_inputs") or "{}"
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
                job["tags"] = json.loads(job["tags"] or "[]")
                job["result"] = (
                    json.loads(job["result"])
                    if job["result"] else None
                )
                job["monetization_risk_report"] = json.loads(
                    job.get("monetization_risk_report") or "{}"
                )
                job["monetization_inputs"] = json.loads(
                    job.get("monetization_inputs") or "{}"
                )
                jobs.append(job)

            return jobs

    @staticmethod
    def _monetization_file_signature(file_path):
        """Fingerprint the reviewed source path, size, and modification time."""
        source = Path(file_path).expanduser().resolve()
        stat = source.stat()
        value = f"{source}|{stat.st_size}|{stat.st_mtime_ns}"
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def ensure_monetization_review_current(self, job_id):
        """Invalidate a prior review if the source file changed or disappeared."""
        with self.connect() as db:
            row = db.execute("""
                SELECT video_file, source_video_file,
                       monetization_review_status,
                       monetization_review_file_signature
                FROM queue_jobs
                WHERE id = ?
            """, (int(job_id),)).fetchone()
        if row is None:
            return False
        if row["monetization_review_status"] not in {"cleared", "approved"}:
            return False

        source_path = row["source_video_file"] or row["video_file"]
        try:
            current_signature = self._monetization_file_signature(source_path)
        except OSError:
            current_signature = None

        if (
            current_signature
            and row["monetization_review_file_signature"]
            and current_signature == row["monetization_review_file_signature"]
        ):
            return True

        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("""
                UPDATE queue_jobs
                SET monetization_risk_level = 'unknown',
                    monetization_risk_report = '{}',
                    monetization_review_status = 'pending',
                    monetization_reviewed_at = NULL,
                    monetization_approved_at = NULL,
                    monetization_review_file_signature = NULL,
                    monetization_review_notes =
                        'Source file changed or became unavailable after review; re-review required.',
                    updated_at = ?
                WHERE id = ?
                  AND status = 'queued'
                  AND monetization_review_status IN ('cleared', 'approved')
            """, (now, int(job_id)))
        return False

    def save_monetization_review(
        self,
        job_id,
        risk_level,
        report,
        inputs,
        review_status,
        notes="",
    ):
        """Persist a reviewed risk assessment and its explicit approval decision."""
        valid_levels = {"low", "medium", "high", "unknown"}
        valid_statuses = {"cleared", "approved", "rejected"}
        if risk_level not in valid_levels:
            raise ValueError("Invalid monetization risk level.")
        if review_status not in valid_statuses:
            raise ValueError("Invalid monetization review status.")
        if not isinstance(report, dict) or not isinstance(inputs, dict):
            raise ValueError("Monetization report and inputs must be objects.")
        allowed_input_keys = {
            "footage_source",
            "has_transformative_commentary",
            "music_rights_confirmed",
            "reused_content",
            "synthetic_media_disclosure_needed",
            "known_policy_sensitive_topic",
        }
        if not set(inputs).issubset(allowed_input_keys):
            raise ValueError("Monetization review contains unsupported input fields.")

        from app.core.monetization_risk_checker import MonetizationRiskChecker
        with self.connect() as db:
            job_record = db.execute(
                """
                SELECT title, description, status, video_file, source_video_file
                FROM queue_jobs WHERE id = ?
                """,
                (int(job_id),),
            ).fetchone()
        if job_record is None or job_record["status"] != "queued":
            raise ValueError(
                "Queue job not found, active, or no longer available for review."
            )

        source_path = job_record["source_video_file"] or job_record["video_file"]
        try:
            file_signature = self._monetization_file_signature(source_path)
        except OSError as error:
            raise ValueError(
                "The source video must exist and be accessible during monetization review."
            ) from error

        expected = MonetizationRiskChecker().evaluate(
            title=job_record["title"],
            description=job_record["description"] or "",
            **inputs,
        )
        expected_report = {
            "overall_level": expected.overall_level.value,
            "findings": [
                {
                    "key": item.key,
                    "level": item.level.value,
                    "message": item.message,
                    "recommendation": item.recommendation,
                }
                for item in expected.findings
            ],
            "disclaimer": expected.disclaimer,
        }
        if risk_level != expected.overall_level.value or report != expected_report:
            raise ValueError(
                "Monetization report does not match the saved review inputs."
            )
        if risk_level in {"high", "unknown"} and review_status == "cleared":
            raise ValueError(
                "High and unknown monetization risk requires explicit approval."
            )
        if risk_level in {"low", "medium"} and review_status == "approved":
            raise ValueError(
                "Only high or unknown risk assessments use the approval override."
            )

        now = datetime.now(timezone.utc).isoformat()
        approved_at = now if review_status == "approved" else None
        with self.connect() as db:
            cursor = db.execute("""
                UPDATE queue_jobs
                SET monetization_risk_level = ?,
                    monetization_risk_report = ?,
                    monetization_inputs = ?,
                    monetization_review_status = ?,
                    monetization_reviewed_at = ?,
                    monetization_approved_at = ?,
                    monetization_review_notes = ?,
                    monetization_review_file_signature = ?,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'queued'
                  AND owner_id IS NULL
            """, (
                risk_level,
                json.dumps(report, ensure_ascii=False),
                json.dumps(inputs, ensure_ascii=False),
                review_status,
                now,
                approved_at,
                str(notes or "").strip() or None,
                file_signature,
                now,
                int(job_id),
            ))
            if cursor.rowcount != 1:
                raise ValueError(
                    "Queue job not found, active, or no longer available for review."
                )
        return self.get_queue_job(job_id)

    def update_queue_job_media_path(self, job_id, owner_id, processed_file):
        """Persist a normalized media path while retaining the original source."""
        if not owner_id:
            raise ValueError("Queue-job owner ID is required.")
        if not processed_file:
            raise ValueError("Processed media path is required.")
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            cursor = db.execute("""
                UPDATE queue_jobs
                SET source_video_file = COALESCE(source_video_file, video_file),
                    video_file = ?,
                    file_signature = NULL,
                    upload_file_size = NULL,
                    uploaded_bytes = 0,
                    resumable_session_uri = NULL,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'uploading'
                  AND owner_id = ?
            """, (processed_file, now, job_id, owner_id))
            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Could not persist normalized media path: "
                    "queue job is missing or ownership was lost."
                )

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

    def interrupt_queue_job(self, job_id, owner_id, reason):
        """Stop an owned upload and retain its resumable session for recovery."""
        if not owner_id:
            raise ValueError("Owner ID is required.")
        message = str(reason or "Upload cancelled by user.")
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""
                UPDATE queue_jobs
                SET status = 'interrupted',
                    error = ?,
                    owner_id = NULL,
                    lease_expires_at = NULL,
                    updated_at = ?
                WHERE id = ?
                  AND status = 'uploading'
                  AND owner_id = ?
            """, (message, now, job_id, owner_id))
            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Could not cancel queue job: it is missing or ownership was lost."
                )
            db.execute("""
                UPDATE upload_history
                SET status = 'interrupted',
                    error = ?,
                    updated_at = ?
                WHERE queue_job_id = ?
            """, (message, now, job_id))
        return True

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

        if not (result.get("id") or result.get("video_id")):
            raise ValueError("Result must contain a YouTube video ID.")

        now = datetime.now(timezone.utc).isoformat()

        with self.connect() as db:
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
        if not self.ensure_monetization_review_current(job_id):
            return False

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
                AND monetization_review_status IN ('cleared', 'approved')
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
