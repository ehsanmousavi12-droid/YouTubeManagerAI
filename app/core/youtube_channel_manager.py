"""OAuth-based multi-channel authorization and profile registration."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from app.core.app_paths import (
    get_data_directory,
    get_google_client_secret_path,
    get_oauth_token_path,
)
from app.core.channel_profiles import ChannelProfile, ChannelProfileRegistry


YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
]


class YouTubeChannelAuthorizationError(RuntimeError):
    """Raised when a YouTube channel cannot be authorized or registered."""


class YouTubeChannelManager:
    def __init__(
        self,
        database_path: str | Path,
        *,
        client_secret_path: str | Path | None = None,
        token_directory: str | Path | None = None,
        profile_registry: ChannelProfileRegistry | None = None,
        flow_factory=None,
        service_builder: Callable[..., Any] | None = None,
    ):
        self.database_path = Path(database_path).expanduser().resolve()
        self.client_secret_path = Path(
            client_secret_path or get_google_client_secret_path()
        ).expanduser().resolve()
        self.token_directory = Path(
            token_directory or (get_data_directory() / "channels")
        ).expanduser().resolve()
        self.token_directory.mkdir(parents=True, exist_ok=True)
        self.registry = profile_registry or ChannelProfileRegistry(
            self.database_path
        )
        self.flow_factory = flow_factory
        self.service_builder = service_builder

    def _google_dependencies(self):
        flow_factory = self.flow_factory
        service_builder = self.service_builder
        if flow_factory is None:
            from google_auth_oauthlib.flow import InstalledAppFlow
            flow_factory = InstalledAppFlow
        if service_builder is None:
            from googleapiclient.discovery import build
            service_builder = build
        return flow_factory, service_builder

    @staticmethod
    def _extract_channel(channel_response: dict[str, Any]) -> tuple[str, str]:
        items = channel_response.get("items") or []
        if not items:
            raise YouTubeChannelAuthorizationError(
                "Google authorization succeeded, but no YouTube channel was returned."
            )
        channel = items[0]
        channel_id = (channel.get("id") or "").strip()
        title = (
            (channel.get("snippet") or {}).get("title") or "YouTube Channel"
        ).strip()
        if not channel_id:
            raise YouTubeChannelAuthorizationError(
                "YouTube did not return a valid channel ID."
            )
        return channel_id, title or "YouTube Channel"

    def _save_profile(
        self,
        channel_id: str,
        display_name: str,
        token_json: str,
    ) -> ChannelProfile:
        token_path = self.token_directory / f"{channel_id}.json"
        temporary_path = token_path.with_suffix(".json.tmp")
        try:
            temporary_path.write_text(token_json, encoding="utf-8")
            os.replace(temporary_path, token_path)
            existing = self.registry.get_by_channel_id(channel_id)
            if existing:
                return self.registry.update_token_file(
                    existing.profile_id,
                    token_path,
                    display_name=display_name,
                )
            return self.registry.register(
                display_name,
                channel_id,
                token_path,
                enabled=True,
            )
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    def authorize_new_channel(self) -> ChannelProfile:
        if not self.client_secret_path.is_file():
            raise FileNotFoundError(
                f"Google OAuth client file not found: {self.client_secret_path}"
            )
        flow_factory, service_builder = self._google_dependencies()
        try:
            flow = flow_factory.from_client_secrets_file(
                str(self.client_secret_path),
                scopes=YOUTUBE_SCOPES,
            )
            credentials = flow.run_local_server(
                port=0,
                access_type="offline",
                prompt="consent",
            )
            service = service_builder(
                "youtube",
                "v3",
                credentials=credentials,
                cache_discovery=False,
            )
            channel_response = (
                service.channels()
                .list(part="snippet", mine=True)
                .execute()
            )
            channel_id, display_name = self._extract_channel(channel_response)
            return self._save_profile(
                channel_id,
                display_name,
                credentials.to_json(),
            )
        except YouTubeChannelAuthorizationError:
            raise
        except Exception as error:
            raise YouTubeChannelAuthorizationError(
                f"YouTube channel authorization failed: {error}"
            ) from error

    def register_current_channel(
        self,
        token_file: str | Path | None = None,
    ) -> ChannelProfile:
        from google.oauth2.credentials import Credentials

        selected_token = Path(token_file or get_oauth_token_path()).expanduser()
        if not selected_token.is_file():
            raise FileNotFoundError(str(selected_token))
        flow_factory, service_builder = self._google_dependencies()
        del flow_factory
        try:
            credentials = Credentials.from_authorized_user_file(
                str(selected_token),
                scopes=YOUTUBE_SCOPES,
            )
            service = service_builder(
                "youtube",
                "v3",
                credentials=credentials,
                cache_discovery=False,
            )
            channel_response = (
                service.channels()
                .list(part="snippet", mine=True)
                .execute()
            )
            channel_id, display_name = self._extract_channel(channel_response)
            return self._save_profile(
                channel_id,
                display_name,
                credentials.to_json(),
            )
        except YouTubeChannelAuthorizationError:
            raise
        except Exception as error:
            raise YouTubeChannelAuthorizationError(
                f"Could not register the current YouTube account: {error}"
            ) from error
