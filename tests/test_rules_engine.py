"""Unit tests for the channel rules engine."""
import unittest

from app.core.rules_engine import ChannelRules, RulesEngine


class RulesEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = RulesEngine()

    def test_category_defaults_cover_all_ten_planned_channels(self):
        self.assertEqual(len(self.engine.category_keys), 10)
        for category_key in self.engine.category_keys:
            rules = self.engine.default_rules(category_key)
            self.assertEqual(rules.category_key, category_key)
            self.assertEqual(rules.minimum_short_edge, 480)
            self.assertEqual(rules.maximum_landscape_width, 2560)
            self.assertEqual(rules.maximum_landscape_height, 1440)
            self.assertTrue(rules.reject_duplicates)
            self.assertTrue(rules.require_monetization_review)

    def test_uncategorized_is_supported(self):
        self.assertEqual(
            self.engine.default_rules("uncategorized").category_key,
            "uncategorized",
        )

    def test_unknown_category_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown channel category"):
            self.engine.default_rules("not-a-real-channel")

    def test_channel_overrides_are_applied_without_changing_category(self):
        rules = self.engine.rules_for_channel(
            "funny_animals",
            {"require_subtitles": True, "scheduling_enabled": False},
        )
        self.assertEqual(rules.category_key, "funny_animals")
        self.assertTrue(rules.require_subtitles)
        self.assertFalse(rules.scheduling_enabled)

    def test_override_cannot_reassign_category(self):
        with self.assertRaisesRegex(ValueError, "cannot change"):
            self.engine.rules_for_channel(
                "funny_animals",
                {"category_key": "movie_scenes"},
            )

    def test_rules_round_trip_serialization(self):
        rules = self.engine.rules_for_channel(
            "soccer",
            {"content_format": "shorts", "require_subtitles": True},
        )
        self.assertEqual(ChannelRules.from_dict(rules.to_dict()), rules)

    def test_unknown_rule_field_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown channel rule field"):
            ChannelRules.from_dict(
                {"category_key": "soccer", "mystery_setting": True}
            )

    def test_candidate_rejected_below_480p(self):
        result = self.engine.evaluate_candidate(
            self.engine.default_rules("funny_animals"),
            width=640,
            height=360,
            monetization_review_status="cleared",
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any("below 480p" in error for error in result.errors))

    def test_candidate_rejected_when_duplicate_found(self):
        result = self.engine.evaluate_candidate(
            self.engine.default_rules("memes"),
            width=1280,
            height=720,
            duplicate_found=True,
            monetization_review_status="cleared",
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any("duplicate" in error.lower() for error in result.errors))

    def test_candidate_requires_monetization_review(self):
        result = self.engine.evaluate_candidate(
            self.engine.default_rules("movie_scenes"),
            width=1280,
            height=720,
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any("monetization review" in error for error in result.errors))

    def test_candidate_passes_after_review_and_no_duplicate(self):
        result = self.engine.evaluate_candidate(
            self.engine.default_rules("talk_shows"),
            width=1920,
            height=1080,
            monetization_review_status="approved",
        )
        self.assertTrue(result.accepted)
        self.assertEqual(result.errors, ())

    def test_channel_can_require_subtitles(self):
        rules = self.engine.rules_for_channel(
            "breaking_news",
            {"require_subtitles": True},
        )
        result = self.engine.evaluate_candidate(
            rules,
            width=1920,
            height=1080,
            monetization_review_status="cleared",
            subtitles_present=False,
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any("requires subtitles" in error for error in result.errors))

    def test_channel_content_format_restriction(self):
        rules = self.engine.rules_for_channel(
            "stand_up_comedy",
            {"content_format": "shorts"},
        )
        result = self.engine.evaluate_candidate(
            rules,
            width=1080,
            height=1920,
            monetization_review_status="cleared",
            content_format="long_form",
        )
        self.assertFalse(result.accepted)
        self.assertTrue(any("only permits shorts" in error for error in result.errors))


if __name__ == "__main__":
    unittest.main()
