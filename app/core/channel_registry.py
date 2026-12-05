"""Unified registry for channel profiles, workspaces, and rule configurations.

This orchestration layer reuses the existing SQLite-backed profile/workspace
registries and persists the RulesEngine configuration per profile. OAuth token
contents and storage secrets are never persisted by this module.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from app.core.channel_profiles import ChannelProfile, ChannelProfileRegistry
from app.core.channel_workspaces import ChannelWorkspace, ChannelWorkspaceRegistry
from app.core.rules_engine import ChannelRules, RulesEngine


@dataclass(frozen=True)
class ManagedChannel:
    profile: ChannelProfile
    workspace: ChannelWorkspace
    rules: ChannelRules


class ChannelRegistry:
    """One interface for a channel profile and its category, workspace, rules."""

    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.profiles = ChannelProfileRegistry(self.database_path)
        self.workspaces = ChannelWorkspaceRegistry(self.database_path)
        self.rules_engine = RulesEngine()
        self._initialize_rules_table()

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

    def _initialize_rules_table(self) -> None:
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS channel_rule_configs (
                    profile_id INTEGER PRIMARY KEY,
                    rules_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(profile_id)
                        REFERENCES channel_profiles(profile_id)
                        ON DELETE CASCADE
                )
            """)

    def register_channel(
        self,
        display_name: str,
        youtube_channel_id: str,
        token_file: str | Path,
        *,
        category_key: str = "uncategorized",
        workspace_dir: str | Path = "",
        enabled: bool = True,
        rule_overrides: Mapping[str, Any] | None = None,
    ) -> ManagedChannel:
        rules = self.rules_engine.rules_for_channel(category_key, rule_overrides)
        profile = self.profiles.register(
            display_name=display_name,
            youtube_channel_id=youtube_channel_id,
            token_file=token_file,
            enabled=enabled,
        )
        try:
            workspace = self.workspaces.ensure_workspace(
                profile.profile_id,
                category_key=rules.category_key,
                workspace_dir=workspace_dir,
            )
            self._save_rules(profile.profile_id, rules)
            return ManagedChannel(profile=profile, workspace=workspace, rules=rules)
        except Exception:
            # Remove dependent data and the profile if setup fails.
            with self._connect() as db:
                db.execute(
                    "DELETE FROM channel_rule_configs WHERE profile_id = ?",
                    (profile.profile_id,),
                )
                db.execute(
                    "DELETE FROM channel_workspaces WHERE profile_id = ?",
                    (profile.profile_id,),
                )
            self.profiles.remove(profile.profile_id)
            raise

    def get_channel(self, profile_id: int) -> ManagedChannel | None:
        profile = self.profiles.get(profile_id)
        if profile is None:
            return None
        workspace = self.workspaces.get_workspace(profile_id)
        if workspace is None:
            workspace = self.workspaces.ensure_workspace(profile_id)
        rules = self._get_rules(profile_id, workspace.category_key)
        return ManagedChannel(profile=profile, workspace=workspace, rules=rules)

    def get_by_youtube_channel_id(
        self,
        youtube_channel_id: str,
    ) -> ManagedChannel | None:
        profile = self.profiles.get_by_channel_id(youtube_channel_id)
        if profile is None:
            return None
        return self.get_channel(profile.profile_id)

    def list_channels(self, *, enabled_only: bool = False) -> list[ManagedChannel]:
        return [
            channel
            for profile in self.profiles.list_profiles(enabled_only=enabled_only)
            if (channel := self.get_channel(profile.profile_id)) is not None
        ]

    def set_enabled(self, profile_id: int, enabled: bool) -> ManagedChannel:
        self.profiles.set_enabled(profile_id, enabled)
        channel = self.get_channel(profile_id)
        if channel is None:
            raise ValueError("Channel profile not found.")
        return channel

    def update_rules(
        self,
        profile_id: int,
        overrides: Mapping[str, Any],
    ) -> ManagedChannel:
        channel = self.get_channel(profile_id)
        if channel is None:
            raise ValueError("Channel profile not found.")
        rules = self.rules_engine.rules_for_channel(
            channel.workspace.category_key,
            overrides,
        )
        self._save_rules(profile_id, rules)
        updated = self.get_channel(profile_id)
        if updated is None:
            raise ValueError("Channel profile not found.")
        return updated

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
    ) -> ManagedChannel:
        current = self.get_channel(profile_id)
        if current is None:
            raise ValueError("Channel profile not found.")
        category_rules = self.rules_engine.default_rules(category_key)
        workspace = self.workspaces.update_workspace(
            profile_id,
            category_key=category_rules.category_key,
            workspace_dir=workspace_dir,
            storage_provider_key=storage_provider_key,
            storage_bucket=storage_bucket,
            storage_prefix=storage_prefix,
            storage_credential_ref=storage_credential_ref,
        )
        # Keep category identity synchronized. Existing explicit rule values
        # remain in force; category defaults are used for newly added settings.
        persisted = self._get_rules(profile_id, workspace.category_key)
        updated_rules = self.rules_engine.rules_for_channel(
            workspace.category_key,
            {
                key: value
                for key, value in persisted.to_dict().items()
                if key != "category_key"
            },
        )
        self._save_rules(profile_id, updated_rules)
        updated = self.get_channel(profile_id)
        if updated is None:
            raise ValueError("Channel profile not found.")
        return updated

    def remove_channel(self, profile_id: int) -> bool:
        with self._connect() as db:
            db.execute(
                "DELETE FROM channel_rule_configs WHERE profile_id = ?",
                (profile_id,),
            )
            db.execute(
                "DELETE FROM channel_workspaces WHERE profile_id = ?",
                (profile_id,),
            )
        return self.profiles.remove(profile_id)

    def _save_rules(self, profile_id: int, rules: ChannelRules) -> None:
        payload = json.dumps(rules.to_dict(), sort_keys=True, separators=(",", ":"))
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("""
                INSERT INTO channel_rule_configs (
                    profile_id, rules_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    rules_json = excluded.rules_json,
                    updated_at = excluded.updated_at
            """, (profile_id, payload, now, now))

    def _get_rules(
        self,
        profile_id: int,
        category_key: str,
    ) -> ChannelRules:
        with self._connect() as db:
            row = db.execute("""
                SELECT rules_json FROM channel_rule_configs
                WHERE profile_id = ?
            """, (profile_id,)).fetchone()
        if row is None:
            defaults = self.rules_engine.default_rules(category_key)
            self._save_rules(profile_id, defaults)
            return defaults
        try:
            payload = json.loads(row["rules_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError(
                f"Stored rules for channel profile {profile_id} are invalid JSON."
            ) from error
        if not isinstance(payload, dict):
            raise ValueError(
                f"Stored rules for channel profile {profile_id} must be an object."
            )
        return ChannelRules.from_dict(payload)
