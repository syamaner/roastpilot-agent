"""Synthetic behavioural contract for fail-closed export eligibility."""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

import pytest

from roastpilot_agent.cloud_sync.eligibility import (
    EligibilityCheck,
    EligibilityEvidence,
    Eligible,
    EvidenceGap,
    Excluded,
    ExcludedOutcome,
    ExclusionReason,
    ExportEvidenceError,
    MarkerEvidence,
    OutcomeEvidence,
    ProvenOrigin,
    PurposeEvidence,
    RunPurpose,
    SourceBinding,
    StartEnrolment,
    Undetermined,
    cloud_run_key,
    evaluate_eligibility,
)

LOCAL = "0123456789abcdef0123456789abcdef"
RUN = cloud_run_key(LOCAL)
OTHER = cloud_run_key("fedcba9876543210fedcba9876543210")
SOURCE = SourceBinding(RUN, "synthetic-session-private-sentinel")
ORIGIN = ProvenOrigin(SOURCE, datetime(2026, 1, 1, 10, tzinfo=UTC))


def make_evidence() -> EligibilityEvidence:
    """Supply synthetic claims without implying current producer verification."""
    return EligibilityEvidence(
        RUN,
        SOURCE,
        StartEnrolment(RUN),
        PurposeEvidence(RUN, RunPurpose.NORMAL),
        MarkerEvidence(RUN, False),
        OutcomeEvidence(RUN, True, ()),
        ORIGIN,
    )


def assert_closed_imports(module: str) -> None:
    """Check every import, including nested imports, against the closed allowlist."""
    root = Path(__file__).resolve().parents[1] / "src/roastpilot_agent/cloud_sync"
    tree = ast.parse((root / f"{module}.py").read_text())
    allowed = {
        "__future__",
        "dataclasses",
        "datetime",
        "enum",
        "fractions",
        "math",
        "re",
        "typing",
        "roastpilot_agent.cloud_sync.eligibility",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name in allowed for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module in allowed


def test_fully_evidenced_run_is_eligible() -> None:
    assert evaluate_eligibility(make_evidence()) == Eligible(SOURCE, ORIGIN)


@pytest.mark.parametrize("check", tuple(EligibilityCheck))
@pytest.mark.parametrize("gap", tuple(EvidenceGap))
def test_each_missing_check_is_undetermined(check: EligibilityCheck, gap: EvidenceGap) -> None:
    decision = evaluate_eligibility(replace(make_evidence(), **{check.value: gap}))
    assert type(decision) is Undetermined
    expected = ((check, gap),)
    if check is EligibilityCheck.BINDING:
        expected += ((EligibilityCheck.ORIGIN, EvidenceGap.UNBOUND),)
    assert decision.issues == expected


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("marker", MarkerEvidence(RUN, True), ExclusionReason.MARKED_TEST_RUN),
        (
            "purpose",
            PurposeEvidence(RUN, RunPurpose.CHARACTERISATION),
            ExclusionReason.NON_NORMAL_PURPOSE,
        ),
        ("purpose", PurposeEvidence(RUN, RunPurpose.DRY_TEST), ExclusionReason.NON_NORMAL_PURPOSE),
        (
            "outcome",
            OutcomeEvidence(RUN, False, (ExcludedOutcome.ABORTED,)),
            ExclusionReason.ABORTED,
        ),
        (
            "outcome",
            OutcomeEvidence(RUN, True, (ExcludedOutcome.FAULTED,)),
            ExclusionReason.FAULTED,
        ),
    ],
)
def test_each_known_exclusion(field: str, value: object, reason: ExclusionReason) -> None:
    assert evaluate_eligibility(replace(make_evidence(), **{field: value})) == Excluded(
        RUN, (reason,)
    )


def test_incomplete_without_exclusion_is_undetermined() -> None:
    assert evaluate_eligibility(
        replace(make_evidence(), outcome=OutcomeEvidence(RUN, False, ()))
    ) == Undetermined(RUN, ((EligibilityCheck.OUTCOME, EvidenceGap.MISSING),))


