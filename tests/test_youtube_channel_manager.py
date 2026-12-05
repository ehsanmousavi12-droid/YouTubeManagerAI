"""Tests for YouTube multi-channel OAuth profile registration."""
import tempfile
import unittest
from pathlib import Path

from app.core.channel_profiles import ChannelProfileRegistry
from app.core.youtube_channel_manager import (
    YouTubeChannelAuthorizationError,
    YouTubeChannelManager,
    YOUTUBE_SCOPES,
)


class FakeCredentials:
    def __init__(self, value):
        self.value = value

    def to_json(self):
        return self.value


class FakeFlow:
    def __init__(self, credentials):
        self.credentials = credentials
        self.kwargs = None

    def run_local_server(self, **kwargs):
        self.kwargs = kwargs
        return self.credentials


class FakeFlowFactory:
    flow = None
    scopes = None
    client_secret_path = None

    @classmethod
    def from_client_secrets_file(cls, path, scopes):
        cls.client_secret_path = path
        cls.scopes = scopes
        return cls.flow


class FakeService:
    def __init__(self, response):
        self.response = response

    def channels(self):
        return self

    def list(self, **kwargs):
        self.list_kwargs = kwargs
        return self

    def execute(self):
        return self.response


class YouTubeChannelManagerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.client_secret = self.root / "client_secret.json"
        self.client_secret.write_text('{"installed":{}}', encoding="utf-8")
        self.registry = ChannelProfileRegistry(self.root / "profiles.sqlite3")
        self.credentials = FakeCredentials('{"refresh_token":"secure-token"}')
        self.flow = FakeFlow(self.credentials)
        FakeFlowFactory.flow = self.flow
        self.response = {
            "items": [{
                "id": "UC-channel-1",
                "snippet": {"title": "Test Channel"},
            }]
        }
        self.service = FakeService(self.response)
        self.manager = YouTubeChannelManager(
            self.root / "profiles.sqlite3",
            client_secret_path=self.client_secret,
            token_directory=self.root / "tokens",
            profile_registry=self.registry,
            flow_factory=FakeFlowFactory,
            service_builder=lambda *args, **kwargs: self.service,
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_authorize_new_channel_saves_token_and_registers_profile(self):
        profile = self.manager.authorize_new_channel()
        self.assertEqual(profile.youtube_channel_id, "UC-channel-1")
        self.assertEqual(profile.display_name, "Test Channel")
        self.assertTrue(Path(profile.token_file).is_file())
        self.assertEqual(
            Path(profile.token_file).read_text(encoding="utf-8"),
            '{"refresh_token":"secure-token"}',
        )
        self.assertEqual(FakeFlowFactory.scopes, YOUTUBE_SCOPES)
        self.assertEqual(self.flow.kwargs["access_type"], "offline")
        self.assertEqual(self.flow.kwargs["prompt"], "consent")

    def test_reauthorizing_existing_channel_updates_profile_token(self):
        first = self.manager.authorize_new_channel()
        self.credentials.value = '{"refresh_token":"new-token"}'
        second = self.manager.authorize_new_channel()
        self.assertEqual(first.profile_id, second.profile_id)
        self.assertEqual(
            Path(second.token_file).read_text(encoding="utf-8"),
            '{"refresh_token":"new-token"}',
        )
        self.assertEqual(len(self.registry.list_profiles()), 1)

    def test_missing_client_secret_is_rejected(self):
        manager = YouTubeChannelManager(
            self.root / "other.sqlite3",
            client_secret_path=self.root / "missing.json",
            token_directory=self.root / "tokens2",
            profile_registry=self.registry,
            flow_factory=FakeFlowFactory,
            service_builder=lambda *args, **kwargs: self.service,
        )
        with self.assertRaises(FileNotFoundError):
            manager.authorize_new_channel()

    def test_no_youtube_channel_is_reported(self):
        self.service.response = {"items": []}
        with self.assertRaises(YouTubeChannelAuthorizationError):
            self.manager.authorize_new_channel()


if __name__ == "__main__":
    unittest.main()
