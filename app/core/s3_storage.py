"""S3-compatible cloud object storage adapter.

Supports S3-compatible endpoints such as Oracle Object Storage, Cloudflare R2,
Backblaze B2, and Google Cloud Storage interoperability endpoints. Credentials
must be supplied by the caller and should be stored in the OS credential store.
"""
from __future__ import annotations

import mimetypes
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


SUPPORTED_PROVIDERS = {
    "oracle_cloud",
    "cloudflare_r2",
    "google_cloud",
    "backblaze_b2",
}


class StorageConfigurationError(ValueError):
    """Invalid S3-compatible storage configuration."""


class StorageOperationError(RuntimeError):
    """A cloud object-storage operation failed."""


@dataclass(frozen=True)
class S3StorageConfig:
    provider_key: str
    endpoint_url: str
    region: str
    bucket: str
    access_key: str
    secret_key: str
    key_prefix: str = ""

    def __post_init__(self):
        if self.provider_key not in SUPPORTED_PROVIDERS:
            raise StorageConfigurationError(
                "Provider is not supported by the S3-compatible adapter."
            )
        parsed = urlparse((self.endpoint_url or "").strip())
        if parsed.scheme != "https" or not parsed.netloc:
            raise StorageConfigurationError(
                "Storage endpoint must be a valid HTTPS URL."
            )
        if not (self.region or "").strip():
            raise StorageConfigurationError("A storage region is required.")
        if not (self.bucket or "").strip():
            raise StorageConfigurationError("A bucket name is required.")
        if not (self.access_key or "").strip() or not (self.secret_key or "").strip():
            raise StorageConfigurationError("Storage access credentials are required.")
        prefix = (self.key_prefix or "").strip().strip("/")
        if prefix and any(part in {"", ".", ".."} for part in prefix.split("/")):
            raise StorageConfigurationError("Storage key prefix is not safe.")
        object.__setattr__(self, "endpoint_url", self.endpoint_url.strip())
        object.__setattr__(self, "region", self.region.strip())
        object.__setattr__(self, "bucket", self.bucket.strip())
        object.__setattr__(self, "key_prefix", prefix)


class S3CompatibleStorageClient:
    def __init__(self, config: S3StorageConfig, *, client=None):
        self.config = config
        self.client = client or self._create_client(config)

    @staticmethod
    def _create_client(config: S3StorageConfig):
        try:
            import boto3
            from botocore.config import Config
            return boto3.client(
                "s3",
                endpoint_url=config.endpoint_url,
                region_name=config.region,
                aws_access_key_id=config.access_key,
                aws_secret_access_key=config.secret_key,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                ),
            )
        except Exception as error:
            raise StorageOperationError(
                f"Could not initialize the S3-compatible storage client: {error}"
            ) from error

    def _object_key(self, key: str) -> str:
        relative = (key or "").strip().lstrip("/")
        if not relative:
            raise StorageConfigurationError("Object key cannot be empty.")
        parts = relative.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise StorageConfigurationError("Object key contains unsafe path segments.")
        return f"{self.config.key_prefix}/{relative}" if self.config.key_prefix else relative

    def test_connection(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.config.bucket)
            return True
        except Exception as error:
            raise StorageOperationError(
                "Could not access the configured storage bucket. "
                "Check the endpoint, region, bucket, and credentials."
            ) from error

    def upload_file(self, local_path: str | Path, key: str) -> str:
        source = Path(local_path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(str(source))
        object_key = self._object_key(key)
        content_type, _ = mimetypes.guess_type(source.name)
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        extra_args = {"Metadata": {"sha256": digest.hexdigest()}}
        if content_type:
            extra_args["ContentType"] = content_type
        try:
            self.client.upload_file(
                str(source),
                self.config.bucket,
                object_key,
                ExtraArgs=extra_args,
            )
        except Exception as error:
            raise StorageOperationError("Cloud upload failed.") from error
        return object_key

    def verify_object(
        self,
        key: str,
        *,
        expected_sha256: str,
        expected_size: int,
    ) -> bool:
        object_key = self._object_key(key)
        try:
            metadata = self.client.head_object(
                Bucket=self.config.bucket,
                Key=object_key,
            )
        except Exception as error:
            raise StorageOperationError(
                "Could not verify the uploaded cloud object."
            ) from error
        actual_size = int(metadata.get("ContentLength", -1))
        actual_hash = str((metadata.get("Metadata") or {}).get("sha256", ""))
        if actual_size != int(expected_size):
            raise StorageOperationError(
                "Cloud object size does not match the local file."
            )
        if actual_hash.lower() != str(expected_sha256).lower():
            raise StorageOperationError(
                "Cloud object SHA-256 metadata does not match the local file."
            )
        return True

    def download_file(self, key: str, destination: str | Path) -> Path:
        object_key = self._object_key(key)
        target = Path(destination).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".download.tmp")
        temporary.unlink(missing_ok=True)
        try:
            self.client.download_file(
                self.config.bucket,
                object_key,
                str(temporary),
            )
            if not temporary.is_file():
                raise StorageOperationError(
                    "Storage provider did not create the downloaded file."
                )
            temporary.replace(target)
        except Exception as error:
            temporary.unlink(missing_ok=True)
            if isinstance(error, StorageOperationError):
                raise
            raise StorageOperationError("Cloud download failed.") from error
        return target

    def list_objects(self, prefix: str = "") -> list[dict[str, Any]]:
        normalized_prefix = self._object_key(prefix) if prefix else self.config.key_prefix
        request = {"Bucket": self.config.bucket}
        if normalized_prefix:
            request["Prefix"] = normalized_prefix
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            objects = []
            for page in paginator.paginate(**request):
                for item in page.get("Contents", []):
                    objects.append({
                        "key": item["Key"],
                        "size": item.get("Size", 0),
                        "last_modified": item.get("LastModified"),
                    })
            return objects
        except Exception as error:
            raise StorageOperationError("Could not list cloud objects.") from error

    def delete_object(self, key: str) -> None:
        object_key = self._object_key(key)
        try:
            self.client.delete_object(
                Bucket=self.config.bucket,
                Key=object_key,
            )
        except Exception as error:
            raise StorageOperationError("Could not delete cloud object.") from error
