"""Closed v2 projection of verified claims, without authenticating their source."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from fractions import Fraction
from typing import TypeAlias, cast

from roastpilot_agent.cloud_sync.eligibility import (
    EligibilityEvidence,
    Eligible,
    EvidenceGap,
    Excluded,
    ExportEvidenceError,
    ProvenOrigin,
    SourceBinding,
    Undetermined,
    evaluate_eligibility,
    validate_exact_type,
    validate_number,
    validate_utc,
)


class RoastEvent(Enum):
    """Closed event slots in chronological order."""

    BEANS_ADDED = "beans_added"
    FIRST_CRACK = "first_crack"
    BEANS_DROPPED = "beans_dropped"


class SummaryCheck(Enum):
    """Canonical summary evidence diagnostics."""

    TIMELINE = "timeline"
    BEANS_ADDED = "beans_added"
    FIRST_CRACK = "first_crack"
    BEANS_DROPPED = "beans_dropped"
    EVENT_ORDER = "event_order"
    INSTANT_RANGE = "instant_range"


class InstantProvenance(Enum):
    """Local-only label for derived event instants."""

    DERIVED_FROM_VERIFIED_ORIGIN = "derived_from_verified_origin"


@dataclass(frozen=True, slots=True)
class ObservedEvent:
    """Verified event offset claim; recorded wall time is local evidence only."""

    source: SourceBinding
    event: RoastEvent
    session_elapsed_seconds: int | float
    recorded_at_utc: datetime | None

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        validate_exact_type(self.event, RoastEvent, "event")
        validate_number(self.session_elapsed_seconds, "session_elapsed_seconds", nonnegative=True)
        if self.recorded_at_utc is not None:
            validate_utc(self.recorded_at_utc, "recorded_at_utc")


@dataclass(frozen=True, slots=True)
class VerifiedEventAbsence:
    """Positive absence claim supplied by a verifier; never a missing record."""

    source: SourceBinding
    event: RoastEvent

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        validate_exact_type(self.event, RoastEvent, "event")


ResolvedEvent: TypeAlias = ObservedEvent | VerifiedEventAbsence
EventEvidence: TypeAlias = ResolvedEvent | EvidenceGap


def _slot(item: object, event: RoastEvent, *, gap_allowed: bool) -> None:
    if gap_allowed and type(item) is EvidenceGap:
        return
    if type(item) not in (ObservedEvent, VerifiedEventAbsence):
        raise ExportEvidenceError(event.value)
    if cast(ResolvedEvent, item).event is not event:
        raise ExportEvidenceError(event.value)


@dataclass(frozen=True, slots=True)
class SessionTimeline:
    """Same-session event claims; this container does not verify provenance."""

    source: SourceBinding
    beans_added: EventEvidence
    first_crack: EventEvidence
    beans_dropped: EventEvidence

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        for event in RoastEvent:
            _slot(getattr(self, event.value), event, gap_allowed=True)


def _timeline_issues(
    source: SourceBinding, origin: ProvenOrigin, events: tuple[ResolvedEvent, ...]
) -> tuple[tuple[SummaryCheck, EvidenceGap], ...]:
    issues: list[tuple[SummaryCheck, EvidenceGap]] = []
    observed = tuple(e for e in events if type(e) is ObservedEvent)
    for event in events:
        if event.source != source:
            issues.append((SummaryCheck(event.event.value), EvidenceGap.UNBOUND))
    if any(
        a.session_elapsed_seconds > b.session_elapsed_seconds
        for i, a in enumerate(observed)
        for b in observed[i + 1 :]
    ) or (
        type(events[0]) is ObservedEvent
        and type(events[2]) is ObservedEvent
        and events[0].session_elapsed_seconds == events[2].session_elapsed_seconds
    ):
        issues.append((SummaryCheck.EVENT_ORDER, EvidenceGap.CONTRADICTED))
    try:
        for event in observed:
            _ = origin.started_at_utc + timedelta(seconds=event.session_elapsed_seconds)
    except OverflowError:
        issues.append((SummaryCheck.INSTANT_RANGE, EvidenceGap.CONTRADICTED))
    return tuple(issues)


@dataclass(frozen=True, slots=True)
class DerivedInstant:
    """Derived datetime plus local recorded UTC and explicit provenance."""

    value: datetime
    provenance: InstantProvenance
    recorded_at_utc: datetime | None

    def __post_init__(self) -> None:
        validate_utc(self.value, "value")
        validate_exact_type(self.provenance, InstantProvenance, "provenance")
        if self.recorded_at_utc is not None:
            validate_utc(self.recorded_at_utc, "recorded_at_utc")


@dataclass(frozen=True, slots=True)
class CuratedSummary:
    """Validated closed summary; supplied evidence is not authenticated here."""

    source: SourceBinding
    origin: ProvenOrigin
    beans_added: ResolvedEvent
    first_crack: ResolvedEvent
    beans_dropped: ResolvedEvent

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        validate_exact_type(self.origin, ProvenOrigin, "origin")
        if self.origin.source != self.source:
            raise ExportEvidenceError("origin")
        for event in RoastEvent:
            _slot(getattr(self, event.value), event, gap_allowed=False)
        if _timeline_issues(self.source, self.origin, self._events):
            raise ExportEvidenceError("events")

    @property
    def _events(self) -> tuple[ResolvedEvent, ...]:
        return (self.beans_added, self.first_crack, self.beans_dropped)

    def instant(self, event: RoastEvent) -> DerivedInstant | None:
        """Resolve an event from elapsed time, preserving local recorded UTC."""
        validate_exact_type(event, RoastEvent, "event")
        item: ResolvedEvent = getattr(self, event.value)
        if type(item) is VerifiedEventAbsence:
            return None
        item = cast(ObservedEvent, item)
        return DerivedInstant(
            self.origin.started_at_utc + timedelta(seconds=item.session_elapsed_seconds),
            InstantProvenance.DERIVED_FROM_VERIFIED_ORIGIN,
            item.recorded_at_utc,
        )

    @property
    def total_roast_seconds(self) -> float | None:
        """Derive duration at source precision without presentation rounding."""
        if (
            type(self.beans_added) is VerifiedEventAbsence
            or type(self.beans_dropped) is VerifiedEventAbsence
        ):
            return None
        return float(
            Fraction(repr(cast(ObservedEvent, self.beans_dropped).session_elapsed_seconds))
            - Fraction(repr(cast(ObservedEvent, self.beans_added).session_elapsed_seconds))
        )

    @property
    def development_time_percent(self) -> float | None:
        """Derive development from original offsets with one float conversion."""
        if (
            type(self.beans_added) is VerifiedEventAbsence
            or type(self.first_crack) is VerifiedEventAbsence
            or type(self.beans_dropped) is VerifiedEventAbsence
        ):
            return None
        added, crack, dropped = (
            Fraction(repr(cast(ObservedEvent, e).session_elapsed_seconds))
            for e in (self.beans_added, self.first_crack, self.beans_dropped)
        )
        return float((dropped - crack) / (dropped - added) * 100)

    def to_payload(self) -> dict[str, object]:
        """Return fresh public v2 data with canonical omissions and no identifiers."""
        measurements: dict[str, object] = {}
        for event in (RoastEvent.FIRST_CRACK, RoastEvent.BEANS_ADDED, RoastEvent.BEANS_DROPPED):
            instant = self.instant(event)
            measurements[f"{event.value}_at_utc"] = (
                None if instant is None else instant.value.isoformat().replace("+00:00", "Z")
            )
        measurements["total_roast_seconds"] = self.total_roast_seconds
        measurements["development_time_percent"] = self.development_time_percent
        return {
            "curated_version": 2,
            "started_at_utc": self.origin.started_at_utc.isoformat().replace("+00:00", "Z"),
            "unavailable": [key for key, value in measurements.items() if value is None],
            **{key: value for key, value in measurements.items() if value is not None},
        }


@dataclass(frozen=True, slots=True)
class SummaryNotEligible:
    """An eligibility decision prevents public projection."""

    decision: Excluded | Undetermined

    def __post_init__(self) -> None:
        if type(self.decision) not in (Excluded, Undetermined):
            raise ExportEvidenceError("decision")


@dataclass(frozen=True, slots=True)
class SummaryBlocked:
    """Well-typed evidence is insufficient to derive a summary."""

    issues: tuple[tuple[SummaryCheck, EvidenceGap], ...]

    def __post_init__(self) -> None:
        validate_exact_type(self.issues, tuple, "issues")
        for issue in self.issues:
            validate_exact_type(issue, tuple, "issues")
            if len(issue) != 2:
                raise ExportEvidenceError("issues")
            validate_exact_type(issue[0], SummaryCheck, "issues")
            validate_exact_type(issue[1], EvidenceGap, "issues")
        if not self.issues or tuple(i[0] for i in self.issues) != tuple(
            e for e in SummaryCheck if any(i[0] is e for i in self.issues)
        ):
            raise ExportEvidenceError("issues")


@dataclass(frozen=True, slots=True)
class SummaryReady:
    """Verified claim projection ready for a later delivery adapter."""

    summary: CuratedSummary

    def __post_init__(self) -> None:
        validate_exact_type(self.summary, CuratedSummary, "summary")


def project_summary(
    evidence: EligibilityEvidence, timeline: SessionTimeline | EvidenceGap
) -> SummaryNotEligible | SummaryBlocked | SummaryReady:
    """Evaluate eligibility independently and project only resolved event claims."""
    decision = evaluate_eligibility(evidence)
    if type(decision) is not Eligible:
        return SummaryNotEligible(cast(Excluded | Undetermined, decision))
    if type(timeline) is EvidenceGap:
        return SummaryBlocked(((SummaryCheck.TIMELINE, timeline),))
    validate_exact_type(timeline, SessionTimeline, "timeline")
    timeline = cast(SessionTimeline, timeline)
    issues: list[tuple[SummaryCheck, EvidenceGap]] = []
    if timeline.source != decision.source:
        issues.append((SummaryCheck.TIMELINE, EvidenceGap.UNBOUND))
    events: list[ResolvedEvent] = []
    for event in RoastEvent:
        item: EventEvidence = getattr(timeline, event.value)
        if type(item) is EvidenceGap:
            issues.append((SummaryCheck(event.value), item))
        else:
            events.append(cast(ResolvedEvent, item))
    if issues:
        return SummaryBlocked(tuple(issues))
    problems = _timeline_issues(decision.source, decision.origin, tuple(events))
    if problems:
        return SummaryBlocked(problems)
    return SummaryReady(CuratedSummary(decision.source, decision.origin, *events))
