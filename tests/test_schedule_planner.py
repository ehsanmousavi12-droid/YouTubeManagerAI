"""Unit tests for timezone-aware scheduling helpers."""
import unittest
from datetime import date, datetime, timedelta

from app.core.schedule_planner import SchedulePlanner, ScheduleValidationError


class FixedRandom:
    def __init__(self, value):
        self.value = value

    def randint(self, low, high):
        self.bounds = (low, high)
        return self.value


class SchedulePlannerTests(unittest.TestCase):
    def test_random_time_is_timezone_aware_and_inside_window(self):
        planner = SchedulePlanner(FixedRandom(30))
        result = planner.random_publish_time(
            date(2026, 12, 8), "Europe/Berlin", 9, 17
        )
        self.assertEqual(result.tzinfo.key, "Europe/Berlin")
        self.assertEqual(result, datetime(2026, 12, 8, 9, 30, tzinfo=result.tzinfo))

    def test_cross_midnight_window_rolls_to_next_date(self):
        planner = SchedulePlanner(FixedRandom(120))
        result = planner.random_publish_time(
            date(2026, 12, 8), "UTC", 22, 2
        )
        self.assertEqual(result.date(), date(2026, 12, 9))
        self.assertEqual(result.hour, 0)
        self.assertEqual(result.minute, 0)

    def test_end_of_window_is_inclusive(self):
        rng = FixedRandom(8 * 60 + 59)
        planner = SchedulePlanner(rng)
        result = planner.random_publish_time(date(2026, 12, 8), "UTC", 9, 17)
        self.assertEqual(result.hour, 17)
        self.assertEqual(result.minute, 59)

    def test_invalid_hour_rejected(self):
        with self.assertRaises(ScheduleValidationError):
            SchedulePlanner().random_publish_time(
                date(2026, 12, 8), "UTC", 24, 17
            )

    def test_unknown_timezone_rejected(self):
        with self.assertRaises(ScheduleValidationError):
            SchedulePlanner().random_publish_time(
                date(2026, 12, 8), "Unknown/Zone", 9, 17
            )

    def test_manual_naive_datetime_gets_selected_timezone(self):
        result = SchedulePlanner.validate_manual_datetime(
            datetime(2026, 12, 8, 12, 30), "Europe/Berlin"
        )
        self.assertEqual(result.tzinfo.key, "Europe/Berlin")

    def test_manual_aware_datetime_converts_timezone(self):
        source = datetime(2026, 12, 8, 12, 30, tzinfo=__import__("datetime").timezone.utc)
        result = SchedulePlanner.validate_manual_datetime(source, "Europe/Berlin")
        self.assertEqual(result.hour, 13)
        self.assertEqual(result.tzinfo.key, "Europe/Berlin")


if __name__ == "__main__":
    unittest.main()
