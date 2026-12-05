"""Unit tests for the S3-compatible cloud storage adapter."""
import tempfile
import unittest
from pathlib import Path

from app.core.s3_storage import (
    S3CompatibleStorageClient,
    S3StorageConfig,
    StorageConfigurationError,
    StorageOperationError,
)


class FakePaginator:
    def paginate(self, **kwargs):
        self.kwargs = kwargs
        return [
            {"Contents": [{"Key": "media/a.mp4", "Size": 100}]},
            {"Contents": [{"Key": "media/b.mp4", "Size": 200}]},
        ]


class FakeS3Client:
    def __init__(self):
        self.uploads = []
        self.downloads = []
        self.deleted = []
        self.paginator = FakePaginator()
        self.fail_download = False

    def head_bucket(self, **kwargs):
        self.bucket = kwargs["Bucket"]

    def upload_file(self, *args, **kwargs):
        self.uploads.append((args, kwargs))
        self.uploaded_metadata = kwargs.get("ExtraArgs", {}).get("Metadata", {})
        self.uploaded_size = Path(args[0]).stat().st_size

    def head_object(self, **kwargs):
        return {
            "ContentLength": getattr(self, "uploaded_size", 0),
            "Metadata": getattr(self, "uploaded_metadata", {}),
        }

    def download_file(self, bucket, key, destination):
        self.downloads.append((bucket, key, destination))
        if self.fail_download:
            raise RuntimeError("network error")
        Path(destination).write_bytes(b"downloaded")

    def get_paginator(self, name):
        self.paginator_name = name
        return self.paginator

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs)


class S3StorageTests(unittest.TestCase):
    def setUp(self):
        self.config = S3StorageConfig(
            provider_key="cloudflare_r2",
            endpoint_url="https://account.r2.cloudflarestorage.com",
            region="auto",
            bucket="media-bucket",
            access_key="access",
            secret_key="secret",
            key_prefix="youtube-manager",
        )
        self.client = FakeS3Client()
        self.storage = S3CompatibleStorageClient(
            self.config,
            client=self.client,
        )

    def test_connection_checks_bucket(self):
        self.assertTrue(self.storage.test_connection())
        self.assertEqual(self.client.bucket, "media-bucket")

    def test_upload_file_uses_prefix_and_content_type(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "clip.mp4"
            source.write_bytes(b"video")
            key = self.storage.upload_file(source, "channel-a/clip.mp4")
        self.assertEqual(key, "youtube-manager/channel-a/clip.mp4")
        args, kwargs = self.client.uploads[0]
        self.assertEqual(args[1], "media-bucket")
        self.assertEqual(args[2], key)
        self.assertEqual(kwargs["ExtraArgs"]["ContentType"], "video/mp4")

    def test_upload_file_stores_sha256_metadata_and_verifies_remote_object(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "clip.mp4"
            payload = b"video payload"
            source.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            key = self.storage.upload_file(source, "channel-a/clip.mp4")
            self.assertTrue(self.storage.verify_object(
                key, expected_sha256=digest, expected_size=len(payload)
            ))
        args, kwargs = self.client.uploads[0]
        self.assertEqual(kwargs["ExtraArgs"]["Metadata"]["sha256"], digest)

    def test_remote_object_verification_rejects_wrong_checksum(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "clip.mp4"
            source.write_bytes(b"video")
            key = self.storage.upload_file(source, "clip.mp4")
            with self.assertRaisesRegex(StorageOperationError, "SHA-256"):
                self.storage.verify_object(
                    key, expected_sha256="0" * 64, expected_size=5
                )

    def test_download_file_writes_atomically(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "restored.mp4"
            result = self.storage.download_file("channel-a/clip.mp4", destination)
            self.assertEqual(result, destination.resolve())
            self.assertEqual(destination.read_bytes(), b"downloaded")
            self.assertFalse(Path(str(destination) + ".download.tmp").exists())

    def test_failed_download_preserves_existing_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "restored.mp4"
            destination.write_bytes(b"original")
            self.client.fail_download = True
            with self.assertRaises(StorageOperationError):
                self.storage.download_file("clip.mp4", destination)
            self.assertEqual(destination.read_bytes(), b"original")

    def test_list_objects_uses_pagination_and_prefix(self):
        result = self.storage.list_objects("channel-a")
        self.assertEqual(len(result), 2)
        self.assertEqual(
            self.client.paginator.kwargs["Prefix"],
            "youtube-manager/channel-a",
        )

    def test_delete_object_uses_prefixed_key(self):
        self.storage.delete_object("clip.mp4")
        self.assertEqual(
            self.client.deleted[0]["Key"],
            "youtube-manager/clip.mp4",
        )

    def test_unsafe_object_keys_rejected(self):
        for key in ("", "../escape", "a//b", "a/../b"):
            with self.assertRaises(StorageConfigurationError):
                self.storage._object_key(key)

    def test_configuration_requires_https_and_credentials(self):
        with self.assertRaises(StorageConfigurationError):
            S3StorageConfig(
                "cloudflare_r2", "http://example.com", "auto",
                "bucket", "access", "secret",
            )
        with self.assertRaises(StorageConfigurationError):
            S3StorageConfig(
                "cloudflare_r2", "https://example.com", "auto",
                "bucket", "", "secret",
            )

    def test_unsupported_provider_rejected(self):
        with self.assertRaises(StorageConfigurationError):
            S3StorageConfig(
                "mega", "https://example.com", "auto",
                "bucket", "access", "secret",
            )


if __name__ == "__main__":
    unittest.main()
