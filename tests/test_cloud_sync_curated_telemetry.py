"""Synthetic complete-sequence attestation and independent-availability contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from typing import Any, cast

import pytest
from test_cloud_sync_curated_summary import timeline
from test_cloud_sync_eligibility import OTHER, RUN, SOURCE, assert_closed_imports, make_evidence

from roastpilot_agent.cloud_sync.curated_summary import SummaryReady, project_summary
from roastpilot_agent.cloud_sync.curated_telemetry import (
    LoggedSamples,
    ProducerSampleAttestation,
    TelemetryBlocked,
    TelemetryCheck,
    TelemetryNotEligible,
    TelemetryReady,
    TelemetrySample,
    TelemetryVerifiedEmpty,
    project_telemetry,
)
from roastpilot_agent.cloud_sync.eligibility import (
    EvidenceGap,
    Excluded,
    ExportEvidenceError,
    MarkerEvidence,
    SourceBinding,
    Undetermined,
    evaluate_eligibility,
)

SAMPLE = TelemetrySample(1.125, 123.456789, 234, 25, 100)
SAMPLES = (SAMPLE, TelemetrySample(2, None, 235.5, None, 0))
LOGGED = LoggedSamples(SOURCE, SAMPLES)
ATTESTED = ProducerSampleAttestation(SOURCE, SAMPLES)


def test_matching_attested_samples_project_exact_rows() -> None:
    result = project_telemetry(make_evidence(), LOGGED, ATTESTED)
    assert type(result) is TelemetryReady
    assert result.logged is LOGGED and result.attestation is ATTESTED
    assert result.source is SOURCE and result.samples is SAMPLES
    rows = result.to_rows()
    assert rows == [
        {
            "type": "telemetry",
            "monotonic_seconds": 1.125,
            "bean_temp_c": 123.456789,
            "env_temp_c": 234,
            "heat_level_percent": 25,
            "fan_level_percent": 100,
        },
        {
            "type": "telemetry",
            "monotonic_seconds": 2,
            "bean_temp_c": None,
            "env_temp_c": 235.5,
            "heat_level_percent": None,
            "fan_level_percent": 0,
        },
    ]
    assert type(rows[0]["env_temp_c"]) is int
    assert type(rows[0]["bean_temp_c"]) is float
    assert type(rows[1]["monotonic_seconds"]) is int


def test_nulls_are_preserved() -> None:
    samples = (TelemetrySample(0, None, None, None, None),)
    result = TelemetryReady(
        LoggedSamples(SOURCE, samples), ProducerSampleAttestation(SOURCE, samples)
    )
    assert result.to_rows()[0] == {
        "type": "telemetry",
        "monotonic_seconds": 0,
        "bean_temp_c": None,
        "env_temp_c": None,
        "heat_level_percent": None,
        "fan_level_percent": None,
    }


@pytest.mark.parametrize("side", ("logged", "attestation"))
@pytest.mark.parametrize("gap", tuple(EvidenceGap))
def test_each_missing_side_blocks(side: str, gap: EvidenceGap) -> None:
    logged, attestation = (gap, ATTESTED) if side == "logged" else (LOGGED, gap)
    assert project_telemetry(make_evidence(), logged, attestation) == TelemetryBlocked(
        ((TelemetryCheck(side), gap),)
    )


@pytest.mark.parametrize("side", ("logged", "attestation"))
@pytest.mark.parametrize(
    "foreign", (SourceBinding(OTHER, SOURCE.session_key), SourceBinding(RUN, "foreign-session"))
)
def test_each_foreign_source_blocks(side: str, foreign: SourceBinding) -> None:
    logged, attestation = (
        (replace(LOGGED, source=foreign), ATTESTED)
        if side == "logged"
        else (LOGGED, replace(ATTESTED, source=foreign))
    )
    assert project_telemetry(make_evidence(), logged, attestation) == TelemetryBlocked(
        ((TelemetryCheck(side), EvidenceGap.UNBOUND),)
    )


MISMATCHES = (
    (),
    SAMPLES[:1],
    SAMPLES + (TelemetrySample(3, 1, 2, 3, 4),),
    tuple(reversed(SAMPLES)),
    (replace(SAMPLE, bean_temp_c=124), SAMPLES[1]),
    (replace(SAMPLE, env_temp_c=234.0), SAMPLES[1]),
    (replace(SAMPLE, heat_level_percent=26), SAMPLES[1]),
    (replace(SAMPLE, fan_level_percent=99), SAMPLES[1]),
    (replace(SAMPLE, monotonic_seconds=0), SAMPLES[1]),
    (TelemetrySample(1.0, 123.456789, 234, 25, 100), SAMPLES[1]),
)


@pytest.mark.parametrize("samples", MISMATCHES)
def test_sample_mismatch_blocks(samples: tuple[TelemetrySample, ...]) -> None:
    result = project_telemetry(make_evidence(), LOGGED, ProducerSampleAttestation(SOURCE, samples))
    assert type(result) is TelemetryBlocked
    assert (TelemetryCheck.SAMPLE_MATCH, EvidenceGap.CONTRADICTED) in result.issues


@pytest.mark.parametrize("field", ("monotonic_seconds", "bean_temp_c", "env_temp_c"))
def test_signed_zero_and_integer_float_are_distinct(field: str) -> None:
    for left, right in ((0.0, -0.0), (1, 1.0)):
        a = replace(SAMPLE, **{field: left})
        b = replace(SAMPLE, **{field: right})
        result = project_telemetry(
            make_evidence(), LoggedSamples(SOURCE, (a,)), ProducerSampleAttestation(SOURCE, (b,))
        )
        assert result == TelemetryBlocked(
            ((TelemetryCheck.SAMPLE_MATCH, EvidenceGap.CONTRADICTED),)
        )


@pytest.mark.parametrize(
    ("samples", "valid"), ((tuple(reversed(SAMPLES)), False), ((SAMPLE, SAMPLE), True))
)
def test_decreasing_time_blocks_equal_time_allowed(
    samples: tuple[TelemetrySample, ...], valid: bool
) -> None:
    result = project_telemetry(
        make_evidence(), LoggedSamples(SOURCE, samples), ProducerSampleAttestation(SOURCE, samples)
    )
    if valid:
        assert type(result) is TelemetryReady and len(result.to_rows()) == 2
    else:
        assert result == TelemetryBlocked(
            ((TelemetryCheck.SAMPLE_ORDER, EvidenceGap.CONTRADICTED),)
        )


def test_verified_empty_is_not_missing_or_ready() -> None:
    logged = LoggedSamples(SOURCE, ())
    attestation = ProducerSampleAttestation(SOURCE, ())
    result = project_telemetry(make_evidence(), logged, attestation)
    assert type(result) is TelemetryVerifiedEmpty
    assert result.logged is logged and result.attestation is attestation
    assert result.source is SOURCE and result.samples == () and result.to_rows() == []
    assert type(result) is not TelemetryReady
    assert (
        type(project_telemetry(make_evidence(), EvidenceGap.MISSING, attestation))
        is TelemetryBlocked
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("monotonic_seconds", True),
        ("monotonic_seconds", -1),
        ("monotonic_seconds", float("nan")),
        ("monotonic_seconds", float("inf")),
        ("monotonic_seconds", 10**400),
        ("bean_temp_c", True),
        ("bean_temp_c", float("inf")),
        ("bean_temp_c", "10"),
        ("env_temp_c", True),
        ("env_temp_c", float("nan")),
        ("env_temp_c", -float("inf")),
        ("heat_level_percent", True),
        ("heat_level_percent", 10.0),
        ("heat_level_percent", -1),
        ("heat_level_percent", 101),
        ("fan_level_percent", True),
        ("fan_level_percent", 10.0),
        ("fan_level_percent", -1),
        ("fan_level_percent", 101),
    ],
)
def test_sample_exact_types(field: str, value: Any) -> None:
    with pytest.raises(ExportEvidenceError, match=f"^{field}$"):
        replace(SAMPLE, **{field: value})


def test_temperature_range_is_not_invented() -> None:
    assert TelemetrySample(0, -10000, 10000.5, 0, 100).bean_temp_c == -10000


@pytest.mark.parametrize("side", ("logged", "attestation"))
def test_summary_ready_when_curve_blocked(side: str) -> None:
    evidence = make_evidence()
    expected = project_summary(evidence, timeline())
    assert type(expected) is SummaryReady
    with pytest.raises(ExportEvidenceError):
        replace(SAMPLE, heat_level_percent=1.5)
    cases: tuple[
        tuple[LoggedSamples | EvidenceGap, ProducerSampleAttestation | EvidenceGap], ...
    ] = (
        (EvidenceGap.INVALID, ATTESTED) if side == "logged" else (LOGGED, EvidenceGap.INVALID),
        (EvidenceGap.MISSING, ATTESTED) if side == "logged" else (LOGGED, EvidenceGap.MISSING),
        (replace(LOGGED, source=SourceBinding(OTHER, "foreign")), ATTESTED),
        (LOGGED, ProducerSampleAttestation(SOURCE, SAMPLES[:1])),
        (
            LoggedSamples(SOURCE, tuple(reversed(SAMPLES))),
            ProducerSampleAttestation(SOURCE, tuple(reversed(SAMPLES))),
        ),
    )
    blocked: list[TelemetryBlocked] = []
    for logged, attestation in cases:
        result = project_telemetry(evidence, logged, attestation)
        assert type(result) is TelemetryBlocked
        blocked.append(result)
        assert project_summary(evidence, timeline()) == expected
    assert blocked[0] != blocked[1]
    assert type(project_telemetry(evidence, LOGGED, ATTESTED)) is TelemetryReady
    assert project_summary(evidence, timeline()) == expected


@pytest.mark.parametrize("constructor", (TelemetryReady, TelemetryVerifiedEmpty))
@pytest.mark.parametrize(
    "pair",
    [
        (None, ATTESTED),
        (LOGGED, None),
        (EvidenceGap.MISSING, ATTESTED),
        (LOGGED, EvidenceGap.INVALID),
        (ATTESTED, LOGGED),
        (LOGGED, LOGGED),
        (replace(LOGGED, source=SourceBinding(OTHER, SOURCE.session_key)), ATTESTED),
        (LOGGED, replace(ATTESTED, source=SourceBinding(RUN, "foreign-session"))),
        (LoggedSamples(SOURCE, ()), ATTESTED),
        (LOGGED, ProducerSampleAttestation(SOURCE, ())),
        *((LOGGED, ProducerSampleAttestation(SOURCE, samples)) for samples in MISMATCHES),
        (
            LoggedSamples(SOURCE, tuple(reversed(SAMPLES))),
            ProducerSampleAttestation(SOURCE, tuple(reversed(SAMPLES))),
        ),
        (
            LoggedSamples(SOURCE, (TelemetrySample(0.0, 1, 2, 3, 4),)),
            ProducerSampleAttestation(SOURCE, (TelemetrySample(-0.0, 1, 2, 3, 4),)),
        ),
        (
            LoggedSamples(SOURCE, (TelemetrySample(0, 1, 2, 3, 4),)),
            ProducerSampleAttestation(SOURCE, (TelemetrySample(0.0, 1, 2, 3, 4),)),
        ),
    ],
)
def test_direct_telemetry_construction_validates(
    constructor: Callable[..., object], pair: tuple[Any, Any]
) -> None:
    with pytest.raises(ExportEvidenceError):
        constructor(*pair)


def test_verified_constructors_reject_each_others_pair() -> None:
    with pytest.raises(ExportEvidenceError):
        TelemetryReady(LoggedSamples(SOURCE, ()), ProducerSampleAttestation(SOURCE, ()))
    with pytest.raises(ExportEvidenceError):
        TelemetryVerifiedEmpty(LOGGED, ATTESTED)


@pytest.mark.parametrize(
    "build",
    [
        lambda: cast(Any, LoggedSamples)(None, SAMPLES),
        lambda: cast(Any, LoggedSamples)(SOURCE, list(SAMPLES)),
        lambda: cast(Any, LoggedSamples)(SOURCE, (None,)),
        lambda: cast(Any, ProducerSampleAttestation)(None, SAMPLES),
        lambda: cast(Any, ProducerSampleAttestation)(SOURCE, list(SAMPLES)),
        lambda: cast(Any, ProducerSampleAttestation)(SOURCE, (None,)),
        lambda: cast(Any, TelemetryNotEligible)(None),
        lambda: cast(Any, TelemetryBlocked)(()),
        lambda: cast(Any, TelemetryBlocked)([]),
        lambda: cast(Any, TelemetryBlocked)(([TelemetryCheck.LOGGED, EvidenceGap.MISSING],)),
        lambda: cast(Any, TelemetryBlocked)(((TelemetryCheck.LOGGED,),)),
        lambda: cast(Any, TelemetryBlocked)((("logged", EvidenceGap.MISSING),)),
        lambda: cast(Any, TelemetryBlocked)(((TelemetryCheck.LOGGED, "missing"),)),
        lambda: cast(Any, TelemetryBlocked)(((TelemetryCheck.LOGGED, EvidenceGap.MISSING),) * 2),
        lambda: cast(Any, project_telemetry)(make_evidence(), None, ATTESTED),
        lambda: cast(Any, project_telemetry)(make_evidence(), LOGGED, None),
    ],
)
def test_all_telemetry_types_validate(build: Callable[[], object]) -> None:
    with pytest.raises(ExportEvidenceError):
        build()


@pytest.mark.parametrize(
    "evidence",
    (
        replace(make_evidence(), marker=MarkerEvidence(RUN, True)),
        replace(make_evidence(), purpose=EvidenceGap.MISSING),
    ),
)
def test_ineligible_never_projects_telemetry(evidence: Any) -> None:
    result = project_telemetry(evidence, LOGGED, ATTESTED)
    assert type(result) is TelemetryNotEligible
    assert type(result.decision) in (Excluded, Undetermined)
    assert result.decision == evaluate_eligibility(evidence)
    assert not hasattr(result, "to_rows")


def test_private_identifiers_never_projected() -> None:
    rows = TelemetryReady(LOGGED, ATTESTED).to_rows()
    assert RUN not in repr(rows) and SOURCE.session_key not in repr(rows)
    with pytest.raises(ExportEvidenceError) as caught:
        TelemetryReady(LOGGED, replace(ATTESTED, source=SourceBinding(OTHER, SOURCE.session_key)))
    assert RUN not in str(caught.value) and SOURCE.session_key not in str(caught.value)
    assert OTHER not in str(caught.value)


def test_projection_mutation_is_isolated() -> None:
    result = TelemetryReady(LOGGED, ATTESTED)
    rows = result.to_rows()
    rows[0]["bean_temp_c"] = 0
    rows.append({"extra": "private"})
    assert result.to_rows()[0]["bean_temp_c"] == SAMPLE.bean_temp_c
    assert len(result.to_rows()) == len(SAMPLES)
    empty = TelemetryVerifiedEmpty(LoggedSamples(SOURCE, ()), ProducerSampleAttestation(SOURCE, ()))
    empty.to_rows().append({"type": "telemetry"})
    assert empty.to_rows() == []


def test_public_types_frozen() -> None:
    for item, field in (
        (SAMPLE, "bean_temp_c"),
        (LOGGED, "samples"),
        (ATTESTED, "samples"),
        (TelemetryReady(LOGGED, ATTESTED), "logged"),
        (
            TelemetryVerifiedEmpty(
                LoggedSamples(SOURCE, ()), ProducerSampleAttestation(SOURCE, ())
            ),
            "logged",
        ),
        (TelemetryBlocked(((TelemetryCheck.LOGGED, EvidenceGap.MISSING),)), "issues"),
        (
            project_telemetry(
                replace(make_evidence(), origin=EvidenceGap.MISSING), LOGGED, ATTESTED
            ),
            "decision",
        ),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(item, field, None)


def test_domain_imports_are_closed() -> None:
    assert_closed_imports("curated_telemetry")


@pytest.mark.parametrize("constructor", (TelemetryReady, TelemetryVerifiedEmpty))
@pytest.mark.parametrize(
    "foreign", (SourceBinding(OTHER, SOURCE.session_key), SourceBinding(RUN, "foreign-session"))
)
@pytest.mark.parametrize("side", ("logged", "attestation"))
def test_each_verified_constructor_source_guard(
    constructor: type[TelemetryReady] | type[TelemetryVerifiedEmpty],
    foreign: SourceBinding,
    side: str,
) -> None:
    samples = () if constructor is TelemetryVerifiedEmpty else SAMPLES
    logged = LoggedSamples(foreign if side == "logged" else SOURCE, samples)
    attestation = ProducerSampleAttestation(foreign if side == "attestation" else SOURCE, samples)
    with pytest.raises(ExportEvidenceError, match="^source$"):
        constructor(logged, attestation)


class LoggedSubclass(LoggedSamples):
    """Subclass adversary retaining otherwise valid empty or nonempty evidence."""


class AttestationSubclass(ProducerSampleAttestation):
    """Subclass adversary retaining otherwise valid empty or nonempty evidence."""


@pytest.mark.parametrize("constructor", (TelemetryReady, TelemetryVerifiedEmpty))
@pytest.mark.parametrize("side", ("logged", "attestation"))
def test_each_verified_constructor_exact_type_guard(
    constructor: type[TelemetryReady] | type[TelemetryVerifiedEmpty], side: str
) -> None:
    samples = () if constructor is TelemetryVerifiedEmpty else SAMPLES
    logged = LoggedSubclass(SOURCE, samples) if side == "logged" else LoggedSamples(SOURCE, samples)
    attestation = (
        AttestationSubclass(SOURCE, samples)
        if side == "attestation"
        else ProducerSampleAttestation(SOURCE, samples)
    )
    with pytest.raises(ExportEvidenceError, match=f"^{side}$"):
        constructor(logged, attestation)
