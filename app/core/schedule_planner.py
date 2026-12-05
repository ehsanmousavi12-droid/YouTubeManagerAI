"""Timezone-aware publishing schedule helpers.

This module computes proposed publication times only. It does not publish,
modify YouTube videos, or trigger uploads by itself.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ScheduleValidationError(ValueError):
    """Raised when a requested publication window is invalid."""


class SchedulePlanner:
    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.SystemRandom()

    @staticmethod
    def _timezone(name: str) -> ZoneInfo:
        if not isinstance(name, str) or not name.strip():
            raise ScheduleValidationError("A timezone name is required.")
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError as error:
            raise ScheduleValidationError(
                f"Unknown timezone: {name}"
            ) from error

    @staticmethod
    def _validate_hour(hour: int, label: str) -> None:
        if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
            raise ScheduleValidationError(
                f"{label} must be an integer from 0 to 23."
            )

    def random_publish_time(
        self,
        publish_date: date,
        timezone_name: str,
        start_hour: int = 9,
        end_hour: int = 17,
    ) -> datetime:
        """Pick a random minute in the configured daily hour window.

        start_hour and end_hour are inclusive hour labels. If end_hour is
        earlier than start_hour, the window crosses midnight into the next day.
        The returned datetime is timezone-aware.
        """
        if isinstance(publish_date, datetime) or not isinstance(publish_date, date):
            raise ScheduleValidationError("publish_date must be a date, not datetime.")
        self._validate_hour(start_hour, "start_hour")
        self._validate_hour(end_hour, "end_hour")
        zone = self._timezone(timezone_name)

        start = datetime.combine(publish_date, time(start_hour, 0), tzinfo=zone)
        end_date = publish_date
        if end_hour < start_hour:
            end_date += timedelta(days=1)
        end = datetime.combine(end_date, time(end_hour, 59), tzinfo=zone)

        total_minutes = int((end - start).total_seconds() // 60)
        if total_minutes < 0:
            raise ScheduleValidationError("Publication window is invalid.")
        offset = self._rng.randint(0, total_minutes)
        return start + timedelta(minutes=offset)

    @staticmethod
    def validate_manual_datetime(value: datetime, timezone_name: str) -> datetime:
        """Interpret naive input in the selected timezone; preserve aware input."""
        zone = SchedulePlanner._timezone(timezone_name)
        if not isinstance(value, datetime):
            raise ScheduleValidationError("Publication time must be a datetime.")
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=zone)
        return value.astimezone(zone)
