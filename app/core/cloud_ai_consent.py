"""Fail-closed consent gate for optional cloud AI processing.

No cloud AI provider is invoked here. Callers must obtain an explicit affirmative
decision for each operation and pass a grant object scoped to that operation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4


class CloudAIConsentError(PermissionError):
    """Raised when cloud AI processing lacks explicit user consent."""


@dataclass(frozen=True)
class CloudAIConsentGrant:
    grant_id: str
    operation_id: str
    provider: str
    purpose: str
    granted_at: str


class CloudAIConsentGate:
    def request_grant(
        self,
        *,
        operation_id: str,
        provider: str,
        purpose: str,
        user_approved: bool,
    ) -> CloudAIConsentGrant:
        operation = (operation_id or "").strip()
        provider_name = (provider or "").strip()
        explanation = (purpose or "").strip()
        if not operation:
            raise ValueError("An operation ID is required.")
        if not provider_name:
            raise ValueError("A cloud AI provider must be identified.")
        if not explanation:
            raise ValueError("The purpose of cloud AI processing must be explained.")
        if user_approved is not True:
            raise CloudAIConsentError(
                "Cloud AI processing is blocked until the user explicitly approves it."
            )
        return CloudAIConsentGrant(
            grant_id=str(uuid4()),
            operation_id=operation,
            provider=provider_name,
            purpose=explanation,
            granted_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def authorize(
        grant: CloudAIConsentGrant | None,
        *,
        operation_id: str,
        provider: str,
    ) -> None:
        if grant is None:
            raise CloudAIConsentError("No cloud AI consent grant was supplied.")
        if grant.operation_id != operation_id:
            raise CloudAIConsentError(
                "Consent grant does not match the requested operation."
            )
        if grant.provider.casefold() != (provider or "").casefold():
            raise CloudAIConsentError(
                "Consent grant does not match the requested provider."
            )
