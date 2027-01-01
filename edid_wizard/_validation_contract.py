"""Shared contracts for multi-issue validation, nominal matching, and FRL diagnostics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

ValidationTier = Literal[
    "structural_integrity",
    "hardware_safety",
    "trial_confirmable",
    "spec_profile",
    "advisory",
]
ValidationScope = Literal["draft", "export", "activation", "trial", "recovery"]
FrlFailureReason = Literal[
    "ok",
    "unsupported_rate",
    "invalid_geometry",
    "audio_blanking_shortfall",
    "line_capacity_exceeded",
    "metering_overflow",
    "slice_geometry_invalid",
]

NOMINAL_RATE_TOLERANCE_HZ: float = 0.5
NOMINAL_H_RATE_TOLERANCE_KHZ: float = 0.5

HARD_BLOCK_CODES: frozenset[str] = frozenset({
    "display_identity_mismatch",
    "edid_interface_type_mismatch",
    "edid_version_mismatch",
    "no_usable_video_modes",
})


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Structured diagnostic emitted by validation, capability, and observation checks."""

    code: str
    tier: ValidationTier
    scope: ValidationScope
    message: str
    location: str = ""
    remediation: str = ""
    confirmable_for_trial: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "tier": self.tier,
            "scope": self.scope,
            "message": self.message,
            "location": self.location,
            "remediation": self.remediation,
            "confirmable_for_trial": self.confirmable_for_trial,
        }


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Collected validation issues grouped by enforcement tier."""

    scope: ValidationScope
    issues: tuple[ValidationIssue, ...] = ()

    @property
    def blocking(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue for issue in self.issues if issue.tier in ("structural_integrity", "hardware_safety")
        )

    @property
    def trial_confirmable(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue
            for issue in self.issues
            if issue.tier == "trial_confirmable" or issue.confirmable_for_trial
        )

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue for issue in self.issues if issue.tier in ("spec_profile", "advisory")
        )

    @property
    def ok(self) -> bool:
        return not self.blocking and not self.trial_confirmable

    @property
    def ok_for_supervised_trial(self) -> bool:
        return not self.blocking

    @property
    def hard_blocking(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue
            for issue in self.issues
            if issue.tier == "structural_integrity" or issue.code in HARD_BLOCK_CODES
        )

    @property
    def experimental_overrides(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue
            for issue in self.issues
            if issue.tier in ("hardware_safety", "trial_confirmable") and issue.code not in HARD_BLOCK_CODES
        )

    @property
    def ok_for_experimental(self) -> bool:
        return not self.hard_blocking

    def to_dict(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "ok": self.ok,
            "ok_for_supervised_trial": self.ok_for_supervised_trial,
            "ok_for_experimental": self.ok_for_experimental,
            "issues": [issue.to_dict() for issue in self.issues],
            "blocking": [issue.to_dict() for issue in self.blocking],
            "hard_blocking": [issue.to_dict() for issue in self.hard_blocking],
            "trial_confirmable": [issue.to_dict() for issue in self.trial_confirmable],
            "experimental_overrides": [issue.to_dict() for issue in self.experimental_overrides],
            "warnings": [issue.to_dict() for issue in self.warnings],
        }


@dataclass(frozen=True, slots=True)
class FrlFitResult:
    """Detailed outcome for an HDMI FRL uncompressed or DSC line-budget check."""

    fits: bool
    reason: FrlFailureReason
    frl: int
    only_420: bool = False
    bpc: int = 8
    blank_tribytes: int = 0
    required_blank_tribytes: int = 0
    used_tribytes: int = 0
    available_tribytes: int = 0
    borrow_tribytes: int = 0
    audio_hz: int = 0
    audio_packets: int = 0
    detail: str = ""
    remediation: str = ""


def nominal_hz_rounded(rate_hz: float) -> int:
    """Round refresh rate to the nearest integer using Linux DRM half-up rounding."""
    return math.floor(rate_hz + 0.5)


def rate_within_integer_bounds(
    floor_hz: float,
    ceiling_hz: float,
    min_v_hz: float,
    max_v_hz: float,
    *,
    tolerance_hz: float = NOMINAL_RATE_TOLERANCE_HZ,
) -> bool:
    """Return True when floor/ceiling Hz round into integer range bounds (half-up at 0.5)."""
    if tolerance_hz > 0:
        return floor_hz >= (min_v_hz - tolerance_hz) and ceiling_hz < (max_v_hz + tolerance_hz)
    return floor_hz >= min_v_hz and ceiling_hz <= max_v_hz


def h_rate_within_integer_bounds(
    h_rate_khz: float,
    min_h_khz: float,
    max_h_khz: float,
    *,
    tolerance_khz: float = NOMINAL_H_RATE_TOLERANCE_KHZ,
) -> bool:
    """Return True when horizontal scan rate lies within integer range bounds plus tolerance."""
    return h_rate_khz >= (min_h_khz - tolerance_khz) and h_rate_khz <= (max_h_khz + tolerance_khz)
