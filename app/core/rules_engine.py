"""Channel-specific rules and common media/upload policy evaluation.

The engine is deliberately independent of the UI and database. A channel can
start from category defaults and apply validated overrides without weakening the
shared minimum-resolution or monetization-review gates.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Mapping

from app.core.channel_workspaces import CHANNEL_CATEGORY_PRESETS
from app.core.media_validation import MediaValidator


VALID_CONTENT_FORMATS = frozenset({"shorts", "long_form", "both"})
VALID_MONETIZATION_REVIEW_STATES = frozenset({"cleared", "approved"})
MINIMUM_SHORT_EDGE = 480
MAXIMUM_LANDSCAPE_WIDTH = 2560
MAXIMUM_LANDSCAPE_HEIGHT = 1440
MAXIMUM_PORTRAIT_WIDTH = 1440
MAXIMUM_PORTRAIT_HEIGHT = 2560
MAXIMUM_SQUARE_EDGE = 1440


@dataclass(frozen=True)
class ChannelRules:
    """Immutable rules configuration for one channel/category."""

    category_key: str
    content_format: str = "both"
    minimum_short_edge: int = MINIMUM_SHORT_EDGE
    maximum_landscape_width: int = MAXIMUM_LANDSCAPE_WIDTH
    maximum_landscape_height: int = MAXIMUM_LANDSCAPE_HEIGHT
    maximum_portrait_width: int = MAXIMUM_PORTRAIT_WIDTH
    maximum_portrait_height: int = MAXIMUM_PORTRAIT_HEIGHT
    maximum_square_edge: int = MAXIMUM_SQUARE_EDGE
    reject_duplicates: bool = True
    require_monetization_review: bool = True
    require_subtitles: bool = False
    scheduling_enabled: bool = True

    def __post_init__(self) -> None:
        category = str(self.category_key or "").strip().lower()
        valid_categories = {key for key, _label in CHANNEL_CATEGORY_PRESETS}
        valid_categories.add("uncategorized")
        if category not in valid_categories:
            raise ValueError(f"Unknown channel category: {self.category_key}")
        object.__setattr__(self, "category_key", category)

        if self.content_format not in VALID_CONTENT_FORMATS:
            raise ValueError(
                "content_format must be one of: shorts, long_form, both."
            )

        numeric_bounds = (
            self.minimum_short_edge,
            self.maximum_landscape_width,
            self.maximum_landscape_height,
            self.maximum_portrait_width,
            self.maximum_portrait_height,
            self.maximum_square_edge,
        )
        if any(isinstance(value, bool) or not isinstance(value, int) for value in numeric_bounds):
            raise ValueError("Resolution bounds must be integer pixel values.")
        if any(value <= 0 for value in numeric_bounds):
            raise ValueError("Resolution bounds must be positive.")
        if self.minimum_short_edge < MINIMUM_SHORT_EDGE:
            raise ValueError(
                f"minimum_short_edge cannot be below {MINIMUM_SHORT_EDGE}."
            )
        if (
            self.maximum_landscape_width < self.maximum_landscape_height
            or self.maximum_portrait_height < self.maximum_portrait_width
        ):
            raise ValueError("Resolution bounds do not match their orientation.")
        if self.maximum_square_edge < self.minimum_short_edge:
            raise ValueError("maximum_square_edge cannot be below the minimum.")

        for field_name in (
            "reject_duplicates",
            "require_monetization_review",
            "require_subtitles",
            "scheduling_enabled",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} must be a boolean.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ChannelRules":
        if not isinstance(payload, Mapping):
            raise TypeError("Channel rules payload must be a mapping.")
        allowed_fields = set(cls.__dataclass_fields__)
        unknown = set(payload) - allowed_fields
        if unknown:
            raise ValueError(f"Unknown channel rule field(s): {', '.join(sorted(unknown))}")
        return cls(**dict(payload))


@dataclass(frozen=True)
class RuleEvaluation:
    accepted: bool
    category_key: str
    messages: tuple[str, ...]

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(message for message in self.messages if message.startswith("Rejected:"))


class RulesEngine:
    """Build category defaults, apply channel overrides, and evaluate candidates."""

    def __init__(self) -> None:
        self._category_labels = dict(CHANNEL_CATEGORY_PRESETS)

    @property
    def category_keys(self) -> tuple[str, ...]:
        return tuple(self._category_labels)

    def category_label(self, category_key: str) -> str:
        key = self._normalize_category(category_key)
        return self._category_labels.get(key, "Uncategorized")

    def default_rules(self, category_key: str) -> ChannelRules:
        key = self._normalize_category(category_key)
        # Category-specific defaults can be added here without changing callers.
        # All ten channel categories currently inherit the same safe baseline.
        return ChannelRules(category_key=key)

    def rules_for_channel(
        self,
        category_key: str,
        overrides: Mapping[str, Any] | None = None,
    ) -> ChannelRules:
        rules = self.default_rules(category_key)
        if not overrides:
            return rules
        if "category_key" in overrides and self._normalize_category(
            str(overrides["category_key"])
        ) != rules.category_key:
            raise ValueError("Rule overrides cannot change the channel category.")
        normalized_overrides = dict(overrides)
        normalized_overrides.pop("category_key", None)
        return replace(rules, **normalized_overrides) if normalized_overrides else rules

    def evaluate_candidate(
        self,
        rules: ChannelRules,
        *,
        width: int,
        height: int,
        duplicate_found: bool = False,
        monetization_review_status: str | None = None,
        subtitles_present: bool = False,
        content_format: str | None = None,
    ) -> RuleEvaluation:
        messages: list[str] = []
        requested_format = content_format or rules.content_format
        if requested_format not in VALID_CONTENT_FORMATS:
            messages.append("Rejected: invalid content format.")
        elif rules.content_format != "both" and requested_format not in {
            rules.content_format,
            "both",
        }:
            messages.append(
                f"Rejected: channel only permits {rules.content_format} content."
            )

        resolution = MediaValidator.validate_resolution(width, height)
        if not resolution.accepted:
            messages.append(f"Rejected: {resolution.message}")
        else:
            messages.append(f"Accepted: {resolution.message}")

        if duplicate_found and rules.reject_duplicates:
            messages.append("Rejected: duplicate media was detected.")
        elif duplicate_found:
            messages.append("Warning: duplicate media detected; channel rule permits it.")

        review_status = str(monetization_review_status or "").strip().lower()
        if rules.require_monetization_review and review_status not in VALID_MONETIZATION_REVIEW_STATES:
            messages.append(
                "Rejected: monetization review must be cleared or explicitly approved."
            )
        if rules.require_subtitles and not subtitles_present:
            messages.append("Rejected: this channel requires subtitles.")

        errors = tuple(message for message in messages if message.startswith("Rejected:"))
        return RuleEvaluation(
            accepted=not errors,
            category_key=rules.category_key,
            messages=tuple(messages),
        )

    @staticmethod
    def _normalize_category(category_key: str) -> str:
        key = str(category_key or "").strip().lower()
        valid_categories = {category for category, _label in CHANNEL_CATEGORY_PRESETS}
        valid_categories.add("uncategorized")
        if key not in valid_categories:
            raise ValueError(f"Unknown channel category: {category_key}")
        return key
