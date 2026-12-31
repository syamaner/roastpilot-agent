# pyright: reportPrivateUsage=false
"""Closed draft and evidence-port contracts, including full offline composition."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from roastpilot_agent.api import create_app
from roastpilot_agent.cloud_sync.application import (
    CreateReady,
    CreateWithheld,
    CurveEvidence,
    CurvePrepared,
    CurveWithheld,
    ExportNotFound,
    ExportPreparation,
    NonExportingEvidence,
    SavedRunFacts,
    SummaryEvidence,
)
from roastpilot_agent.cloud_sync.create_draft import (
    UNRESOLVED_CREATE_KEYS,
    CreateDraft,
    MetadataBlocked,
    PublicRoastMetadata,
    curate_metadata,
)
from roastpilot_agent.cloud_sync.curated_summary import (
    CuratedSummary,
    ObservedEvent,
    RoastEvent,
    SessionTimeline,
    SummaryBlocked,
    SummaryNotEligible,
    VerifiedEventAbsence,
)
from roastpilot_agent.cloud_sync.curated_telemetry import (
    LoggedSamples,
    ProducerSampleAttestation,
    TelemetryBlocked,
    TelemetryReady,
    TelemetrySample,
)
from roastpilot_agent.cloud_sync.eligibility import (
    EligibilityCheck,
    EvidenceGap,
    ExportEvidenceError,
    OutcomeEvidence,
    ProvenOrigin,
    PurposeEvidence,
    RunPurpose,
    SourceBinding,
    Undetermined,
    cloud_run_key,
)
from roastpilot_agent.models import RoastStyle
from roastpilot_agent.store import RoastStore
from tests.test_api import _profile
from tests.test_cloud_sync_enrolment import finish, start
from tests.test_store import fetch_one

pytest_plugins = ["tests.test_cloud_sync_enrolment"]

RUN = "a" * 32
KEY = cloud_run_key(RUN)
SOURCE = SourceBinding(KEY, "private-session-sentinel")
ORIGIN = datetime(2026, 12, 1, 1, 2, 3, tzinfo=UTC)


def timeline(source: SourceBinding = SOURCE) -> SessionTimeline:
    """Independent synthetic producer proof, unrelated to files or saved clock."""
    return SessionTimeline(
        source,
        ObservedEvent(source, RoastEvent.BEANS_ADDED, 20, None),
        VerifiedEventAbsence(source, RoastEvent.FIRST_CRACK),
        ObservedEvent(source, RoastEvent.BEANS_DROPPED, 650, None),
    )


def facts(**changes: Any) -> SavedRunFacts:
    return replace(
        SavedRunFacts(
            RUN, True, "completed", "complete", 0, 1, 1, SOURCE.session_key, False, _profile()
        ),
        **changes,
    )


class Facts:
    """Replaceable synthetic local-facts port."""

    def __init__(self, value: Any = None) -> None:
        self.value = value
        self.calls = 0

    async def read_export_facts(self, run_id: str) -> Any:
        self.calls += 1
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


class SyntheticEvidence:
    """Independently authored proof; never reads saved files or manifest."""

    def __init__(self) -> None:
        self.summary_calls = 0
        self.curve_calls = 0
        self.summary_change: dict[str, Any] = {}
        self.curve_change: dict[str, Any] = {}
        self.summary_error: BaseException | None = None
        self.curve_error: BaseException | None = None
        self.curve_gap: EvidenceGap | None = None

    async def read_summary(self, source: SourceBinding) -> SummaryEvidence:
        self.summary_calls += 1
        if self.summary_error is not None:
            raise self.summary_error
        return replace(
            SummaryEvidence(
                source,
                PurposeEvidence(source.run_key, RunPurpose.NORMAL),
                ProvenOrigin(source, ORIGIN),
                timeline(source),
            ),
            **self.summary_change,
        )

    async def read_curve(self, source: SourceBinding) -> CurveEvidence:
        self.curve_calls += 1
        if self.curve_error is not None:
            raise self.curve_error
        sample = TelemetrySample(25.0, 142.0, None, 30, 40)
        return replace(
            CurveEvidence(
                source,
                self.curve_gap or LoggedSamples(source, (sample,)),
                self.curve_gap or ProducerSampleAttestation(source, (sample,)),
            ),
            **self.curve_change,
        )


def preparation(value: Any = None) -> tuple[ExportPreparation, SyntheticEvidence]:
    source = SyntheticEvidence()
    return ExportPreparation(
        Facts(facts() if value is None else value), summary=source, curve=source
    ), source


def summary() -> CuratedSummary:
    t = timeline()
    assert isinstance(t.beans_added, ObservedEvent)
    assert isinstance(t.first_crack, VerifiedEventAbsence)
    assert isinstance(t.beans_dropped, ObservedEvent)
    return CuratedSummary(
        SOURCE, ProvenOrigin(SOURCE, ORIGIN), t.beans_added, t.first_crack, t.beans_dropped
    )


def test_metadata_closed_fields() -> None:
    profile = _profile().model_copy(
        update={
            "description": "private-description",
            "farm": "private-farm",
            "country": "private-country",
            "source_url": "https://private.invalid",
            "altitude_m": 987,
            "bean_species": "robusta",
            "is_blend": True,
            "processing": "anaerobic",
            "charge_guidance_min_c": 173.0,
            "charge_guidance_max_c": 198.0,
            "initial_heat_percent": 94,
            "initial_fan_percent": 67,
            "pre_fc_heat": 91,
            "pre_fc_fan": 41,
            "target_drop_temp_c": 211.0,
            "target_development_percent": 17.0,
            "first_crack_bean_temp_c": 180.0,
        }
    )
    metadata = curate_metadata(profile)
    assert isinstance(metadata, PublicRoastMetadata)
    assert metadata.profile_name == profile.name
    assert metadata.bean_weight_g == profile.bean_weight_grams
    assert all(
        v not in repr(metadata)
        for v in ("private-description", "private-farm", "private-country", "private.invalid")
    )
    assert "987" not in repr(metadata)
    assert "robusta" not in repr(metadata)
    assert "anaerobic" not in repr(metadata)
    output = CreateDraft(metadata, summary()).to_fields()
    assert "altitude_m" not in output
    assert (
        not (
            set(type(profile).model_fields)
            - {"name", "bean_origin", "bean_varietal", "bean_weight_grams", "roast_style"}
        )
        & output.keys()
    )
    assert set(metadata.__dataclass_fields__) == {
        "bean_origin",
        "bean_varietal",
        "bean_weight_g",
        "profile_name",
        "roast_level",
    }


@pytest.mark.parametrize("field", ["bean_origin", "bean_varietal", "name"])
@pytest.mark.parametrize(
    "text", ["host 192.168.1.2", "host abcd:12:34", "::1", "ab::", "210 °F", "210 ° f", "210 ℉"]
)
def test_metadata_rejects_not_scrubs(field: str, text: str) -> None:
    # SQL's exact patterns, no normalisation or extra flags.
    result = curate_metadata(_profile().model_copy(update={field: text}))
    assert result == MetadataBlocked(("profile_name" if field == "name" else field,))
    assert text not in repr(result)


def test_missing_level_stays_null() -> None:
    metadata = curate_metadata(
        _profile().model_copy(update={"roast_style": None, "bean_varietal": None})
    )
    assert isinstance(metadata, PublicRoastMetadata)
    draft = CreateDraft(metadata, summary())
    assert draft.to_fields()["roast_level"] is None
    assert draft.to_fields()["bean_varietal"] is None


@pytest.mark.parametrize("weight", [True, float("nan"), float("inf"), 0, -1, "250"])
def test_metadata_requires_positive_finite_weight(weight: Any) -> None:
    result = curate_metadata(_profile().model_copy(update={"bean_weight_grams": weight}))
    assert result == MetadataBlocked(("bean_weight_g",))
    with pytest.raises(ExportEvidenceError, match="bean_weight_g"):
        PublicRoastMetadata("Origin", None, weight, "Name", None)


@pytest.mark.parametrize("style", ["light", object(), 1])
def test_metadata_style_validated_before_value(style: Any) -> None:
    assert curate_metadata(_profile().model_copy(update={"roast_style": style})) == MetadataBlocked(
        ("roast_level",)
    )


@pytest.mark.parametrize("level", ["unknown", "°F", "1.2.3.4", "::1"])
def test_metadata_constructor_guards(level: str) -> None:
    with pytest.raises(ExportEvidenceError, match="roast_level"):
        PublicRoastMetadata("Origin", "Varietal", 250, "Name", level)


@pytest.mark.parametrize("populated", [False, True])
def test_draft_exact_keys_and_baseline(populated: bool) -> None:
    profile = _profile()
    if populated:
        profile = type(profile).model_validate(
            {
                **profile.model_dump(),
                "bean_origin": "Distinct public origin",
                "bean_varietal": "Distinct public varietal",
                "bean_weight_grams": 287.5,
                "name": "Distinct public profile",
                "roast_style": RoastStyle.DARK,
            }
        )
    metadata = curate_metadata(profile)
    assert isinstance(metadata, PublicRoastMetadata)
    draft = CreateDraft(metadata, summary())
    fields = draft.to_fields()
    assert set(fields) == {
        "bean_origin",
        "bean_varietal",
        "bean_weight_g",
        "profile_name",
        "roast_level",
        "visibility",
        "operator_rating",
        "operator_notes",
        "contributed_to_learning",
        "roasted_at_utc",
        "summary",
    }
    assert fields["bean_origin"] == profile.bean_origin
    assert fields["bean_varietal"] == profile.bean_varietal
    assert fields["bean_weight_g"] == profile.bean_weight_grams
    assert fields["profile_name"] == profile.name
    assert fields["roast_level"] == ("dark" if populated else None)
    assert fields["operator_rating"] is fields["operator_notes"] is None
    assert fields["contributed_to_learning"] is False
    assert fields["visibility"] == "unlisted"
    assert fields["roasted_at_utc"] is ORIGIN
    assert fields["summary"] == summary().to_payload()
    assert draft.run_key == KEY
    assert UNRESOLVED_CREATE_KEYS == ("public_slug", "artifact_kinds")
    fields["summary"] = "changed"
    assert draft.to_fields()["summary"] != "changed"


@pytest.mark.parametrize(
    "changes,check,gap",
    [
        (
            {"cloud_enrolled": None, "learning_consent": None},
            EligibilityCheck.ENROLMENT,
            EvidenceGap.MISSING,
        ),
        ({"marker": None}, EligibilityCheck.MARKER, EvidenceGap.MISSING),
        ({"session": None}, EligibilityCheck.BINDING, EvidenceGap.MISSING),
        ({"shared_session": True}, EligibilityCheck.BINDING, EvidenceGap.CONTRADICTED),
        ({"completed": False}, EligibilityCheck.OUTCOME, None),
        ({"outcome": None}, EligibilityCheck.OUTCOME, EvidenceGap.MISSING),
        ({"phase": "faulted"}, EligibilityCheck.OUTCOME, EvidenceGap.CONTRADICTED),
        ({"cloud_enrolled": 0}, EligibilityCheck.ENROLMENT, EvidenceGap.INVALID),
        ({"learning_consent": 2}, EligibilityCheck.ENROLMENT, EvidenceGap.INVALID),
        ({"marker": 2}, EligibilityCheck.MARKER, EvidenceGap.INVALID),
    ],
)
def test_saved_fact_mapping(
    changes: dict[str, Any], check: EligibilityCheck, gap: EvidenceGap | None
) -> None:
    result = facts(**changes).eligibility(KEY)
    actual = getattr(result, check.value)
    if gap is None:
        assert actual == OutcomeEvidence(KEY, False, ())
    else:
        assert actual is gap


@pytest.mark.parametrize("outcome", ["aborted", "faulted", "completed"])
def test_saved_fact_outcomes(outcome: str) -> None:
    evidence = facts(outcome=outcome).eligibility(KEY)
    assert isinstance(evidence.outcome, OutcomeEvidence)
    assert evidence.outcome.completed
    assert tuple(e.value for e in evidence.outcome.exclusions) == (
        () if outcome == "completed" else (outcome,)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"marker": 1},
        {"cloud_enrolled": None, "learning_consent": None},
        {"session": None},
        {"outcome": "aborted"},
        {"outcome": "faulted"},
        {"completed": False},
    ],
)
async def test_ineligible_run_calls_no_source(changes: dict[str, Any]) -> None:
    service, source = preparation(facts(**changes))
    assert isinstance(await service.prepare_create(RUN), CreateWithheld)
    assert isinstance(await service.prepare_curve(RUN), CurveWithheld)
    assert source.summary_calls == source.curve_calls == 0


@pytest.mark.asyncio
async def test_nonexporting_source_never_ready() -> None:
    service = ExportPreparation(Facts(facts()))
    created = await service.prepare_create(RUN)
    curve = await service.prepare_curve(RUN)
    assert isinstance(created, CreateWithheld)
    assert isinstance(curve, CurveWithheld)
    assert isinstance(created.decision, SummaryNotEligible)
    assert isinstance(created.decision.decision, Undetermined)
    assert (EligibilityCheck.PURPOSE, EvidenceGap.MISSING) in created.decision.decision.issues
    assert (EligibilityCheck.ORIGIN, EvidenceGap.MISSING) in created.decision.decision.issues


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["purpose", "origin", "timeline", "beans_added", "first_crack", "beans_dropped"]
)
async def test_each_external_proof_required(field: str) -> None:
    service, source = preparation()
    if field in ("purpose", "origin", "timeline"):
        source.summary_change[field] = EvidenceGap.MISSING
    else:
        source.summary_change["timeline"] = replace(timeline(), **{field: EvidenceGap.MISSING})
    assert isinstance(await service.prepare_create(RUN), CreateWithheld)
    assert isinstance(await service.prepare_curve(RUN), CurveWithheld)
    assert source.curve_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", [EvidenceGap.MISSING, EvidenceGap.INVALID, "foreign"])
async def test_curve_requires_same_source_verified_timeline(gap: EvidenceGap | str) -> None:
    service, source = preparation()
    source.summary_change["timeline"] = (
        gap
        if isinstance(gap, EvidenceGap)
        else timeline(SourceBinding(cloud_run_key("b" * 32), "foreign"))
    )
    result = await service.prepare_curve(RUN)
    assert isinstance(result, CurveWithheld)
    assert isinstance(result.summary, SummaryBlocked)
    assert source.curve_calls == 0
    source.summary_change.clear()
    retried = await service.prepare_curve(RUN)
    assert isinstance(retried, CurvePrepared)
    assert isinstance(retried.projection, TelemetryReady)


@pytest.mark.asyncio
@pytest.mark.parametrize("port", ["summary", "curve"])
@pytest.mark.parametrize(
    "foreign", [SourceBinding(cloud_run_key("b" * 32), "foreign"), SourceBinding(KEY, "foreign")]
)
async def test_foreign_envelope_unbound(port: str, foreign: SourceBinding) -> None:
    service, source = preparation()
    getattr(source, port + "_change")["source"] = foreign
    result = await (
        service.prepare_create(RUN) if port == "summary" else service.prepare_curve(RUN)
    )
    if isinstance(result, CreateWithheld):
        assert isinstance(result.decision, SummaryNotEligible)
        assert isinstance(result.decision.decision, Undetermined)
        assert all(gap is EvidenceGap.UNBOUND for _, gap in result.decision.decision.issues)
    else:
        assert isinstance(result, CurvePrepared)
        assert isinstance(result.projection, TelemetryBlocked)
        assert all(gap is EvidenceGap.UNBOUND for _, gap in result.projection.issues)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["purpose", "origin", "timeline", "event", "logged", "attestation"]
)
async def test_foreign_nested_source_blocks(field: str) -> None:
    service, source = preparation()
    foreign = SourceBinding(cloud_run_key("b" * 32), "foreign")
    if field == "purpose":
        source.summary_change[field] = PurposeEvidence(foreign.run_key, RunPurpose.NORMAL)
    elif field == "origin":
        source.summary_change[field] = ProvenOrigin(foreign, ORIGIN)
    elif field == "timeline":
        source.summary_change[field] = timeline(foreign)
    elif field == "event":
        source.summary_change["timeline"] = replace(
            timeline(), first_crack=VerifiedEventAbsence(foreign, RoastEvent.FIRST_CRACK)
        )
    else:
        source.curve_change[field] = (
            LoggedSamples(foreign, ())
            if field == "logged"
            else ProducerSampleAttestation(foreign, ())
        )
    result = await service.prepare_curve(RUN)
    assert isinstance(result, CurveWithheld) or (
        isinstance(result, CurvePrepared) and isinstance(result.projection, TelemetryBlocked)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("port", ["summary", "curve"])
@pytest.mark.parametrize(
    "error,gap",
    [
        (ExportEvidenceError("private-error"), EvidenceGap.INVALID),
        (RuntimeError("private-error"), EvidenceGap.MISSING),
        ("malformed", EvidenceGap.INVALID),
    ],
)
async def test_source_errors_are_isolated(
    port: str, error: BaseException | str, gap: EvidenceGap
) -> None:
    service, source = preparation()
    if isinstance(error, BaseException):
        setattr(source, port + "_error", error)
    else:

        async def malformed(source: SourceBinding) -> Any:
            return {"private-error": 123}

        setattr(source, "read_" + port, malformed)
    result = await (
        service.prepare_create(RUN) if port == "summary" else service.prepare_curve(RUN)
    )
    assert "private-error" not in repr(result)
    if isinstance(result, CreateWithheld):
        assert isinstance(result.decision, SummaryNotEligible)
        assert isinstance(result.decision.decision, Undetermined)
        assert all(g is gap for _, g in result.decision.decision.issues)
    else:
        assert isinstance(result, CurvePrepared)
        assert isinstance(result.projection, TelemetryBlocked)
        assert all(g is gap for _, g in result.projection.issues)


@pytest.mark.asyncio
@pytest.mark.parametrize("port", ["summary", "curve"])
async def test_source_cancellation_propagates(port: str) -> None:
    service, source = preparation()
    setattr(source, port + "_error", asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await (service.prepare_create(RUN) if port == "summary" else service.prepare_curve(RUN))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value", [object(), RuntimeError("private-facts"), ExportEvidenceError("private-facts")]
)
async def test_malformed_facts_are_typed_gaps(value: Any) -> None:
    service, source = preparation(value)
    result = await service.prepare_create(RUN)
    assert isinstance(result, CreateWithheld)
    assert "private-facts" not in repr(result)
    assert source.summary_calls == 0


@pytest.mark.asyncio
async def test_returned_facts_bound_to_request() -> None:
    service, source = preparation(facts(run_id="b" * 32))
    result = await service.prepare_create(RUN)
    assert isinstance(result, CreateWithheld)
    assert isinstance(result.decision, SummaryNotEligible)
    assert isinstance(result.decision.decision, Undetermined)
    assert all(g is EvidenceGap.UNBOUND for _, g in result.decision.decision.issues)
    assert source.summary_calls == 0


@pytest.mark.asyncio
async def test_not_found_and_malformed_id() -> None:
    port = Facts()
    service = ExportPreparation(port)
    assert await service.prepare_create(RUN) == ExportNotFound(KEY)
    assert await service.prepare_curve(RUN) == ExportNotFound(KEY)
    for value in ("bad-private-id", True, "A" * 32):
        with pytest.raises(ExportEvidenceError) as error:
            await service.prepare_create(value)  # type: ignore[arg-type]
        assert str(value) not in str(error.value)
    assert port.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("source_class", [NonExportingEvidence, SyntheticEvidence])
async def test_evidence_port_contract(source_class: Any) -> None:
    source = source_class()
    before = repr(source)
    for binding in (SOURCE, SourceBinding(cloud_run_key("b" * 32), "second")):
        first = await source.read_summary(binding)
        second = await source.read_summary(binding)
        curve = await source.read_curve(binding)
        assert type(first) is SummaryEvidence and first.source == binding and first == second
        assert type(curve) is CurveEvidence and curve.source == binding
        assert "private-session-sentinel" not in repr(first)
        assert "private-session-sentinel" not in repr(curve)
    assert repr(source) == before


@pytest.mark.asyncio
async def test_duplicate_session_blocks_both_runs(store: RoastStore) -> None:
    for run_id in (RUN, "b" * 32):
        from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
        from roastpilot_agent.config import AppConfig
        from roastpilot_agent.models import RoastPhase

        await store.create_run(
            run_id=run_id,
            profile=_profile(),
            config=AppConfig(),
            agent_phase=RoastPhase.STARTING,
            enrolment=ConsentSnapshot(True),
            test_run=False,
        )
        await store.complete_run(
            run_id=run_id,
            outcome="completed",
            agent_phase=RoastPhase.COMPLETE,
            mcp_session_id=SOURCE.session_key,
        )
    source = SyntheticEvidence()
    service = ExportPreparation(store, summary=source, curve=source)
    for run_id in (RUN, "b" * 32):
        result = await service.prepare_create(run_id)
        assert isinstance(result, CreateWithheld)
        assert isinstance(result.decision, SummaryNotEligible)
        assert isinstance(result.decision.decision, Undetermined)
        assert (
            EligibilityCheck.BINDING,
            EvidenceGap.CONTRADICTED,
        ) in result.decision.decision.issues
    assert source.summary_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [True, False])
@pytest.mark.parametrize("consent", [True, False])
async def test_offline_composition(store: RoastStore, marker: bool, consent: bool) -> None:
    service, _, _, run_id = await start(store, marker=marker, consent=consent)
    await finish(service)
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service)), base_url="http://test"
    ) as client:
        assert (
            await client.post(
                f"/api/roasts/{run_id}/rating", json={"stars": 5, "notes": "private-note-sentinel"}
            )
        ).status_code == 200
    await service.shutdown()
    path = store._db_path
    await store.close()
    reopened = RoastStore(path)
    await reopened.initialize()
    try:
        source = SyntheticEvidence()
        source.curve_gap = EvidenceGap.MISSING
        preparation = ExportPreparation(reopened, summary=source, curve=source)
        draft = await preparation.prepare_create(run_id)
        if marker:
            assert isinstance(draft, CreateWithheld)
            assert isinstance(await preparation.prepare_curve(run_id), CurveWithheld)
            assert source.summary_calls == source.curve_calls == 0
            return
        assert isinstance(draft, CreateReady)
        assert draft.consent.contributes_to_learning is consent
        assert draft.draft.metadata.profile_name == _profile().name
        assert await fetch_one(
            reopened, "SELECT operator_rating, operator_notes FROM roast_runs"
        ) == (5, "private-note-sentinel")
        assert draft.draft.to_fields()["operator_rating"] is None
        assert draft.draft.to_fields()["operator_notes"] is None
        assert draft.draft.to_fields()["roasted_at_utc"] == ORIGIN
        assert source.curve_calls == 0
        missing = await preparation.prepare_curve(run_id)
        assert isinstance(missing, CurvePrepared) and isinstance(
            missing.projection, TelemetryBlocked
        )
        source.curve_gap = EvidenceGap.INVALID
        invalid = await preparation.prepare_curve(run_id)
        assert isinstance(invalid, CurvePrepared) and isinstance(
            invalid.projection, TelemetryBlocked
        )
        source.curve_gap = None
        valid = await preparation.prepare_curve(run_id)
        assert isinstance(valid, CurvePrepared) and isinstance(valid.projection, TelemetryReady)
        assert all(r.run_key == cloud_run_key(run_id) for r in (draft, missing, invalid, valid))
        assert await preparation.prepare_create(run_id) == draft
        saved = await reopened.read_export_facts(run_id)
        assert saved is not None and saved.profile == _profile()
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_invalid_saved_profile_blocks_create_only(store: RoastStore) -> None:
    # Synthetic corruption before completion, without changing any shipped trigger.
    service, _, _, run_id = await start(store)
    await store.connection.execute(
        "UPDATE roast_runs SET profile_json='invalid-private-profile' WHERE id=?", (run_id,)
    )
    await finish(service)
    source = SyntheticEvidence()
    preparation = ExportPreparation(store, summary=source, curve=source)
    result = await preparation.prepare_create(run_id)
    assert isinstance(result, CreateWithheld) and result.decision == MetadataBlocked(("profile",))
    curve = await preparation.prepare_curve(run_id)
    assert isinstance(curve, CurvePrepared) and isinstance(curve.projection, TelemetryReady)
    assert "invalid-private-profile" not in repr(await store.read_export_facts(run_id))
    await service.shutdown()


@pytest.mark.asyncio
async def test_private_values_absent_everywhere(
    store: RoastStore, caplog: pytest.LogCaptureFixture
) -> None:
    from roastpilot_agent.advisor import FakeAdvisor
    from roastpilot_agent.api import RoastService
    from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
    from roastpilot_agent.models import SseEventType
    from tests.conftest import FakeClock
    from tests.test_api import _live_decision
    from tests.test_cloud_sync_enrolment import Wire, adapter, export_result

    class PrivacyWire(Wire):
        bean = 178.0
        env = 185.0
        t0 = False
        fc = False

        async def __call__(self, tool: str, args: dict[str, object]) -> Any:
            result = await super().__call__(tool, args)
            if tool == "get_roast_state":
                result["device_state"]["bean_temp_c"] = self.bean
                result["device_state"]["env_temp_c"] = self.env
                result["t0_status"]["status"] = "detected" if self.t0 else "pending"
                result["first_crack_status"]["status"] = "detected" if self.fc else "pending"
                result["elapsed_monotonic_seconds"] = clock.now
                result["events"] = []
            return result

    wire = PrivacyWire()
    wire.session = "disjoint-private-session-identity"
    control = adapter(wire)
    clock = FakeClock()
    advisor = FakeAdvisor(default_decision=_live_decision())
    service = RoastService(
        store,
        roaster=control,
        advisor=advisor,
        clock=clock,
        run_loop=False,
        _start_enrolment=ConsentSnapshot(False),
    )
    queue = service.events.subscribe()
    public: list[Any] = []
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/roasts", json={**_profile().model_dump(mode="json"), "test_run": False}
        )
        assert response.status_code == 201
        public.append(response.text)
        run_id = response.json()["id"]
        assert service.runner is not None
        clock.advance(1)
        assert not await service.runner.tick_once()
        wire.bean, wire.env, wire.t0 = 95.0, 150.0, True
        for _ in range(3):
            clock.advance(1)
            assert not await service.runner.tick_once()
        assert service.runner._controller.phase.value == "roasting_pre_first_crack"
        wire.bean, wire.env, wire.fc = 180.0, 205.0, True
        clock.advance(1)
        assert not await service.runner.tick_once()
        assert service.runner._controller.phase.value == "development"

        class Exporter:
            async def export_roast_log(self) -> Any:
                return export_result(wire.session, True)

        service.runner._exporter = Exporter()
        await finish(service)
        await service.runner._flush_events()
        for path in (
            "/api/health",
            "/api/roasts",
            f"/api/roasts/{run_id}",
            f"/api/roasts/{run_id}/timeline",
            f"/api/roasts/{run_id}/telemetry",
            f"/api/roasts/{run_id}/log",
        ):
            response = await client.get(path)
            assert response.status_code == 200, (path, response.text)
            public.append(response.text)
    for table in ("roast_events", "telemetry_snapshots", "advisor_decisions", "safety_evaluations"):
        rows = [tuple(r) for r in await store.connection.execute_fetchall(f"SELECT * FROM {table}")]
        assert rows, table
        public.append(rows)
    assert advisor.contexts
    public.append([c.model_dump() for c in advisor.contexts])
    frames = [queue.get_nowait() for _ in range(queue.qsize())]
    assert any(f.event is SseEventType.TELEMETRY for f in frames)
    assert any(f.event is SseEventType.ADVISORY for f in frames)
    assert any(f.event is SseEventType.LOGS_EXPORTED for f in frames)
    public.append([f.render() for f in frames])
    public.append(await fetch_one(store, "SELECT export_manifest_json FROM roast_runs"))
    public.append(repr(service.runner._controller.snapshot()))
    public.append(caplog.text)
    for forbidden in (
        wire.session,
        "cloud_enrolled",
        "learning_consent",
        "ConsentSnapshot",
        "run_start_identity",
    ):
        assert forbidden not in repr(public)
    await service.shutdown()


@pytest.mark.asyncio
async def test_missing_saved_run_uses_real_store(store: RoastStore) -> None:
    assert await ExportPreparation(store).prepare_create(RUN) == ExportNotFound(KEY)


def test_malformed_saved_facts_constructor_is_value_free() -> None:
    with pytest.raises(ExportEvidenceError, match="profile") as error:
        facts(profile="private-malformed-profile")
    assert "private-malformed-profile" not in str(error.value)


def test_metadata_invalid_profile_and_draft_constructor() -> None:
    assert curate_metadata(None) == MetadataBlocked(("profile",))  # type: ignore[arg-type]
    with pytest.raises(ExportEvidenceError, match="draft"):
        CreateDraft(None, summary())  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [True, False])
async def test_private_sql_parameters_redact_real_driver_debug(
    store: RoastStore, caplog: pytest.LogCaptureFixture, ready: bool
) -> None:
    import logging

    from roastpilot_agent.api import RoastService
    from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
    from roastpilot_agent.models import OperatorRatingRequest
    from tests.test_cloud_sync_enrolment import Wire, adapter, export_result

    session = "sql-private-session-sentinel"
    note = "sql-private-note-sentinel"
    wire = Wire()
    wire.session = session
    control = adapter(wire)
    service = RoastService(
        store, roaster=control, run_loop=False, _start_enrolment=ConsentSnapshot(True)
    )

    class Exporter:
        async def export_roast_log(self) -> Any:
            return export_result(session, ready)

    with caplog.at_level(logging.DEBUG, logger="aiosqlite"):
        detail = await service.start_roast(_profile(), test_run=False)
        assert service.runner is not None
        service.runner._exporter = Exporter()
        await finish(service)
        await service.rate(detail.id, OperatorRatingRequest(stars=4, notes=note))
        saved = await store.read_export_facts(detail.id)
        assert saved is not None and saved.session == session
        assert saved.cloud_enrolled == saved.learning_consent == 1
    driver = [r for r in caplog.records if r.name == "aiosqlite"]
    assert driver and any("executing" in r.getMessage() for r in driver)
    private_operations = [r.getMessage() for r in driver if "_PrivateParameters" in r.getMessage()]
    assert any("INSERT INTO roast_runs" in m for m in private_operations)
    assert any("COALESCE(mcp_session_id" in m for m in private_operations)
    assert any("operator_notes = CASE" in m for m in private_operations)
    assert any("SELECT r.id" in m for m in private_operations)
    assert all("_PrivateParameters(<redacted>)" in m for m in private_operations)
    assert session not in caplog.text and note not in caplog.text
    app_records = [r.getMessage() for r in caplog.records if r.name.startswith("roastpilot_agent")]
    assert all(session not in m and note not in m for m in app_records)
    # Verify persisted values outside capture; tests never weaken or disable the driver logger.
    assert await fetch_one(
        store,
        "SELECT mcp_session_id, cloud_enrolled, learning_consent,"
        " operator_rating, operator_notes FROM roast_runs",
    ) == (session, 1, 1, 4, note)
    await service.shutdown()


def test_private_parameter_sequence_preserves_values_with_redacted_repr() -> None:
    from roastpilot_agent.store import _private_parameters

    values = ("private-session", "private-note", 1, 0, None)
    parameters = _private_parameters(*values)
    assert tuple(parameters) == values
    assert repr(parameters) == str(parameters) == "_PrivateParameters(<redacted>)"
    assert "private-session" not in repr(parameters)
    assert "private-note" not in repr(parameters)


@pytest.mark.asyncio
async def test_ready_result_reprs_do_not_reveal_nested_sources() -> None:
    service, _ = preparation()
    created = await service.prepare_create(RUN)
    curve = await service.prepare_curve(RUN)
    assert isinstance(created, CreateReady)
    assert isinstance(curve, CurvePrepared) and isinstance(curve.projection, TelemetryReady)
    assert created.draft.summary.source.session_key == SOURCE.session_key
    assert curve.projection.source.session_key == SOURCE.session_key
    assert SOURCE.session_key not in repr(created)
    assert SOURCE.session_key not in repr(curve)


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["start_roast_session", "set_recording_metadata"])
async def test_new_run_completed_before_older_duplicate_stays_blocked(
    tmp_path: Any, pause: str
) -> None:
    from roastpilot_agent.api import RoastService
    from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
    from tests.test_cloud_sync_enrolment import Wire, adapter

    path = tmp_path / "pending.sqlite3"
    wire = Wire()
    control = adapter(wire)
    control.reset_session_identity_for_new_run()
    wire.pause = pause
    pending = asyncio.create_task(
        control.start_session(recording_origin="bean", recording_roast_num=1)
    )
    await wire.entered.wait()
    wire.pause = None
    db = RoastStore(path)
    await db.initialize()
    service = RoastService(
        db, roaster=control, run_loop=False, _start_enrolment=ConsentSnapshot(True)
    )
    try:
        detail = await service.start_roast(_profile(), test_run=False)
        await finish(service)
        await service.shutdown()
        await db.close()
        reopened = RoastStore(path)
        await reopened.initialize()
        try:
            evidence = SyntheticEvidence()
            saved = await reopened.read_export_facts(detail.id)
            assert saved is not None
            good = ExportPreparation(
                Facts(replace(saved, session=wire.session)),
                summary=SyntheticEvidence(),
                curve=SyntheticEvidence(),
            )
            assert isinstance(await good.prepare_create(detail.id), CreateReady)
            good_curve = await good.prepare_curve(detail.id)
            assert isinstance(good_curve, CurvePrepared)
            assert isinstance(good_curve.projection, TelemetryReady)
            preparation = ExportPreparation(reopened, summary=evidence, curve=evidence)
            for resolved in (False, True):
                if resolved:
                    wire.release.set()
                    await pending
                assert await fetch_one(
                    reopened,
                    "SELECT outcome, mcp_session_id FROM roast_runs WHERE id=?",
                    (detail.id,),
                ) == ("completed", None)
                assert isinstance(await preparation.prepare_create(detail.id), CreateWithheld)
                assert isinstance(await preparation.prepare_curve(detail.id), CurveWithheld)
            assert evidence.summary_calls == evidence.curve_calls == 0
            assert control.run_start_identity.session_id is None
        finally:
            await reopened.close()
    finally:
        wire.release.set()
        await pending
        await service.shutdown()
        await db.close()