def test_known_exclusion_precedes_missing_evidence() -> None:
    evidence = replace(
        make_evidence(),
        enrolment=EvidenceGap.MISSING,
        marker=MarkerEvidence(RUN, True),
        purpose=PurposeEvidence(RUN, RunPurpose.DRY_TEST),
        outcome=OutcomeEvidence(RUN, False, tuple(ExcludedOutcome)),
    )
    assert evaluate_eligibility(evidence) == Excluded(RUN, tuple(ExclusionReason))


@pytest.mark.parametrize("field", ("binding", "enrolment", "purpose", "marker", "outcome"))
def test_other_run_evidence_is_unbound(field: str) -> None:
    values: dict[str, object] = {
        "binding": SourceBinding(OTHER, SOURCE.session_key),
        "enrolment": StartEnrolment(OTHER),
        "purpose": PurposeEvidence(OTHER, RunPurpose.DRY_TEST),
        "marker": MarkerEvidence(OTHER, True),
        "outcome": OutcomeEvidence(OTHER, False, tuple(ExcludedOutcome)),
    }
    decision = evaluate_eligibility(replace(make_evidence(), **{field: values[field]}))
    assert type(decision) is Undetermined
    assert decision.issues[0] == (EligibilityCheck(field), EvidenceGap.UNBOUND)


@pytest.mark.parametrize("binding", (SOURCE, EvidenceGap.MISSING, SourceBinding(OTHER, "foreign")))
def test_origin_requires_same_session(binding: SourceBinding | EvidenceGap) -> None:
    origin = ProvenOrigin(SourceBinding(RUN, "another-session"), ORIGIN.started_at_utc)
    decision = evaluate_eligibility(replace(make_evidence(), binding=binding, origin=origin))
    assert type(decision) is Undetermined
    assert (EligibilityCheck.ORIGIN, EvidenceGap.UNBOUND) in decision.issues


def test_matching_foreign_binding_and_origin_are_both_unbound() -> None:
    foreign = SourceBinding(OTHER, SOURCE.session_key)
    evidence = replace(
        make_evidence(),
        binding=foreign,
        origin=ProvenOrigin(foreign, ORIGIN.started_at_utc),
    )
    assert evaluate_eligibility(evidence) == Undetermined(
        RUN,
        (
            (EligibilityCheck.BINDING, EvidenceGap.UNBOUND),
            (EligibilityCheck.ORIGIN, EvidenceGap.UNBOUND),
        ),
    )


def test_enrolment_has_no_clock_or_marker() -> None:
    assert [f.name for f in fields(StartEnrolment)] == ["run_key"]


def test_non_criteria_are_not_inputs() -> None:
    assert [f.name for f in fields(EligibilityEvidence)] == [
        "run_key",
        "binding",
        "enrolment",
        "purpose",
        "marker",
        "outcome",
        "origin",
    ]


def test_cloud_run_key_is_repeatable_exact_roundtrip() -> None:
    assert RUN == "01234567-89ab-cdef-0123-456789abcdef"
    assert cloud_run_key(LOCAL).replace("-", "") == LOCAL
    assert cloud_run_key(LOCAL) == cloud_run_key(LOCAL)


@pytest.mark.parametrize(
    "value",
    (
        LOCAL[:-1],
        LOCAL + "0",
        LOCAL.upper(),
        LOCAL + "\n",
        " " + LOCAL,
        "g" * 32,
        RUN,
        None,
        1,
        True,
    ),
)
def test_cloud_run_key_rejects_malformed(value: Any) -> None:
    with pytest.raises(ExportEvidenceError, match="^local_run_id$"):
        cloud_run_key(value)


class StringSubclass(str):
    """Exact type adversary."""


class DateSubclass(datetime):
    """Exact datetime adversary."""


