"""Pure export claims supplied by a later verifier; these types authenticate nothing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from math import isfinite
from typing import TypeAlias, cast


class ExportEvidenceError(ValueError):
    """Malformed evidence, diagnosed by field name without its private value."""


def validate_exact_type(value: object, expected: type, field: str) -> None:
    """Reject subclasses and coercion with field-only diagnostics."""
    if type(value) is not expected:
        raise ExportEvidenceError(field)


def _run(value: object) -> None:
    validate_exact_type(value, str, "run_key")
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", str(value)) is None:
        raise ExportEvidenceError("run_key")


def cloud_run_key(local_run_id: str) -> str:
    """Insert Cloud UUID separators into an exact lowercase local identifier."""
    validate_exact_type(local_run_id, str, "local_run_id")
    if re.fullmatch(r"[0-9a-f]{32}", local_run_id) is None:
        raise ExportEvidenceError("local_run_id")
    return "-".join(
        (
            local_run_id[:8],
            local_run_id[8:12],
            local_run_id[12:16],
            local_run_id[16:20],
            local_run_id[20:],
        )
    )


def validate_number(value: object, field: str, *, nonnegative: bool = False) -> None:
    """Validate finite exact numbers without coercing stored evidence."""
    if type(value) not in (int, float):
        raise ExportEvidenceError(field)
    numeric = cast(int | float, value)
    try:
        finite = isfinite(float(numeric))
    except OverflowError:
        raise ExportEvidenceError(field) from None
    if not finite or (nonnegative and numeric < 0):
        raise ExportEvidenceError(field)


def validate_utc(value: object, field: str) -> None:
    """Require an adapter-normalised exact UTC datetime."""
    validate_exact_type(value, datetime, field)
    if cast(datetime, value).tzinfo is not UTC:
        raise ExportEvidenceError(field)


class EvidenceGap(Enum):
    """Absent, unbound, contradicted or present-but-invalid evidence."""

    MISSING = "missing"
    UNBOUND = "unbound"
    CONTRADICTED = "contradicted"
    INVALID = "invalid"


class RunPurpose(Enum):
    """Explicit purpose recorded for the run."""

    NORMAL = "normal"
    CHARACTERISATION = "characterisation"
    DRY_TEST = "dry"


class ExcludedOutcome(Enum):
    """Known disqualifying completion outcomes."""

    ABORTED = "aborted"
    FAULTED = "faulted"


class ExclusionReason(Enum):
    """Canonical ordering of known exclusions."""

    MARKED_TEST_RUN = "marked"
    NON_NORMAL_PURPOSE = "purpose"
    ABORTED = "aborted"
    FAULTED = "faulted"


class EligibilityCheck(Enum):
    """Canonical ordering of required evidence checks."""

    BINDING = "binding"
    ENROLMENT = "enrolment"
    PURPOSE = "purpose"
    MARKER = "marker"
    OUTCOME = "outcome"
    ORIGIN = "origin"


@dataclass(frozen=True, slots=True)
class SourceBinding:
    """Claim of a verified run/session association; not authentication."""

    run_key: str
    session_key: str

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.session_key, str, "session_key")
        if not self.session_key or self.session_key.strip() != self.session_key:
            raise ExportEvidenceError("session_key")


@dataclass(frozen=True, slots=True)
class StartEnrolment:
    """Claim of enrolment recorded at start, without inventing a clock."""

    run_key: str

    def __post_init__(self) -> None:
        _run(self.run_key)


@dataclass(frozen=True, slots=True)
class PurposeEvidence:
    """Claim of explicitly verified purpose."""

    run_key: str
    purpose: RunPurpose

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.purpose, RunPurpose, "purpose")


@dataclass(frozen=True, slots=True)
class MarkerEvidence:
    """Claim of an explicitly recorded marker, never an inferred null."""

    run_key: str
    marked: bool

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.marked, bool, "marked")


@dataclass(frozen=True, slots=True)
class OutcomeEvidence:
    """Claim of completion and canonical known exclusions."""

    run_key: str
    completed: bool
    exclusions: tuple[ExcludedOutcome, ...]

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.completed, bool, "completed")
        validate_exact_type(self.exclusions, tuple, "exclusions")
        for exclusion in self.exclusions:
            validate_exact_type(exclusion, ExcludedOutcome, "exclusions")
        if self.exclusions != tuple(e for e in ExcludedOutcome if e in self.exclusions):
            raise ExportEvidenceError("exclusions")


@dataclass(frozen=True, slots=True)
class ProvenOrigin:
    """Verified session elapsed zero claim; a clock pair alone is insufficient."""

    source: SourceBinding
    started_at_utc: datetime

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        validate_utc(self.started_at_utc, "started_at_utc")


@dataclass(frozen=True, slots=True)
class EligibilityEvidence:
    """Closed eligibility inputs asserted by a later independent verifier."""

    run_key: str
    binding: SourceBinding | EvidenceGap
    enrolment: StartEnrolment | EvidenceGap
    purpose: PurposeEvidence | EvidenceGap
    marker: MarkerEvidence | EvidenceGap
    outcome: OutcomeEvidence | EvidenceGap
    origin: ProvenOrigin | EvidenceGap

    def __post_init__(self) -> None:
        _run(self.run_key)
        for field, expected in (
            ("binding", SourceBinding),
            ("enrolment", StartEnrolment),
            ("purpose", PurposeEvidence),
            ("marker", MarkerEvidence),
            ("outcome", OutcomeEvidence),
            ("origin", ProvenOrigin),
        ):
            if type(getattr(self, field)) not in (expected, EvidenceGap):
                raise ExportEvidenceError(field)


@dataclass(frozen=True, slots=True)
class Eligible:
    """All eligibility claims passed; no source authentication is implied."""

    source: SourceBinding
    origin: ProvenOrigin

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        validate_exact_type(self.origin, ProvenOrigin, "origin")
        if self.origin.source != self.source:
            raise ExportEvidenceError("origin")


@dataclass(frozen=True, slots=True)
class Excluded:
    """Known bound exclusions in canonical order."""

    run_key: str
    reasons: tuple[ExclusionReason, ...]

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.reasons, tuple, "reasons")
        for reason in self.reasons:
            validate_exact_type(reason, ExclusionReason, "reasons")
        if not self.reasons or self.reasons != tuple(
            e for e in ExclusionReason if e in self.reasons
        ):
            raise ExportEvidenceError("reasons")


@dataclass(frozen=True, slots=True)
class Undetermined:
    """Missing proof, distinct from a known exclusion."""

    run_key: str
    issues: tuple[tuple[EligibilityCheck, EvidenceGap], ...]

    def __post_init__(self) -> None:
        _run(self.run_key)
        validate_exact_type(self.issues, tuple, "issues")
        for issue in self.issues:
            validate_exact_type(issue, tuple, "issues")
            if len(issue) != 2:
                raise ExportEvidenceError("issues")
            validate_exact_type(issue[0], EligibilityCheck, "issues")
            validate_exact_type(issue[1], EvidenceGap, "issues")
        if not self.issues or tuple(i[0] for i in self.issues) != tuple(
            e for e in EligibilityCheck if any(i[0] is e for i in self.issues)
        ):
            raise ExportEvidenceError("issues")


EligibilityDecision: TypeAlias = Eligible | Excluded | Undetermined


def evaluate_eligibility(evidence: EligibilityEvidence) -> EligibilityDecision:
    """Fail closed on incomplete claims, retaining bound known exclusions."""
    validate_exact_type(evidence, EligibilityEvidence, "evidence")
    issues: list[tuple[EligibilityCheck, EvidenceGap]] = []
    reasons: set[ExclusionReason] = set()
    for check in EligibilityCheck:
        item = getattr(evidence, check.value)
        if type(item) is EvidenceGap:
            issues.append((check, item))
            continue
        if check is EligibilityCheck.ORIGIN:
            bound = (
                type(evidence.binding) is SourceBinding
                and evidence.binding.run_key == evidence.run_key
                and item.source == evidence.binding
            )
        else:
            bound = item.run_key == evidence.run_key
        if not bound:
            issues.append((check, EvidenceGap.UNBOUND))
            continue
        if check is EligibilityCheck.PURPOSE and item.purpose is not RunPurpose.NORMAL:
            reasons.add(ExclusionReason.NON_NORMAL_PURPOSE)
        if check is EligibilityCheck.MARKER and item.marked:
            reasons.add(ExclusionReason.MARKED_TEST_RUN)
        if check is EligibilityCheck.OUTCOME:
            reasons.update(ExclusionReason(e.value) for e in item.exclusions)
            if not item.completed and not item.exclusions:
                issues.append((check, EvidenceGap.MISSING))
    if reasons:
        return Excluded(evidence.run_key, tuple(e for e in ExclusionReason if e in reasons))
    if issues:
        return Undetermined(evidence.run_key, tuple(issues))
    assert type(evidence.binding) is SourceBinding
    assert type(evidence.origin) is ProvenOrigin
    return Eligible(evidence.binding, evidence.origin)
