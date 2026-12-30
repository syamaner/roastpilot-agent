"""Pure comparison of independently verified telemetry claims, not authentication."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import copysign
from typing import cast

from roastpilot_agent.cloud_sync.eligibility import (
    EligibilityEvidence,
    Eligible,
    EvidenceGap,
    Excluded,
    ExportEvidenceError,
    SourceBinding,
    Undetermined,
    evaluate_eligibility,
    validate_exact_type,
    validate_number,
)


class TelemetryCheck(Enum):
    """Canonical curve diagnostics, independent of summary availability."""

    LOGGED = "logged"
    ATTESTATION = "attestation"
    SAMPLE_MATCH = "sample_match"
    SAMPLE_ORDER = "sample_order"


@dataclass(frozen=True, slots=True)
class TelemetrySample:
    """A verified same-session sample claim, with temperatures in Celsius."""

    monotonic_seconds: int | float
    bean_temp_c: int | float | None
    env_temp_c: int | float | None
    heat_level_percent: int | None
    fan_level_percent: int | None

    def __post_init__(self) -> None:
        validate_number(self.monotonic_seconds, "monotonic_seconds", nonnegative=True)
        for field in ("bean_temp_c", "env_temp_c"):
            value = getattr(self, field)
            if value is not None:
                validate_number(value, field)
        for field in ("heat_level_percent", "fan_level_percent"):
            value = getattr(self, field)
            if value is not None:
                validate_exact_type(value, int, field)
                if not 0 <= value <= 100:
                    raise ExportEvidenceError(field)


def _samples(source: SourceBinding, samples: tuple[TelemetrySample, ...]) -> None:
    validate_exact_type(source, SourceBinding, "source")
    validate_exact_type(samples, tuple, "samples")
    for sample in samples:
        validate_exact_type(sample, TelemetrySample, "samples")


@dataclass(frozen=True, slots=True)
class LoggedSamples:
    """Ordered recording claims; must come from independently verified records."""

    source: SourceBinding
    samples: tuple[TelemetrySample, ...]

    def __post_init__(self) -> None:
        _samples(self.source, self.samples)


@dataclass(frozen=True, slots=True)
class ProducerSampleAttestation:
    """Independent producer claims; never derive these from the candidate log."""

    source: SourceBinding
    samples: tuple[TelemetrySample, ...]

    def __post_init__(self) -> None:
        _samples(self.source, self.samples)


def _pair_issues(
    logged: LoggedSamples, attestation: ProducerSampleAttestation
) -> tuple[tuple[TelemetryCheck, EvidenceGap], ...]:
    issues: list[tuple[TelemetryCheck, EvidenceGap]] = []
    left = tuple(
        (
            sample.monotonic_seconds,
            sample.bean_temp_c,
            sample.env_temp_c,
            sample.heat_level_percent,
            sample.fan_level_percent,
        )
        for sample in logged.samples
    )
    right = tuple(
        (
            sample.monotonic_seconds,
            sample.bean_temp_c,
            sample.env_temp_c,
            sample.heat_level_percent,
            sample.fan_level_percent,
        )
        for sample in attestation.samples
    )
    if len(left) != len(right) or any(
        type(a) is not type(b)
        or a != b
        or (type(a) is float and type(b) is float and a == 0 and copysign(1, a) != copysign(1, b))
        for row_a, row_b in zip(left, right, strict=False)
        for a, b in zip(row_a, row_b, strict=True)
    ):
        issues.append((TelemetryCheck.SAMPLE_MATCH, EvidenceGap.CONTRADICTED))
    if any(
        a.monotonic_seconds > b.monotonic_seconds
        for samples in (logged.samples, attestation.samples)
        for a, b in zip(samples, samples[1:], strict=False)
    ):
        issues.append((TelemetryCheck.SAMPLE_ORDER, EvidenceGap.CONTRADICTED))
    return tuple(issues)


def _verified_pair(
    logged: LoggedSamples, attestation: ProducerSampleAttestation, *, empty: bool
) -> None:
    validate_exact_type(logged, LoggedSamples, "logged")
    validate_exact_type(attestation, ProducerSampleAttestation, "attestation")
    if logged.source != attestation.source:
        raise ExportEvidenceError("source")
    if _pair_issues(logged, attestation):
        raise ExportEvidenceError("samples")
    if (not logged.samples) is not empty:
        raise ExportEvidenceError("samples")


@dataclass(frozen=True, slots=True)
class TelemetryReady:
    """Nonempty matched pair; construction validates claims without authenticating."""

    logged: LoggedSamples
    attestation: ProducerSampleAttestation

    def __post_init__(self) -> None:
        _verified_pair(self.logged, self.attestation, empty=False)

    @property
    def source(self) -> SourceBinding:
        """Return the shared verified source claim."""
        return self.logged.source

    @property
    def samples(self) -> tuple[TelemetrySample, ...]:
        """Return the exact retained ordered samples."""
        return self.logged.samples

    def to_rows(self) -> list[dict[str, str | int | float | None]]:
        """Return fresh closed rows preserving source numeric types and nulls."""
        return [
            {
                "type": "telemetry",
                "monotonic_seconds": s.monotonic_seconds,
                "bean_temp_c": s.bean_temp_c,
                "env_temp_c": s.env_temp_c,
                "heat_level_percent": s.heat_level_percent,
                "fan_level_percent": s.fan_level_percent,
            }
            for s in self.samples
        ]


@dataclass(frozen=True, slots=True)
class TelemetryVerifiedEmpty:
    """Matched empty claims, explicitly not a loadable or completed curve."""

    logged: LoggedSamples
    attestation: ProducerSampleAttestation

    def __post_init__(self) -> None:
        _verified_pair(self.logged, self.attestation, empty=True)

    @property
    def source(self) -> SourceBinding:
        """Return the shared verified source claim."""
        return self.logged.source

    @property
    def samples(self) -> tuple[TelemetrySample, ...]:
        """Return the retained empty tuple."""
        return self.logged.samples

    def to_rows(self) -> list[dict[str, str | int | float | None]]:
        """Return an empty fresh list, never a completed curve."""
        return []


@dataclass(frozen=True, slots=True)
class TelemetryNotEligible:
    """An eligibility decision prevents any public telemetry rows."""

    decision: Excluded | Undetermined

    def __post_init__(self) -> None:
        if type(self.decision) not in (Excluded, Undetermined):
            raise ExportEvidenceError("decision")


@dataclass(frozen=True, slots=True)
class TelemetryBlocked:
    """Curve evidence failure, independent of verified summary availability."""

    issues: tuple[tuple[TelemetryCheck, EvidenceGap], ...]

    def __post_init__(self) -> None:
        validate_exact_type(self.issues, tuple, "issues")
        for issue in self.issues:
            validate_exact_type(issue, tuple, "issues")
            if len(issue) != 2:
                raise ExportEvidenceError("issues")
            validate_exact_type(issue[0], TelemetryCheck, "issues")
            validate_exact_type(issue[1], EvidenceGap, "issues")
        if not self.issues or tuple(i[0] for i in self.issues) != tuple(
            e for e in TelemetryCheck if any(i[0] is e for i in self.issues)
        ):
            raise ExportEvidenceError("issues")


def project_telemetry(
    evidence: EligibilityEvidence,
    logged: LoggedSamples | EvidenceGap,
    attestation: ProducerSampleAttestation | EvidenceGap,
) -> TelemetryNotEligible | TelemetryBlocked | TelemetryVerifiedEmpty | TelemetryReady:
    """Release exact ordered matching claims only after independent eligibility."""
    decision = evaluate_eligibility(evidence)
    if type(decision) is not Eligible:
        return TelemetryNotEligible(cast(Excluded | Undetermined, decision))
    issues: list[tuple[TelemetryCheck, EvidenceGap]] = []
    for check, side, expected in (
        (TelemetryCheck.LOGGED, logged, LoggedSamples),
        (TelemetryCheck.ATTESTATION, attestation, ProducerSampleAttestation),
    ):
        if type(side) is EvidenceGap:
            issues.append((check, side))
        else:
            validate_exact_type(side, expected, check.value)
            if cast(LoggedSamples | ProducerSampleAttestation, side).source != decision.source:
                issues.append((check, EvidenceGap.UNBOUND))
    if issues:
        return TelemetryBlocked(tuple(issues))
    assert type(logged) is LoggedSamples
    assert type(attestation) is ProducerSampleAttestation
    problems = _pair_issues(logged, attestation)
    if problems:
        return TelemetryBlocked(problems)
    if not logged.samples:
        return TelemetryVerifiedEmpty(logged, attestation)
    return TelemetryReady(logged, attestation)
