"""Tests for the offline monetization risk checklist."""
import unittest

from app.core.monetization_risk_checker import (
    MonetizationRiskChecker,
    RiskLevel,
)


class MonetizationRiskCheckerTests(unittest.TestCase):
    def setUp(self):
        self.checker = MonetizationRiskChecker()

    def test_original_video_with_confirmed_audio_is_low(self):
        report = self.checker.evaluate(
            title="Original educational video",
            footage_source="original",
            music_rights_confirmed=True,
        )
        self.assertEqual(report.overall_level, RiskLevel.LOW)

    def test_reused_uncommented_footage_is_high(self):
        report = self.checker.evaluate(
            title="Compilation",
            footage_source="third_party",
            reused_content=True,
            has_transformative_commentary=False,
            music_rights_confirmed=True,
        )
        self.assertEqual(report.overall_level, RiskLevel.HIGH)
        self.assertEqual(report.findings[0].key, "reused_footage")

    def test_transformative_commentary_reduces_heuristic_level(self):
        report = self.checker.evaluate(
            title="Analysis",
            footage_source="reused",
            has_transformative_commentary=True,
            music_rights_confirmed=True,
        )
        self.assertEqual(report.overall_level, RiskLevel.MEDIUM)

    def test_unknown_source_is_unknown_risk(self):
        report = self.checker.evaluate(title="Title", music_rights_confirmed=True)
        self.assertEqual(report.overall_level, RiskLevel.UNKNOWN)

    def test_unknown_source_remains_unknown_when_other_medium_findings_exist(self):
        report = self.checker.evaluate(
            title="Unverified source",
            footage_source="unknown",
            music_rights_confirmed=False,
        )
        self.assertEqual(report.overall_level, RiskLevel.UNKNOWN)

    def test_unconfirmed_music_rights_adds_finding(self):
        report = self.checker.evaluate(
            title="Title",
            footage_source="original",
            music_rights_confirmed=False,
        )
        self.assertIn("music_rights", {item.key for item in report.findings})
        self.assertEqual(report.overall_level, RiskLevel.MEDIUM)

    def test_sensitive_topic_and_disclosure_flags_are_reported(self):
        report = self.checker.evaluate(
            title="Topic",
            footage_source="original",
            music_rights_confirmed=True,
            synthetic_media_disclosure_needed=True,
            known_policy_sensitive_topic=True,
        )
        keys = {item.key for item in report.findings}
        self.assertIn("synthetic_media_disclosure", keys)
        self.assertIn("policy_sensitive_topic", keys)
        self.assertEqual(report.overall_level, RiskLevel.MEDIUM)

    def test_missing_title_flagged(self):
        report = self.checker.evaluate(
            title=" ",
            footage_source="original",
            music_rights_confirmed=True,
        )
        self.assertIn("missing_title", {item.key for item in report.findings})

    def test_report_contains_limitation_disclaimer(self):
        report = self.checker.evaluate(title="Title", footage_source="original")
        self.assertIn("cannot guarantee", report.disclaimer)


if __name__ == "__main__":
    unittest.main()
