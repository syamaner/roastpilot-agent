"""Offline export orchestration and pure mapping of independent operator intent."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Protocol, TypeAlias, TypeVar

from roastpilot_agent.cloud_sync.create_draft import CreateDraft, MetadataBlocked, curate_metadata
from roastpilot_agent.cloud_sync.curated_summary import (
    SessionTimeline,
    SummaryBlocked,
    SummaryNotEligible,
    SummaryReady,
    project_summary,
)
from roastpilot_agent.cloud_sync.curated_telemetry import (
    LoggedSamples,
    ProducerSampleAttestation,
    TelemetryBlocked,
    TelemetryNotEligible,
    TelemetryReady,
    TelemetryVerifiedEmpty,
    project_telemetry,
)
from roastpilot_agent.cloud_sync.eligibility import (
    EligibilityCheck,
    EligibilityEvidence,
    EvidenceGap,
    Excluded,
    ExcludedOutcome,
    ExportEvidenceError,
    MarkerEvidence,
    OutcomeEvidence,
    ProvenOrigin,
    PurposeEvidence,
    SourceBinding,
    StartEnrolment,
    Undetermined,
    cloud_run_key,
    evaluate_eligibility,
    validate_exact_type,
)
from roastpilot_agent.cloud_sync.intent import (
    ABSENT,
    Absent,
    ConsentSnapshot,
    PrivateNote,
    RoastSyncState,
)
from roastpilot_agent.models import RoastProfile


def apply_operator_edit(
    state: RoastSyncState,
    *,
    rating: int | None | Absent = ABSENT,
    notes: str | None | Absent = ABSENT,
) -> RoastSyncState:
    """Map one edit without acknowledging or persisting any candidate."""
    note = PrivateNote(notes) if isinstance(notes, str) else notes
    return state.edit(operator_rating=rating, operator_notes=note)


@dataclass(frozen=True, slots=True)
class SavedRunFacts:
    """Local immutable facts; private session and frozen profile are redacted."""

    run_id: str
    completed: bool
    outcome: str | None
    phase: str
    marker: int | None
    cloud_enrolled: int | None
    learning_consent: int | None
    session: str | None = field(repr=False)
    shared_session: bool
    profile: RoastProfile | EvidenceGap = field(repr=False)

    def __post_init__(self) -> None:
        for value, expected in (
            (self.run_id, str),
            (self.completed, bool),
            (self.phase, str),
            (self.shared_session, bool),
        ):
            validate_exact_type(value, expected, "facts")
        for value, expected in (
            (self.outcome, str),
            (self.marker, int),
            (self.cloud_enrolled, int),
            (self.learning_consent, int),
            (self.session, str),
        ):
            if value is not None:
                validate_exact_type(value, expected, "facts")
        if type(self.profile) not in (RoastProfile, EvidenceGap):
            raise ExportEvidenceError("profile")

    def eligibility(self, run_key: str) -> EligibilityEvidence:
        """Map stored facts without inventing external producer proof."""
        gap = EvidenceGap.MISSING
        if self.run_id != run_key.replace("-", ""):
            return _empty_eligibility(run_key, EvidenceGap.UNBOUND)
        binding: SourceBinding | EvidenceGap = gap
        if self.session is not None:
            binding = (
                EvidenceGap.CONTRADICTED
                if self.shared_session
                else SourceBinding(run_key, self.session)
            )
        enrolment: StartEnrolment | EvidenceGap = gap
        if self.cloud_enrolled is not None:
            enrolment = (
                StartEnrolment(run_key)
                if (
                    type(self.cloud_enrolled) is int
                    and self.cloud_enrolled == 1
                    and type(self.learning_consent) is int
                    and self.learning_consent in (0, 1)
                )
                else EvidenceGap.INVALID
            )
        marker: MarkerEvidence | EvidenceGap = gap
        if self.marker is not None:
            marker = (
                MarkerEvidence(run_key, bool(self.marker))
                if type(self.marker) is int and self.marker in (0, 1)
                else EvidenceGap.INVALID
            )
        outcome: OutcomeEvidence | EvidenceGap
        if not self.completed:
            outcome = OutcomeEvidence(run_key, False, ())
        elif self.outcome in ("aborted", "faulted"):
            outcome = OutcomeEvidence(run_key, True, (ExcludedOutcome(self.outcome),))
        elif self.outcome is None:
            outcome = gap
        elif self.outcome == "completed" and self.phase == "complete":
            outcome = OutcomeEvidence(run_key, True, ())
        else:
            outcome = EvidenceGap.CONTRADICTED
        return EligibilityEvidence(run_key, binding, enrolment, gap, marker, outcome, gap)


class RunFactsSource(Protocol):
    """Consumer-owned read port for saved local facts."""

    def read_export_facts(self, run_id: str) -> Awaitable[SavedRunFacts | None]:
        """Read one saved row, without deriving external proof."""
        ...


@dataclass(frozen=True, slots=True)
class SummaryEvidence:
    """Independent producer envelope; gaps are explicit, never inferred."""

    source: SourceBinding = field(repr=False)
    purpose: PurposeEvidence | EvidenceGap
    origin: ProvenOrigin | EvidenceGap = field(repr=False)
    timeline: SessionTimeline | EvidenceGap = field(repr=False)

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        self.source.__post_init__()
        for value, expected in (
            (self.purpose, PurposeEvidence),
            (self.origin, ProvenOrigin),
            (self.timeline, SessionTimeline),
        ):
            _validate_claim(value, expected)
        if type(self.timeline) is SessionTimeline:
            for item in (
                self.timeline.beans_added,
                self.timeline.first_crack,
                self.timeline.beans_dropped,
            ):
                if not isinstance(item, EvidenceGap):
                    item.__post_init__()


@dataclass(frozen=True, slots=True)
class CurveEvidence:
    """Independently supplied logged samples and producer attestation."""

    source: SourceBinding = field(repr=False)
    logged: LoggedSamples | EvidenceGap = field(repr=False)
    attestation: ProducerSampleAttestation | EvidenceGap = field(repr=False)

    def __post_init__(self) -> None:
        validate_exact_type(self.source, SourceBinding, "source")
        self.source.__post_init__()
        for value, expected in (
            (self.logged, LoggedSamples),
            (self.attestation, ProducerSampleAttestation),
        ):
            _validate_claim(value, expected)
            if not isinstance(value, EvidenceGap):
                for sample in value.samples:
                    sample.__post_init__()


def _validate_claim(value: object, expected: type) -> None:
    if type(value) is not EvidenceGap:
        validate_exact_type(value, expected, "evidence")
        value.__post_init__()  # type: ignore[attr-defined]


class SummaryEvidenceSource(Protocol):
    """Independent summary proof capability."""

    async def read_summary(self, source: SourceBinding) -> SummaryEvidence:
        """Read explicit purpose, origin and event evidence."""
        ...


class CurveEvidenceSource(Protocol):
    """Independent curve proof capability."""

    async def read_curve(self, source: SourceBinding) -> CurveEvidence:
        """Read logged samples and a separately established attestation."""
        ...


class NonExportingEvidence:
    """Default evidence source; no production verifier is implemented."""

    async def read_summary(self, source: SourceBinding) -> SummaryEvidence:
        """Return explicit missing producer proof."""
        return SummaryEvidence(
            source, EvidenceGap.MISSING, EvidenceGap.MISSING, EvidenceGap.MISSING
        )

    async def read_curve(self, source: SourceBinding) -> CurveEvidence:
        """Return explicit missing curve proof."""
        return CurveEvidence(source, EvidenceGap.MISSING, EvidenceGap.MISSING)


SummaryResult: TypeAlias = SummaryNotEligible | SummaryBlocked | SummaryReady
CurveResult: TypeAlias = (
    TelemetryNotEligible | TelemetryBlocked | TelemetryVerifiedEmpty | TelemetryReady
)


@dataclass(frozen=True, slots=True)
class ExportNotFound:
    """No saved run exists for this validated Cloud key."""

    run_key: str


@dataclass(frozen=True, slots=True)
class CreateReady:
    """Offline draft and saved consent for E2's future one-time state seed."""

    draft: CreateDraft = field(repr=False)
    consent: ConsentSnapshot = field(repr=False)

    @property
    def run_key(self) -> str:
        """Return the unchanged verified run key."""
        return self.draft.run_key


