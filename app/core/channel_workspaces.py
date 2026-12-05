"""Per-channel workspace configuration registry.

A workspace is metadata linked to an authorized YouTube channel. It keeps
content category and storage assignment separate from OAuth credentials.
Secrets are never stored in this database; storage_credential_ref is only a
Windows Credential Manager/keyring lookup key.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


CHANNEL_CATEGORY_PRESETS = (
    ("funny_animals", "Funny Animals"),
    ("memes", "Meme Channel"),
    ("funny_kids", "Funny Kids"),
    ("soccer", "Soccer — Funny Moments & Goals"),
    ("gym_motivation", "Gym Motivation"),
    ("stand_up_comedy", "Stand-up Comedy Shorts"),
    ("movie_scenes", "Movie Scenes"),
    ("breaking_news", "Breaking News"),
    ("reaction_videos", "Famous YouTuber Reactions"),
    ("talk_shows", "Talk Show Videos"),
)
CATEGORY_LABELS = dict(CHANNEL_CATEGORY_PRESETS)
_VALID_CATEGORY_KEYS = frozenset(CATEGORY_LABELS) | {"uncategorized"}
_VALID_STORAGE_PROVIDERS = frozenset({
    "oracle_cloud",
    "cloudflare_r2",
    "google_cloud",
    "backblaze_b2",
})


@dataclass(frozen=True)
class ChannelWorkspace:
    profile_id: int
    category_key: str
    workspace_dir: str
    storage_provider_key: str | None
    storage_bucket: str | None
    storage_prefix: str
    storage_credential_ref: str | None
    auto_sync_enabled: bool
    created_at: str
    updated_at: str

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category_key, "Uncategorized")


class ChannelWorkspaceRegistry:
    """SQLite-backed workspace settings, one record per channel profile."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS channel_workspaces (
                    profile_id INTEGER PRIMARY KEY,
                    category_key TEXT NOT NULL DEFAULT 'uncategorized',
                    workspace_dir TEXT NOT NULL DEFAULT '',
                    storage_provider_key TEXT,
                    storage_bucket TEXT,
                    storage_prefix TEXT NOT NULL DEFAULT '',
                    storage_credential_ref TEXT,
                    auto_sync_enabled INTEGER NOT NULL DEFAULT 0
                        CHECK (auto_sync_enabled IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(profile_id)
                        REFERENCES channel_profiles(profile_id)
                        ON DELETE CASCADE
                )
            """)
            columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(channel_workspaces)"
            ).fetchall()}
            if "auto_sync_enabled" not in columns:
                db.execute("""
                    ALTER TABLE channel_workspaces
                    ADD COLUMN auto_sync_enabled INTEGER NOT NULL DEFAULT 0
                """)
            db.execute("""
                UPDATE channel_workspaces
                SET category_key = 'movie_scenes'
                WHERE category_key = 'history'
            """)

    @staticmethod
    def _to_workspace(row: sqlite3.Row | None) -> ChannelWorkspace | None:
        if row is None:
            return None
        return ChannelWorkspace(
            profile_id=int(row["profile_id"]),
            category_key=str(row["category_key"]),
            workspace_dir=str(row["workspace_dir"]),
            storage_provider_key=row["storage_provider_key"],
            storage_bucket=row["storage_bucket"],
            storage_prefix=str(row["storage_prefix"]),
            storage_credential_ref=row["storage_credential_ref"],
            auto_sync_enabled=bool(row["auto_sync_enabled"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _validate_category(category_key: str) -> str:
        key = str(category_key or "").strip().lower()
        if key not in _VALID_CATEGORY_KEYS:
            raise ValueError(f"Unknown channel category: {category_key}")
        return key

    @staticmethod
    def _validate_storage(
        provider_key: str | None,
        bucket: str | None,
        prefix: str,
        credential_ref: str | None,
    ) -> tuple[str | None, str | None, str, str | None]:
        provider = str(provider_key or "").strip().lower() or None
        normalized_bucket = str(bucket or "").strip() or None
        normalized_prefix = str(prefix or "").strip().strip("/")
        credential = str(credential_ref or "").strip() or None

        if provider is None:
            if normalized_bucket or normalized_prefix or credential:
                raise ValueError(
                    "Storage bucket, prefix, and credential reference require a provider."
                )
            return None, None, "", None

        if provider not in _VALID_STORAGE_PROVIDERS:
            raise ValueError(
                "Select a supported persistent storage provider. "
                "MEGA is planned and Telegram is temporary-transfer only."
            )
        if not normalized_bucket:
            raise ValueError("A storage bucket or container is required.")
        if normalized_prefix and any(
            part in {"", ".", ".."} for part in normalized_prefix.split("/")
        ):
            raise ValueError("Storage prefix contains an unsafe path segment.")
        if credential and not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", credential):
            raise ValueError("Storage credential reference contains invalid characters.")
        return provider, normalized_bucket, normalized_prefix, credential

    def ensure_workspace(
        self,
        profile_id: int,
        *,
        category_key: str = "uncategorized",
        workspace_dir: str | Path = "",
    ) -> ChannelWorkspace:
        category = self._validate_category(category_key)
        directory = (
            str(Path(workspace_dir).expanduser())
            if str(workspace_dir).strip()
            else ""
        )
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("""
                INSERT OR IGNORE INTO channel_workspaces (
                    profile_id, category_key, workspace_dir,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
            """, (int(profile_id), category, directory, now, now))
            if directory:
                db.execute("""
                    UPDATE channel_workspaces
                    SET workspace_dir = ?, updated_at = ?
                    WHERE profile_id = ?
                      AND (workspace_dir IS NULL OR workspace_dir = '')
                """, (directory, now, int(profile_id)))
            row = db.execute("""
                SELECT * FROM channel_workspaces WHERE profile_id = ?
            """, (int(profile_id),)).fetchone()
            workspace = self._to_workspace(row)
            if workspace is None:
                raise ValueError("Channel profile not found.")

        if workspace.workspace_dir:
            Path(workspace.workspace_dir).expanduser().mkdir(
                parents=True,
                exist_ok=True,
            )
        return workspace

    def get_workspace(self, profile_id: int) -> ChannelWorkspace | None:
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM channel_workspaces WHERE profile_id = ?
            """, (int(profile_id),)).fetchone()
            return self._to_workspace(row)

    def list_workspaces(self) -> list[ChannelWorkspace]:
        with self._connect() as db:
            rows = db.execute("""
                SELECT w.*
                FROM channel_workspaces AS w
                INNER JOIN channel_profiles AS p
                    ON p.profile_id = w.profile_id
                ORDER BY p.profile_id ASC
            """).fetchall()
            return [
                workspace for row in rows
                if (workspace := self._to_workspace(row)) is not None
            ]

    def update_workspace(
        self,
        profile_id: int,
        *,
        category_key: str,
        workspace_dir: str | Path,
        storage_provider_key: str | None = None,
        storage_bucket: str | None = None,
        storage_prefix: str = "",
        storage_credential_ref: str | None = None,
        auto_sync_enabled: bool = False,
    ) -> ChannelWorkspace:
        category = self._validate_category(category_key)
        directory = str(Path(workspace_dir).expanduser()) if str(workspace_dir).strip() else ""
        provider, bucket, prefix, credential = self._validate_storage(
            storage_provider_key,
            storage_bucket,
            storage_prefix,
            storage_credential_ref,
        )
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("""
                INSERT INTO channel_workspaces (
                    profile_id, category_key, workspace_dir,
                    storage_provider_key, storage_bucket, storage_prefix,
                    storage_credential_ref, auto_sync_enabled, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    category_key = excluded.category_key,
                    workspace_dir = excluded.workspace_dir,
                    storage_provider_key = excluded.storage_provider_key,
                    storage_bucket = excluded.storage_bucket,
                    storage_prefix = excluded.storage_prefix,
                    storage_credential_ref = excluded.storage_credential_ref,
                    auto_sync_enabled = excluded.auto_sync_enabled,
                    updated_at = excluded.updated_at
            """, (
                int(profile_id), category, directory, provider, bucket,
                prefix, credential, int(bool(auto_sync_enabled)), now, now,
            ))
            row = db.execute("""
                SELECT * FROM channel_workspaces WHERE profile_id = ?
            """, (int(profile_id),)).fetchone()
            workspace = self._to_workspace(row)
            if workspace is None:
                raise ValueError("Channel profile not found.")
            return workspace
