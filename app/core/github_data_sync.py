"""Private-repository GitHub synchronization for portable application data.

The client refuses to read or write operational data in a public repository.
It stores only the sanitized data-exchange JSON and never sends OAuth tokens,
resumable upload URLs, worker leases, or arbitrary API response bodies.
"""
from __future__ import annotations

import base64
import gzip
import json
import re
from typing import Any, Mapping, Sequence
from urllib.parse import quote

import requests

from app.core.data_exchange import (
    build_export_payload,
    export_to_json,
    validate_import_payload,
)


class GitHubSyncError(RuntimeError):
    """Raised when a safe GitHub data synchronization cannot be completed."""


class GitHubDataSyncClient:
    API_ROOT = "https://api.github.com"

    def __init__(
        self,
        token: str,
        repository: str,
        *,
        data_path: str = "app-data/main_data.json.gz",
        session=None,
        timeout_seconds: int = 30,
    ):
        self.token = (token or "").strip()
        self.repository = (repository or "").strip()
        self.data_path = (data_path or "").strip().strip("/")
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds

        if not self.token:
            raise ValueError("A GitHub token is required.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise ValueError("Repository must use the owner/repository format.")
        if not self.data_path or any(part in {"", ".", ".."} for part in self.data_path.split("/")):
            raise ValueError("A safe repository data path is required.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")

        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _request(self, method: str, url: str, **kwargs):
        try:
            response = self.session.request(
                method,
                url,
                headers=self.headers,
                timeout=self.timeout_seconds,
                **kwargs,
            )
        except requests.RequestException as error:
            raise GitHubSyncError(f"GitHub request failed: {error}") from error
        return response

    def verify_private_repository(self) -> dict[str, Any]:
        url = f"{self.API_ROOT}/repos/{self.repository}"
        response = self._request("GET", url)
        if response.status_code != 200:
            raise GitHubSyncError(
                f"Could not verify repository access (HTTP {response.status_code})."
            )
        details = response.json()
        if details.get("private") is not True:
            raise GitHubSyncError(
                "GitHub data sync is disabled because the target repository is public. "
                "Make it private before syncing operational data."
            )
        return details

    def _contents_url(self) -> str:
        encoded_path = quote(self.data_path, safe="/")
        return f"{self.API_ROOT}/repos/{self.repository}/contents/{encoded_path}"

    def download_payload(self) -> dict[str, Any]:
        self.verify_private_repository()
        response = self._request("GET", self._contents_url())
        if response.status_code == 404:
            raise GitHubSyncError("No application-data export exists in this repository yet.")
        if response.status_code != 200:
            raise GitHubSyncError(
                f"Could not download application data (HTTP {response.status_code})."
            )
        document = response.json()
        if document.get("type") != "file" or not document.get("content"):
            raise GitHubSyncError("GitHub did not return a regular data file.")
        try:
            encoded = document["content"].replace("\n", "")
            compressed = base64.b64decode(encoded, validate=True)
            raw = gzip.decompress(compressed)
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise GitHubSyncError("The GitHub data file is not valid UTF-8 JSON.") from error
        try:
            return validate_import_payload(payload)
        except ValueError as error:
            raise GitHubSyncError(f"GitHub data file failed schema validation: {error}") from error

    def upload_payload(self, payload: Mapping[str, Any], message: str = "Update YouTube Manager AI data") -> dict[str, Any]:
        self.verify_private_repository()
        sanitized = validate_import_payload(dict(payload))
        serialized = export_to_json(sanitized)
        compressed = gzip.compress(serialized.encode("utf-8"), compresslevel=9, mtime=0)
        encoded = base64.b64encode(compressed).decode("ascii")
        if len(encoded) > 950_000:
            raise GitHubSyncError(
                "Compressed application data exceeds the GitHub Contents API size limit. "
                "Use a dedicated private storage backend for larger histories."
            )

        current = self._request("GET", self._contents_url())
        if current.status_code not in (200, 404):
            raise GitHubSyncError(
                f"Could not check the existing data file (HTTP {current.status_code})."
            )

        body: dict[str, Any] = {
            "message": (message or "Update application data").strip(),
            "content": encoded,
        }
        if current.status_code == 200:
            existing = current.json()
            if existing.get("type") != "file" or not existing.get("sha"):
                raise GitHubSyncError("Existing GitHub data file has no valid SHA.")
            body["sha"] = existing["sha"]

        response = self._request("PUT", self._contents_url(), json=body)
        if response.status_code not in (200, 201):
            if response.status_code in (409, 422):
                raise GitHubSyncError(
                    "GitHub rejected the data update because of a conflict. "
                    "Download the latest file and retry."
                )
            raise GitHubSyncError(
                f"Could not upload application data (HTTP {response.status_code})."
            )
        result = response.json()
        return {
            "path": result.get("content", {}).get("path", self.data_path),
            "sha": result.get("content", {}).get("sha"),
            "commit": result.get("commit", {}).get("sha"),
        }

    def export_records(
        self,
        upload_history: Sequence[Mapping[str, Any]],
        queue_jobs: Sequence[Mapping[str, Any]],
        *,
        include_file_paths: bool = True,
    ) -> dict[str, Any]:
        payload = build_export_payload(
            upload_history,
            queue_jobs,
            include_file_paths=include_file_paths,
        )
        return self.upload_payload(payload)

    def import_into_database(self, database_path: str) -> dict[str, int]:
        from app.core.main_data_importer import MainDataImporter

        payload = self.download_payload()
        return MainDataImporter(database_path).import_payload(payload)