@pytest.mark.parametrize(
    "build",
    [
        lambda: cast(Any, SourceBinding)(RUN.upper(), "session"),
        lambda: cast(Any, SourceBinding)(RUN + "\n", "session"),
        lambda: cast(Any, SourceBinding)(StringSubclass(RUN), "session"),
        lambda: cast(Any, SourceBinding)(RUN, ""),
        lambda: cast(Any, SourceBinding)(RUN, " session"),
        lambda: cast(Any, SourceBinding)(RUN, 1),
        lambda: cast(Any, MarkerEvidence)(RUN, 1),
        lambda: cast(Any, PurposeEvidence)(RUN, "normal"),
        lambda: cast(Any, OutcomeEvidence)(RUN, 1, ()),
        lambda: cast(Any, OutcomeEvidence)(RUN, True, []),
        lambda: cast(Any, OutcomeEvidence)(RUN, True, ("aborted",)),
        lambda: cast(Any, OutcomeEvidence)(RUN, True, (ExcludedOutcome.ABORTED,) * 2),
        lambda: cast(Any, OutcomeEvidence)(RUN, True, tuple(reversed(tuple(ExcludedOutcome)))),
        lambda: cast(Any, ProvenOrigin)(SOURCE, datetime(2026, 1, 1)),
        lambda: cast(Any, ProvenOrigin)(
            SOURCE, datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1)))
        ),
        lambda: cast(Any, ProvenOrigin)(SOURCE, DateSubclass(2026, 1, 1, tzinfo=UTC)),
        lambda: cast(Any, ProvenOrigin)(None, ORIGIN.started_at_utc),
        lambda: replace(make_evidence(), binding=None),
        lambda: cast(Any, evaluate_eligibility)(None),
    ],
)
def test_evidence_exact_types_and_grammar(build: Callable[[], Any]) -> None:
    with pytest.raises(ExportEvidenceError) as caught:
        build()
    assert RUN not in str(caught.value) and SOURCE.session_key not in str(caught.value)


@pytest.mark.parametrize(
    "build",
    [
        lambda: cast(Any, Eligible)(None, ORIGIN),
        lambda: cast(Any, Eligible)(SOURCE, None),
        lambda: cast(Any, Eligible)(SourceBinding(OTHER, "foreign"), ORIGIN),
        lambda: cast(Any, Excluded)(RUN, ()),
        lambda: cast(Any, Excluded)(RUN, [ExclusionReason.ABORTED]),
        lambda: cast(Any, Excluded)(RUN, ("aborted",)),
        lambda: cast(Any, Excluded)(RUN, (ExclusionReason.FAULTED,) * 2),
        lambda: cast(Any, Undetermined)(RUN, ()),
        lambda: cast(Any, Undetermined)(RUN, []),
        lambda: cast(Any, Undetermined)(RUN, ([EligibilityCheck.MARKER, EvidenceGap.MISSING],)),
        lambda: cast(Any, Undetermined)(RUN, ((EligibilityCheck.MARKER,),)),
        lambda: cast(Any, Undetermined)(RUN, (("marker", EvidenceGap.MISSING),)),
        lambda: cast(Any, Undetermined)(RUN, ((EligibilityCheck.MARKER, "missing"),)),
        lambda: cast(Any, Undetermined)(RUN, ((EligibilityCheck.MARKER, EvidenceGap.MISSING),) * 2),
    ],
)
def test_decision_constructors_validate(build: Callable[[], Any]) -> None:
    with pytest.raises(ExportEvidenceError):
        build()


def test_public_types_frozen() -> None:
    evidence = make_evidence()
    for item in (
        evidence,
        SOURCE,
        ORIGIN,
        evidence.enrolment,
        evidence.purpose,
        evidence.marker,
        evidence.outcome,
        Eligible(SOURCE, ORIGIN),
        Excluded(RUN, (ExclusionReason.ABORTED,)),
        Undetermined(RUN, ((EligibilityCheck.BINDING, EvidenceGap.MISSING),)),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(item, fields(item)[0].name, None)  # type: ignore[arg-type]


def test_domain_imports_are_closed() -> None:
    assert_closed_imports("eligibility")
