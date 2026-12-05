"""Offline pre-upload monetization risk checklist.

The report is heuristic and informational. It cannot determine copyright status,
YouTube policy outcomes, or guarantee monetization eligibility.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RiskFinding:
    key: str
    level: RiskLevel
    message: str
    recommendation: str


@dataclass(frozen=True)
class MonetizationRiskReport:
    overall_level: RiskLevel
    findings: tuple[RiskFinding, ...]
    disclaimer: str = (
        "This offline heuristic is not a legal opinion or YouTube decision. "
        "It cannot guarantee monetization eligibility or detect every copyright issue."
    )


class MonetizationRiskChecker:
    def evaluate(
        self,
        *,
        title: str,
        description: str = "",
        footage_source: str = "unknown",
        has_transformative_commentary: bool = False,
        music_rights_confirmed: bool = False,
        reused_content: bool = False,
        synthetic_media_disclosure_needed: bool = False,
        known_policy_sensitive_topic: bool = False,
    ) -> MonetizationRiskReport:
        findings: list[RiskFinding] = []

        if reused_content or footage_source in {"third_party", "reused"}:
            findings.append(RiskFinding(
                key="reused_footage",
                level=RiskLevel.HIGH if not has_transformative_commentary else RiskLevel.MEDIUM,
                message="The video uses third-party or reused footage.",
                recommendation=(
                    "Verify permission/license and add substantial original "
                    "commentary, analysis, or creative contribution where appropriate."
                ),
            ))
        elif footage_source == "original":
            findings.append(RiskFinding(
                key="footage_origin",
                level=RiskLevel.LOW,
                message="Footage is declared as original.",
                recommendation="Keep source project files and evidence of ownership.",
            ))
        else:
            findings.append(RiskFinding(
                key="footage_origin_unknown",
                level=RiskLevel.UNKNOWN,
                message="Footage ownership/source has not been declared.",
                recommendation="Document the source and verify usage rights before publishing.",
            ))

        if not music_rights_confirmed:
            findings.append(RiskFinding(
                key="music_rights",
                level=RiskLevel.MEDIUM,
                message="Music licensing/usage rights are not confirmed.",
                recommendation="Use original, properly licensed, or platform-cleared audio and retain proof.",
            ))
        else:
            findings.append(RiskFinding(
                key="music_rights_confirmed",
                level=RiskLevel.LOW,
                message="Music rights are declared as confirmed.",
                recommendation="Retain the license or rights documentation.",
            ))

        if synthetic_media_disclosure_needed:
            findings.append(RiskFinding(
                key="synthetic_media_disclosure",
                level=RiskLevel.MEDIUM,
                message="The content may require an altered or synthetic media disclosure.",
                recommendation="Review current YouTube disclosure requirements and set the disclosure accurately.",
            ))

        if known_policy_sensitive_topic:
            findings.append(RiskFinding(
                key="policy_sensitive_topic",
                level=RiskLevel.MEDIUM,
                message="The topic was marked as policy-sensitive.",
                recommendation="Review advertiser-friendly content guidance and contextualize the material.",
            ))

        if not title.strip():
            findings.append(RiskFinding(
                key="missing_title",
                level=RiskLevel.MEDIUM,
                message="A video title is missing.",
                recommendation="Add a clear, accurate title that does not mislead viewers.",
            ))

        levels = {finding.level for finding in findings}
        if RiskLevel.HIGH in levels:
            overall = RiskLevel.HIGH
        elif RiskLevel.UNKNOWN in levels:
            overall = RiskLevel.UNKNOWN
        elif RiskLevel.MEDIUM in levels:
            overall = RiskLevel.MEDIUM
        else:
            overall = RiskLevel.LOW

        return MonetizationRiskReport(
            overall_level=overall,
            findings=tuple(findings),
        )