@dataclass(frozen=True, slots=True)
class CreateWithheld:
    """A summary or metadata decision withholds the draft."""

    run_key: str
    decision: SummaryNotEligible | SummaryBlocked | MetadataBlocked


@dataclass(frozen=True, slots=True)
class CurveWithheld:
    """No curve read is permitted without a verified summary."""

    run_key: str
    summary: SummaryNotEligible | SummaryBlocked


@dataclass(frozen=True, slots=True)
class CurvePrepared:
    """Curve-only projection; it never changes the verified summary draft."""

    run_key: str
    projection: CurveResult = field(repr=False)


def _empty_eligibility(key: str, gap: EvidenceGap) -> EligibilityEvidence:
    return EligibilityEvidence(key, gap, gap, gap, gap, gap, gap)


_Envelope = TypeVar("_Envelope", SummaryEvidence, CurveEvidence)


async def _read_evidence(
    read: Callable[[], Awaitable[_Envelope]], expected: type[_Envelope]
) -> _Envelope | EvidenceGap:
    try:
        result = await read()
    except ExportEvidenceError:
        return EvidenceGap.INVALID
    except Exception:
        return EvidenceGap.MISSING
    try:
        validate_exact_type(result, expected, "evidence")
        result.__post_init__()
        return result
    except Exception:
        return EvidenceGap.INVALID


