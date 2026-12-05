"""Tests for private-only GitHub data synchronization."""
import base64
import gzip
import json
import unittest

from app.core.data_exchange import DATA_FORMAT, DATA_SCHEMA_VERSION
from app.core.github_data_sync import GitHubDataSyncClient, GitHubSyncError


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.payload = payload or {}

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


def valid_payload():
    return {
        "format": DATA_FORMAT,
        "schema_version": DATA_SCHEMA_VERSION,
        "upload_history": [],
        "queue_jobs": [],
    }


class GitHubDataSyncTests(unittest.TestCase):
    def test_public_repository_is_rejected_before_data_access(self):
        session = FakeSession([FakeResponse(200, {"private": False})])
        client = GitHubDataSyncClient("secret-token", "owner/repo", session=session)
        with self.assertRaisesRegex(GitHubSyncError, "public"):
            client.download_payload()
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][0], "GET")

    def test_private_repository_download_decodes_and_validates_payload(self):
        encoded = base64.b64encode(
            gzip.compress(json.dumps(valid_payload()).encode("utf-8"), mtime=0)
        ).decode("ascii")
        session = FakeSession([
            FakeResponse(200, {"private": True}),
            FakeResponse(200, {"type": "file", "content": encoded}),
        ])
        client = GitHubDataSyncClient("secret-token", "owner/private-repo", session=session)
        self.assertEqual(client.download_payload()["format"], DATA_FORMAT)
        self.assertEqual(len(session.calls), 2)

    def test_export_creates_file_only_after_private_check(self):
        session = FakeSession([
            FakeResponse(200, {"private": True}),
            FakeResponse(404),
            FakeResponse(201, {
                "content": {"path": "app-data/main_data.json.gz", "sha": "file-sha"},
                "commit": {"sha": "commit-sha"},
            }),
        ])
        client = GitHubDataSyncClient("secret-token", "owner/private-repo", session=session)
        result = client.upload_payload(valid_payload())
        self.assertEqual(result["sha"], "file-sha")
        put_call = session.calls[2]
        body = put_call[2]["json"]
        decoded = json.loads(gzip.decompress(base64.b64decode(body["content"])))
        self.assertEqual(decoded["format"], DATA_FORMAT)
        self.assertNotIn("secret-token", body["content"])

    def test_export_updates_existing_file_with_sha(self):
        session = FakeSession([
            FakeResponse(200, {"private": True}),
            FakeResponse(200, {"type": "file", "sha": "old-sha"}),
            FakeResponse(200, {
                "content": {"path": "app-data/main_data.json", "sha": "new-sha"},
                "commit": {"sha": "commit-sha"},
            }),
        ])
        client = GitHubDataSyncClient("secret-token", "owner/private-repo", session=session)
        client.upload_payload(valid_payload())
        self.assertEqual(session.calls[2][2]["json"]["sha"], "old-sha")

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(ValueError):
            GitHubDataSyncClient("secret-token", "owner/repo", data_path="../secrets.json")

    def test_missing_repository_data_file_is_reported(self):
        session = FakeSession([
            FakeResponse(200, {"private": True}),
            FakeResponse(404),
        ])
        client = GitHubDataSyncClient("secret-token", "owner/private-repo", session=session)
        with self.assertRaisesRegex(GitHubSyncError, "No application-data export"):
            client.download_payload()


if __name__ == "__main__":
    unittest.main()
