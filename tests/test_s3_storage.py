"""Unit tests for the S3-compatible cloud storage adapter."""
import io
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
        self.objects = {}
        self.multipart_uploads = {}
        self.fail_part_number = None
        self.next_upload_id = 1

    def head_bucket(self, **kwargs):
        self.bucket = kwargs["Bucket"]

    def upload_file(self, *args, **kwargs):
        self.uploads.append((args, kwargs))
        metadata = kwargs.get("ExtraArgs", {}).get("Metadata", {})
        payload = Path(args[0]).read_bytes()
        self.objects[args[2]] = {"data": payload, "metadata": metadata}

    def put_object(self, **kwargs):
        self.objects[kwargs["Key"]] = {
            "data": kwargs["Body"].read(),
            "metadata": kwargs.get("Metadata", {}),
        }

    def create_multipart_upload(self, **kwargs):
        upload_id = f"upload-{self.next_upload_id}"
        self.next_upload_id += 1
        self.multipart_uploads[upload_id] = {
            "key": kwargs["Key"],
            "metadata": kwargs.get("Metadata", {}),
            "parts": {},
        }
        return {"UploadId": upload_id}

    def list_parts(self, **kwargs):
        upload = self.multipart_uploads[kwargs["UploadId"]]
        parts = [
            {"PartNumber": number, "ETag": value["ETag"], "Size": len(value["Body"])}
            for number, value in sorted(upload["parts"].items())
        ]
        return {"Parts": parts, "IsTruncated": False}

    def upload_part(self, **kwargs):
        if self.fail_part_number == kwargs["PartNumber"]:
            raise RuntimeError("simulated interrupted part")
        upload = self.multipart_uploads[kwargs["UploadId"]]
        etag = f"etag-{kwargs['PartNumber']}"
        upload["parts"][kwargs["PartNumber"]] = {
            "ETag": etag, "Body": kwargs["Body"]
        }
        return {"ETag": etag}

    def complete_multipart_upload(self, **kwargs):
        upload = self.multipart_uploads[kwargs["UploadId"]]
        payload = b"".join(
            upload["parts"][part["PartNumber"]]["Body"]
            for part in kwargs["MultipartUpload"]["Parts"]
        )
        self.objects[kwargs["Key"]] = {
            "data": payload, "metadata": upload["metadata"]
        }
        del self.multipart_uploads[kwargs["UploadId"]]
        return {"ETag": "complete-etag"}

    def head_object(self, **kwargs):
        obj = self.objects[kwargs["Key"]]
        return {
            "ContentLength": len(obj["data"]),
            "Metadata": obj["metadata"],
        }

    def get_object(self, **kwargs):
        obj = self.objects[kwargs["Key"]]
        return {"Body": io.BytesIO(obj["data"])}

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

    def test_multipart_upload_resumes_from_persisted_part_checkpoint(self):
        import hashlib
        part_size = 5 * 1024 * 1024
        payload = (b"a" * part_size) + (b"b" * part_size) + b"last"
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "large.mp4"
            source.write_bytes(payload)
            checkpoints = []
            self.client.fail_part_number = 2

            def checkpoint(upload_id, parts):
                checkpoints.append((upload_id, dict(parts)))

            with self.assertRaises(StorageOperationError):
                self.storage.upload_file_resumable(
                    source, "channel-a/large.mp4",
                    checkpoint_callback=checkpoint,
                    part_size=part_size,
                )
            saved_upload_id, saved_parts = checkpoints[-1]
            self.assertIsNotNone(saved_upload_id)
            self.assertIn("1", saved_parts)
            self.client.fail_part_number = None
            self.storage.upload_file_resumable(
                source, "channel-a/large.mp4",
                upload_id=saved_upload_id,
                completed_parts=saved_parts,
                checkpoint_callback=checkpoint,
                part_size=part_size,
            )
            digest = hashlib.sha256(payload).hexdigest()
            self.assertTrue(self.storage.verify_object(
                "channel-a/large.mp4",
                expected_sha256=digest,
                expected_size=len(payload),
            ))
            self.assertEqual(
                self.client.objects["youtube-manager/channel-a/large.mp4"]["data"],
                payload,
            )

    def test_small_resumable_upload_uses_single_put_and_verifiable_metadata(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "small.mp4"
            source.write_bytes(b"small payload")
            self.storage.upload_file_resumable(
                source, "small.mp4", part_size=5 * 1024 * 1024
            )
            digest = hashlib.sha256(b"small payload").hexdigest()
            self.assertTrue(self.storage.verify_object(
                "small.mp4", expected_sha256=digest, expected_size=13
            ))

    def test_remote_object_verification_rejects_wrong_checksum(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "clip.mp4"
            source.write_bytes(b"video")
            key = self.storage.upload_file(source, "clip.mp4")
            with self.assertRaisesRegex(StorageOperationError, "SHA-256"):
                self.storage.verify_object(
                    key, expected_sha256="0" * 64, expected_size=5
                )

    def test_remote_object_verification_hashes_downloaded_bytes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "clip.mp4"
            source.write_bytes(b"original bytes")
            digest = hashlib.sha256(b"original bytes").hexdigest()
            key = self.storage.upload_file(source, "clip.mp4")
            self.client.objects[key]["data"] = b"corrupted bytes"
            with self.assertRaisesRegex(StorageOperationError, "content failed SHA-256"):
                self.storage.verify_object(
                    key, expected_sha256=digest, expected_size=len(b"original bytes")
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