class ExportPreparation:
    """Offline composition only; runtime composition never constructs this service."""

    def __init__(
        self,
        facts: RunFactsSource,
        *,
        summary: SummaryEvidenceSource | None = None,
        curve: CurveEvidenceSource | None = None,
    ) -> None:
        """Inject independently replaceable facts, summary and curve capabilities."""
        self._facts = facts
        self._summary_source = summary if summary is not None else NonExportingEvidence()
        self._curve_source = curve if curve is not None else NonExportingEvidence()

    async def _summary(
        self, run_id: str
    ) -> tuple[SavedRunFacts | None, EligibilityEvidence, SummaryResult] | ExportNotFound:
        key = cloud_run_key(run_id)  # malformed IDs fail before any port call
        facts: SavedRunFacts | EvidenceGap | None
        try:
            facts = await self._facts.read_export_facts(run_id)
        except ExportEvidenceError:
            facts = EvidenceGap.INVALID
        except Exception:
            facts = EvidenceGap.MISSING
        if facts is None:
            return ExportNotFound(key)
        gap = facts if isinstance(facts, EvidenceGap) else None
        try:
            validate_exact_type(facts, SavedRunFacts, "facts")
            assert isinstance(facts, SavedRunFacts)
            facts.__post_init__()
            evidence = facts.eligibility(key)
        except Exception:
            evidence = _empty_eligibility(key, gap or EvidenceGap.INVALID)
            decision = evaluate_eligibility(evidence)
            assert isinstance(decision, Undetermined)
            return None, evidence, SummaryNotEligible(decision)
        local = evaluate_eligibility(evidence)
        if type(local) is Excluded or (
            type(local) is Undetermined
            and any(
                check not in (EligibilityCheck.PURPOSE, EligibilityCheck.ORIGIN)
                for check, _ in local.issues
            )
        ):
            return facts, evidence, SummaryNotEligible(local)
        assert type(evidence.binding) is SourceBinding
        source = evidence.binding
        envelope = await _read_evidence(
            lambda: self._summary_source.read_summary(source), SummaryEvidence
        )
        if isinstance(envelope, EvidenceGap):
            evidence = replace(evidence, purpose=envelope, origin=envelope)
            timeline = envelope
        elif envelope.source != source:
            evidence = replace(evidence, purpose=EvidenceGap.UNBOUND, origin=EvidenceGap.UNBOUND)
            timeline = EvidenceGap.UNBOUND
        else:
            evidence = replace(evidence, purpose=envelope.purpose, origin=envelope.origin)
            timeline = envelope.timeline
        return facts, evidence, project_summary(evidence, timeline)

    async def prepare_create(self, run_id: str) -> CreateReady | CreateWithheld | ExportNotFound:
        """Prepare a draft from saved facts and independently verified summary only."""
        result = await self._summary(run_id)
        if isinstance(result, ExportNotFound):
            return result
        facts, evidence, summary = result
        if not isinstance(summary, SummaryReady):
            return CreateWithheld(evidence.run_key, summary)
        assert facts is not None
        metadata = (
            curate_metadata(facts.profile)
            if isinstance(facts.profile, RoastProfile)
            else MetadataBlocked(("profile",))
        )
        if isinstance(metadata, MetadataBlocked):
            return CreateWithheld(evidence.run_key, metadata)
        return CreateReady(
            CreateDraft(metadata, summary.summary), ConsentSnapshot(facts.learning_consent == 1)
        )

    async def prepare_curve(self, run_id: str) -> CurvePrepared | CurveWithheld | ExportNotFound:
        """Require a same-source verified summary before even reading curve evidence."""
        result = await self._summary(run_id)
        if isinstance(result, ExportNotFound):
            return result
        _, evidence, summary = result
        if not isinstance(summary, SummaryReady):
            return CurveWithheld(evidence.run_key, summary)
        source = summary.summary.source
        envelope = await _read_evidence(
            lambda: self._curve_source.read_curve(source), CurveEvidence
        )
        if isinstance(envelope, EvidenceGap):
            logged = attestation = envelope
        elif envelope.source != source:
            logged = attestation = EvidenceGap.UNBOUND
        else:
            logged, attestation = envelope.logged, envelope.attestation
        return CurvePrepared(evidence.run_key, project_telemetry(evidence, logged, attestation))
