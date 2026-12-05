"""Auditable media intake and channel/category routing.

URL acquisition is deliberately separate from routing: a supported downloader
must obtain the media file, after which intake_local_file validates and routes
the resulting file into the configured channel workspace. This module never
publishes or uploads content.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from app.core.channel_registry import ChannelRegistry

_ALLOWED_URL_HOSTS = frozenset({
    "instagram.com", "www.instagram.com", "m.instagram.com",
    "instagr.am", "www.instagr.am",
})
_ALLOWED_MEDIA_SUFFIXES = frozenset({
    ".mp4", ".mov", ".mkv", ".webm", ".m4v",
})
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class IntakeItem:
    intake_id: int
    source_kind: str
    source_reference: str
    profile_id: int
    category_key: str
    status: str
    media_path: str | None
    sha256: str | None
    error_message: str | None
    duplicate_of_intake_id: int | None
    created_at: str
    updated_at: str


class MediaIntakeService:
    """SQLite-backed deduplicated intake, local-file routing, and provenance."""

    def __init__(self, database_path: str | Path, channel_registry: ChannelRegistry):
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.channels = channel_registry
        self._initialize()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.database_path), timeout=15)
        db.row_factory = sqlite3.Row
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
                CREATE TABLE IF NOT EXISTS media_intake (
                    intake_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_kind TEXT NOT NULL,
                    source_reference TEXT NOT NULL,
                    profile_id INTEGER NOT NULL,
                    category_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    media_path TEXT,
                    sha256 TEXT,
                    error_message TEXT,
                    duplicate_of_intake_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(source_kind, source_reference)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(media_intake)").fetchall()}
            if "duplicate_of_intake_id" not in columns:
                db.execute("ALTER TABLE media_intake ADD COLUMN duplicate_of_intake_id INTEGER")
            db.execute("CREATE INDEX IF NOT EXISTS idx_media_intake_status ON media_intake(status)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_media_intake_profile_hash ON media_intake(profile_id, sha256) WHERE sha256 IS NOT NULL")

    @staticmethod
    def normalize_instagram_url(url: str) -> str:
        value = str(url or "").strip()
        parsed = urlparse(value)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError("Instagram source must use HTTP or HTTPS.")
        host = (parsed.hostname or "").lower()
        if host not in _ALLOWED_URL_HOSTS:
            raise ValueError("Only Instagram URLs are accepted by this intake source.")
        if parsed.username or parsed.password or parsed.port not in {None, 80, 443}:
            raise ValueError("Instagram URL contains disallowed authority information.")
        path = parsed.path.rstrip("/")
        if not path or not any(path.startswith(prefix) for prefix in (
            "/p/", "/reel/", "/reels/", "/tv/", "/stories/",
        )):
            raise ValueError("URL is not a recognized Instagram post, reel, or story path.")
        # Query strings and fragments are not needed for source identity.
        return urlunparse(("https", "www.instagram.com", path, "", "", ""))

    def register_instagram_url(
        self, url: str, *, profile_id: int, category_key: str | None = None,
    ) -> IntakeItem:
        normalized = self.normalize_instagram_url(url)
        channel = self.channels.get_channel(int(profile_id))
        if channel is None or not channel.profile.enabled:
            raise ValueError("Target channel profile is missing or disabled.")
        category = str(category_key or channel.workspace.category_key).strip().lower()
        if category != channel.workspace.category_key:
            raise ValueError("Intake category must match the selected channel workspace.")
        if category == "uncategorized":
            raise ValueError("Assign a channel category before routing intake media.")
        scoped_reference = f"profile:{int(profile_id)}|{normalized}"
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("""
                INSERT OR IGNORE INTO media_intake (
                    source_kind, source_reference, profile_id, category_key,
                    status, created_at, updated_at
                ) VALUES ('instagram', ?, ?, ?, 'pending_download', ?, ?)
            """, (scoped_reference, int(profile_id), category, now, now))
            row = db.execute("""
                SELECT * FROM media_intake
                WHERE source_kind='instagram' AND source_reference=?
                  AND profile_id=?
            """, (scoped_reference, int(profile_id))).fetchone()
            return self._to_item(row)

    def intake_local_file(
        self, source_file: str | Path, *, profile_id: int,
        category_key: str | None = None, source_reference: str | None = None,
    ) -> IntakeItem:
        source = Path(source_file).expanduser().resolve()
        if not source.is_file():
            raise ValueError("Intake source file does not exist.")
        if source.suffix.lower() not in _ALLOWED_MEDIA_SUFFIXES:
            raise ValueError("Unsupported media file extension.")
        channel = self.channels.get_channel(int(profile_id))
        if channel is None or not channel.profile.enabled:
            raise ValueError("Target channel profile is missing or disabled.")
        category = str(category_key or channel.workspace.category_key).strip().lower()
        if category != channel.workspace.category_key or category == "uncategorized":
            raise ValueError("Select the channel's configured category before intake.")
        workspace = Path(channel.workspace.workspace_dir).expanduser()
        if not str(workspace).strip():
            raise ValueError("Channel workspace directory is not configured.")
        intake_dir = workspace / "incoming"
        intake_dir.mkdir(parents=True, exist_ok=True)
        digest = self._sha256_file(source)
        reference = str(source_reference or f"sha256:{digest}").strip()
        scoped_reference = f"profile:{int(profile_id)}|{reference}"
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            existing = db.execute("""
                SELECT * FROM media_intake
                WHERE source_kind='local' AND source_reference=? AND profile_id=?
            """, (scoped_reference, int(profile_id))).fetchone()
            if existing is not None:
                if existing["sha256"] == digest:
                    return self._to_item(existing)
                raise ValueError("This intake reference already exists with different media.")
            duplicate = db.execute("""
                SELECT intake_id FROM media_intake
                WHERE profile_id=? AND sha256=? AND status='received'
                ORDER BY intake_id LIMIT 1
            """, (int(profile_id), digest)).fetchone()
            destination = None
            status = "duplicate" if duplicate else "received"
            duplicate_of = int(duplicate["intake_id"]) if duplicate else None
            if duplicate is None:
                safe_stem = _SAFE_NAME.sub("_", source.stem).strip("._")[:80] or "media"
                destination = intake_dir / f"{safe_stem}_{digest[:12]}{source.suffix.lower()}"
                if not destination.exists():
                    shutil.copy2(source, destination)
            db.execute("""
                INSERT INTO media_intake (
                    source_kind, source_reference, profile_id, category_key,
                    status, media_path, sha256, duplicate_of_intake_id, created_at, updated_at
                ) VALUES ('local', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (scoped_reference, int(profile_id), category, status,
                  str(destination) if destination else None, digest, duplicate_of, now, now))
            row = db.execute("""
                SELECT * FROM media_intake WHERE source_kind='local' AND source_reference=? AND profile_id=?
            """, (scoped_reference, int(profile_id))).fetchone()
            return self._to_item(row)

    def mark_downloaded(
        self, intake_id: int, downloaded_file: str | Path,
    ) -> IntakeItem:
        """Attach a downloader-produced file to a registered Instagram intake."""
        source = Path(downloaded_file).expanduser().resolve()
        if not source.is_file() or source.suffix.lower() not in _ALLOWED_MEDIA_SUFFIXES:
            raise ValueError("Downloaded media is missing or has an unsupported file type.")
        with self._connect() as db:
            row = db.execute("SELECT * FROM media_intake WHERE intake_id=?", (int(intake_id),)).fetchone()
            if row is None:
                raise ValueError("Intake item not found.")
            if row["source_kind"] != "instagram":
                raise ValueError("Only registered Instagram intake items can be marked downloaded.")
            channel = self.channels.get_channel(int(row["profile_id"]))
            if channel is None or not channel.profile.enabled:
                raise ValueError("Target channel profile is missing or disabled.")
            workspace = Path(channel.workspace.workspace_dir).expanduser()
            if not str(workspace).strip():
                raise ValueError("Channel workspace directory is not configured.")
            target_dir = workspace / "incoming"
            target_dir.mkdir(parents=True, exist_ok=True)
            digest = self._sha256_file(source)
            duplicate = db.execute("""
                SELECT intake_id FROM media_intake
                WHERE profile_id=? AND sha256=? AND status='received' AND intake_id<>?
                ORDER BY intake_id LIMIT 1
            """, (int(row["profile_id"]), digest, int(intake_id))).fetchone()
            if duplicate is not None:
                now = datetime.now(timezone.utc).isoformat()
                db.execute("""
                    UPDATE media_intake SET status='duplicate', media_path=NULL, sha256=?,
                        duplicate_of_intake_id=?, error_message=NULL, updated_at=?
                    WHERE intake_id=?
                """, (digest, int(duplicate["intake_id"]), now, int(intake_id)))
                updated = db.execute("SELECT * FROM media_intake WHERE intake_id=?", (int(intake_id),)).fetchone()
                return self._to_item(updated)
            stem = _SAFE_NAME.sub("_", source.stem).strip("._")[:80] or "media"
            destination = target_dir / f"{stem}_{digest[:12]}{source.suffix.lower()}"
            if not destination.exists():
                shutil.copy2(source, destination)
            now = datetime.now(timezone.utc).isoformat()
            db.execute("""
                UPDATE media_intake SET status='received', media_path=?, sha256=?,
                    duplicate_of_intake_id=NULL, error_message=NULL, updated_at=? WHERE intake_id=?
            """, (str(destination), digest, now, int(intake_id)))
            updated = db.execute("SELECT * FROM media_intake WHERE intake_id=?", (int(intake_id),)).fetchone()
            return self._to_item(updated)

    def mark_download_failed(self, intake_id: int, error_message: str) -> IntakeItem:
        """Persist a recoverable acquisition failure without losing its provenance."""
        message = str(error_message or "Unknown download error.").strip()
        if not message:
            message = "Unknown download error."
        message = message[:2000]
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM media_intake WHERE intake_id=?",
                (int(intake_id),),
            ).fetchone()
            if row is None:
                raise ValueError("Intake item not found.")
            if row["source_kind"] != "instagram":
                raise ValueError("Only Instagram intake items can record download failures.")
            if row["status"] == "received" and row["media_path"]:
                raise ValueError("Received media cannot be marked as a failed download.")
            db.execute(
                """
                UPDATE media_intake
                SET status='download_failed', error_message=?, updated_at=?
                WHERE intake_id=?
                """,
                (message, now, int(intake_id)),
            )
            updated = db.execute(
                "SELECT * FROM media_intake WHERE intake_id=?",
                (int(intake_id),),
            ).fetchone()
            return self._to_item(updated)

    def list_items(self, *, status: str | None = None) -> list[IntakeItem]:
        with self._connect() as db:
            if status:
                rows = db.execute("SELECT * FROM media_intake WHERE status=? ORDER BY intake_id", (status,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM media_intake ORDER BY intake_id").fetchall()
            return [self._to_item(row) for row in rows]

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _to_item(row: sqlite3.Row) -> IntakeItem:
        return IntakeItem(
            intake_id=int(row["intake_id"]),
            source_kind=str(row["source_kind"]),
            source_reference=str(row["source_reference"]),
            profile_id=int(row["profile_id"]),
            category_key=str(row["category_key"]),
            status=str(row["status"]),
            media_path=row["media_path"],
            sha256=row["sha256"],
            error_message=row["error_message"],
            duplicate_of_intake_id=(int(row["duplicate_of_intake_id"]) if row["duplicate_of_intake_id"] is not None else None),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
