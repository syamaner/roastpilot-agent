"""Synthetic truth tables for the closed derived-time v2 summary."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any, cast

import pytest
from test_cloud_sync_eligibility import (
    ORIGIN,
    OTHER,
    RUN,
    SOURCE,
    assert_closed_imports,
    make_evidence,
)

from roastpilot_agent.cloud_sync.curated_summary import (
    CuratedSummary,
    DerivedInstant,
    InstantProvenance,
    ObservedEvent,
    RoastEvent,
    SessionTimeline,
    SummaryBlocked,
    SummaryCheck,
    SummaryNotEligible,
    SummaryReady,
    VerifiedEventAbsence,
    project_summary,
)
from roastpilot_agent.cloud_sync.eligibility import (
    EvidenceGap,
    Excluded,
    ExportEvidenceError,
    MarkerEvidence,
    ProvenOrigin,
    SourceBinding,
    Undetermined,
    evaluate_eligibility,
)

ORDER = (
    "first_crack_at_utc",
    "beans_added_at_utc",
    "beans_dropped_at_utc",
    "total_roast_seconds",
    "development_time_percent",
)


def timeline(
    offsets: tuple[int | float, int | float, int | float] = (6, 16, 26),
) -> SessionTimeline:
    """Construct synthetic independently verified same-session event claims."""
    return SessionTimeline(
        SOURCE,
        *(
            ObservedEvent(SOURCE, event, offset, None)
            for event, offset in zip(RoastEvent, offsets, strict=True)
        ),
    )


def ready(value: SessionTimeline | None = None) -> CuratedSummary:
    """Require a successful independent summary projection."""
    result = project_summary(make_evidence(), timeline() if value is None else value)
    assert type(result) is SummaryReady
    return result.summary


def test_reference_timeline() -> None:
    assert ready().to_payload() == {
        "curated_version": 2,
        "started_at_utc": "2026-01-01T10:00:00Z",
        "unavailable": [],
        "beans_added_at_utc": "2026-01-01T10:00:06Z",
        "first_crack_at_utc": "2026-01-01T10:00:16Z",
        "beans_dropped_at_utc": "2026-01-01T10:00:26Z",
        "total_roast_seconds": 20.0,
        "development_time_percent": 50.0,
    }


@pytest.mark.parametrize("recorded", ((76, 86), (16, 86)))
def test_wall_clock_step_does_not_change_payload(recorded: tuple[int, int]) -> None:
    value = timeline()
    crack = cast(ObservedEvent, value.first_crack)
    drop = cast(ObservedEvent, value.beans_dropped)
    changed = replace(
        value,
        first_crack=replace(
            crack, recorded_at_utc=ORIGIN.started_at_utc + timedelta(seconds=recorded[0])
        ),
        beans_dropped=replace(
            drop, recorded_at_utc=ORIGIN.started_at_utc + timedelta(seconds=recorded[1])
        ),
    )
    summary = ready(changed)
    assert summary.to_payload() == ready().to_payload()
    instant = summary.instant(RoastEvent.FIRST_CRACK)
    assert instant is not None
    assert instant.recorded_at_utc == ORIGIN.started_at_utc + timedelta(seconds=recorded[0])


@pytest.mark.parametrize("gap", tuple(EvidenceGap))
def test_origin_gap_blocks_summary(gap: EvidenceGap) -> None:
    result = project_summary(replace(make_evidence(), origin=gap), timeline())
    assert type(result) is SummaryNotEligible
    assert type(result.decision) is Undetermined


def test_derived_label_is_local_only() -> None:
    summary = ready()
    instant = summary.instant(RoastEvent.BEANS_ADDED)
    assert instant is not None
    assert instant.provenance is InstantProvenance.DERIVED_FROM_VERIFIED_ORIGIN
    assert "derived" not in repr(summary.to_payload())
    assert "provenance" not in summary.to_payload()


def assert_sql_grammar(payload: dict[str, object]) -> None:
    """Independent SQL v2 grammar copy: closed keys, omissions and UTC stamps."""
    assert type(payload["curated_version"]) is int and payload["curated_version"] == 2
    assert set(payload) <= {"curated_version", "started_at_utc", "unavailable", *ORDER}
    unavailable = payload["unavailable"]
    assert type(unavailable) is list
    assert unavailable == [key for key in ORDER if key in unavailable]
    for key in ("started_at_utc", *ORDER):
        if key in unavailable:
            assert key not in payload
        else:
            assert key in payload and payload[key] is not None
            if key.endswith("_utc"):
                value = payload[key]
                assert type(value) is str
                assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value)
            else:
                assert type(payload[key]) in (int, float)


@pytest.mark.parametrize("present", tuple(product((False, True), repeat=3)))
def test_verified_absence_truth_table(present: tuple[bool, bool, bool]) -> None:
    events = tuple(
        ObservedEvent(SOURCE, event, offset, None)
        if exists
        else VerifiedEventAbsence(SOURCE, event)
        for event, offset, exists in zip(RoastEvent, (6, 16, 26), present, strict=True)
    )
    summary = ready(SessionTimeline(SOURCE, *events))
    expected_missing = {
        f"{event.value}_at_utc"
        for event, exists in zip(RoastEvent, present, strict=True)
        if not exists
    }
    if not (present[0] and present[2]):
        expected_missing.add("total_roast_seconds")
    if not all(present):
        expected_missing.add("development_time_percent")
    payload = summary.to_payload()
    assert payload["unavailable"] == [key for key in ORDER if key in expected_missing]
    assert set(payload) == {
        "curated_version",
        "started_at_utc",
        "unavailable",
        *(key for key in ORDER if key not in expected_missing),
    }
    assert_sql_grammar(payload)


@pytest.mark.parametrize("present", tuple(product((False, True), repeat=3)))
def test_payload_matches_closed_grammar(present: tuple[bool, bool, bool]) -> None:
    events = tuple(
        ObservedEvent(SOURCE, event, offset, None)
        if exists
        else VerifiedEventAbsence(SOURCE, event)
        for event, offset, exists in zip(RoastEvent, (6, 16, 26), present, strict=True)
    )
    assert_sql_grammar(ready(SessionTimeline(SOURCE, *events)).to_payload())


@pytest.mark.parametrize("event", tuple(RoastEvent))
@pytest.mark.parametrize("gap", tuple(EvidenceGap))
def test_event_gap_never_becomes_unavailable(event: RoastEvent, gap: EvidenceGap) -> None:
    assert project_summary(
        make_evidence(), replace(timeline(), **{event.value: gap})
    ) == SummaryBlocked(((SummaryCheck(event.value), gap),))


@pytest.mark.parametrize("gap", tuple(EvidenceGap))
def test_timeline_gap(gap: EvidenceGap) -> None:
    assert project_summary(make_evidence(), gap) == SummaryBlocked(((SummaryCheck.TIMELINE, gap),))


@pytest.mark.parametrize(
    "foreign", (SourceBinding(OTHER, SOURCE.session_key), SourceBinding(RUN, "other-session"))
)
@pytest.mark.parametrize("slot", ("timeline", *(e.value for e in RoastEvent)))
@pytest.mark.parametrize("absent", (False, True))
def test_timeline_and_event_source_must_match(
    foreign: SourceBinding, slot: str, absent: bool
) -> None:
    value = timeline()
    if slot == "timeline":
        value = replace(value, source=foreign)
    else:
        event = RoastEvent(slot)
        item = (
            VerifiedEventAbsence(foreign, event)
            if absent
            else ObservedEvent(foreign, event, 16, None)
        )
        value = replace(value, **{slot: item})
    result = project_summary(make_evidence(), value)
    assert type(result) is SummaryBlocked
    assert (SummaryCheck(slot), EvidenceGap.UNBOUND) in result.issues


@pytest.mark.parametrize("offsets", ((16, 6, 26), (6, 26, 16), (6, 6, 6), (26, 16, 6)))
def test_contradictory_order_blocks(offsets: tuple[int, int, int]) -> None:
    assert project_summary(make_evidence(), timeline(offsets)) == SummaryBlocked(
        ((SummaryCheck.EVENT_ORDER, EvidenceGap.CONTRADICTED),)
    )


@pytest.mark.parametrize(
    ("absent", "offsets"),
    (
        (RoastEvent.FIRST_CRACK, (26, 16, 6)),
        (RoastEvent.FIRST_CRACK, (6, 16, 6)),
        (RoastEvent.BEANS_DROPPED, (16, 6, 26)),
        (RoastEvent.BEANS_ADDED, (6, 26, 16)),
    ),
    ids=(
        "no-crack-reversed",
        "no-crack-equal",
        "no-drop-crack-before-added",
        "no-added-drop-before-crack",
    ),
)
def test_contradictory_order_with_verified_absence_blocks(
    absent: RoastEvent, offsets: tuple[int, int, int]
) -> None:
    value = replace(timeline(offsets), **{absent.value: VerifiedEventAbsence(SOURCE, absent)})
    assert project_summary(make_evidence(), value) == SummaryBlocked(
        ((SummaryCheck.EVENT_ORDER, EvidenceGap.CONTRADICTED),)
    )


@pytest.mark.parametrize(("crack", "percent"), ((6, 100.0), (26, 0.0)))
def test_equal_crack_boundaries_allowed(crack: int, percent: float) -> None:
    assert ready(timeline((6, crack, 26))).development_time_percent == percent


@pytest.mark.parametrize(
    "offset", (True, float("nan"), float("inf"), -float("inf"), -1, 10**400, "1", None)
)
def test_offset_types_and_overflow(offset: Any) -> None:
    with pytest.raises(ExportEvidenceError, match="^session_elapsed_seconds$"):
        ObservedEvent(SOURCE, RoastEvent.BEANS_ADDED, offset, None)


def test_datetime_overflow_blocks() -> None:
    evidence = replace(
        make_evidence(), origin=ProvenOrigin(SOURCE, datetime.max.replace(tzinfo=UTC))
    )
    assert project_summary(evidence, timeline()) == SummaryBlocked(
        ((SummaryCheck.INSTANT_RANGE, EvidenceGap.CONTRADICTED),)
    )
    assert project_summary(make_evidence(), timeline((0, 1, 1e300))) == SummaryBlocked(
        ((SummaryCheck.INSTANT_RANGE, EvidenceGap.CONTRADICTED),)
    )


@pytest.mark.parametrize(
    ("added", "crack", "drop", "total", "development"),
    ((6.1, 16.1, 26.1, 20.0, 50.0), (0.1, 0.2, 0.3, 0.2, 50.0)),
)
def test_fractional_arithmetic(
    added: float, crack: float, drop: float, total: float, development: float
) -> None:
    assert 0.3 - 0.1 != 0.2  # Genuine mutation killer, independent of 26.1 - 6.1.
    summary = ready(timeline((added, crack, drop)))
    assert summary.total_roast_seconds == total
    assert summary.development_time_percent == development


def test_subsecond_and_rollover() -> None:
    summary = ready(timeline((0.1234567, 60.25, 86400.5)))
    instant = summary.instant(RoastEvent.BEANS_ADDED)
    assert instant is not None and instant.value.microsecond == 123457
    assert cast(ObservedEvent, summary.beans_added).session_elapsed_seconds == 0.1234567
    assert summary.to_payload()["beans_dropped_at_utc"] == "2026-01-02T10:00:00.500000Z"


@pytest.mark.parametrize(
    "change",
    [
        {"source": None},
        {"origin": None},
        {"source": SourceBinding(OTHER, "foreign")},
        {"beans_added": EvidenceGap.MISSING},
        {"first_crack": None},
        {"first_crack": ObservedEvent(SOURCE, RoastEvent.BEANS_ADDED, 16, None)},
        {"first_crack": ObservedEvent(SOURCE, RoastEvent.FIRST_CRACK, 0, None)},
        {
            "beans_dropped": ObservedEvent(
                SourceBinding(OTHER, "foreign"), RoastEvent.BEANS_DROPPED, 26, None
            )
        },
    ],
)
def test_direct_summary_construction_validates(change: dict[str, Any]) -> None:
    with pytest.raises(ExportEvidenceError):
        replace(ready(), **change)


@pytest.mark.parametrize(
    "foreign",
    (SourceBinding(OTHER, SOURCE.session_key), SourceBinding(RUN, "other-session")),
    ids=("different-run", "different-session"),
)
def test_direct_summary_rejects_foreign_origin(foreign: SourceBinding) -> None:
    summary = ready()
    with pytest.raises(ExportEvidenceError, match="^origin$"):
        CuratedSummary(
            summary.source,
            ProvenOrigin(foreign, summary.origin.started_at_utc),
            summary.beans_added,
            summary.first_crack,
            summary.beans_dropped,
        )


@pytest.mark.parametrize("slot", tuple(RoastEvent))
@pytest.mark.parametrize("kind", ("observed", "absence", "none"))
def test_direct_timeline_rejects_wrong_slot(slot: RoastEvent, kind: str) -> None:
    wrong_event = (
        RoastEvent.FIRST_CRACK if slot is RoastEvent.BEANS_ADDED else RoastEvent.BEANS_ADDED
    )
    item = (
        ObservedEvent(SOURCE, wrong_event, 16, None)
        if kind == "observed"
        else VerifiedEventAbsence(SOURCE, wrong_event)
        if kind == "absence"
        else None
    )
    values: dict[str, Any] = {event.value: getattr(timeline(), event.value) for event in RoastEvent}
    values[slot.value] = item
    with pytest.raises(ExportEvidenceError, match=f"^{slot.value}$"):
        SessionTimeline(SOURCE, **values)


def test_derived_instant_rejects_naive_value() -> None:
    with pytest.raises(ExportEvidenceError, match="^value$"):
        DerivedInstant(datetime(2026, 1, 1), InstantProvenance.DERIVED_FROM_VERIFIED_ORIGIN, None)


@pytest.mark.parametrize(
    "build",
    [
        lambda: cast(Any, SessionTimeline)(
            None, *tuple(timeline().__getattribute__(e.value) for e in RoastEvent)
        ),
        lambda: cast(Any, ObservedEvent)(None, RoastEvent.BEANS_ADDED, 1, None),
        lambda: cast(Any, ObservedEvent)(SOURCE, "beans_added", 1, None),
        lambda: cast(Any, ObservedEvent)(SOURCE, RoastEvent.BEANS_ADDED, 1, datetime(2026, 1, 1)),
        lambda: cast(Any, VerifiedEventAbsence)(None, RoastEvent.BEANS_ADDED),
        lambda: cast(Any, VerifiedEventAbsence)(SOURCE, "beans_added"),
        lambda: cast(Any, SummaryReady)(None),
        lambda: cast(Any, SummaryNotEligible)(None),
        lambda: cast(Any, SummaryBlocked)(()),
        lambda: cast(Any, SummaryBlocked)([]),
        lambda: cast(Any, SummaryBlocked)(([SummaryCheck.TIMELINE, EvidenceGap.MISSING],)),
        lambda: cast(Any, SummaryBlocked)(((SummaryCheck.TIMELINE,),)),
        lambda: cast(Any, SummaryBlocked)((("timeline", EvidenceGap.MISSING),)),
        lambda: cast(Any, SummaryBlocked)(((SummaryCheck.TIMELINE, "missing"),)),
        lambda: cast(Any, SummaryBlocked)(((SummaryCheck.TIMELINE, EvidenceGap.MISSING),) * 2),
        lambda: cast(Any, DerivedInstant)(ORIGIN.started_at_utc, "derived", None),
        lambda: DerivedInstant(
            ORIGIN.started_at_utc,
            InstantProvenance.DERIVED_FROM_VERIFIED_ORIGIN,
            datetime(2026, 1, 1),
        ),
        lambda: cast(Any, project_summary)(make_evidence(), None),
        lambda: cast(Any, ready().instant)("beans_added"),
    ],
)
def test_all_summary_types_validate(build: Callable[[], object]) -> None:
    with pytest.raises(ExportEvidenceError):
        build()


@pytest.mark.parametrize(
    "evidence",
    (
        replace(make_evidence(), marker=MarkerEvidence(RUN, True)),
        replace(make_evidence(), enrolment=EvidenceGap.MISSING),
    ),
)
def test_ineligible_never_projects_summary(evidence: Any) -> None:
    result = project_summary(evidence, timeline())
    assert type(result) is SummaryNotEligible
    assert type(result.decision) in (Excluded, Undetermined)
    assert result.decision == evaluate_eligibility(evidence)


def test_private_identifiers_never_projected() -> None:
    payload = ready().to_payload()
    assert RUN not in repr(payload) and SOURCE.session_key not in repr(payload)
    with pytest.raises(ExportEvidenceError) as caught:
        replace(ready(), source=SourceBinding(OTHER, SOURCE.session_key))
    assert RUN not in str(caught.value) and SOURCE.session_key not in str(caught.value)
    assert OTHER not in str(caught.value)


def test_projection_mutation_is_isolated() -> None:
    summary = ready(SessionTimeline(SOURCE, *(VerifiedEventAbsence(SOURCE, e) for e in RoastEvent)))
    first = summary.to_payload()
    first["started_at_utc"] = "mutated"
    cast(list[str], first["unavailable"]).clear()
    assert summary.to_payload()["unavailable"] == list(ORDER)
    assert summary.to_payload()["started_at_utc"] == "2026-01-01T10:00:00Z"


def test_public_types_frozen() -> None:
    summary = ready()
    for item, field in (
        (summary, "source"),
        (timeline(), "source"),
        (summary.beans_added, "source"),
        (VerifiedEventAbsence(SOURCE, RoastEvent.BEANS_ADDED), "source"),
        (summary.instant(RoastEvent.BEANS_ADDED), "value"),
        (SummaryReady(summary), "summary"),
        (SummaryBlocked(((SummaryCheck.TIMELINE, EvidenceGap.MISSING),)), "issues"),
        (
            project_summary(replace(make_evidence(), origin=EvidenceGap.MISSING), timeline()),
            "decision",
        ),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(item, field, None)


def test_domain_imports_are_closed() -> None:
    assert_closed_imports("curated_summary")
