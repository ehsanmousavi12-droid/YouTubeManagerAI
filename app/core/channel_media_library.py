"""Per-channel media libraries and durable cloud-sync queue.

This module never contacts cloud storage by itself. A sync job is only queued
when a media item is explicitly eligible and either automatic sync is enabled
for that workspace or the user explicitly requests a one-off sync.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


_LIBRARY_KINDS = frozenset({"videos", "thumbnails", "subtitles", "project_files"})
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class ChannelLibraryItem:
    item_id: int
    profile_id: int
    media_kind: str
    original_path: str
    library_path: str
    sha256: str
    size_bytes: int
    sync_eligible: bool
    guardian_job_id: int | None
    guardian_review_signature: str | None
    created_at: str


@dataclass(frozen=True)
class CloudSyncJob:
    job_id: int
    item_id: int
    profile_id: int
    provider_key: str
    bucket: str
    object_key: str
    status: str
    attempts: int
    sha256: str
    error: str | None
    created_at: str
    updated_at: str


class ChannelMediaLibrary:
    """SQLite-backed per-channel media library and persistent sync queue."""

    def __init__(self, database_path: str | Path, library_root: str | Path):
        self.database_path = Path(database_path).expanduser()
        self.library_root = Path(library_root).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.library_root.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.database_path), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA foreign_keys=ON")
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS channel_library_items (
                    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id INTEGER NOT NULL,
                    media_kind TEXT NOT NULL,
                    original_path TEXT NOT NULL,
                    library_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sync_eligible INTEGER NOT NULL DEFAULT 0
                        CHECK (sync_eligible IN (0, 1)),
                    guardian_job_id INTEGER,
                    guardian_review_signature TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(profile_id, media_kind, sha256)
                )
            """)
            library_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(channel_library_items)"
            ).fetchall()}
            if "guardian_job_id" not in library_columns:
                db.execute("ALTER TABLE channel_library_items ADD COLUMN guardian_job_id INTEGER")
            if "guardian_review_signature" not in library_columns:
                db.execute("ALTER TABLE channel_library_items ADD COLUMN guardian_review_signature TEXT")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_channel_library_profile
                ON channel_library_items(profile_id, created_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS cloud_sync_jobs (
                    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL,
                    provider_key TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    object_key TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'uploading', 'synced', 'failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL,
                    multipart_upload_id TEXT,
                    multipart_parts TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(item_id, provider_key, bucket),
                    FOREIGN KEY(item_id) REFERENCES channel_library_items(item_id)
                        ON DELETE CASCADE
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_cloud_sync_status
                ON cloud_sync_jobs(status, updated_at)
            """)
            sync_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(cloud_sync_jobs)"
            ).fetchall()}
            if "multipart_upload_id" not in sync_columns:
                db.execute("ALTER TABLE cloud_sync_jobs ADD COLUMN multipart_upload_id TEXT")
            if "multipart_parts" not in sync_columns:
                db.execute(
                    "ALTER TABLE cloud_sync_jobs ADD COLUMN multipart_parts TEXT NOT NULL DEFAULT '{}'"
                )

    def recover_interrupted_sync_jobs(self) -> int:
        """Requeue jobs left uploading by a previous application process.

        Call once during application startup, never from an active sync worker.
        """
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE cloud_sync_jobs
                SET status='queued',
                    error=COALESCE(error, 'Recovered after an interrupted sync attempt.'),
                    updated_at=?
                WHERE status='uploading'
            """, (self._now(),))
            return int(cursor.rowcount)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _hash_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _monetization_signature(path: Path) -> str:
        stat = path.stat()
        value = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _safe_component(value: str) -> str:
        cleaned = _SAFE_NAME.sub("_", str(value or "").strip()).strip("._-")
        return cleaned[:80] or "channel"

    @classmethod
    def _guardian_review_problem(cls, db, item) -> str | None:
        job_id = item["guardian_job_id"]
        review_signature = item["guardian_review_signature"]
        if job_id is None or not review_signature:
            return "This media item has no Guardian review provenance."
        review = db.execute("""
            SELECT monetization_review_status, monetization_review_file_signature
            FROM queue_jobs WHERE id=?
        """, (int(job_id),)).fetchone()
        if review is None or review["monetization_review_status"] not in {"cleared", "approved"}:
            return "The associated Monetization Guardian review is no longer cleared or approved."
        if review["monetization_review_file_signature"] != review_signature:
            return "The associated Guardian review fingerprint has changed."
        source = Path(item["original_path"]).expanduser().resolve()
        if not source.is_file():
            return "The reviewed source file is no longer available."
        if cls._monetization_signature(source) != review_signature:
            return "The reviewed source file changed after Guardian review."
        return None

    @staticmethod
    def _to_item(row: sqlite3.Row) -> ChannelLibraryItem:
        return ChannelLibraryItem(
            item_id=int(row["item_id"]),
            profile_id=int(row["profile_id"]),
            media_kind=str(row["media_kind"]),
            original_path=str(row["original_path"]),
            library_path=str(row["library_path"]),
            sha256=str(row["sha256"]),
            size_bytes=int(row["size_bytes"]),
            sync_eligible=bool(row["sync_eligible"]),
            guardian_job_id=(int(row["guardian_job_id"]) if row["guardian_job_id"] is not None else None),
            guardian_review_signature=row["guardian_review_signature"],
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _to_job(row: sqlite3.Row) -> CloudSyncJob:
        return CloudSyncJob(
            job_id=int(row["job_id"]),
            item_id=int(row["item_id"]),
            profile_id=int(row["profile_id"]),
            provider_key=str(row["provider_key"]),
            bucket=str(row["bucket"]),
            object_key=str(row["object_key"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            sha256=str(row["sha256"]),
            error=row["error"],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def ensure_workspace(
        self,
        profile_id: int,
        *,
        channel_id: str = "",
        display_name: str = "",
        workspace_dir: str | Path | None = None,
    ) -> dict[str, str]:
        identity = self._safe_component(channel_id or display_name or f"profile-{profile_id}")
        root = (
            Path(workspace_dir).expanduser()
            if workspace_dir and str(workspace_dir).strip()
            else self.library_root / f"{int(profile_id)}-{identity}" / "workspace"
        )
        root = root.resolve()
        directories = {
            "root": root,
            "videos": root / "library" / "videos",
            "thumbnails": root / "library" / "thumbnails",
            "subtitles": root / "library" / "subtitles",
            "project_files": root / "library" / "project_files",
            "incoming": root / "incoming",
            "approved": root / "approved",
            "uploaded": root / "uploaded",
            "archive": root / "archive",
        }
        for directory in directories.values():
            directory.mkdir(parents=True, exist_ok=True)
        return {key: str(value) for key, value in directories.items()}

    def add_media(
        self,
        profile_id: int,
        source_path: str | Path,
        *,
        media_kind: str = "videos",
        workspace_dir: str | Path | None = None,
        channel_id: str = "",
        display_name: str = "",
    ) -> ChannelLibraryItem:
        if media_kind not in _LIBRARY_KINDS:
            raise ValueError(f"Unsupported library media kind: {media_kind}")
        source = Path(source_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(str(source))
        digest = self._hash_file(source)
        size = source.stat().st_size
        folders = self.ensure_workspace(
            profile_id,
            channel_id=channel_id,
            display_name=display_name,
            workspace_dir=workspace_dir,
        )
        safe_stem = self._safe_component(source.stem)
        filename = f"{digest}_{safe_stem}{source.suffix.lower()}"
        destination = Path(folders[media_kind]) / filename
        now = self._now()

        with self._connect() as db:
            existing = db.execute("""
                SELECT * FROM channel_library_items
                WHERE profile_id=? AND media_kind=? AND sha256=?
            """, (int(profile_id), media_kind, digest)).fetchone()
            if existing is not None:
                existing_path = Path(existing["library_path"])
                if (
                    not existing_path.is_file()
                    or self._hash_file(existing_path) != digest
                ):
                    existing_path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = existing_path.with_name(existing_path.name + ".part")
                    temporary.unlink(missing_ok=True)
                    try:
                        shutil.copy2(source, temporary)
                        if self._hash_file(temporary) != digest:
                            raise IOError("Repaired library file failed SHA-256 verification.")
                        temporary.replace(existing_path)
                    finally:
                        temporary.unlink(missing_ok=True)
                return self._to_item(existing)

            if source != destination and (
                not destination.is_file()
                or self._hash_file(destination) != digest
            ):
                destination.parent.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_name(destination.name + ".part")
                temporary.unlink(missing_ok=True)
                try:
                    shutil.copy2(source, temporary)
                    if self._hash_file(temporary) != digest:
                        raise IOError("Copied library file failed SHA-256 verification.")
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)

            cursor = db.execute("""
                INSERT INTO channel_library_items (
                    profile_id, media_kind, original_path, library_path,
                    sha256, size_bytes, sync_eligible, guardian_job_id,
                    guardian_review_signature, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, NULL, ?)
            """, (
                int(profile_id), media_kind, str(source), str(destination),
                digest, size, now,
            ))
            row = db.execute("""
                SELECT * FROM channel_library_items WHERE item_id=?
            """, (cursor.lastrowid,)).fetchone()
            return self._to_item(row)

    def import_reviewed_queue_job(
        self,
        job_id: int,
        *,
        workspace_dir: str | Path | None = None,
        channel_id: str = "",
        display_name: str = "",
    ) -> ChannelLibraryItem:
        """Import only a queue video with a current cleared/approved review.

        The signature algorithm intentionally matches Database's monetization
        review fingerprint so a changed source cannot inherit old approval.
        """
        with self._connect() as db:
            row = db.execute("""
                SELECT q.*, p.profile_id, p.display_name, p.youtube_channel_id
                FROM queue_jobs AS q
                INNER JOIN channel_profiles AS p ON p.youtube_channel_id=q.channel_id
                WHERE q.id=?
            """, (int(job_id),)).fetchone()
        if row is None:
            raise ValueError("Reviewed upload job or its channel profile was not found.")
        if row["monetization_review_status"] not in {"cleared", "approved"}:
            raise PermissionError("Media must pass Monetization Guardian review before library sync.")
        source_value = row["source_video_file"] or row["video_file"]
        source = Path(source_value).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(str(source))
        current_signature = self._monetization_signature(source)
        if current_signature != row["monetization_review_file_signature"]:
            raise PermissionError(
                "The source file changed after monetization review; review it again before cloud sync."
            )
        item = self.add_media(
            int(row["profile_id"]),
            source,
            media_kind="videos",
            workspace_dir=workspace_dir,
            channel_id=channel_id or str(row["youtube_channel_id"]),
            display_name=display_name or str(row["display_name"]),
        )
        with self._connect() as db:
            db.execute("""
                UPDATE channel_library_items
                SET sync_eligible=1, original_path=?,
                    guardian_job_id=?, guardian_review_signature=?
                WHERE item_id=?
            """, (
                str(source), int(job_id), current_signature, item.item_id,
            ))
            approved = db.execute("""
                SELECT * FROM channel_library_items WHERE item_id=?
            """, (item.item_id,)).fetchone()
            return self._to_item(approved)

    def list_items(self, profile_id: int) -> list[ChannelLibraryItem]:
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM channel_library_items
                WHERE profile_id=? ORDER BY created_at DESC, item_id DESC
            """, (int(profile_id),)).fetchall()
            items = []
            for row in rows:
                if bool(row["sync_eligible"]):
                    problem = self._guardian_review_problem(db, row)
                    if problem:
                        db.execute("""
                            UPDATE channel_library_items SET sync_eligible=0
                            WHERE item_id=?
                        """, (int(row["item_id"]),))
                        row = db.execute("""
                            SELECT * FROM channel_library_items WHERE item_id=?
                        """, (int(row["item_id"]),)).fetchone()
                items.append(self._to_item(row))
            return items

    def enqueue_sync(
        self,
        item_id: int,
        *,
        provider_key: str,
        bucket: str,
        object_prefix: str = "",
        auto_sync_enabled: bool = False,
        explicitly_requested: bool = False,
    ) -> CloudSyncJob:
        if not (auto_sync_enabled or explicitly_requested):
            raise PermissionError(
                "Cloud sync requires workspace auto-sync opt-in or an explicit sync request."
            )
        provider = str(provider_key or "").strip().lower()
        bucket_name = str(bucket or "").strip()
        if provider not in {"oracle_cloud", "cloudflare_r2", "google_cloud", "backblaze_b2"}:
            raise ValueError("Provider is not approved for persistent cloud storage.")
        if not bucket_name:
            raise ValueError("A cloud bucket or container is required.")
        prefix = str(object_prefix or "").strip().strip("/")
        if prefix and any(part in {"", ".", ".."} for part in prefix.split("/")):
            raise ValueError("Cloud object prefix contains an unsafe path segment.")

        now = self._now()
        with self._connect() as db:
            item = db.execute("""
                SELECT * FROM channel_library_items WHERE item_id=?
            """, (int(item_id),)).fetchone()
            if item is None:
                raise ValueError("Library item not found.")
            if not bool(item["sync_eligible"]):
                raise PermissionError("This library item has not been approved for cloud sync.")
            review_problem = self._guardian_review_problem(db, item)
            if review_problem:
                raise PermissionError(review_problem)
            profile = db.execute("""
                SELECT enabled FROM channel_profiles WHERE profile_id=?
            """, (int(item["profile_id"]),)).fetchone()
            if profile is None or not bool(profile["enabled"]):
                raise PermissionError("Disabled or missing channel profiles cannot sync media.")
            path = Path(item["library_path"])
            if not path.is_file():
                raise FileNotFoundError(str(path))
            if self._hash_file(path) != str(item["sha256"]):
                raise IOError("Library item changed after registration; re-import it before syncing.")
            key = f"channels/{int(item['profile_id'])}/{item['media_kind']}/{path.name}"
            if prefix:
                key = f"{prefix}/{key}"
            db.execute("""
                INSERT INTO cloud_sync_jobs (
                    item_id, profile_id, provider_key, bucket, object_key,
                    status, attempts, sha256, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
                ON CONFLICT(item_id, provider_key, bucket) DO UPDATE SET
                    object_key=excluded.object_key,
                    status=CASE
                        WHEN cloud_sync_jobs.status='synced' THEN 'synced'
                        ELSE 'queued'
                    END,
                    error=NULL,
                    updated_at=excluded.updated_at
            """, (
                int(item_id), int(item["profile_id"]), provider, bucket_name,
                key, str(item["sha256"]), now, now,
            ))
            row = db.execute("""
                SELECT * FROM cloud_sync_jobs
                WHERE item_id=? AND provider_key=? AND bucket=?
            """, (int(item_id), provider, bucket_name)).fetchone()
            return self._to_job(row)

    def list_sync_jobs(
        self, profile_id: int | None = None
    ) -> list[CloudSyncJob]:
        query = "SELECT * FROM cloud_sync_jobs"
        parameters: tuple = ()
        if profile_id is not None:
            query += " WHERE profile_id=?"
            parameters = (int(profile_id),)
        query += " ORDER BY updated_at DESC, job_id DESC"
        with self._connect() as db:
            rows = db.execute(query, parameters).fetchall()
            return [self._to_job(row) for row in rows]

    def retry_failed_sync(self, job_id: int) -> CloudSyncJob:
        now = self._now()
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE cloud_sync_jobs
                SET status='queued', error=NULL, updated_at=?
                WHERE job_id=? AND status='failed'
            """, (now, int(job_id)))
            if cursor.rowcount != 1:
                raise ValueError("Only a failed cloud sync job can be retried.")
            row = db.execute("""
                SELECT * FROM cloud_sync_jobs WHERE job_id=?
            """, (int(job_id),)).fetchone()
            return self._to_job(row)

    def process_sync_job(self, job_id: int, storage_client) -> CloudSyncJob:
        now = self._now()
        with self._connect() as db:
            row = db.execute("""
                SELECT j.*, i.library_path, i.size_bytes AS local_size,
                       i.original_path, i.sync_eligible,
                       i.guardian_job_id, i.guardian_review_signature,
                       p.enabled AS profile_enabled
                FROM cloud_sync_jobs AS j
                INNER JOIN channel_library_items AS i ON i.item_id=j.item_id
                LEFT JOIN channel_profiles AS p ON p.profile_id=j.profile_id
                WHERE j.job_id=?
            """, (int(job_id),)).fetchone()
            if row is None:
                raise ValueError("Cloud sync job not found.")
            if row["status"] == "synced":
                return self._to_job(row)
            if row["status"] not in {"queued", "failed"}:
                raise RuntimeError(f"Cloud sync job is already {row['status']}.")
            review_problem = self._guardian_review_problem(db, row)
            if review_problem:
                db.execute("""
                    UPDATE channel_library_items SET sync_eligible=0 WHERE item_id=?
                """, (int(row["item_id"]),))
                db.execute("""
                    UPDATE cloud_sync_jobs
                    SET status='failed', error=?, updated_at=? WHERE job_id=?
                """, (review_problem, self._now(), int(job_id)))
                blocked = db.execute("""
                    SELECT * FROM cloud_sync_jobs WHERE job_id=?
                """, (int(job_id),)).fetchone()
                return self._to_job(blocked)
            if row["profile_enabled"] is None or not bool(row["profile_enabled"]):
                db.execute("""
                    UPDATE cloud_sync_jobs
                    SET status='failed', error=?, updated_at=? WHERE job_id=?
                """, (
                    "Channel profile is disabled or missing; cloud sync was blocked.",
                    self._now(), int(job_id),
                ))
                blocked = db.execute("""
                    SELECT * FROM cloud_sync_jobs WHERE job_id=?
                """, (int(job_id),)).fetchone()
                return self._to_job(blocked)
            client_config = getattr(storage_client, "config", None)
            if client_config is not None and (
                client_config.provider_key != row["provider_key"]
                or client_config.bucket != row["bucket"]
            ):
                db.execute("""
                    UPDATE cloud_sync_jobs
                    SET status='failed', error=?, updated_at=? WHERE job_id=?
                """, (
                    "Configured cloud client does not match this job's provider and bucket.",
                    self._now(), int(job_id),
                ))
                blocked = db.execute("""
                    SELECT * FROM cloud_sync_jobs WHERE job_id=?
                """, (int(job_id),)).fetchone()
                return self._to_job(blocked)
            db.execute("""
                UPDATE cloud_sync_jobs
                SET status='uploading', attempts=attempts+1, error=NULL, updated_at=?
                WHERE job_id=?
            """, (now, int(job_id)))
            local_path = Path(row["library_path"])
            expected_hash = str(row["sha256"])
            expected_size = int(row["local_size"])
            object_key = str(row["object_key"])
            upload_id = row["multipart_upload_id"]
            completed_parts = json.loads(row["multipart_parts"] or "{}")

        def save_checkpoint(saved_upload_id, saved_parts):
            with self._connect() as db:
                db.execute("""
                    UPDATE cloud_sync_jobs
                    SET multipart_upload_id=?, multipart_parts=?, updated_at=?
                    WHERE job_id=?
                """, (
                    saved_upload_id,
                    json.dumps(saved_parts or {}, sort_keys=True),
                    self._now(),
                    int(job_id),
                ))

        try:
            if not local_path.is_file():
                raise FileNotFoundError(str(local_path))
            if local_path.stat().st_size != expected_size or self._hash_file(local_path) != expected_hash:
                raise IOError("Local library file changed; refusing to sync unverified content.")
            if hasattr(storage_client, "upload_file_resumable"):
                storage_client.upload_file_resumable(
                    local_path,
                    object_key,
                    upload_id=upload_id,
                    completed_parts=completed_parts,
                    checkpoint_callback=save_checkpoint,
                )
            else:
                storage_client.upload_file(local_path, object_key)
            storage_client.verify_object(
                object_key,
                expected_sha256=expected_hash,
                expected_size=expected_size,
            )
        except Exception as error:
            with self._connect() as db:
                db.execute("""
                    UPDATE cloud_sync_jobs
                    SET status='failed', error=?, updated_at=? WHERE job_id=?
                """, (str(error)[:2000], self._now(), int(job_id)))
                failed = db.execute("""
                    SELECT * FROM cloud_sync_jobs WHERE job_id=?
                """, (int(job_id),)).fetchone()
                return self._to_job(failed)

        with self._connect() as db:
            db.execute("""
                UPDATE cloud_sync_jobs
                SET status='synced', error=NULL, multipart_upload_id=NULL,
                    multipart_parts='{}', updated_at=? WHERE job_id=?
            """, (self._now(), int(job_id)))
            synced = db.execute("""
                SELECT * FROM cloud_sync_jobs WHERE job_id=?
            """, (int(job_id),)).fetchone()
            return self._to_job(synced)
