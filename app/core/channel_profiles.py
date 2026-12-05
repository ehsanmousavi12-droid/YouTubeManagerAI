"""Local registry for YouTube channel profiles.

This registry stores profile metadata and a reference to each channel's OAuth
token file. It deliberately does not store token contents or credentials.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class ChannelProfile:
    profile_id: int
    display_name: str
    youtube_channel_id: str
    token_file: str
    enabled: bool
    created_at: str
    updated_at: str


class ChannelProfileRegistry:
    """SQLite-backed CRUD registry for authorized channel profiles."""

    def __init__(self, database_path: str | Path = "data/channel_profiles.db"):
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=15)
        connection.row_factory = sqlite3.Row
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
                CREATE TABLE IF NOT EXISTS channel_profiles (
                    profile_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    display_name TEXT NOT NULL,
                    youtube_channel_id TEXT NOT NULL UNIQUE,
                    token_file TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                        CHECK (enabled IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_channel_profiles_enabled
                ON channel_profiles(enabled)
            """)

    @staticmethod
    def _to_profile(row: sqlite3.Row | None) -> ChannelProfile | None:
        if row is None:
            return None
        return ChannelProfile(
            profile_id=int(row["profile_id"]),
            display_name=str(row["display_name"]),
            youtube_channel_id=str(row["youtube_channel_id"]),
            token_file=str(row["token_file"]),
            enabled=bool(row["enabled"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def register(
        self,
        display_name: str,
        youtube_channel_id: str,
        token_file: str | Path,
        enabled: bool = True,
    ) -> ChannelProfile:
        name = (display_name or "").strip()
        channel_id = (youtube_channel_id or "").strip()
        token_path = str(Path(token_file).expanduser())

        if not name:
            raise ValueError("Channel display name cannot be empty.")
        if not channel_id:
            raise ValueError("YouTube channel ID cannot be empty.")
        if not token_path.strip():
            raise ValueError("OAuth token file path cannot be empty.")

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute("""
                INSERT INTO channel_profiles (
                    display_name, youtube_channel_id, token_file,
                    enabled, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (name, channel_id, token_path, int(enabled), now, now))
            row = db.execute("""
                SELECT * FROM channel_profiles WHERE profile_id = ?
            """, (cursor.lastrowid,)).fetchone()
            profile = self._to_profile(row)
            assert profile is not None
            return profile

    def get(self, profile_id: int) -> ChannelProfile | None:
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM channel_profiles WHERE profile_id = ?
            """, (profile_id,)).fetchone()
            return self._to_profile(row)

    def get_by_channel_id(
        self, youtube_channel_id: str
    ) -> ChannelProfile | None:
        channel_id = (youtube_channel_id or "").strip()
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM channel_profiles
                WHERE youtube_channel_id = ?
            """, (channel_id,)).fetchone()
            return self._to_profile(row)

    def list_profiles(self, enabled_only: bool = False) -> list[ChannelProfile]:
        query = "SELECT * FROM channel_profiles"
        parameters: tuple = ()
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY profile_id ASC"
        with self._connect() as db:
            rows = db.execute(query, parameters).fetchall()
            return [
                profile for row in rows
                if (profile := self._to_profile(row)) is not None
            ]

    def set_enabled(self, profile_id: int, enabled: bool) -> ChannelProfile:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE channel_profiles
                SET enabled = ?, updated_at = ?
                WHERE profile_id = ?
            """, (int(enabled), now, profile_id))
            if cursor.rowcount != 1:
                raise ValueError("Channel profile not found.")
            row = db.execute("""
                SELECT * FROM channel_profiles WHERE profile_id = ?
            """, (profile_id,)).fetchone()
            profile = self._to_profile(row)
            assert profile is not None
            return profile

    def update_token_file(
        self,
        profile_id: int,
        token_file: str | Path,
        display_name: str | None = None,
    ) -> ChannelProfile:
        token_path = str(Path(token_file).expanduser())
        if not token_path.strip():
            raise ValueError("OAuth token file path cannot be empty.")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            if display_name is None:
                cursor = db.execute("""
                    UPDATE channel_profiles
                    SET token_file = ?, updated_at = ?
                    WHERE profile_id = ?
                """, (token_path, now, profile_id))
            else:
                name = display_name.strip()
                if not name:
                    raise ValueError("Channel display name cannot be empty.")
                cursor = db.execute("""
                    UPDATE channel_profiles
                    SET token_file = ?, display_name = ?, updated_at = ?
                    WHERE profile_id = ?
                """, (token_path, name, now, profile_id))
            if cursor.rowcount != 1:
                raise ValueError("Channel profile not found.")
            row = db.execute("""
                SELECT * FROM channel_profiles WHERE profile_id = ?
            """, (profile_id,)).fetchone()
            profile = self._to_profile(row)
            assert profile is not None
            return profile

    def remove(self, profile_id: int) -> bool:
        with self._connect() as db:
            cursor = db.execute("""
                DELETE FROM channel_profiles WHERE profile_id = ?
            """, (profile_id,))
            return cursor.rowcount == 1
