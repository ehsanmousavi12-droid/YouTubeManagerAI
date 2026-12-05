"""Cloud storage provider registry and policy guards.

This is a provider catalog/contract only. It does not claim that provider
connectors are implemented or authenticated. YouTube is intentionally forbidden
as a storage provider; Telegram is experimental and temporary-transfer only.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ProviderStatus(str, Enum):
    PLANNED = "planned"
    EXPERIMENTAL = "experimental"
    AVAILABLE = "available"


@dataclass(frozen=True)
class StorageProviderSpec:
    key: str
    display_name: str
    status: ProviderStatus
    purpose: str
    requires_credentials: bool = True
    supports_temporary_transfer: bool = False


_PROVIDER_SPECS = (
    StorageProviderSpec(
        key="oracle_cloud",
        display_name="Oracle Cloud",
        status=ProviderStatus.AVAILABLE,
        purpose="S3-compatible object storage adapter; account endpoint and credentials require verification",
    ),
    StorageProviderSpec(
        key="cloudflare_r2",
        display_name="Cloudflare R2",
        status=ProviderStatus.AVAILABLE,
        purpose="S3-compatible object storage adapter; account endpoint and credentials require verification",
    ),
    StorageProviderSpec(
        key="google_cloud",
        display_name="Google Cloud",
        status=ProviderStatus.AVAILABLE,
        purpose="Google Cloud Storage interoperability endpoint using S3 HMAC credentials",
    ),
    StorageProviderSpec(
        key="backblaze_b2",
        display_name="Backblaze B2",
        status=ProviderStatus.AVAILABLE,
        purpose="S3-compatible object storage adapter; account endpoint and credentials require verification",
    ),
    StorageProviderSpec(
        key="mega",
        display_name="MEGA",
        status=ProviderStatus.PLANNED,
        purpose="Cloud file storage candidate",
    ),
    StorageProviderSpec(
        key="telegram",
        display_name="Telegram",
        status=ProviderStatus.EXPERIMENTAL,
        purpose="Temporary transfer/storage candidate pending policy and technical tests",
        supports_temporary_transfer=True,
    ),
)


class StorageProviderRegistry:
    def __init__(self, specs: tuple[StorageProviderSpec, ...] = _PROVIDER_SPECS):
        keys = [spec.key for spec in specs]
        if len(keys) != len(set(keys)):
            raise ValueError("Storage provider keys must be unique.")
        self._specs = {spec.key: spec for spec in specs}

    def list_providers(self, include_experimental: bool = True) -> tuple[StorageProviderSpec, ...]:
        providers = tuple(self._specs.values())
        if include_experimental:
            return providers
        return tuple(
            spec for spec in providers
            if spec.status != ProviderStatus.EXPERIMENTAL
        )

    def get(self, provider_key: str) -> StorageProviderSpec:
        key = str(provider_key).strip().lower()
        if key in {"youtube", "youtube_private", "youtube_channel"}:
            raise ValueError(
                "YouTube channels are prohibited as storage providers."
            )
        try:
            return self._specs[key]
        except KeyError as error:
            raise ValueError(f"Unknown storage provider: {provider_key}") from error

    def assert_can_use_for_persistent_storage(self, provider_key: str) -> StorageProviderSpec:
        spec = self.get(provider_key)
        if spec.status == ProviderStatus.EXPERIMENTAL:
            raise ValueError(
                f"{spec.display_name} is experimental and cannot be used "
                "for persistent storage until approved and tested."
            )
        if spec.status != ProviderStatus.AVAILABLE:
            raise RuntimeError(
                f"{spec.display_name} connector is planned, not implemented."
            )
        return spec

    def assert_can_use_for_temporary_transfer(self, provider_key: str) -> StorageProviderSpec:
        spec = self.get(provider_key)
        if not spec.supports_temporary_transfer:
            raise ValueError(
                f"{spec.display_name} is not registered for temporary transfer."
            )
        if spec.status != ProviderStatus.AVAILABLE and spec.status != ProviderStatus.EXPERIMENTAL:
            raise RuntimeError(
                f"{spec.display_name} temporary-transfer connector is not available."
            )
        return spec
