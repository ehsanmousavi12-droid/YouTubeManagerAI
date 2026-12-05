"""Tests for explicit cloud AI consent grant scoping."""
import unittest

from app.core.cloud_ai_consent import CloudAIConsentError, CloudAIConsentGate


class CloudAIConsentGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = CloudAIConsentGate()

    def test_explicit_approval_creates_scoped_grant(self):
        grant = self.gate.request_grant(
            operation_id="subtitle-translation-42",
            provider="ProviderX",
            purpose="Translate subtitle text into Spanish",
            user_approved=True,
        )
        self.gate.authorize(
            grant,
            operation_id="subtitle-translation-42",
            provider="ProviderX",
        )
        self.assertEqual(grant.operation_id, "subtitle-translation-42")
        self.assertTrue(grant.grant_id)

    def test_denial_fails_closed(self):
        with self.assertRaises(CloudAIConsentError):
            self.gate.request_grant(
                operation_id="op",
                provider="ProviderX",
                purpose="summarize",
                user_approved=False,
            )

    def test_missing_grant_fails_closed(self):
        with self.assertRaises(CloudAIConsentError):
            self.gate.authorize(None, operation_id="op", provider="ProviderX")

    def test_grant_cannot_be_reused_for_another_operation(self):
        grant = self.gate.request_grant(
            operation_id="op-a",
            provider="ProviderX",
            purpose="summarize",
            user_approved=True,
        )
        with self.assertRaisesRegex(CloudAIConsentError, "operation"):
            self.gate.authorize(grant, operation_id="op-b", provider="ProviderX")

    def test_grant_cannot_be_reused_for_another_provider(self):
        grant = self.gate.request_grant(
            operation_id="op-a",
            provider="ProviderX",
            purpose="summarize",
            user_approved=True,
        )
        with self.assertRaisesRegex(CloudAIConsentError, "provider"):
            self.gate.authorize(grant, operation_id="op-a", provider="ProviderY")

    def test_missing_operation_provider_or_purpose_rejected(self):
        with self.assertRaises(ValueError):
            self.gate.request_grant(
                operation_id="", provider="ProviderX", purpose="purpose",
                user_approved=True,
            )
        with self.assertRaises(ValueError):
            self.gate.request_grant(
                operation_id="op", provider="", purpose="purpose",
                user_approved=True,
            )
        with self.assertRaises(ValueError):
            self.gate.request_grant(
                operation_id="op", provider="ProviderX", purpose="",
                user_approved=True,
            )


if __name__ == "__main__":
    unittest.main()
