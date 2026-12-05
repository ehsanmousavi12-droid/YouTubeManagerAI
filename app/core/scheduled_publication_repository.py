"""Persistent local repository for planned queue publication times.

This records schedule intent but intentionally does not auto-upload or invoke
YouTube. A future dispatch coordinator must explicitly consume due entries.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class ScheduledPublicationError(ValueError):
    """Invalid or inconsistent scheduled publication record."""


class ScheduledPublicationRepository:
    VALID_STATUSES = {"pending", "dispatched", "cancelled", "failed"}

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path).expanduser().resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.database_path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _initialize(self):
        with self._connect() as db:
            existing = db.execute("""
                SELECT sql FROM sqlite_master
                WHERE type = 'table' AND name = 'scheduled_publications'
            """).fetchone()
            if existing and "'failed'" not in (existing["sql"] or ""):
                db.execute("DROP INDEX IF EXISTS idx_scheduled_publications_due")
                db.execute(
                    "ALTER TABLE scheduled_publications "
                    "RENAME TO scheduled_publications_legacy"
                )

            db.execute("""
                CREATE TABLE IF NOT EXISTS scheduled_publications (
                    schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    queue_job_id INTEGER NOT NULL UNIQUE,
                    publish_at_utc TEXT NOT NULL,
                    timezone_name TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending', 'dispatched', 'cancelled', 'failed')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            legacy = db.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'scheduled_publications_legacy'
            """).fetchone()
            if legacy:
                db.execute("""
                    INSERT INTO scheduled_publications (
                        schedule_id, queue_job_id, publish_at_utc,
                        timezone_name, status, created_at, updated_at
                    )
                    SELECT schedule_id, queue_job_id, publish_at_utc,
                           timezone_name, status, created_at, updated_at
                    FROM scheduled_publications_legacy
                """)
                db.execute("DROP TABLE scheduled_publications_legacy")

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_scheduled_publications_due
                ON scheduled_publications(status, publish_at_utc)
            """)

    @staticmethod
    def _normalize_datetime(value: datetime) -> str:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ScheduledPublicationError("Publication datetime must be timezone-aware.")
        return value.astimezone(timezone.utc).isoformat()

    def schedule(self, queue_job_id: int, publish_at: datetime, timezone_name: str):
        if isinstance(queue_job_id, bool) or not isinstance(queue_job_id, int) or queue_job_id < 1:
            raise ScheduledPublicationError("queue_job_id must be a positive integer.")
        zone_name = (timezone_name or "").strip()
        if not zone_name:
            raise ScheduledPublicationError("Timezone name is required.")
        publish_at_utc = self._normalize_datetime(publish_at)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            existing = db.execute("""
                SELECT schedule_id, status FROM scheduled_publications
                WHERE queue_job_id = ?
            """, (queue_job_id,)).fetchone()
            if existing:
                if existing["status"] == "pending":
                    raise ScheduledPublicationError(
                        "A pending schedule already exists for this queue job."
                    )
                if existing["status"] == "dispatched":
                    raise ScheduledPublicationError(
                        "This queue job has already been dispatched."
                    )
                db.execute("""
                    UPDATE scheduled_publications
                    SET publish_at_utc = ?, timezone_name = ?,
                        status = 'pending', updated_at = ?
                    WHERE schedule_id = ?
                """, (publish_at_utc, zone_name, now, existing["schedule_id"]))
                row = db.execute(
                    "SELECT * FROM scheduled_publications WHERE schedule_id = ?",
                    (existing["schedule_id"],),
                ).fetchone()
                return dict(row)

            cursor = db.execute("""
                INSERT INTO scheduled_publications (
                    queue_job_id, publish_at_utc, timezone_name,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, 'pending', ?, ?)
            """, (queue_job_id, publish_at_utc, zone_name, now, now))
            row = db.execute(
                "SELECT * FROM scheduled_publications WHERE schedule_id = ?",
                (cursor.lastrowid,),
            ).fetchone()
            return dict(row)

    def get(self, schedule_id: int):
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM scheduled_publications WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_pending(self):
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM scheduled_publications
                WHERE status = 'pending'
                ORDER BY publish_at_utc ASC, schedule_id ASC
            """).fetchall()
            return [dict(row) for row in rows]

    def list_all(self):
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM scheduled_publications
                ORDER BY publish_at_utc ASC, schedule_id ASC
            """).fetchall()
            return [dict(row) for row in rows]

    def list_due(self, now: datetime | None = None):
        cutoff = self._normalize_datetime(now or datetime.now(timezone.utc))
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM scheduled_publications
                WHERE status = 'pending' AND publish_at_utc <= ?
                ORDER BY publish_at_utc ASC, schedule_id ASC
            """, (cutoff,)).fetchall()
            return [dict(row) for row in rows]

    def set_status(self, schedule_id: int, status: str):
        if status not in self.VALID_STATUSES:
            raise ScheduledPublicationError("Invalid schedule status.")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE scheduled_publications
                SET status = ?, updated_at = ?
                WHERE schedule_id = ? AND status = 'pending'
            """, (status, now, schedule_id))
            if cursor.rowcount != 1:
                raise ScheduledPublicationError(
                    "Schedule not found or is no longer pending."
                )
        return self.get(schedule_id)
