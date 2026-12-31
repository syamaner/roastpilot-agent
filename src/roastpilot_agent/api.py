"""FastAPI application: REST + SSE + static SPA mount (component plan §6).

E7 builds the full REST + SSE surface the SPA renders from — one backend
authority: the SPA never calls MCP, it renders from these routes, the typed
SSE event stream, and snapshots. The deterministic controller and the MCP
child that *drive* a live roast are wired into this surface by the E9 vertical
slice; E7 establishes the API contract, the operator action queue, and the
SSE event vocabulary those depend on.

E7-S1 (this module's first slice) covers the REST routes and their typed
response models: health, roast lifecycle start, history/detail reads, the
downsampled telemetry series, the decision-trace timeline, the export-log
manifest + downloads, and operator rating. The operator action queue (S2)
and the SSE stream (S3) extend :class:`RoastService` in place.
"""

import asyncio
import contextlib
import json
import logging
import math
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Generator
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, PrivateAttr, ValidationError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from roastpilot_agent import __version__
from roastpilot_agent.advisor import (
    AdvisorContext,
    AdvisorDescriptor,
    RoastAdvisor,
    RoastDecision,
)
from roastpilot_agent.advisor_screen import advice_models
from roastpilot_agent.ambient_evidence import (
    RECOVERY_PAYLOAD_KEY,
    DoctrineRecoveryState,
)
from roastpilot_agent.bean_sourcing import (
    BEAN_EXTRACTION_PROMPT_VERSION,
    BeanExtractionError,
    BeanExtractionUnavailableError,
    BeanFetchError,
    BeanSourcingDiagnostics,
    draft_bean_profile_from_url,
    redact_url_for_error,
    resolve_extraction_model_slug,
)
from roastpilot_agent.catalogue_recommendations import (
    CATALOGUE_EXTRACTION_PROMPT_VERSION,
    CatalogueRankingContext,
    recommend_from_catalogue,
)
from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
from roastpilot_agent.config import AdvisorConfig, AppConfig, ControllerConfig, MCPDeviceConfig
from roastpilot_agent.config_store import (
    AppConfigEdit,
    AppConfigSnapshot,
    ConfigFileError,
    build_config_snapshot,
    load_app_config,
    load_saved_raw,
    persist_config_edit,
)
from roastpilot_agent.controller import (
    TRANSITION_TABLE,
    CommandArbiter,
    CommandExecutor,
    ControllerSnapshot,
    FaultControlExecutor,
    FaultControlPort,
    HumanEvidenceReader,
    RoastController,
    StateReader,
    TickScheduler,
)
from roastpilot_agent.human_bootstrap import (
    BootstrapInventory,
    HumanBootstrapEvidence,
    HumanStartAccepted,
    HumanStartRefused,
    StartAttemptState,
    StartRefusal,
)
from roastpilot_agent.human_persistence import (
    CommandReference,
    HistoryUnavailable,
    StorageCaller,
    StorageDeadline,
    current_audit_command,
    current_storage_caller,
    storage_caller,
)
from roastpilot_agent.human_protection import (
    CommandDisposition,
    ControlAuthority,
    EndpointDisposition,
    ToolDiscovery,
    WriteClass,
)
from roastpilot_agent.human_run_ownership import (
    AdmissionCloseReason,
    HumanCallAdmissionFence,
    HumanRunAdmission,
    HumanRunOwnership,
    HumanSessionBinding,
)
from roastpilot_agent.mcp_client import (
    ExportRoastLogResult,
    MCPConnectionError,
    MCPServerProcess,
    RoasterControlAdapter,
    RoastSessionState,
    RunStartIdentity,
    SessionPresence,
    ambient_reading_is_live,
    ambient_reading_is_malformed,
    project_mic_status,
    project_recordable_ambient,
    reset_non_finite_telemetry_warnings,
)
from roastpilot_agent.models import (
    ACTIVE_ROAST_PHASES,
    AdvisorHealth,
    AdvisorHealthStatus,
    AdvisorTraceStatus,
    BeanProfile,
    BeanProfileDraft,
    BeanProfileInput,
    BeanProfileList,
    CatalogueRecommendationList,
    ChargeWeightRequest,
    ClearStaleSessionRequest,
    ClearStaleSessionResult,
    ClosureOnlyClearanceResult,
    EndRecoveredRunResult,
    FaultAcknowledgementState,
    FaultControlsActionRequest,
    FaultControlsActionResult,
    FaultControlsProjection,
    FaultControlState,
    FaultCoolingStopResult,
    FaultLeaseClosureProvenance,
    FaultLeaseStatus,
    HardwareClearAcknowledgementRequest,
    HardwareClearAcknowledgementResult,
    HealthResponse,
    HumanCommandProjection,
    HumanEndpointProjection,
    HumanHistoryDurability,
    HumanProtectionHeartbeat,
    HumanProtectionProjection,
    InitializeSafetyRecordResult,
    LogManifest,
    MCPChildStatus,
    MicStatus,
    OperatorAction,
    OperatorActionRequest,
    OperatorActionResult,
    OperatorRatingRequest,
    ProcessingMethod,
    ReferenceRoast,
    RestartClearanceProjection,
    RestartClearanceRequest,
    RestartClearanceResult,
    RestartClearanceState,
    RoastCommand,
    RoastDetail,
    RoastedWeightRequest,
    RoastEventKind,
    RoastEventSource,
    RoastHistory,
    RoastPhase,
    RoastProfile,
    RoastTimeline,
    SseEvent,
    SseEventType,
    StartAttemptHold,
    StartAttemptHoldRead,
    StartAttemptHoldState,
    StartHoldDisposition,
    StartHoldInstallOutcome,
    StartHoldSettlementOutcome,
    StartRoastRequest,
    StrandedFaultRetirementEventData,
    StrandedFaultRetirementEventOutcome,
    StrandedFaultRetirementRequest,
    StrandedFaultRetirementResult,
    TastingEntryRequest,
    TastingList,
    TelemetryEventData,
    TelemetrySeries,
    recording_origin_slug,
    sanitize_non_finite,
)
from roastpilot_agent.safety import (
    OPERATOR_ACTION_COMMAND,
    SafetyEvaluation,
    SafetyPolicy,
    SafetyVerdict,
    enabled_operator_actions,
)
from roastpilot_agent.seed import SEED_BEAN_PROFILES
from roastpilot_agent.store import (
    BeanDraftAttemptAlreadyClaimedError,
    BeanDraftAttemptClaimError,
    BeanProfileNotFoundError,
    FaultControlCloseResult,
    FaultControlLease,
    FaultControlLeaseAbsence,
    FrozenRunConfig,
    PersistedRun,
    PhysicallyImpossibleWeightError,
    RoastStore,
    RunActivelyDrivenError,
    StrandedFaultRetirementCommit,
)

_log = logging.getLogger(__name__)


class FiniteJSONResponse(JSONResponse):
    """Strict JSON response for direct construction or per-route opt-in.

    Typed app routes retain FastAPI's default response placeholder so its
    response-field ``dump_json`` fast path serialises them. Installing this class
    globally would disable that fast path; use it only where a response model is
    not in the path.
    """

    def render(self, content: Any) -> bytes:
        """Encode content with Starlette-compatible strict JSON settings."""
        return json.dumps(
            sanitize_non_finite(content),
            ensure_ascii=False,
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
        ).encode("utf-8")


#: The route paths the access-log quiet filter targets, as the single source of
#: truth (issue #267). Both the FastAPI route registration in :func:`create_app`
#: and the CLI's ``uvicorn.access`` quiet filter read these, so a future route
#: rename can never silently un-quiet the chatty paths (a drift test pins it).
#:
#: ``TELEMETRY_PATH`` and ``EVENTS_PATH`` carry the ``{run_id}`` template
#: segment. They are matched by the filter as **prefix + suffix** patterns (see
#: ``cli._access_path_matches``) so ``/api/roasts/<any-run-id>/telemetry`` and
#: the per-run SSE stream are caught regardless of the run id — the chatty paths
#: are per-run, so an exact literal would never match a real request line.
HEALTH_PATH = "/api/health"
TELEMETRY_PATH = "/api/roasts/{run_id}/telemetry"
EVENTS_PATH = "/api/roasts/{run_id}/events"

#: The scaffold-fallback ``instance_id`` (#516) — minted once at MODULE IMPORT
#: (which happens once per process, the same "once per process" guarantee
#: ``RoastService.instance_id`` gets from its ``__init__``), for the no-service
#: scaffold app path in :func:`health` below. A per-request mint here would
#: defeat the whole point: every scaffold-mode health poll would report a
#: DIFFERENT instance id, making every health read look like a process change.
_SCAFFOLD_INSTANCE_ID = uuid.uuid4().hex

#: The default access-log quiet-path set (issue #267): the SSE stream, the
#: per-tick telemetry series, and the health poll — the three paths that flood
#: the console during a live roast. Sourced from the route constants above so it
#: cannot drift from the real routes.
DEFAULT_HTTP_ACCESS_LOG_QUIET_PATHS: tuple[str, ...] = (
    EVENTS_PATH,
    TELEMETRY_PATH,
    HEALTH_PATH,
)


#: A roaster control surface satisfies both controller protocols (read + write).
#: The E9 live stack wires either the real ``RoasterControlAdapter`` (over the
#: MCP child) or a test fake here — the controller never sees the MCP client.
class FaultAcknowledgementControl(Protocol):
    """Consumer-owned post-fault state and command capability."""

    @property
    def latest_fault_session_id(self) -> str | None:
        """Return the current-run session identity, or ``None`` when unknown."""
        ...

    @property
    def run_started_session_id(self) -> str | None:
        """Return the MCP session this run's own Start confirmed, or ``None`` (#1150)."""
        ...

    async def read_fault_acknowledgement_state(self, session_id: str) -> FaultAcknowledgementState:
        """Read the exact session state required for acknowledgement."""
        ...

    async def stop_cooling_for_fault_acknowledgement(
        self, expected_session_id: str
    ) -> FaultCoolingStopResult:
        """Issue one exact-session cooling stop and return its typed proof."""
        ...

    async def read_session_presence(self) -> SessionPresence:
        """Read the current child's typed MCP session-presence snapshot."""
        ...


class RoasterControl(StateReader, CommandExecutor, FaultAcknowledgementControl, Protocol): ...


class RecordingReplayControl:
    """Nominal marker for the recording-only replay control composition."""


class LogExporter(Protocol):
    """Exports the roast log at completion (the runner's step 11)."""

    async def export_roast_log(self) -> ExportRoastLogResult:
        """Export logs and return the manifest result."""
        ...


class RawStateSource(Protocol):
    """Supplies the last raw MCP session state for telemetry-row enrichment."""

    @property
    def last_state(self) -> RoastSessionState | None:
        """The most recent raw ``RoastSessionState``, or ``None``."""
        ...


@dataclass
class _HumanTickRawState:
    source: RawStateSource | None
    last_state: RoastSessionState | None = None

    def capture(self) -> str:
        self.last_state = self.source.last_state if self.source is not None else None
        if self.last_state is None:
            return "absent"
        status = self.last_state.ambient_status
        if ambient_reading_is_malformed(status):
            return "invalid"
        if project_recordable_ambient(status) != (None, None, None):
            return "valid"
        return "absent"


@runtime_checkable
class NewRunSessionIdentityReset(Protocol):
    """Optional adapter seam clearing cached identity before runner publication."""

    def reset_session_identity_for_new_run(self) -> None:
        """Discard any session identity retained from a prior Agent run."""
        ...


#: Operator actions that resolve to an MCP write command, used for the queue's
#: phase-validity pre-check (E7-S2). Aliased to the canonical map in ``safety.py``
#: (next to the matrix) so the queue pre-check and the ``enabled_actions``
#: derivation share one source of truth. The control actions — ``pause_advisory``
#: / ``resume_advisory`` / ``acknowledge_recovery`` / ``acknowledge_fault`` (#206)
#: — issue no MCP write and so have no matrix entry; they are accepted at the
#: queue and validated by the controller on drain.
_ACTION_COMMAND = OPERATOR_ACTION_COMMAND

FaultAcknowledgementFailureReason = Literal[
    "duplicate",
    "not_faulted",
    "state_unavailable",
    "no_session",
    "unsafe_state",
    "session_mismatch",
    "policy_rejected",
    "stop_unconfirmed",
    "lease_unavailable",
    "persistence_unconfirmed",
    "superseded_by_emergency_stop",
]
"""Closed public reason codes for failed fault-acknowledgement execution."""


class QueuedOperatorAction(BaseModel):
    """One operator action placed on the controller queue (E7-S2).

    The transport item the controller drains each tick (E9): it carries the
    target run, the typed action, and the operator-supplied payload. The
    queue never bypasses safety — the controller re-runs the full policy
    (rate limits, bounds, phase, drop eligibility) before any MCP write; the
    queue's phase pre-check only gives the operator immediate feedback."""

    run_id: str
    action: OperatorAction
    payload: dict[str, Any] | None = None


class _OpenFaultLeaseActionRoute(Enum):
    """Internal admission result for an OPEN per-run fault control.

    ``None`` remains the fail-closed result for actions that must not pass an
    OPEN or UNKNOWN lease.  Live D212 is the sole continuation: its runner
    owns the safe-zero proof and atomic close, but it still must pass the
    ordinary queue's phase and controller-safety checks.
    """

    LIVE_D212 = auto()


def _as_event_data(payload: object) -> dict[str, Any]:
    """Coerce a controller event payload to the SSE ``data`` dict.

    Controller emit sites always pass JSON-safe dicts; a non-dict is wrapped
    so the typed envelope always carries a mapping."""
    if isinstance(payload, dict):
        return cast("dict[str, Any]", payload)
    return {"value": payload}


_HUMAN_RECOVERY_PHASES = frozenset({RoastPhase.OPERATOR_RECOVERY_REQUIRED, RoastPhase.FAULTED})


_HUMAN_ENDPOINT_PROJECTION = {
    EndpointDisposition.NONE: HumanEndpointProjection.NONE,
    EndpointDisposition.ADMITTED: HumanEndpointProjection.ADMITTED,
    EndpointDisposition.IN_FLIGHT: HumanEndpointProjection.IN_FLIGHT,
    EndpointDisposition.ISSUED: HumanEndpointProjection.ISSUED,
    EndpointDisposition.UNKNOWN: HumanEndpointProjection.UNKNOWN,
    EndpointDisposition.WITHHELD: HumanEndpointProjection.WITHHELD,
    EndpointDisposition.HISTORY_UNKNOWN: HumanEndpointProjection.HISTORY_UNKNOWN,
}
_HUMAN_COMMAND_PROJECTION = {
    CommandDisposition.SETTLED: HumanCommandProjection.SETTLED,
    CommandDisposition.UNKNOWN: HumanCommandProjection.UNKNOWN,
}


def _without_recovery_drop(actions: list[OperatorAction]) -> list[OperatorAction]:
    return [action for action in actions if action is not OperatorAction.DROP_BEANS]


def _phase_changed_target(data: dict[str, Any]) -> RoastPhase | None:
    phase_value = data.get("phase")
    if not isinstance(phase_value, str):
        return None  # pragma: no cover — controller always emits a phase string
    try:
        return RoastPhase(phase_value)
    except ValueError:  # pragma: no cover — controller emits valid phase values
        return None


class _HumanRecoveryPhaseEvent(SseEvent):
    """Keep run identity private while a recovery frame is queued or buffered."""

    _run_id: str = PrivateAttr()
    _phase: RoastPhase = PrivateAttr()

    def __init__(self, *, run_id: str, phase: RoastPhase, data: dict[str, Any], id: int) -> None:
        super().__init__(event=SseEventType.PHASE_CHANGED, data=data, id=id)
        self._run_id = run_id
        self._phase = phase

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def phase(self) -> RoastPhase:
        return self._phase


class EventBroadcaster:
    """Typed SSE event fan-out to connected clients (E7-S3).

    Implements the controller's ``EventEmitter`` protocol — the controller
    (E9) emits agent-level events here — and also accepts the per-tick
    telemetry the API originates. Each SSE connection subscribes a bounded
    queue; :meth:`emit` is synchronous and non-blocking so it never stalls the
    controller tick. A subscriber too slow to keep up overflows its queue and
    the event is dropped for that client only (it resyncs from a snapshot on
    reconnect) — one stalled browser tab can never back-pressure the roast.

    A UI disconnect only removes that subscriber (the SSE generator's cleanup
    calls :meth:`unsubscribe`); it triggers no cooling and no state change,
    structurally — the broadcaster holds no controller, executor, or MCP
    reference, so backend safety continues with no client attached.

    A bounded ring buffer of recent frames (each carrying its monotonic id) backs
    ``Last-Event-ID`` resume (#339): a reconnecting client passes the id of its last applied frame
    to :meth:`subscribe`, and every buffered frame newer than that is pre-loaded
    into its queue before live frames resume, so a backgrounding/network hiccup
    self-heals without losing the discrete fault/recovery/CLAMP/advisory frames in
    the gap. Beyond the buffer's depth the gap is too old to replay losslessly —
    the client still re-bases from the REST snapshot, but events older than the
    oldest buffered id are gone (documented in :meth:`subscribe`).
    """

    #: Ring-buffer depth: recent frames retained for Last-Event-ID
    #: resume. Sized to the same order as ``max_queue`` (1000) — at the 1 s
    #: controller tick that is ~16 min of telemetry plus interleaved events, far
    #: longer than any realistic backgrounding/network hiccup, while staying a
    #: small, fixed-size buffer (one shared frame object per id, O(1) append).
    DEFAULT_REPLAY_BUFFER: int = 1000

    def __init__(self, *, max_queue: int = 1000, replay_buffer: int | None = None) -> None:
        self._subscribers: set[asyncio.Queue[SseEvent]] = set()
        self._human_history_signal = asyncio.Event()
        self._max_queue = max_queue
        self._sequence = 0
        # Enforce replay_buffer <= max_queue: subscribe() pre-seeds oldest-first and
        # suppresses QueueFull, so a resumable slice larger than the queue would
        # silently drop the NEWEST gap frames (delivering stale ones and missing the
        # most recent). Keeping the buffer no larger than the queue makes that
        # overflow impossible, so the suppress is only a defensive no-op. An
        # EXPLICIT oversized replay_buffer is a caller error → fail loudly; the
        # default just clamps to max_queue (so a small max_queue still constructs).
        if replay_buffer is not None and replay_buffer > max_queue:
            raise ValueError(
                f"replay_buffer ({replay_buffer}) must not exceed max_queue "
                f"({max_queue}): pre-seeding iterates oldest-first and would drop the "
                "newest gap frames if the resumable slice overflowed the queue."
            )
        effective_replay = (
            replay_buffer
            if replay_buffer is not None
            else min(self.DEFAULT_REPLAY_BUFFER, max_queue)
        )
        # Bounded recent-frame history for Last-Event-ID resume. ``deque`` with a
        # ``maxlen`` evicts the oldest in O(1) on append, so the buffer never grows
        # and the append never stalls the controller tick.
        self._replay_buffer: deque[SseEvent] = deque(maxlen=effective_replay)

    @property
    def human_history_signal(self) -> asyncio.Event:
        """Return the signal for the next HUMAN history projection change."""
        return self._human_history_signal

    def notify_human_history(self) -> None:
        """Wake stream views without consuming space in their live event queues."""
        signal = self._human_history_signal
        self._human_history_signal = asyncio.Event()
        signal.set()

    @property
    def subscriber_count(self) -> int:
        """Number of attached SSE connections."""
        return len(self._subscribers)

    @property
    def last_event_id(self) -> int:
        """The id stamped on the most recently published frame (0 before any).

        The same monotonic sequence every ``SseEvent`` carries, so a caller that
        drove the stream synchronously (the replay step surface, E10-S1) can wait
        until a client's ``lastEventId`` has caught up to this value — a
        deterministic settle signal with no arbitrary sleep."""
        return self._sequence

    def subscribe(self, last_event_id: int | None = None) -> asyncio.Queue[SseEvent]:
        """Register a new subscriber queue for one SSE connection.

        Args:
            last_event_id: The id of the last frame the client already applied
                (its ``Last-Event-ID``), or ``None`` for a fresh connection. When
                given, every buffered frame with a strictly greater id is
                pre-loaded into the new queue in order, so a reconnecting client
                replays exactly the gap before live frames resume (#339).

        Returns:
            The subscriber's queue, pre-seeded with the resumable gap when a
            ``last_event_id`` is supplied.

        Note:
            Resume is lossless only within the ring buffer's depth
            (:data:`DEFAULT_REPLAY_BUFFER`). If ``last_event_id`` is older than the
            oldest buffered frame the buffered frames are still replayed, but the
            client is missing the frames between its id and the oldest buffered one
            — it relies on the REST snapshot re-hydration for current state, and
            those discrete in-gap events are unrecoverable. A subscriber too slow
            to drain (queue full) still drops live frames per :meth:`_publish`.
        """
        queue: asyncio.Queue[SseEvent] = asyncio.Queue(maxsize=self._max_queue)
        if last_event_id is not None:
            for event in self._replay_buffer:
                if event.id is not None and event.id > last_event_id:
                    # Pre-seed in order (deque iterates oldest→newest). The
                    # resumable slice is a suffix of the buffer, and the constructor
                    # guarantees replay_buffer <= max_queue, so the slice always fits
                    # the queue — the suppress is a defensive no-op, never the path
                    # that decides which frames survive.
                    with contextlib.suppress(asyncio.QueueFull):
                        queue.put_nowait(event)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[SseEvent]) -> None:
        """Remove a subscriber (idempotent — safe in a generator's finally)."""
        self._subscribers.discard(queue)

    def _publish(
        self,
        event_type: SseEventType,
        data: dict[str, Any],
        *,
        human_recovery: tuple[str, RoastPhase] | None = None,
    ) -> None:
        # Stamp the sequence at construction (never mutate post-build): one
        # frame object is fanned out to every subscriber, read-only via
        # render(), so no client can observe another's state.
        self._sequence += 1
        event = (
            SseEvent(event=event_type, data=data, id=self._sequence)
            if human_recovery is None
            else _HumanRecoveryPhaseEvent(
                run_id=human_recovery[0],
                phase=human_recovery[1],
                data=data,
                id=self._sequence,
            )
        )
        # Retain in the ring buffer for Last-Event-ID resume (O(1), bounded by
        # maxlen — oldest evicted automatically). Done before fan-out so a
        # subscriber that reconnects mid-publish never sees a frame missing from
        # the buffer it would resume against.
        self._replay_buffer.append(event)
        for queue in self._subscribers:
            # The client fell behind; drop rather than block the roast. It
            # resyncs from REST snapshots on reconnect.
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    def emit(
        self, kind: RoastEventKind, payload: object, *, human_run_id: str | None = None
    ) -> None:
        """Publish a controller event without reading dynamic control authority.

        Ordinary phase frames use the command matrix. HUMAN recovery frames
        carry private run identity and a conservative action list until the
        stream renders the current projection outside controller execution.
        """
        data = _as_event_data(payload)
        human_recovery: tuple[str, RoastPhase] | None = None
        if kind is RoastEventKind.PHASE_CHANGED:
            phase = _phase_changed_target(data)
            if phase is not None:
                actions = enabled_operator_actions(phase)
                if human_run_id is not None and phase in _HUMAN_RECOVERY_PHASES:
                    human_recovery = (human_run_id, phase)
                    actions = _without_recovery_drop(actions)
                data = {**data, "enabled_actions": [action.value for action in actions]}
        self._publish(SseEventType(kind.value), data, human_recovery=human_recovery)

    def emit_telemetry(self, data: TelemetryEventData) -> None:
        """Publish the per-tick ``telemetry`` event (plan §6)."""
        self._publish(SseEventType.TELEMETRY, data.model_dump(mode="json"))


#: A downloadable export artifact name (plan §6 log manifest), validated
#: against the known artifact set in :meth:`RoastService.log_artifact_path`.
LogArtifactName = str


_BEAN_DRAFT_CANCELLATION_GRACE_SECONDS = 0.5
_BEAN_DRAFT_FINALIZE_TIMEOUT_SECONDS = 1.0
_BEAN_DRAFT_EXPIRY_RETRY_SECONDS = 1.0

#: Ordered teardown must observe an admitted e-stop lease write, but never let
#: a wedged SQLite worker prevent the process from reaching its bounded
#: fail-closed shutdown outcome.
_FAULT_LEASE_TEARDOWN_PERSISTENCE_TIMEOUT_SECONDS = 1.0
_BEAN_DRAFT_EXPIRY_MAX_SLEEP_SECONDS = 60.0
_BEAN_ATTEMPT_LEASE_HEARTBEAT_SECONDS = 30.0
_HARDWARE_CLEAR_PATH = "/api/mcp/acknowledge-hardware-clear"
_HARDWARE_CLEAR_MAX_BODY_BYTES = 2048
_HARDWARE_CLEAR_MIN_INTERVAL_SECONDS = 1.0
_RESTART_CLEARANCE_PATH = "/api/restart-clearance"
_CLOSURE_ONLY_CLEARANCE_PATH = "/api/restart-clearance/closure-only"
_INITIALIZE_SAFETY_RECORD_PATH = "/api/restart-clearance/initialize-safety-record"
_RETIRE_STRANDED_FAULT_PATH = "/api/restart-clearance/retire-stranded-fault"
_FAULT_CONTROLS_ACTIONS_PATH = "/api/fault-controls/actions"
_FAULT_CONTROLS_MAX_BODY_BYTES = 1024


class _OwnedHumanStartHistoryUnavailable(HistoryUnavailable):
    def __init__(self, run_id: str, original: HistoryUnavailable) -> None:
        super().__init__(
            "HUMAN Start is owned and its history is unavailable", receipt=original.receipt
        )
        self.run_id = run_id


class RoastRunConflictError(Exception):
    """A request conflicts with the current run state (maps to HTTP 409):
    starting a roast while one is active, or rating an in-progress run."""


class RoastConfigError(Exception):
    """A roast cannot start because the configuration is internally incoherent
    (maps to HTTP 409). Distinct from a pydantic ``ValidationError``: the config
    is CONSTRUCTIBLE and a running roast keeps using it, but starting a NEW roast
    on it would produce a silently meaningless result (#732)."""


class OperatorActionRateLimitError(Exception):
    """A safety-relevant operator mutation exceeded its admission bound."""


class BeanDraftAlreadyClaimedConflictError(RoastRunConflictError):
    """A draft id was already claimed using different profile values."""


class RoastRunNotFoundError(Exception):
    """No run (or no requested artifact) matches the id (maps to HTTP 404)."""


class RoastRunGoneError(Exception):
    """An operator action targets a terminal (COMPLETE/FAULTED) run (HTTP 410).

    A completed or faulted run has no live controller loop draining its queue and
    no hot hardware to act on; the action is gone, not merely conflicting."""


@dataclass
class _BeanSourcingOperation:
    """One registered bean-sourcing task and its cancellation reason."""

    task: asyncio.Task[BeanProfileDraft | CatalogueRankingContext | CatalogueRecommendationList]
    preempted_by_start: bool = False


def _before_the_minute(tasted_at_utc: str, completed_at_utc: str) -> bool:
    """Whether ``tasted_at_utc`` is strictly earlier than ``completed_at_utc``
    at MINUTE precision (#522 round 4).

    The FE's ``datetime-local`` picker cannot express seconds, so comparing
    the two full-precision ISO-8601 strings would 409 an honest "tasted at
    the completion minute" entry whenever ``completed_at_utc`` itself has a
    non-zero seconds/microseconds component (it always does — it is
    ``datetime.now(UTC).isoformat()``). Truncating both to the minute makes
    same-minute read as simultaneous, matching what the operator's input can
    actually express, while still catching any minute-scale (or coarser)
    negative offset.

    Args:
        tasted_at_utc: The (already UTC-normalized) operator-supplied tasting
            instant.
        completed_at_utc: The run's completion instant.

    Returns:
        ``True`` iff ``tasted_at_utc`` falls in a minute strictly before
        ``completed_at_utc``'s minute.
    """

    tasted_minute = datetime.fromisoformat(tasted_at_utc).replace(second=0, microsecond=0)
    completed_minute = datetime.fromisoformat(completed_at_utc).replace(second=0, microsecond=0)
    return tasted_minute < completed_minute


@dataclass(frozen=True)
class _ClosureOnlyContext:
    """Process-local evidence authorising only one recovered-run closure."""

    process_id: str
    run_id: str
    child: MCPServerProcess
    child_epoch: int
    lease: FaultControlLease
    emergency_stop_admission_epoch: int


@dataclass(frozen=True)
class _SafetyRecordInitializationContext:
    """One D220 proof bound to the current process, child, and absence fence."""

    child: MCPServerProcess
    child_epoch: int
    expected_lease: FaultControlLease
    emergency_stop_admission_epoch: int
    generation: int
    operation_id: str


@dataclass(frozen=True)
class _RetirementIdentity:
    """No-await binding for one stranded-fault retirement attempt."""

    process_id: str
    child: MCPServerProcess
    child_epoch: int
    cache_lease: FaultControlLease
    emergency_stop_admission_epoch: int


@dataclass(frozen=True)
class _StrandedFaultRetirementContext:
    """One owned D225 operation bound to an exact open lease."""

    identity: _RetirementIdentity
    expected_lease: FaultControlLease
    operation_id: str


@dataclass(frozen=True)
class _StrandedFaultRetirementSnapshot:
    """One coherent, fail-closed public view of D225 retirement state."""

    lease: FaultControlLease
    active: PersistedRun | None
    latest: PersistedRun | None
    gate: RestartClearanceState | None
    provenance: FaultLeaseClosureProvenance | None
    available: bool
    physical_stop_operative: bool
    fresh: bool
    read_failed: bool
    expected_cache: FaultControlLease
    emergency_stop_admission_epoch: int


@dataclass(frozen=True)
class _FaultControlsProjectionBinding:
    """No-await binding for preserving an established D212 controls projection."""

    process_id: str
    child: MCPServerProcess | None
    child_epoch: int | None
    child_running: bool | None
    child_stop_unconfirmed: bool | None
    roaster: object | None
    executor: object | None
    cache_lease: FaultControlLease
    emergency_stop_admission_epoch: int
    requires_live_restart_clearance: bool
    restart_clearance_state: RestartClearanceState
    shutdown_started: bool
    recording_replay_mode: bool
    transients: "_RetirementSnapshotTransients"


@dataclass(frozen=True)
class _RetirementSnapshotTransients:
    """Reference-preserving local bindings for one D225 projection read."""

    hardware_clear_request_in_flight: bool
    starting_run_id: str | None
    unpublished_start_run_id: str | None
    active_run_id: str | None
    runner: object | None
    loop_task: object | None
    detached_recovery_loop: object | None
    fault_finalization_started: bool
    emergency_stop_active: bool
    d212_close_reserved: bool
    retirement_fence: _StrandedFaultRetirementContext | None
    retirement_reservation: object | None
    retirement_reservation_done: bool
    safety_record_initialization: object | None
    safety_record_initialization_done: bool
    unconfirmed_safety_record_generation: int | None
    unconfirmed_fault_lease_generation: int | None
    fault_lease_persistence_count: int
    emergency_dispatch_active: bool
    closure_end_task: object | None


@dataclass(frozen=True)
class _DetachedRecoveryLoop:
    """One retired recovered-run loop kept solely as a Start admission fence."""

    run_id: str
    task: asyncio.Task[None]


#: Fallback agent-event → source mapping for persisted ``roast_events`` rows.
#: A ``source`` carried in the event payload (e.g. an operator/MCP first-crack,
#: an advisor/operator command) wins over this map; it is the default for events
#: that do not name their origin. Most controller events are the controller's.
_EVENT_SOURCE: dict[RoastEventKind, RoastEventSource] = {
    RoastEventKind.ADVISORY: RoastEventSource.ADVISOR,
    RoastEventKind.FAULT: RoastEventSource.SAFETY,
    RoastEventKind.RECOVERY_REQUIRED: RoastEventSource.SAFETY,
    RoastEventKind.SAFETY_ALERT: RoastEventSource.SAFETY,
    RoastEventKind.T0_DETECTED: RoastEventSource.MCP,
    RoastEventKind.FAULT_ACKNOWLEDGEMENT_EXECUTED: RoastEventSource.OPERATOR,
}


@dataclass(frozen=True)
class _BufferedEvent:
    """One controller event captured for deferred store persistence, stamped
    with the controller-clock time it was emitted (not flush time)."""

    kind: RoastEventKind
    payload: object
    monotonic_seconds: float
    audit_command: CommandReference | None = None
    storage_origin: StorageCaller | None = None


def _event_source(event: _BufferedEvent) -> RoastEventSource:
    """Resolve the persisted ``source`` for an event: the payload's own
    ``source`` field when present and valid, else the fallback map, else the
    controller."""
    payload = event.payload
    if isinstance(payload, dict):
        named = cast("dict[str, Any]", payload).get("source")
        if isinstance(named, str):
            try:
                return RoastEventSource(named)
            except ValueError:  # pragma: no cover — defensive: emit sites use valid sources
                pass
    return _EVENT_SOURCE.get(event.kind, RoastEventSource.CONTROLLER)


class BufferingEventEmitter:
    """The controller's ``EventEmitter`` for a live run (E9): fan out to SSE
    immediately, buffer for deferred store persistence.

    ``emit`` is synchronous (the controller contract) and cannot ``await`` the
    async ``record_event``; so it forwards to the broadcaster for real-time SSE
    and appends to an in-memory buffer the runner drains and persists at the end
    of each tick. The ``monotonic_seconds`` is captured **at emit time** so the
    decision trace preserves intra-tick ordering (e.g. an operator drop before a
    safety fault in the same tick), not a single flush-time stamp."""

    def __init__(
        self,
        broadcaster: "EventBroadcaster",
        *,
        clock: Callable[[], float],
        human_run_id: str | None = None,
    ) -> None:
        self._broadcaster = broadcaster
        self._human_run_id = human_run_id
        self.human_phase_frame_id: int | None = None
        self._clock = clock
        self._buffer: list[_BufferedEvent] = []
        self._on_dropped_history: Callable[[_BufferedEvent], None] | None = None
        self._dispatch_events: ContextVar[
            tuple[asyncio.Task[object] | None, list[_BufferedEvent]] | None
        ] = ContextVar("human_dispatch_audit", default=None)

    def emit(self, kind: RoastEventKind, payload: object) -> None:
        """``EventEmitter`` protocol: publish to SSE now, buffer for persistence."""
        self._broadcaster.emit(kind, payload, human_run_id=self._human_run_id)
        if self._human_run_id is not None and kind is RoastEventKind.PHASE_CHANGED:
            self.human_phase_frame_id = self._broadcaster.last_event_id
        origin = current_storage_caller() if self._human_run_id is not None else None
        if origin is not None and origin.run_id != self._human_run_id:
            origin = None
        event = _BufferedEvent(kind, payload, self._clock(), current_audit_command(), origin)
        dispatch = self._dispatch_events.get()
        if (
            dispatch is not None
            and dispatch[0] is asyncio.current_task()
            and kind in (RoastEventKind.COMMAND_EXECUTED, RoastEventKind.COMMAND_FAILED)
        ):
            dispatch[1].append(event)
        self._buffer.append(event)
        if self._on_dropped_history is not None and len(self._buffer) > 256:
            self._on_dropped_history(self._buffer.pop(0))

    @contextlib.contextmanager
    def capture_dispatch_events(self) -> Generator[list[_BufferedEvent]]:
        """Capture outcomes from this attempt independently of the shared event buffer."""
        events: list[_BufferedEvent] = []
        token = self._dispatch_events.set((asyncio.current_task(), events))
        try:
            yield events
        finally:
            self._dispatch_events.reset(token)

    def bound_history_buffer(self, on_drop: Callable[[_BufferedEvent], None]) -> None:
        """Bound the HUMAN audit queue and report discarded rows."""
        self._on_dropped_history = on_drop

    def notify_history_projection(self) -> None:
        """Wake viewers once a HUMAN turn's projection has settled."""
        self._broadcaster.notify_human_history()

    def emit_telemetry(self, data: TelemetryEventData) -> None:
        """Publish the per-tick ``telemetry`` SSE frame (not a persisted event)."""
        self._broadcaster.emit_telemetry(data)

    def peek(self) -> list[_BufferedEvent]:
        """A copy of the un-flushed buffer (e.g. to read a fault reason before
        the flush drains it)."""
        return list(self._buffer)

    @property
    def last_buffered_event(self) -> _BufferedEvent | None:
        """Return the current tail for a waiter to identify its eligible prefix."""
        return self._buffer[-1] if self._buffer else None

    def drain_through(self, boundary: _BufferedEvent | None) -> list[_BufferedEvent]:
        """Remove the still-buffered prefix ending at this exact event."""
        if boundary is not None:
            for index, event in enumerate(self._buffer):
                if event is boundary:
                    stop = index + 1
                    prefix = self._buffer[:stop]
                    del self._buffer[:stop]
                    return prefix
        return []

    def drain(self) -> list[_BufferedEvent]:
        """Return and clear the buffered events for persistence."""
        items = self._buffer
        self._buffer = []
        return items


class StoreSnapshotSink:
    """The controller's ``SnapshotSink`` for a live run (E9).

    ``persist_evaluation`` is the decision trace's verdict stream — every safety
    evaluation lands in ``safety_evaluations`` keyed by the current tick.
    ``persist_snapshot`` is a deliberate no-op: the runner persists an enriched
    telemetry row post-tick (with phase, commanded heat/fan, MCP phase, dev %,
    and the raw session dump) rather than the bare projected reading."""

    def __init__(self, store: RoastStore, run_id: str, tick: Callable[[], int]) -> None:
        self._store = store
        self._run_id = run_id
        self._tick = tick

    async def persist_snapshot(self, telemetry: object) -> None:
        return  # the runner owns the enriched telemetry row (see RoastRunner)

    async def persist_evaluation(self, evaluation: SafetyEvaluation) -> int | None:
        return await self._store.record_safety_evaluation(
            run_id=self._run_id, tick=self._tick(), evaluation=evaluation
        )

    async def persist_advisor_decision(
        self,
        *,
        descriptor: AdvisorDescriptor,
        context: AdvisorContext,
        latency_ms: int | None,
        decision: RoastDecision | None,
        status: AdvisorTraceStatus,
        safety_evaluation_id: int | None,
    ) -> None:
        await self._store.record_advisor_decision(
            run_id=self._run_id,
            tick=self._tick(),
            provider=descriptor.provider,
            model=descriptor.model,
            prompt_version=descriptor.prompt_version,
            context=context,
            latency_ms=latency_ms,
            decision=decision,
            status=status,
            safety_evaluation_id=safety_evaluation_id,
        )


class _TickCounter:
    """A shared mutable tick index — the runner advances it; the snapshot sink
    reads it so persisted evaluations carry the same tick as the row."""

    def __init__(self) -> None:
        self.value = 0


class _FaultAcknowledgementGate:
    """Synchronize fault acknowledgement with admitted emergency-stop intent."""

    def __init__(self) -> None:
        self.emergency_request_epoch = 0
        self.fault_finalization_started = False
        self._next_terminal_owner = 0
        self._terminal_owner: int | None = None

    def admit_emergency_stop(self) -> bool:
        """Record an enqueued e-stop unless fault finalization has started."""
        if self.fault_finalization_started:
            return False
        self.emergency_request_epoch += 1
        return True

    def begin_fault_finalization(self, acknowledgement_epoch: int) -> bool:
        """Atomically reserve finalization when no newer e-stop is queued."""
        if self.emergency_request_epoch != acknowledgement_epoch:
            return False
        self.fault_finalization_started = True
        return True

    def begin_terminal_lease_close(self) -> int | None:
        """Reserve the safe-zero-to-CAS interval for terminal D212.

        The terminal executor has no live runner to own its close operation,
        so it must take the same in-process reservation before its durable
        CAS.  A global e-stop advances the lease generation independently and
        remains able to supersede this reservation.
        """
        if self.fault_finalization_started:
            return None
        self.fault_finalization_started = True
        self._next_terminal_owner += 1
        self._terminal_owner = self._next_terminal_owner
        return self._terminal_owner

    def invalidate_fault_acknowledgement(self) -> None:
        """Invalidate pending acknowledgement proof for an emergency stop."""
        self.emergency_request_epoch += 1

    def abort_fault_finalization(self) -> None:
        """Release a failed durable-finalisation reservation for a later retry."""
        if self._terminal_owner is not None:
            # A live-run finalizer can observe a newer terminal D212 after an
            # e-stop/reopen interleaving. It must not release that other
            # operation's owner token.
            return
        self.fault_finalization_started = False

    def release_terminal_lease_close(self, owner: int) -> None:
        """Release a terminal D212 reservation only for its exact owner."""
        if self._terminal_owner == owner:
            self._terminal_owner = None
            self.fault_finalization_started = False

    def finalization_is_current(self, acknowledgement_epoch: int) -> bool:
        """Return whether no emergency stop superseded this finalization.

        The reservation only prevents two acknowledgement finalizers from
        proceeding together.  It does not make a later admitted emergency stop
        stale: that action must fence every acknowledgement success report that
        follows an awaited immutable-history write.
        """
        return (
            self.fault_finalization_started
            and self.emergency_request_epoch == acknowledgement_epoch
        )


# The MCP ambient reading is cached for about 30 seconds, so one bad read can
# shadow charge for a full cache period.  Three periods with margin allow a
# truthful charge-room capture while room drift remains negligible.  This is
# deliberately independent of the doctrine's max-reading-age configuration.
AMBIENT_CAPTURE_GRACE_SECONDS: float = 90.0


class ShutdownHeatOffOutcome(Enum):
    """Typed result of graceful-shutdown heat-off handling.

    ``UNCONFIRMED`` is deliberately distinct from the two safe no-op outcomes:
    a failed active e-stop can never be recast as an idle shutdown by a later
    durable-store read.
    """

    NO_RUNNER = auto()
    NOT_ACTIVE = auto()
    DISPATCHED = auto()
    UNCONFIRMED = auto()


class _FinalisationCloseEvidence(Enum):
    COMMITTED = auto()
    PROVEN_NOT_COMMITTED = auto()
    UNCERTAIN = auto()


class RoastRunner:
    """Drives one live roast: the controller tick loop wired to MCP, the store,
    the operator queue, and the SSE broadcaster (E9 vertical slice).

    Per tick (the documented order): drain the operator queue through the full
    safety policy → run the controller tick → finalize on a terminal phase
    (export logs, complete the run) → flush buffered events to the store →
    publish + persist the telemetry row → persist a phase change. The advisor
    only advises; every roaster write still passes through the controller's
    safety policy. A restart never resumes heat/fan — the runner issues no
    hardware write on construction or recovery."""

    def __init__(
        self,
        *,
        controller: RoastController,
        store: RoastStore,
        emitter: BufferingEventEmitter,
        operator_queue: "asyncio.Queue[QueuedOperatorAction]",
        counter: _TickCounter,
        config: AppConfig,
        run_id: str,
        clock: Callable[[], float],
        exporter: LogExporter | None = None,
        raw_state: RawStateSource | None = None,
        human_raw_state: _HumanTickRawState | None = None,
        fault_acknowledgement: FaultAcknowledgementControl | None = None,
        fault_acknowledgement_gate: _FaultAcknowledgementGate | None = None,
        fault_lease_close: (
            Callable[[int | None, str | None, str | None], Awaitable[_FinalisationCloseEvidence]]
            | None
        ) = None,
        current_fault_lease_generation: Callable[[], int | None] | None = None,
        closed_fault_lease_generation: Callable[[], int | None] | None = None,
        fault_lease_generation_is_current: Callable[[int], bool] | None = None,
        routine_fault_lease_is_closed: Callable[[], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        configured_doctrine_enabled: bool | None = None,
        recovered_history_mutation_lock: asyncio.Lock | None = None,
        _start_identity_epoch: int | None = None,
        _start_identity_source: Callable[[], RunStartIdentity] | None = None,
    ) -> None:
        self._start_identity_epoch = _start_identity_epoch
        self._start_identity_source = _start_identity_source
        self._export_session_id: str | None = None
        self._export_identity_invalid = False
        self._controller = controller
        self._store = store
        self._emitter = emitter
        self._queue = operator_queue
        self._counter = counter
        self._config = config
        self._run_id = run_id
        self._clock = clock
        self._exporter = exporter
        self._raw_state = raw_state
        self._human_raw_state = human_raw_state
        self._fault_acknowledgement = fault_acknowledgement
        self._fault_acknowledgement_gate = fault_acknowledgement_gate or _FaultAcknowledgementGate()
        self._fault_lease_close = fault_lease_close
        self._current_fault_lease_generation = current_fault_lease_generation
        self._closed_fault_lease_generation = closed_fault_lease_generation
        self._fault_lease_generation_is_current = fault_lease_generation_is_current
        self._routine_fault_lease_is_closed = routine_fault_lease_is_closed
        self._fault_acknowledgement_epoch: int | None = None
        self._fault_acknowledgement_command_generation: int | None = None
        self._fault_acknowledgement_session_id: str | None = None
        # #1150: the MCP session of a faulted run whose acknowledgement was
        # confirmed; its roast log is exported once the run loop has ended.
        self._closed_fault_export_session_id: str | None = None
        self._d212_acknowledgement_requested = False
        self._admitted_emergency_stops = 0
        self._emergency_stop_since_last_drain = False
        self._event_flush_lock = asyncio.Lock()
        self._sleep = sleep
        self._finalized = False
        self._completion_persistence_initiated = False
        self._completion_storage_uncertain = False
        self._history_turn_in_progress = False
        self._start_history_cancelled = False
        self._supervise_on_later_emergency_retry: Callable[[], bool] | None = None
        if controller.authority is ControlAuthority.HUMAN:
            store.enable_human_storage(clock, config.controller.tick_interval_seconds)
            emitter.bound_history_buffer(self._note_unwritten_event)
        # D221: a pre-retirement e-stop can synchronously revoke D216 closure
        # authority after its durable End CAS has committed.  The runner then
        # remains alive solely to retry its already-admitted heat-off posture;
        # its historical run row is immutable and must receive no ordinary
        # tick persistence or terminal completion.
        self._post_durable_end_emergency_retry_only = False
        # Whether the operator has acknowledged a fault (#206). A fault no longer
        # auto-finalises: the run stays live (loop ticking, heat at 0) until
        # acknowledge_fault flips this and _handle_completion finalises it.
        self._fault_acknowledged = False
        # A typed MCP stop result is durable command evidence for this runner.
        # A later read timeout must not turn an idempotent retry into another
        # unscoped cooling-stop write against the same fault session.
        self._confirmed_fault_cooling_stop_sessions: set[str] = set()
        # The fault reason latched on FAULTED entry (#206). A fault finalises on a
        # later tick (after ack), by which point the FAULT event was already flushed
        # from the emitter buffer — so the reason must be captured before the flush.
        self._captured_fault_reason: str | None = None
        self._last_persisted_phase: RoastPhase | None = None
        self._phase_write_unconfirmed: RoastPhase | None = None
        # Whether the absolute charge/T0 instant has been persisted for this run
        # (#235). Written once, the first tick the controller reports its charge
        # clock stamped, so a later restart→resume can restore the advisory DTR
        # clock. A restore on recovery seeds this True so it is never re-stamped.
        self._t0_persisted = False
        self._t0_write_unconfirmed = False
        # Whether the ambient (temperature/humidity/pressure) reading has been
        # persisted for this run (#342, D85). Written once, the same tick as
        # ``_t0_persisted`` first goes True (the debounced charge transition) —
        # mirrors that latch's lifecycle exactly, but is its own flag because a
        # `None` ambient reading (probe disabled/unavailable) is itself a valid
        # persisted value and so cannot double as a "not yet written" sentinel
        # the way ``t0_detected_at_utc IS NULL`` does for the T0 write-once guard.
        self._ambient_persisted = False
        self._ambient_write_unconfirmed = False
        # One operator diagnostic per runner. This is intentionally not persisted:
        # a restart constructs a new runner and may warn once again.
        self._ambient_malformed_warned = False
        #: Wall-clock instant after which an unusable-but-live probe stops
        #: being retried and NULLs are latched. Stamped on the first charged
        #: tick. Deliberately NOT derived from the charge clock, which
        #: freezes at drop (#758 review finding 1).
        self._ambient_grace_deadline: float | None = None
        self._scheduler: TickScheduler | None = None
        # On recovery the rebuilt runner config may retire an enabled frozen
        # doctrine.  Retain the start-generation flag solely to stamp the
        # recovery breadcrumb; controller behaviour remains owned by config.
        self._configured_doctrine_enabled = (
            config.controller.ambient_fan_doctrine.enabled
            if configured_doctrine_enabled is None
            else configured_doctrine_enabled
        )
        self._recovered_history_mutation_lock = recovered_history_mutation_lock

    async def start(self, profile: RoastProfile, *, recording_roast_num: int | None = None) -> None:
        """Begin the run: drive the controller's idle→preheating start, then
        flush its startup events and persist the resulting phase. Issues the
        profile's initial heat/fan through the controller's safety policy (never
        raw) — the controller owns that, not the runner.

        Args:
            profile: The roast profile to start.
            recording_roast_num: The store-derived per-origin recording roast
                number (#385), forwarded to the controller for the MCP recording
                filename. ``None`` lets the controller fall back to its per-process
                counter.
        """
        await self._controller.start_run(
            profile,
            recording_roast_num=recording_roast_num,
            on_history_cancelled=self._note_start_history_cancellation,
        )
        try:
            events_persisted = await self._flush_events()
            if self._controller.authority is ControlAuthority.HUMAN and not events_persisted:
                raise HistoryUnavailable("HUMAN Start event history is unavailable")
            await self._persist_phase_if_changed()
        except asyncio.CancelledError:
            self._note_start_history_cancellation()
            raise
        if self._controller.authority is ControlAuthority.HUMAN:
            self._store.note_human_history_pass(self._run_id)

    def _note_start_history_cancellation(self) -> None:
        if self._controller.authority is ControlAuthority.HUMAN:
            self._start_history_cancelled = True
            if self._controller.owns_confirmed_human_start():
                self._controller.inhibit_human_routine_for_storage_failure()

    @property
    def start_history_cancelled(self) -> bool:
        """Whether caller cancellation interrupted this HUMAN Start's history."""
        return self._start_history_cancelled

    async def recover(
        self,
        profile: RoastProfile,
        persisted_phase: RoastPhase,
        *,
        t0_detected_at_utc: str | None = None,
        ambient_captured: bool = False,
    ) -> None:
        """Restart into recovery: classify the persisted run into
        ``operator_recovery_required`` without resuming heat or fan, persist the
        resulting phase, and flush the recovery events. Issues no MCP write — the
        restart-never-auto-resumes invariant (controller ``recover_from_restart``
        owns the rule; the runner only persists and surfaces it).

        When the persisted run had already charged (``t0_detected_at_utc`` set,
        #235) the advisory DTR clock is restored from that absolute instant so a
        later operator-resume into pre-FC/development keeps a non-zero
        seconds-since-charge denominator. The restore seeds ``_t0_persisted`` so
        the live tick never re-stamps it, and is advisory/display-only — it
        touches no transition, verdict, or hardware write.

        ``ambient_captured`` (#342, D85) mirrors that seeding for the ambient
        triad: restoring the charge clock makes ``snapshot.charge_detected``
        true again on the very next tick, which would otherwise re-fire the
        once-only ambient capture and potentially overwrite a good pre-restart
        corpus reading with a transient post-restart probe hiccup. Seeding
        ``_ambient_persisted`` from the persisted run's already-captured state
        keeps the capture genuinely once-per-run across a restart."""
        self._controller.load_profile(profile)
        if t0_detected_at_utc is not None:
            self._controller.restore_charge_clock(t0_detected_at_utc)
            self._t0_persisted = True
        if ambient_captured:
            self._ambient_persisted = True
        elif t0_detected_at_utc is not None:
            # #758 review finding 2. Before the grace window, the capture always
            # wrote on the first charged tick, so a charged run was always
            # already captured by the time a restart could happen. The window
            # makes charged-but-uncaptured routinely reachable, and a fresh
            # runner would restart the window and write whatever the probe says
            # NOW as this run's charge ambient — a mid-roast reading in the
            # column that means "the room at charge". The restart is itself
            # proof we are past the charge instant, so accept the lost
            # breadcrumb rather than record a false one. A runner-local
            # deadline cannot close this; only the seed can.
            self._ambient_persisted = True
        await self._controller.recover_from_restart(persisted_phase)
        await self._flush_events()
        await self._persist_phase_if_changed()

    async def recover_faulted(self, profile: RoastProfile) -> None:
        """Restart into the operable-faulted state for a persisted fault (#206).

        A hard fault (or e-stop) before the restart must NOT offer
        resume-into-roasting (the ``operator_recovery_required`` row permits it).
        This re-enters ``faulted`` via
        :meth:`RoastController.recover_into_faulted`: the loop stays alive, heat
        and fan are NOT auto-resumed (``faulted`` is heat-off), emergency stop and
        engage/stop-cooling remain available, and the run finalises only when the
        operator acknowledges the fault. Issues no MCP write — same
        restart-never-auto-resumes invariant as :meth:`recover`.

        NB (#331): ``recover_on_start`` no longer calls this — it now AUTO-FINALISES
        a stale faulted run instead (see :meth:`recover_on_start`). This method is
        retained DELIBERATELY: it carries the #206 ``_captured_fault_reason`` latch
        (latch BEFORE ``_flush_events`` drains the FAULT event), pinned by
        ``test_recover_faulted_then_acknowledge_preserves_fault_reason`` which now
        exercises it directly. Do NOT delete it as "dead code" — that would drop the
        latch regression coverage. It is also the obvious hook if the operator ever
        decides a restored fault should stay operable-for-cooling rather than
        auto-finalise (the #331 trade)."""
        self._controller.load_profile(profile)
        await self._controller.recover_into_faulted(RoastPhase.FAULTED)
        # Latch before flush — the FAULT event is about to be drained from the
        # emitter buffer, and _captured_fault_reason must survive to finalisation
        # (#206: the normal multi-tick path latches in _handle_completion, but
        # that fires after the flush, so the recover path needs its own latch).
        if self._captured_fault_reason is None:
            self._captured_fault_reason = self._last_fault_reason()
        await self._flush_events()
        await self._persist_phase_if_changed()

    async def shutdown_heat_off(self, *, already_admitted: bool = False) -> ShutdownHeatOffOutcome:
        """Command heat off on graceful shutdown, through the safety path (#142).

        A graceful ``serve`` teardown (Ctrl-C / SIGTERM) must not leave the
        Hottop commanded hot with no software control surface left: once the
        process dies the UI Emergency Stop is gone too. So before the MCP child
        is stopped, while it can still receive a write, drive heat to 0 through
        the controller's :meth:`RoastController.operator_emergency_stop` — the
        existing, tested heat-off path that produces a typed
        ``EMERGENCY_STOP`` :class:`~roastpilot_agent.safety.SafetyEvaluation`,
        commands the MCP ``emergency_stop`` write, and faults the run. This is
        an operator-initiated stop, not an auto-resume, so it does not weaken
        the restart→``operator_recovery_required`` invariant (a hard kill that
        skips this still relies on that path).

        Only acts when the controller is in an
        :data:`~roastpilot_agent.models.ACTIVE_ROAST_PHASES` phase — a phase in
        which the machine may be hot with control active. In ``idle`` /
        ``starting`` / ``complete`` / ``faulted`` /
        ``operator_recovery_required`` there is no live heat to command off, so
        this is a no-op (heat is already off or never engaged). The emitted
        events + the ``EMERGENCY_STOP`` evaluation are flushed and the phase
        change persisted so the decision trace records the shutdown stop.

        Returns:
            ``DISPATCHED`` only when this call's heat-off e-stop completed at
            MCP; otherwise ``UNCONFIRMED``. ``NOT_ACTIVE`` means the runner is
            already hardware-off.
        """
        if self._controller.phase not in ACTIVE_ROAST_PHASES:
            return ShutdownHeatOffOutcome.NOT_ACTIVE
        confirmed = await self.dispatch_shutdown_emergency_stop(
            QueuedOperatorAction(
                run_id=self._run_id,
                action=OperatorAction.EMERGENCY_STOP,
                payload={"reason": "graceful shutdown"},
            ),
            already_admitted=already_admitted,
        )
        if self._controller.authority is ControlAuthority.HUMAN:
            with contextlib.suppress(HistoryUnavailable):
                await self._persist_phase_if_changed()
        else:
            await self._persist_phase_if_changed()
        return (
            ShutdownHeatOffOutcome.DISPATCHED if confirmed else ShutdownHeatOffOutcome.UNCONFIRMED
        )

    async def retry_shutdown_heat_off(
        self, *, already_admitted: bool = False
    ) -> ShutdownHeatOffOutcome:
        """Retry a previously unconfirmed shutdown e-stop through safety policy.

        The first bounded attempt can enter ``FAULTED`` while its MCP write is
        cancelled. Emergency stop remains available from that phase, so this
        retry deliberately bypasses the ordinary active-phase no-op guard. It
        issues only the controller-owned emergency-stop command; it never
        resumes a routine command or changes the terminal phase.
        """
        confirmed = await self.dispatch_shutdown_emergency_stop(
            QueuedOperatorAction(
                run_id=self._run_id,
                action=OperatorAction.EMERGENCY_STOP,
                payload={"reason": "graceful shutdown retry"},
            ),
            already_admitted=already_admitted,
        )
        if self._controller.authority is ControlAuthority.HUMAN:
            with contextlib.suppress(HistoryUnavailable):
                await self._persist_phase_if_changed()
        else:
            await self._persist_phase_if_changed()
        return (
            ShutdownHeatOffOutcome.DISPATCHED if confirmed else ShutdownHeatOffOutcome.UNCONFIRMED
        )

    async def record_shutdown_unconfirmed(self, *, command: str, reason: str) -> None:
        """Persist a 'shutdown step did NOT confirm' marker to the trace (#177).

        Records that a fail-closed shutdown step went unacknowledged, so the
        post-roast decision trace makes it unambiguous and a recovery read / a
        human can see it. Two callers, two signals:

        - ``command="shutdown_heat_off"`` — :meth:`RoastService.safe_shutdown_heat_off`
          when the bounded heat-off (including its single retry) timed out or
          errored against a wedged child. The controller already persisted the
          ``EMERGENCY_STOP`` *intent* before the hang, but no confirmation
          landed — the heater may have stayed commanded and the power switch
          was the real stop.
        - ``command="mcp_stop"`` — :meth:`RoastService.record_child_stop_unconfirmed`
          when ``MCPServerProcess.stop_unconfirmed`` is True after teardown: the
          owner exited unexpectedly or teardown did not confirm cleanly.
          Force-termination is best-effort, so the marker records uncertainty,
          not a claim that a kill signal succeeded.

        Written **directly to the store** (not via the emitter buffer): the
        heat-off coroutine that owns the buffer may have just been cancelled by
        a timeout, so a drain is unreliable — a direct ``record_event`` is the
        robust channel. Reuses the existing ``COMMAND_FAILED`` event kind (no
        new SSE event kind, so no cross-boundary FE-contract change) with a
        distinguishing ``command`` / ``unconfirmed`` payload.

        This is **observability for diagnosis / recovery only** — never a
        trigger to auto-act. A restart still enters
        ``operator_recovery_required`` and never auto-resumes heat/fan.

        Fail-safe: a store error here is logged and swallowed — a missing trace
        breadcrumb must never block the rest of teardown.

        Args:
            command: The shutdown step that went unconfirmed
                (``"shutdown_heat_off"`` or ``"mcp_stop"``), stamped on the
                marker payload.
            reason: A short human-readable cause (e.g. ``"timeout"``) stamped on
                the marker payload for the trace.
        """
        try:
            # Deliberate kind choice: COMMAND_FAILED, not a new event kind.
            # (a) An unacknowledged safety command IS a failed command from the
            # trace's point of view; (b) a new kind would force a cross-boundary
            # FE event-kind contract change (the BE/FE parity rule in
            # web/src/lib/contract.test.ts). The payload — context="shutdown",
            # unconfirmed=True, command, reason — disambiguates it from an
            # ordinary tick-time command failure, so the semantics are
            # deliberate, not incidental.
            await self._store.record_event(
                run_id=self._run_id,
                kind=RoastEventKind.COMMAND_FAILED,
                source=RoastEventSource.SAFETY,
                payload={
                    "command": command,
                    "context": "shutdown",
                    "unconfirmed": True,
                    "reason": reason,
                },
            )
        except Exception:  # noqa: BLE001 — fail-safe: a marker write must never block teardown
            _log.error(
                "could not persist the shutdown-unconfirmed marker (command=%s, reason=%s) "
                "— the trace will not record that %s went unacknowledged",
                command,
                reason,
                command,
                exc_info=True,
            )

    @property
    def finalized(self) -> bool:
        """Whether the run reached a terminal phase and was completed."""
        return self._finalized

    def owns_human_phase_frame(self, event_id: int | None) -> bool:
        """Recognize only the current phase publication for this runner."""
        return event_id is not None and event_id == self._emitter.human_phase_frame_id

    def controller_for_human_fault_drop(self) -> RoastController | None:
        """Bind terminal drop checks to this exact HUMAN controller."""
        if self._controller.authority is ControlAuthority.HUMAN:
            return self._controller
        return None

    def emergency_stop_must_bypass_terminal_writer(self) -> bool:
        """Prove direct e-stop routing is needed before HUMAN completion persistence."""
        controller = self.controller_for_human_fault_drop()
        return (
            controller is not None
            and not self._completion_persistence_initiated
            and controller.human_drop_evaluation_outstanding()
        )

    def history_durability(self) -> HumanHistoryDurability:
        """Read durability without waiting on the storage or actuation path."""
        value = self._store.human_history_durability(self._run_id)
        if value is HumanHistoryDurability.COMPLETE and self._history_turn_in_progress:
            return HumanHistoryDurability.UNKNOWN
        if (
            value in (HumanHistoryDurability.COMPLETE, HumanHistoryDurability.DELAYED)
            and self._emitter.last_buffered_event is not None
        ):
            return HumanHistoryDurability.UNKNOWN
        return value

    def controller_snapshot(self) -> "ControllerSnapshot":
        """The controller's current post-tick snapshot (phase + commanded levels).

        A read-only projection the replay step surface (E10-S1) reads to report
        the settled agent phase / elapsed without touching the store; the
        controller owns the phase, never the caller."""
        return self._controller.snapshot()

    @property
    def current_tick(self) -> int:
        """The current tick index (the runner's shared counter).

        The replay harness (E10-S1) reads it to key its synthesized advisory
        trace to the same tick as the surrounding telemetry rows."""
        return self._counter.value

    async def run(self) -> None:
        """Production loop: tick at the configured interval until the run ends."""
        scheduler = TickScheduler(
            interval_seconds=self._config.controller.tick_interval_seconds,
            tick=self._tick_step,
            clock=self._clock,
            sleep=self._sleep,
        )
        self._scheduler = scheduler
        await scheduler.run()
        await self.export_closed_faulted_run()

    async def _tick_step(self) -> None:
        if await self.tick_once() and self._scheduler is not None:
            self._scheduler.stop()

    async def tick_once(self) -> bool:
        """Run one live tick; return whether the run is now finalized.

        Order is load-bearing: drain (operator writes, safety re-checked) →
        controller tick → completion side effects (which emit events) → single
        event flush (last, so terminal events like ``run_completed`` /
        ``logs_exported`` are never emitted-but-unpersisted) → telemetry."""
        self._counter.value += 1
        if self._controller.authority is ControlAuthority.AUTOMATIC:
            return await self._tick_once(None)
        caller = self._new_storage_caller(turn=self._counter.value)
        with storage_caller(caller):
            self._history_turn_in_progress = True
            try:
                finalized = await self._tick_once(caller.deadline)
                self._store.note_human_history_pass(self._run_id)
                return finalized
            except HistoryUnavailable:
                self._controller.inhibit_human_routine_for_storage_failure()
                if not self._finalized:
                    self._release_unconfirmed_fault_finalization()
                self._discard_unwritten_events()
                return self._finalized
            finally:
                self._history_turn_in_progress = False
                self._emitter.notify_history_projection()

    def _new_storage_caller(self, *, turn: int | None = None) -> StorageCaller:
        return StorageCaller(
            StorageDeadline.start(self._clock, self._config.controller.tick_interval_seconds),
            self._run_id,
            turn,
        )

    def _release_unconfirmed_fault_finalization(self) -> None:
        self._fault_acknowledged = False
        self._fault_acknowledgement_epoch = None
        self._fault_acknowledgement_session_id = None
        self._d212_acknowledgement_requested = False
        self._fault_acknowledgement_gate.abort_fault_finalization()
        close_generation = self._fault_acknowledgement_command_generation
        if close_generation is not None:
            self._controller.release_fault_acknowledgement_close(close_generation)
            self._fault_acknowledgement_command_generation = None

    async def _tick_once(self, deadline: StorageDeadline | None) -> bool:
        if self._post_durable_end_emergency_retry_only:
            # The durable D216 End transaction already wrote immutable aborted
            # history. Retain only the controller's terminal fail-safe retry;
            # do not drain ordinary actions, finalise, or persist any new
            # event/telemetry/phase evidence against that completed row.
            self._emitter.drain()
            if self._controller.phase is RoastPhase.FAULTED:
                await self._controller.tick()
            self._emitter.drain()
            return False
        if self._human_raw_state is not None:
            self._human_raw_state.last_state = None
        human_start_index = await self._drain_queue()
        events_before_controller_tick = (
            len(self._emitter.peek()) if human_start_index is None else human_start_index
        )
        await self._controller.tick()
        lock = self._recovered_history_mutation_lock
        if lock is not None:
            if deadline is None:
                async with lock:
                    return await self._persist_tick_history(events_before_controller_tick)
            try:
                await deadline.wait(lock.acquire)
            except HistoryUnavailable:
                self._store.note_human_history_gap("recovered_history_lock", self._run_id)
                raise
            try:
                return await self._persist_tick_history(events_before_controller_tick)
            finally:
                lock.release()
        return await self._persist_tick_history(events_before_controller_tick)

    async def _persist_tick_history(self, events_before_controller_tick: int) -> bool:
        """Persist one completed controller tick unless durable D216 End won.

        The optional lock is owned by the service's recovered-run closure
        transaction and is deliberately acquired only after controller/MCP
        work has finished. It serializes history writes, not roaster control.
        """
        if self._post_durable_end_emergency_retry_only:
            # The mode can be entered while this ordinary tick is awaiting a
            # failed heat-off write. Recheck before any completion, event, or
            # telemetry persistence touches the now-terminal run row.
            self._emitter.drain()
            return False
        if self._controller_tick_emergency_stop_emitted(events_before_controller_tick):
            self._fault_acknowledgement_gate.invalidate_fault_acknowledgement()
            self._confirmed_fault_cooling_stop_sessions.clear()
        finalized = await self._handle_completion()
        await self._flush_events()
        await self._publish_and_persist_telemetry()
        if not finalized:
            await self._persist_phase_if_changed()
        return finalized

    async def _drain_queue(self) -> int | None:
        """Execute every queued operator action through the controller (which
        re-runs the full safety policy before any MCP write). Emergency stops are
        dispatched first so a queue backlog can never delay an e-stop."""
        batch: list[QueuedOperatorAction] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            # A single service-level queue is shared across runs; drop any item
            # left over from a prior run rather than apply it to this one.
            if item.run_id == self._run_id:
                batch.append(item)
        batch.sort(key=lambda item: item.action is not OperatorAction.EMERGENCY_STOP)
        emergency_stop_wins_batch = self._emergency_stop_since_last_drain or any(
            item.action is OperatorAction.EMERGENCY_STOP for item in batch
        )
        self._emergency_stop_since_last_drain = False
        events_before_urgent: int | None = None
        if self._controller.authority is ControlAuthority.HUMAN:
            deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]] = (
                deque()
            )
            deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]] = deque()
            caller = current_storage_caller()
            assert caller is not None  # the HUMAN runner owns this queue turn
            try:
                for item in batch:
                    if item.action is OperatorAction.EMERGENCY_STOP:
                        await self._dispatch(
                            item,
                            deferred_commands=deferred_commands,
                            deferred_evaluations=deferred_evaluations,
                        )
                events_before_urgent = len(self._emitter.peek())
                await self._controller.human_urgent_stage(
                    emergency_won_batch=emergency_stop_wins_batch
                )
                await self._controller.apply_human_storage_failure_after_urgent()
                await self._persist_deferred_stop_audits(
                    caller, deferred_evaluations, deferred_commands
                )
            except (asyncio.CancelledError, Exception):
                self._note_unentered_stop_audits(caller, deferred_evaluations, deferred_commands)
                raise
            batch = [item for item in batch if item.action is not OperatorAction.EMERGENCY_STOP]
        fault_acknowledgement_seen = False
        for item in batch:
            if item.action in (
                OperatorAction.ACKNOWLEDGE_FAULT,
                OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
            ):
                # An e-stop in this drain creates or refreshes the fault cooling
                # cycle. A confirmation captured before it cannot terminate that
                # new cycle; require a fresh operator acknowledgement afterwards.
                if emergency_stop_wins_batch or fault_acknowledgement_seen:
                    try:
                        await self._record_fault_acknowledgement_failure(
                            "superseded_by_emergency_stop"
                            if emergency_stop_wins_batch
                            else "duplicate"
                        )
                    except HistoryUnavailable:
                        if self._controller.authority is not ControlAuthority.HUMAN:
                            raise
                        self._controller.inhibit_human_routine_for_storage_failure()
                    continue
                fault_acknowledgement_seen = True
                if self._completion_storage_uncertain:
                    with contextlib.suppress(HistoryUnavailable):
                        await self._record_fault_acknowledgement_failure("persistence_unconfirmed")
                    continue
            try:
                await self._dispatch(item)
            except HistoryUnavailable:
                if self._controller.authority is not ControlAuthority.HUMAN:
                    raise
                self._controller.inhibit_human_routine_for_storage_failure()
        return events_before_urgent

    async def _dispatch(
        self,
        item: QueuedOperatorAction,
        *,
        deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]]
        | None = None,
        deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]] | None = None,
    ) -> bool:
        if self._controller.authority is ControlAuthority.AUTOMATIC:
            return await self._dispatch_action(item)
        with self._emitter.capture_dispatch_events() as outcomes:
            try:
                return await self._dispatch_action(
                    item,
                    outcomes=outcomes,
                    deferred_commands=deferred_commands,
                    deferred_evaluations=deferred_evaluations,
                )
            except asyncio.CancelledError:
                if deferred_commands is not None and item.action is OperatorAction.EMERGENCY_STOP:
                    # The controller can emit a failed stop before propagating
                    # cancellation. Preserve that audit without attempting SQLite.
                    deferred_commands.extend(
                        (RoastCommand.EMERGENCY_STOP, item, event)
                        for event in outcomes
                        if event.kind is RoastEventKind.COMMAND_FAILED
                    )
                raise

    async def _dispatch_action(
        self,
        item: QueuedOperatorAction,
        *,
        outcomes: list[_BufferedEvent] | None = None,
        deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]]
        | None = None,
        deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]] | None = None,
    ) -> bool:
        """Route one operator action to its controller handler and record the
        executed MCP command (when one was issued) in the decision trace.

        Returns:
            Positive MCP completion for an emergency-stop item. Routine callers
            deliberately ignore this value; it exists only for the bounded
            graceful-shutdown confirmation path.
        """
        controller = self._controller
        payload = item.payload or {}
        # A routine action may have entered the queue while the lease was
        # closed, then been superseded by an e-stop before this drain.  The
        # service cache advances synchronously on e-stop admission, so this
        # final controller-side check prevents any unguarded MCP write from
        # crossing a newly OPEN or UNKNOWN lease.  D212 is the one routine
        # fault action that deliberately requires the current OPEN generation;
        # its stricter generation check remains below.
        if (
            item.action
            not in (OperatorAction.EMERGENCY_STOP, OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE)
            and self._routine_fault_lease_is_closed is not None
            and not self._routine_fault_lease_is_closed()
        ):
            await self._store.record_operator_action(
                action=item.action.value,
                result="failed",
                run_id=self._run_id,
                payload=item.payload,
            )
            return False
        tool: RoastCommand | None = None
        emergency_stop_confirmed = False
        before = len(self._emitter.peek())
        if item.action is OperatorAction.EMERGENCY_STOP:
            reason = payload.get("reason")
            already_admitted = self._admitted_emergency_stops > 0
            if already_admitted:
                self._admitted_emergency_stops -= 1
            emergency_stop_confirmed = await controller.operator_emergency_stop(
                reason if isinstance(reason, str) else None,
                already_admitted=already_admitted,
                defer_evaluation=None
                if deferred_evaluations is None
                else lambda evaluation, command: deferred_evaluations.append((evaluation, command)),
            )
            # An e-stop starts a new cooling cycle even if the MCP retains the
            # same session identity, so an earlier stop proof cannot be reused.
            self._confirmed_fault_cooling_stop_sessions.clear()
            tool = RoastCommand.EMERGENCY_STOP
        elif item.action is OperatorAction.MARK_BEANS_ADDED:
            await controller.operator_mark_beans_added()
            tool = RoastCommand.MARK_BEANS_ADDED
        elif item.action is OperatorAction.MARK_FIRST_CRACK:
            await controller.operator_mark_first_crack()
            tool = RoastCommand.MARK_FIRST_CRACK
        elif item.action is OperatorAction.DROP_BEANS:
            await controller.operator_drop_beans()
            tool = RoastCommand.DROP_BEANS
        elif item.action is OperatorAction.START_COOLING:
            await controller.operator_start_cooling()
            tool = RoastCommand.START_COOLING
        elif item.action is OperatorAction.STOP_COOLING:
            await controller.operator_stop_cooling()
            tool = RoastCommand.STOP_COOLING
        elif item.action is OperatorAction.PAUSE_ADVISORY:
            controller.operator_pause_advisory()
        elif item.action is OperatorAction.RESUME_ADVISORY:
            controller.operator_resume_advisory()
        elif item.action is OperatorAction.ACKNOWLEDGE_RECOVERY:
            await self._dispatch_acknowledge(payload)
        elif item.action in (
            OperatorAction.ACKNOWLEDGE_FAULT,
            OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
        ):  # pragma: no cover — exhaustive chain
            if item.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE:
                expected_generation = payload.get("expected_generation")
                if (
                    not isinstance(expected_generation, int)
                    or isinstance(expected_generation, bool)
                    or expected_generation <= 0
                    or self._current_fault_lease_generation is None
                    or self._current_fault_lease_generation() != expected_generation
                ):
                    self._d212_acknowledgement_requested = False
                    await self._record_fault_acknowledgement_failure("lease_unavailable")
                    return False
                self._d212_acknowledgement_requested = True
            await self._dispatch_acknowledge_fault(payload)
        if tool is not None:
            if outcomes is not None:
                for event in outcomes:
                    event_payload = event.payload
                    if not isinstance(event_payload, dict):
                        continue
                    command_payload = cast(dict[str, object], event_payload)
                    if command_payload.get("command") != tool.value:
                        continue
                    if (
                        tool is RoastCommand.MARK_FIRST_CRACK
                        and event.kind is RoastEventKind.COMMAND_FAILED
                        and command_payload.get("diagnostic_only") is True
                    ):
                        continue
                    if (
                        tool is RoastCommand.DROP_BEANS
                        and event.kind is RoastEventKind.COMMAND_FAILED
                        and event.audit_command is None
                        and command_payload.get("outcome") == "withheld"
                        and command_payload.get("reason") == "history_unavailable"
                    ):
                        continue
                    if deferred_commands is None:
                        await self._persist_dispatch_audit(tool, item, event)
                    else:
                        deferred_commands.append((tool, item, event))
            else:
                await self._record_dispatch_command(tool, item, since=before)
        return emergency_stop_confirmed

    async def _persist_dispatch_audit(
        self,
        tool: RoastCommand,
        item: QueuedOperatorAction,
        event: _BufferedEvent,
    ) -> None:
        caller = current_storage_caller() or self._new_storage_caller()
        try:
            with storage_caller(replace(caller, command=event.audit_command)):
                await self._store.record_command(
                    run_id=self._run_id,
                    tick=self._counter.value,
                    tool=tool,
                    source="operator",
                    status="ok" if event.kind is RoastEventKind.COMMAND_EXECUTED else "failed",
                    args=item.payload,
                )
        except HistoryUnavailable:
            self._controller.inhibit_human_routine_for_storage_failure()
        except Exception:  # noqa: BLE001 - a trace fault cannot rewrite the command result
            with storage_caller(replace(caller, command=event.audit_command)):
                self._store.note_human_history_gap(
                    "record_command",
                    self._run_id,
                    detail=tool.value,
                    unverified=True,
                )
            self._controller.inhibit_human_routine_for_storage_failure()

    async def _persist_deferred_stop_audits(
        self,
        caller: StorageCaller,
        deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]],
        deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]],
    ) -> None:
        while deferred_evaluations:
            evaluation, command = deferred_evaluations.popleft()
            with storage_caller(replace(caller, command=command)):
                try:
                    await self._store.record_safety_evaluation(
                        run_id=self._run_id, tick=self._counter.value, evaluation=evaluation
                    )
                except HistoryUnavailable:
                    self._controller.inhibit_human_routine_for_storage_failure()
                except Exception:  # noqa: BLE001 - a trace fault cannot stop supervision
                    self._store.note_human_history_gap(
                        "record_safety_evaluation", self._run_id, unverified=True
                    )
                    self._controller.inhibit_human_routine_for_storage_failure()
        while deferred_commands:
            tool, item, event = deferred_commands.popleft()
            await self._persist_dispatch_audit(tool, item, event)

    def _note_unentered_stop_audits(
        self,
        caller: StorageCaller,
        deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]],
        deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]],
    ) -> None:
        # The store retains the audit already passed to it. Entries
        # still in these queues never entered their storage operation.
        for _, command in deferred_evaluations:
            with storage_caller(replace(caller, command=command)):
                self._store.note_human_history_gap("record_safety_evaluation", self._run_id)
        for tool, _, event in deferred_commands:
            with storage_caller(replace(caller, command=event.audit_command)):
                self._store.note_human_history_gap(
                    "record_command", self._run_id, detail=tool.value
                )
        if deferred_evaluations or deferred_commands:
            self._controller.inhibit_human_routine_for_storage_failure()

    def defer_failed_start_supervision(self, supervise: Callable[[], bool]) -> None:
        """Retain supervision for an existing retry from a later priority stop."""
        self._supervise_on_later_emergency_retry = supervise

    async def _dispatch_emergency_with_audit(
        self, item: QueuedOperatorAction, *, resume_failed_start: bool = False
    ) -> bool:
        if self._controller.authority is ControlAuthority.AUTOMATIC:
            confirmed = await self._dispatch(item)
            await self._flush_events()
            return confirmed
        caller = self._new_storage_caller()
        deferred_commands: deque[tuple[RoastCommand, QueuedOperatorAction, _BufferedEvent]] = (
            deque()
        )
        deferred_evaluations: deque[tuple[SafetyEvaluation, CommandReference | None]] = deque()
        try:
            try:
                with storage_caller(caller):
                    confirmed = await self._dispatch(
                        item,
                        deferred_commands=deferred_commands,
                        deferred_evaluations=deferred_evaluations,
                    )
            finally:
                # Hand off the armed retry outside the stop's storage caller,
                # before any audit can delay the ordinary supervisor.
                supervise = self._supervise_on_later_emergency_retry
                if (
                    resume_failed_start
                    and supervise is not None
                    and self._controller.has_pending_emergency_stop_retry()
                    and supervise()
                ):
                    self._supervise_on_later_emergency_retry = None
            with storage_caller(caller):
                await self._persist_deferred_stop_audits(
                    caller, deferred_evaluations, deferred_commands
                )
        except (asyncio.CancelledError, Exception):
            self._note_unentered_stop_audits(caller, deferred_evaluations, deferred_commands)
            raise
        with storage_caller(caller):
            await self._flush_events()
        return confirmed

    async def dispatch_priority_emergency_stop(
        self, item: QueuedOperatorAction, *, already_admitted: bool = False
    ) -> bool:
        """Execute an already-admitted e-stop outside the bounded routine queue.

        A write already executing cannot be interrupted, but this controller-owned
        route issues the next emergency command without waiting for queued routine
        actions or available queue capacity. It preserves the ordinary safety
        evaluation because :meth:`_dispatch` reaches ``operator_emergency_stop``.
        """
        if self._finalized:
            return False
        if not already_admitted:
            self._fault_acknowledgement_gate.invalidate_fault_acknowledgement()
            self._emergency_stop_since_last_drain = True
            self.admit_emergency_stop()
        await self._dispatch_emergency_with_audit(item, resume_failed_start=already_admitted)
        return True

    async def dispatch_shutdown_emergency_stop(
        self, item: QueuedOperatorAction, *, already_admitted: bool = False
    ) -> bool:
        """Dispatch a shutdown e-stop and retain only positive MCP evidence.

        Unlike the ordinary operator route, graceful teardown must not treat a
        controller fault transition after a caught MCP exception as confirmation
        that heat-off landed. The safety policy and priority admission remain
        identical; only the result classification is stricter.
        """
        if self._finalized:
            return False
        if not already_admitted:
            self._fault_acknowledgement_gate.invalidate_fault_acknowledgement()
            self._emergency_stop_since_last_drain = True
            self.admit_emergency_stop()
        return await self._dispatch_emergency_with_audit(item)

    def admit_emergency_stop(self) -> None:
        """Synchronously fence routine controller work before queue dispatch."""
        self._controller.admit_emergency_stop()
        self._admitted_emergency_stops += 1

    def consume_admitted_emergency_stop_for_exact_dispatch(self) -> None:
        """Consume the runner's ledger entry when the executor owns dispatch."""
        if self._admitted_emergency_stops > 0:
            self._admitted_emergency_stops -= 1

    def rearm_emergency_stop_fail_safe(self) -> None:
        """Keep the controller's typed heat-off retry armed after a failed stop."""
        self._controller.rearm_emergency_stop_fail_safe()

    def retain_emergency_stop_retry_after_durable_end(self) -> None:
        """Retain only fail-safe heat-off retries after immutable D216 End.

        The service invokes this only after the exact D216 terminal
        postcondition is proven and an e-stop has synchronously won the
        closure binding. The runner remains dispatchable for safety retries,
        but all normal lifecycle and historical persistence is suppressed.
        """
        self._post_durable_end_emergency_retry_only = True

    def confirm_external_emergency_stop(self) -> None:
        """Release the live controller gate after terminal proof confirms a stop."""
        self._controller.confirm_external_emergency_stop()

    @property
    def run_id(self) -> str:
        """Return the sole run whose queue entries this runner may dispatch."""
        return self._run_id

    async def dispatch_emergency_stop_during_fault_finalization(
        self, item: QueuedOperatorAction, *, already_admitted: bool = False
    ) -> bool:
        """Execute an admitted e-stop while fault completion awaits persistence."""
        if not self._fault_acknowledgement_gate.fault_finalization_started:
            return False
        return await self.dispatch_priority_emergency_stop(item, already_admitted=already_admitted)

    def invalidate_fault_acknowledgement_for_emergency_stop(self) -> None:
        """Fence fault acknowledgement before a global e-stop can await.

        A terminal exact-session e-stop may bypass this runner's command
        queue.  Its admission still supersedes every pending acknowledgement
        proof, including one currently awaiting a durable audit write.
        """
        self._fault_acknowledgement_gate.invalidate_fault_acknowledgement()
        self._emergency_stop_since_last_drain = True
        self._confirmed_fault_cooling_stop_sessions.clear()

    def _controller_tick_emergency_stop_emitted(self, start: int) -> bool:
        """Return whether this controller tick invalidated safe-zero proof."""
        for event in self._emitter.peek()[start:]:
            payload = _as_event_data(event.payload)
            if event.kind in (RoastEventKind.COMMAND_EXECUTED, RoastEventKind.COMMAND_FAILED):
                command = payload.get("command")
                if isinstance(command, str):
                    try:
                        if RoastCommand(command) is RoastCommand.EMERGENCY_STOP:
                            return True
                    except ValueError:
                        pass
            if event.kind is RoastEventKind.FAULT:
                verdict = payload.get("verdict")
                if isinstance(verdict, SafetyVerdict):
                    if verdict is SafetyVerdict.EMERGENCY_STOP:
                        return True
                elif isinstance(verdict, str):
                    try:
                        if SafetyVerdict(verdict) is SafetyVerdict.EMERGENCY_STOP:
                            return True
                    except ValueError:
                        pass
        return False

    async def _dispatch_acknowledge(self, payload: dict[str, Any]) -> None:
        """Phase-based ``acknowledge_recovery``: from ``operator_recovery_required``
        it resumes to the ``resume_to`` target in the payload (validated against
        the recovery transition row — ``starting`` is never legal). Any other
        phase records a failed operator action — never a guessed resume, and never
        a reset of a live run.

        A terminal phase is *not* acknowledged here. Post-#206 a fault no longer
        auto-finalises: the faulted run stays operable (loop alive, heat off) until
        the operator acknowledges it via ``acknowledge_fault``
        (:meth:`_dispatch_acknowledge_fault`). Resetting a live faulted run to
        ``idle`` from the drain would leave an ``idle`` run with no
        ``completed_at`` — which ``active_run`` would treat as still active. So an
        ``acknowledge_recovery`` racing an e-stop in the same tick is recorded
        failed; the run becomes operable-faulted, not idle. (Records two
        ``operator_actions`` rows for a control-only action: the queue-acceptance
        row at submit, then this execution-outcome row — the only meaningful
        outcome signal for an action with no matrix pre-check.)"""
        phase = self._controller.phase
        if phase is RoastPhase.OPERATOR_RECOVERY_REQUIRED:
            target = _parse_resume_target(payload.get("resume_to"))
            if target is not None:
                if self._controller.authority is ControlAuthority.AUTOMATIC:
                    self._controller.operator_resume(target)
                    return
                if await self._controller.human_operator_continue(target):
                    return
        await self._store.record_operator_action(
            action=OperatorAction.ACKNOWLEDGE_RECOVERY.value,
            result="failed",
            run_id=self._run_id,
            payload=payload or None,
        )

    async def _dispatch_acknowledge_fault(self, payload: dict[str, Any]) -> None:
        """Complete a fault only after a matching MCP safe-zero proof."""
        expected_generation = payload.get("expected_generation")
        d212 = expected_generation is not None
        acknowledgement_epoch = self._fault_acknowledgement_gate.emergency_request_epoch
        command_generation = self._controller.command_generation
        if d212 and (
            not isinstance(expected_generation, int)
            or isinstance(expected_generation, bool)
            or self._current_fault_lease_generation is None
            or self._current_fault_lease_generation() != expected_generation
        ):
            self._d212_acknowledgement_requested = False
            await self._record_fault_acknowledgement_failure("lease_unavailable")
            return
        if self._controller.phase is not RoastPhase.FAULTED or self._fault_acknowledged:
            await self._record_fault_acknowledgement_failure("not_faulted")
            return
        # This reservation precedes every D212 read and optional cooling-stop
        # write.  It fences work already admitted to the controller while the
        # exact-session safe-zero proof crosses awaited MCP boundaries.
        if not self._fault_acknowledgement_gate.begin_fault_finalization(
            acknowledgement_epoch
        ) or not self._controller.reserve_fault_acknowledgement_close(command_generation):
            self._fault_acknowledgement_gate.abort_fault_finalization()
            await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
            return
        proof_retained = False
        capability = self._fault_acknowledgement
        try:
            if capability is None:
                await self._record_fault_acknowledgement_failure("state_unavailable")
                return
            session_id = capability.latest_fault_session_id
            if session_id is None:
                await self._record_fault_acknowledgement_failure("no_session")
                return
            # A close reservation blocks later routine writes, but a routine
            # command already inside the MCP must finish before this proof's
            # first observation can describe a safe-zero state.
            if not await self._controller.wait_for_fault_acknowledgement_proof(command_generation):
                await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
                return
            before = await capability.read_fault_acknowledgement_state(session_id)
            if (
                self._controller.authority is ControlAuthority.HUMAN
                and self._fault_acknowledgement_gate.emergency_request_epoch
                != acknowledgement_epoch
            ):
                await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
                return
            if not self._fault_acknowledgement_state_is_ready(before, session_id):
                await self._record_fault_acknowledgement_failure("unsafe_state")
                return
            if before.cooling_on and session_id not in self._confirmed_fault_cooling_stop_sessions:
                if not await self._controller.authorize_fault_acknowledgement_stop_cooling():
                    await self._record_fault_acknowledgement_failure("policy_rejected")
                    return
                if (
                    self._fault_acknowledgement_gate.emergency_request_epoch
                    != acknowledgement_epoch
                ):
                    await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
                    return
                # Bind the unscoped MCP stop to the still-current session
                # immediately before the write. The shared command arbiter
                # rechecks this D212 reservation at its dispatch boundary.
                immediately_before_stop = await capability.read_fault_acknowledgement_state(
                    session_id
                )
                if not self._fault_acknowledgement_state_is_ready(
                    immediately_before_stop, session_id
                ):
                    await self._record_fault_acknowledgement_failure("unsafe_state")
                    return
                if immediately_before_stop.cooling_on:
                    try:
                        (
                            dispatched,
                            stopped,
                        ) = await self._controller.execute_fault_acknowledgement_stop(
                            command_generation,
                            lambda: capability.stop_cooling_for_fault_acknowledgement(session_id),
                            close_reservation=command_generation,
                            write_class=WriteClass.NON_HEAT,
                        )
                    except Exception:  # noqa: BLE001 - no automatic retry after uncertain write
                        await self._record_fault_acknowledgement_failure("stop_unconfirmed")
                        return
                    if (
                        not dispatched
                        or stopped is None
                        or not self._fault_cooling_stop_is_confirmed(stopped, session_id)
                    ):
                        await self._record_fault_acknowledgement_failure("stop_unconfirmed")
                        return
                    self._confirmed_fault_cooling_stop_sessions.add(session_id)
            after = await capability.read_fault_acknowledgement_state(session_id)
            if not self.fault_acknowledgement_controls_are_safe(after, session_id):
                await self._record_fault_acknowledgement_failure("unsafe_state")
                return
            if self._fault_acknowledgement_gate.emergency_request_epoch != acknowledgement_epoch:
                await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
                return
            if d212 and (
                self._current_fault_lease_generation is None
                or self._current_fault_lease_generation() != expected_generation
            ):
                await self._record_fault_acknowledgement_failure("lease_unavailable")
                return
            # The proof remains reserved until completion persists the terminal
            # history and the D212 lease close/audit resolves.
            self._fault_acknowledgement_epoch = acknowledgement_epoch
            self._fault_acknowledgement_command_generation = command_generation
            self._fault_acknowledgement_session_id = session_id
            proof_retained = True
        except Exception:  # noqa: BLE001 - MCP timeout/error/malformed state fails closed
            await self._record_fault_acknowledgement_failure("state_unavailable")
        finally:
            if not proof_retained:
                if d212:
                    self._d212_acknowledgement_requested = False
                self._fault_acknowledgement_session_id = None
                self._fault_acknowledgement_command_generation = None
                self._fault_acknowledgement_gate.abort_fault_finalization()
                self._controller.release_fault_acknowledgement_close(command_generation)

    @staticmethod
    def fault_acknowledgement_controls_are_safe(state: object, session_id: str) -> bool:
        """Return whether one exact inactive session proves safe-zero controls."""
        return (
            isinstance(state, FaultAcknowledgementState)
            and state.session_id == session_id
            and state.mcp_phase == "fault"
            and not state.active
            and state.device_connected
            and state.heat_level_percent == 0
            and state.fan_level_percent == 0
            and not state.cooling_on
        )

    @staticmethod
    def _fault_acknowledgement_state_is_ready(state: object, session_id: str) -> bool:
        """Return whether an exact fault session is safe to stop cooling once."""
        return (
            isinstance(state, FaultAcknowledgementState)
            and state.session_id == session_id
            and state.mcp_phase == "fault"
            and not state.active
            and state.device_connected
            and state.heat_level_percent == 0
            and 0 <= state.fan_level_percent <= 100
        )

    @staticmethod
    def _fault_cooling_stop_is_confirmed(result: object, session_id: str) -> bool:
        """Return whether one exact stop result reports safe-zero fault recovery."""
        return (
            isinstance(result, FaultCoolingStopResult)
            and result.session_id == session_id
            and result.phase == "fault"
            and result.event_kind == "cooling_stopped"
            and result.recovery_after_fault is True
            and result.heat_level_percent == 0
            and result.fan_level_percent == 0
            and result.cooling_on is False
        )

    async def _record_fault_acknowledgement_failure(
        self, outcome: FaultAcknowledgementFailureReason
    ) -> None:
        """Record a bounded failure without MCP identity or error details."""
        self._emitter.emit(
            RoastEventKind.FAULT_ACKNOWLEDGEMENT_EXECUTED,
            {"outcome": "failed", "reason": outcome},
        )
        await self._store.record_operator_action(
            action=OperatorAction.ACKNOWLEDGE_FAULT.value,
            result="failed",
            run_id=self._run_id,
            payload={"fault_acknowledgement": outcome},
        )

    async def _commit_fault_acknowledgement_confirmation(self, acknowledgement_epoch: int) -> bool:
        """Durably resolve and publish an acknowledgement only if still current.

        The audit row begins as a non-success candidate.  Every await is
        followed by an epoch fence, so a global e-stop admitted mid-write is
        recorded as superseded and cannot leave either a confirmed audit or a
        confirmation SSE frame behind.
        """
        audit_id = await self._store.begin_fault_acknowledgement_confirmation(self._run_id)
        if not self._fault_acknowledgement_gate.finalization_is_current(acknowledgement_epoch):
            await self._store.resolve_fault_acknowledgement_confirmation(audit_id, confirmed=False)
            return False
        if not await self._store.resolve_fault_acknowledgement_confirmation(
            audit_id, confirmed=True
        ):
            return False
        if not self._fault_acknowledgement_gate.finalization_is_current(acknowledgement_epoch):
            await self._store.resolve_fault_acknowledgement_confirmation(audit_id, confirmed=False)
            return False
        return True

    async def _record_dispatch_command(
        self, tool: RoastCommand, item: QueuedOperatorAction, *, since: int
    ) -> None:
        """Record the operator-issued MCP command in ``command_log`` with the
        outcome the controller's events report. A phase-rejected action issues no
        command (its REJECT verdict is already in ``safety_evaluations``) and so
        is not logged here."""
        new_events = self._emitter.peek()[since:]
        executed = any(e.kind is RoastEventKind.COMMAND_EXECUTED for e in new_events)
        failed = any(e.kind is RoastEventKind.COMMAND_FAILED for e in new_events)
        if not executed and not failed:
            return
        await self._store.record_command(
            run_id=self._run_id,
            tick=self._counter.value,
            tool=tool,
            source="operator",
            status="ok" if executed else "failed",
            args=item.payload,
        )

    async def _handle_completion(self) -> bool:
        """Finalise the run on a terminal phase — but a fault no longer
        auto-finalises (#206).

        ``complete`` finalises immediately. ``faulted`` finalises ONLY after a
        safe-zero acknowledgement proof reserves finalization: until then
        the faulted run stays live (the loop keeps ticking and draining the
        queue, heat already forced to 0) so the operator can still engage or stop
        cooling on a physically-running machine — a fault must never strand a hot
        roaster with no software control surface (the #206 loss-of-control gap).

        Returns:
            ``True`` once the run is finalized (the loop should stop);
            ``False`` while it must keep running (no terminal phase, or a faulted
            run awaiting acknowledgement).
        """
        phase = self._controller.phase
        if phase is RoastPhase.FAULTED and self._captured_fault_reason is None:
            # Latch the reason while the FAULT event is still in the emitter
            # buffer — finalisation happens on a later (acknowledge) tick, after
            # the flush has drained it (#206).
            self._captured_fault_reason = self._last_fault_reason()
        finalise = phase is RoastPhase.COMPLETE or (
            phase is RoastPhase.FAULTED and self._fault_acknowledgement_epoch is not None
        )
        if not finalise or self._completion_storage_uncertain:
            return False
        if self._finalized:
            return True
        d212_acknowledgement = False
        d212_generation: int | None = None
        acknowledgement_epoch: int | None = None

        async def refuse_superseded_acknowledgement() -> bool:
            self._fault_acknowledged = False
            self._fault_acknowledgement_epoch = None
            self._fault_acknowledgement_session_id = None
            await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
            self._fault_acknowledgement_gate.abort_fault_finalization()
            self._controller.release_fault_acknowledgement_close(
                self._controller.command_generation
            )
            return False

        if phase is RoastPhase.FAULTED:
            acknowledgement_epoch = self._fault_acknowledgement_epoch
            if (
                acknowledgement_epoch is None
                or not self._fault_acknowledgement_gate.finalization_is_current(
                    acknowledgement_epoch
                )
            ):
                # A newer admitted e-stop supersedes the acknowledgement and
                # keeps the fault operable.
                return await refuse_superseded_acknowledgement()
            d212_acknowledgement = self._d212_acknowledgement_requested
            if d212_acknowledgement and self._current_fault_lease_generation is not None:
                d212_generation = self._current_fault_lease_generation()
        human = self._controller.authority is ControlAuthority.HUMAN
        close = self._fault_lease_close
        session_id = self._fault_acknowledgement_session_id
        settled = True
        if human and (
            not d212_acknowledgement
            or (d212_generation is not None and session_id is not None and close is not None)
        ):
            self._controller.begin_human_completion()
            caller = current_storage_caller()
            try:
                settled = (
                    await self._controller.settle_human_drop_evaluations()
                    if caller is None
                    else await caller.deadline.wait(self._controller.settle_human_drop_evaluations)
                )
            except HistoryUnavailable:
                self._store.note_human_history_gap("terminal_evaluation_settlement", self._run_id)
                settled = False
            if acknowledgement_epoch is not None and (
                not self._fault_acknowledgement_gate.finalization_is_current(acknowledgement_epoch)
            ):
                # The barrier introduced an await before persistence. The
                # same epoch must still own finalisation after that await.
                return await refuse_superseded_acknowledgement()

        d212_closed_atomically = False
        if d212_acknowledgement:
            # D212 owns terminal history and lease closure in its dedicated
            # store transaction. Do not start it over unsettled HUMAN evidence.
            if (
                settled
                and d212_generation is not None
                and session_id is not None
                and close is not None
            ):
                if human:
                    self._completion_persistence_initiated = True
                try:
                    evidence = await close(
                        d212_generation,
                        self._captured_fault_reason or self._last_fault_reason(),
                        session_id,
                    )
                except (Exception, asyncio.CancelledError):
                    if human:
                        self._completion_storage_uncertain = True
                        self._controller.begin_human_completion(uncertain=True)
                        self._release_unconfirmed_fault_finalization()
                    raise
                d212_closed_atomically = evidence is _FinalisationCloseEvidence.COMMITTED
                if human:
                    if evidence is _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED:
                        self._controller.clear_human_completion_after_proven_non_commit()
                        if not self._controller.human_drop_closed():
                            self._completion_persistence_initiated = False
                    elif evidence is _FinalisationCloseEvidence.UNCERTAIN:
                        self._completion_storage_uncertain = True
                        self._controller.begin_human_completion(uncertain=True)
                        self._release_unconfirmed_fault_finalization()
                        with contextlib.suppress(HistoryUnavailable):
                            await self._record_fault_acknowledgement_failure(
                                "persistence_unconfirmed"
                            )
                        return False
            if not d212_closed_atomically:
                self._fault_acknowledged = False
                self._fault_acknowledgement_epoch = None
                self._fault_acknowledgement_session_id = None
                self._d212_acknowledgement_requested = False
                await self._record_fault_acknowledgement_failure(
                    "lease_unavailable"
                    if d212_generation is None
                    else (
                        "superseded_by_emergency_stop"
                        if acknowledgement_epoch is None
                        or not self._fault_acknowledgement_gate.finalization_is_current(
                            acknowledgement_epoch
                        )
                        else "persistence_unconfirmed"
                    )
                )
                self._fault_acknowledgement_gate.abort_fault_finalization()
                self._controller.release_fault_acknowledgement_close(
                    self._controller.command_generation
                )
                return False
        elif not settled:
            return False
        if human:
            self._completion_persistence_initiated = True
        try:
            if phase is RoastPhase.COMPLETE:
                session_id = self._completion_session_id()
                manifest = await self._export_logs()
                if session_id != self._completion_session_id():
                    session_id = None
                if self._export_identity_invalid or (
                    self._export_session_id is not None and self._export_session_id != session_id
                ):
                    session_id = None
                if (
                    manifest is not None
                    and manifest.ready
                    and self._export_session_id != session_id
                ):
                    session_id = None
                await self._store.complete_run(
                    run_id=self._run_id,
                    outcome="completed",
                    agent_phase=phase,
                    mcp_session_id=session_id,
                    log_dir=None if manifest is None else manifest.log_dir,
                    export_manifest=None if manifest is None else manifest.model_dump(mode="json"),
                )
            elif not d212_closed_atomically:
                # The reason was latched when the run entered FAULTED (the FAULT
                # event is no longer in the buffer at this later finalise tick, #206);
                # fall back to a live read for a same-tick fault+ack edge case.
                await self._store.complete_run(
                    run_id=self._run_id,
                    outcome="faulted",
                    agent_phase=phase,
                    fault_reason=self._captured_fault_reason or self._last_fault_reason(),
                )
        except (Exception, asyncio.CancelledError):
            if human:
                self._completion_storage_uncertain = True
                self._controller.begin_human_completion(uncertain=True)
                self._release_unconfirmed_fault_finalization()
            raise
        if phase is RoastPhase.FAULTED:
            # A row can become terminal while this await is in flight, but it
            # is history only.  A direct e-stop advances the fault lease and
            # invalidates this epoch synchronously; terminal exact-session
            # controls must remain available and the older acknowledgement
            # must never be reported as confirmed.
            acknowledgement_epoch = self._fault_acknowledgement_epoch
            if (
                acknowledgement_epoch is None
                or not self._fault_acknowledgement_gate.finalization_is_current(
                    acknowledgement_epoch
                )
            ):
                self._fault_acknowledged = False
                self._fault_acknowledgement_epoch = None
                self._fault_acknowledgement_session_id = None
                await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
            elif d212_acknowledgement:
                # The atomic close has already persisted the lease, matching
                # audit, and (when live) terminal history.  Publish only after
                # the service has rechecked the current generation/close owner.
                if d212_closed_atomically:
                    confirmation_generation = (
                        None
                        if self._closed_fault_lease_generation is None
                        else self._closed_fault_lease_generation()
                    )
                    if (
                        confirmation_generation is not None
                        and self._fault_lease_generation_is_current is not None
                        and self._fault_lease_generation_is_current(confirmation_generation)
                    ):
                        self._fault_acknowledged = True
                        self._controller.note_fault_acknowledged()
                        self._emitter.emit(
                            RoastEventKind.FAULT_ACKNOWLEDGEMENT_EXECUTED,
                            {"outcome": "confirmed"},
                        )
                    else:
                        self._d212_acknowledgement_requested = False
                        await self._record_fault_acknowledgement_failure("persistence_unconfirmed")
                else:
                    await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
            else:
                # Legacy acknowledgement still must wait for the durable row
                # and the same post-await e-stop fence before it becomes a
                # confirmed operator outcome.
                try:
                    confirmed = await self._commit_fault_acknowledgement_confirmation(
                        acknowledgement_epoch
                    )
                except HistoryUnavailable:
                    if human:
                        self._completion_storage_uncertain = True
                        self._controller.begin_human_completion(uncertain=True)
                    raise
                if confirmed:
                    self._fault_acknowledged = True
                    self._controller.note_fault_acknowledged()
                    self._emitter.emit(
                        RoastEventKind.FAULT_ACKNOWLEDGEMENT_EXECUTED,
                        {"outcome": "confirmed"},
                    )
                else:
                    await self._record_fault_acknowledgement_failure("superseded_by_emergency_stop")
        self._last_persisted_phase = phase
        self._finalized = True
        self._controller.note_human_run_durably_closed()
        self._fault_acknowledgement_gate.abort_fault_finalization()
        close_generation = self._fault_acknowledgement_command_generation
        self._fault_acknowledgement_command_generation = None
        if close_generation is not None:
            self._controller.release_fault_acknowledgement_close(close_generation)
        started_session_id = (
            None
            if self._fault_acknowledgement is None
            else self._fault_acknowledgement.run_started_session_id
        )
        if (
            phase is RoastPhase.FAULTED
            and self._fault_acknowledged
            and session_id is not None
            and session_id == started_session_id
        ):
            # #1150: remember the closed run's own MCP session (the one its own
            # Start confirmed, never just the adapter's latest); the export
            # runs after the run loop ends, outside every tick and deadline.
            self._closed_fault_export_session_id = session_id
        return True

    async def export_closed_faulted_run(self) -> None:
        """Export a closed faulted run's roast log and attach it (#1150).

        A faulted run closes without the completion export, so its detail page
        had no JSONL / CSV / summary downloads. This runs once, after the run
        loop has ended, and only for a run whose fault acknowledgement was
        confirmed against its own MCP session. A result for any other session
        is dropped, and every failure is logged and dropped: the run's outcome
        and fault are already durable. It emits no events, because the run's
        event stream is closed.
        """
        session_id = self._closed_fault_export_session_id
        self._closed_fault_export_session_id = None
        if session_id is None or self._exporter is None:
            return
        try:
            result = await self._exporter.export_roast_log()
        except Exception:
            _log.warning("faulted run %s: roast-log export failed", self._run_id, exc_info=True)
            return
        if result.session_id != session_id:
            _log.warning(
                "faulted run %s: roast-log export was for session %s, not %s; dropped",
                self._run_id,
                result.session_id,
                session_id,
            )
            return
        manifest = LogManifest(
            log_dir=result.log_dir,
            jsonl_path=result.jsonl_path,
            csv_path=result.csv_path,
            summary_path=result.summary_path,
            ready=result.ready,
            note=result.note,
        )
        try:
            await self._store.attach_faulted_run_export(self._run_id, manifest)
        except Exception:
            _log.warning(
                "faulted run %s: could not store the roast-log export", self._run_id, exc_info=True
            )

    def _completion_session_id(self) -> str | None:
        try:
            if self._start_identity_epoch is None or self._start_identity_source is None:
                return None
            identity = self._start_identity_source()
            if (
                type(identity) is not RunStartIdentity
                or identity.epoch != self._start_identity_epoch
            ):
                return None
            value = identity.session_id
            if type(value) is not str or not value or value != value.strip() or "\x00" in value:
                return None
            value.encode("utf-8")
            return value
        except Exception:
            return None

    async def _export_logs(self) -> LogManifest | None:
        """Export the roast log at completion (step 11). Export is a diagnostic
        file write, not a roaster control command, so it does not route through
        the command×phase matrix. A failed export surfaces as ``command_failed``
        and leaves the run completed without a manifest."""
        self._export_session_id = None
        self._export_identity_invalid = False
        if self._exporter is None:  # pragma: no cover — production wires the adapter exporter
            return None
        try:
            result = await self._exporter.export_roast_log()
        except Exception:
            self._emitter.emit(RoastEventKind.COMMAND_FAILED, {"command": "export_roast_log"})
            return None
        if self._start_identity_epoch is not None:
            try:
                export_session = getattr(result, "session_id", None)
                if export_session is None or type(export_session) is str:
                    self._export_session_id = export_session
                else:
                    self._export_identity_invalid = True
            except Exception:
                self._export_identity_invalid = True
        manifest = LogManifest(
            log_dir=result.log_dir,
            jsonl_path=result.jsonl_path,
            csv_path=result.csv_path,
            summary_path=result.summary_path,
            ready=result.ready,
            note=result.note,
        )
        self._emitter.emit(RoastEventKind.LOGS_EXPORTED, manifest.model_dump(mode="json"))
        return manifest

    def _last_fault_reason(self) -> str | None:
        for event in reversed(self._emitter.peek()):
            payload = event.payload
            if event.kind is RoastEventKind.FAULT and isinstance(payload, dict):
                reason = cast("dict[str, Any]", payload).get("reason")
                if isinstance(reason, str):
                    return reason
        return None  # pragma: no cover — every fault evaluation carries a reason

    def _note_unwritten_event(self, event: _BufferedEvent) -> None:
        # An ownerless event gets a diagnostic deadline and no turn.
        caller = event.storage_origin or self._new_storage_caller()
        with storage_caller(replace(caller, command=event.audit_command)):
            self._store.note_human_history_gap(
                "record_event", self._run_id, detail=event.kind.value
            )
        self._controller.inhibit_human_routine_for_storage_failure()

    def _discard_unwritten_events(self) -> None:
        for event in self._emitter.drain():
            self._note_unwritten_event(event)

    async def _flush_events(self) -> bool:
        caller = current_storage_caller()
        if caller is None and self._controller.authority is ControlAuthority.HUMAN:
            caller = self._new_storage_caller()
        lock = self._event_flush_lock
        if caller is None:
            await lock.acquire()
        else:
            boundary = self._emitter.last_buffered_event
            try:
                await caller.deadline.wait(lock.acquire)
            except (HistoryUnavailable, asyncio.CancelledError) as exc:
                # The current lock owner may have consumed this prefix.
                # Events appended after this waiter began belong to a later flush.
                for event in self._emitter.drain_through(boundary):
                    self._note_unwritten_event(event)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return False
        persisted = True
        try:
            events = self._emitter.drain()
            for index, event in enumerate(events):
                try:
                    with (
                        contextlib.nullcontext()
                        if caller is None
                        else storage_caller(replace(caller, command=event.audit_command))
                    ):
                        payload = self._event_payload_for_persistence(event)
                        await self._store.record_event(
                            run_id=self._run_id,
                            kind=event.kind,
                            source=_event_source(event),
                            monotonic_seconds=event.monotonic_seconds,
                            payload=payload,
                        )
                except asyncio.CancelledError:
                    if caller is not None:
                        for sibling in events[index + 1 :]:
                            self._note_unwritten_event(sibling)
                    raise
                except Exception:  # noqa: BLE001 - one failed row cannot crash the safety tick
                    persisted = False
                    if caller is not None:
                        self._controller.inhibit_human_routine_for_storage_failure()
        finally:
            lock.release()
        return persisted

    def _event_payload_for_persistence(self, event: _BufferedEvent) -> object:
        """Add recovery evidence to the persisted copy without changing SSE bytes."""
        payload = event.payload
        if event.kind is not RoastEventKind.RECOVERY_REQUIRED or not isinstance(payload, dict):
            return payload
        source_payload = cast("dict[str, object]", payload)
        if RECOVERY_PAYLOAD_KEY in source_payload:
            return source_payload
        effective_enabled = self._config.controller.ambient_fan_doctrine.enabled
        state = (
            DoctrineRecoveryState.RETIRED.value
            if self._configured_doctrine_enabled and not effective_enabled
            else DoctrineRecoveryState.PRESERVED.value
        )
        persistence_payload: dict[str, object] = {
            **source_payload,
            RECOVERY_PAYLOAD_KEY: {
                "configured_enabled": self._configured_doctrine_enabled,
                "effective_enabled": effective_enabled,
                "state": state,
            },
        }
        return persistence_payload

    async def _persist_t0_if_charged(self, snapshot: ControllerSnapshot) -> None:
        """Persist the absolute charge/T0 instant once, when the controller first
        reports its charge clock stamped (#235).

        Restart recovery restores the advisory DTR clock from this timestamp, so
        the charge-referenced roast clock survives a resume instead of resetting
        to ``0.0``. Advisory/display-only — nothing safety-gating reads it. A
        store failure is swallowed (like the event flush): a missing recovery
        breadcrumb only degrades a later resumed run's DTR to the pre-#235
        behaviour, it never affects the live safety tick.

        #337: the controller now backdates its charge clock to the MCP-reported
        turning point, so the persisted instant is derived as
        ``now - charge_elapsed_seconds`` (the snapshot's charge-referenced clock,
        already backdated) rather than the bare persist-tick wall-clock. This
        keeps a resumed run's restored DTR clock consistent with the live one
        instead of re-introducing the ~17 s T0 lag on recovery. A missing /
        non-finite elapsed falls back to "now" (the pre-#337 behaviour)."""
        if self._t0_persisted or self._t0_write_unconfirmed or not snapshot.charge_detected:
            return
        charged_at_utc = self._backdated_charge_utc(snapshot.charge_elapsed_seconds)
        try:
            await self._store.record_t0_detected_at(self._run_id, t0_detected_at_utc=charged_at_utc)
        except HistoryUnavailable as exc:
            self._t0_write_unconfirmed = exc.write_may_have_landed
            self._controller.inhibit_human_routine_for_storage_failure()
            return
        except Exception:  # pragma: no cover — fail-safe: a store error on this
            # advisory-only breadcrumb must never crash the safety tick; the only
            # cost is a resumed run's DTR degrading to the pre-#235 behaviour.
            return
        self._t0_persisted = True

    async def _persist_ambient_if_charged(self, snapshot: ControllerSnapshot) -> None:
        """Persist the MCP-owned ambient reading once, near charge (#342, D85).

        Starts on the same charged tick as :meth:`_persist_t0_if_charged`, reads
        the ambient triad off the *already-available* raw MCP state
        (``self._raw_state``, the same ``RoastSessionState``
        :meth:`_live_mic_status` projects ``mic_status`` from — no redundant
        extra MCP round-trip), and swallows any store error so a bad write never
        crashes the safety tick. Read-only corpus metadata: no safety gate,
        transition, or advisor context ever reads the persisted columns, so the
        only cost of a failure here is a run's ambient triad reading back
        ``None``.

        The triad comes from :func:`project_recordable_ambient` rather than a
        second hand-rolled ``status == "ok"`` test (#745): a ``status``-only
        check records a frozen reading from a stopped probe, or one nothing can
        date, as this run's corpus breadcrumb while the live paths correctly saw
        ambient as absent — a mislabelled RP-B arm (#709). That predicate's own
        docstring carries the full rationale, including why a populated column
        is NOT evidence that the doctrine reasoned on ambient (#742); it is not
        repeated here.

        A live probe with a temporarily unusable reading retries without a
        write for a bounded post-charge grace period. This covers both malformed
        readings and a live runtime awaiting its first sample without turning a
        later roast reading into "ambient at charge". A store failure remains
        fail-soft and unlatched, as before — but once the deadline has passed,
        the outcome for THIS run is settled as "no ambient", and that decision
        is latched into the values written, not just into whether a write is
        attempted. Without this, a transient ``set_ambient`` failure on the
        first post-deadline tick leaves ``_ambient_persisted`` False; if the
        probe then recovers before a later tick's retry, the early-return guard
        above no longer applies (the triad is no longer ``(None, None, None)``),
        and a reading taken arbitrarily late in the roast — possibly during
        cooling, next to a hot roaster — would be written into the charge-time
        ambient columns. That is exactly the mislabel class #745 removed. So the
        expired-window triad is forced to all-``None`` before the write,
        regardless of what the probe reports on that tick; the write itself
        stays fail-soft and retryable (retrying a NULL write is harmless), only
        the *values* are pinned.

        A ``"disabled"``/``"unavailable"`` MCP ambient config, a stopped-but-
        ``"ok"`` runtime, or another legitimately absent probe persists nulls
        immediately (the MCP's own fail-soft contract — never a fault or a
        recovery).

        The window is measured on the runner's own clock, NOT on
        ``snapshot.charge_elapsed_seconds``. That clock freezes at drop
        (``_effective_now`` returns ``min(now, drop_monotonic)``,
        ``controller.py:1009-1035``), so a roast dropped inside the window would
        hold it below the bound forever and write whatever the probe reported
        whenever it recovered — a cooling-time reading stamped as "the room at
        charge", which is the mislabel class #745 removed and precisely what this
        bound exists to prevent. A wall-clock deadline stamped on the first
        charged tick closes on time regardless of phase."""
        if (
            self._ambient_persisted
            or self._ambient_write_unconfirmed
            or not snapshot.charge_detected
        ):
            return
        state = self._tick_raw_state()
        if state is None:
            return
        triad = project_recordable_ambient(state.ambient_status)
        if self._ambient_grace_deadline is None:
            self._ambient_grace_deadline = self._clock() + AMBIENT_CAPTURE_GRACE_SECONDS
        window_expired = self._clock() > self._ambient_grace_deadline
        if (
            not window_expired
            and triad == (None, None, None)
            and ambient_reading_is_live(state.ambient_status)
        ):
            return
        # Once the window has expired, the outcome is settled: pin the triad to
        # all-None so a transient store failure below can never leave the door
        # open for a later-recovered reading to be substituted in its place.
        if window_expired:
            triad = (None, None, None)
        temperature_c, humidity_percent, pressure_hpa = triad
        try:
            await self._store.set_ambient(
                self._run_id,
                temperature_c=temperature_c,
                humidity_percent=humidity_percent,
                pressure_hpa=pressure_hpa,
            )
        except HistoryUnavailable as exc:
            self._ambient_write_unconfirmed = exc.write_may_have_landed
            self._controller.inhibit_human_routine_for_storage_failure()
            return
        except Exception:
            # Fail-safe: a store error on this corpus-only breadcrumb must never
            # crash the safety tick; the only cost is this run's ambient triad
            # reading back None (see test_ambient_capture_is_fail_soft_on_store_error).
            return
        self._ambient_persisted = True

    def _warn_once_on_malformed_ambient(self, state: RoastSessionState | None) -> None:
        """Warn once when a live probe publishes unusable ambient bytes (#758).

        The latch is runner-local and deliberately not persisted, so a process
        restart may emit one fresh diagnostic for the recovered run.
        """
        if (
            self._ambient_malformed_warned
            or state is None
            or not ambient_reading_is_malformed(state.ambient_status)
        ):
            return
        status = state.ambient_status
        _log.warning(
            "Ambient probe reports live (status='ok', ambient_running=True) but its reading is "
            "unusable (temperature_c=%r, humidity_percent=%r, pressure_hpa=%r, "
            "last_reading_monotonic_seconds=%r); this run's ambient will read as absent "
            "(corpus columns NULL, advisor on the absent-ambient branch) until a usable "
            "reading arrives. The corpus capture stops retrying %.0f s after charge and then "
            "latches NULL for good — check the ambient probe / MCP ambient reader. #758",
            status.temperature_c,
            status.humidity_percent,
            status.pressure_hpa,
            status.last_reading_monotonic_seconds,
            AMBIENT_CAPTURE_GRACE_SECONDS,
        )
        self._ambient_malformed_warned = True

    @staticmethod
    def _backdated_charge_utc(charge_elapsed_seconds: float | None) -> str | None:
        """Reconstruct the backdated charge UTC from the charge-referenced clock.

        Returns ``now - charge_elapsed_seconds`` as an ISO-8601 UTC string so the
        persisted recovery breadcrumb matches the controller's backdated charge
        clock (#337). ``None`` (defer to the store's own ``now``) when the elapsed
        is absent or non-finite — never fabricate a future or garbage instant.

        Args:
            charge_elapsed_seconds: Seconds since the (backdated) charge from the
                controller snapshot, or ``None`` before charge.

        Timing assumption (advisory-only, accepted): ``charge_elapsed_seconds``
        is read from the *current* snapshot while the reference here is live
        ``datetime.now(UTC)``. On the normal first-charged tick the two are
        same-tick, so the persisted instant is exact. The one drift case — the
        store write fails on the first charged tick and only succeeds on a retry
        AFTER drop (``charge_elapsed_seconds`` freezes at drop via
        ``_effective_now`` while ``now`` keeps advancing) — would persist a charge
        instant later than the true one. That path is itself ``# pragma: no
        cover``-rare (a store failure spanning the drop) and the persisted value
        is ADVISORY-ONLY: no safety or control gate reads it; the only effect is a
        resumed run's DTR *readout* reading slightly short. Accepted rather than
        threading a per-tick wall-clock through the snapshot for a degraded
        readout on a doubly-rare path (claude-review / Augment adjudication, #337).

        Returns:
            The backdated charge instant as an ISO-8601 UTC string, or ``None``.
        """
        if charge_elapsed_seconds is None or not math.isfinite(charge_elapsed_seconds):
            return None
        # `max(0.0, …)` is defensive narrowing: the snapshot's charge-elapsed is
        # `_effective_now() - _charge_monotonic`, and `_effective_now() >=
        # _charge_monotonic` always (charge precedes the current/drop instant, and
        # `_backdated_now` keeps the anchor <= now), so this never clamps.
        elapsed = max(0.0, charge_elapsed_seconds)  # pragma: no cover - unreachable narrowing
        return (datetime.now(UTC) - timedelta(seconds=elapsed)).isoformat()

    def _tick_raw_state(self) -> RoastSessionState | None:
        if self._controller.authority is ControlAuthority.HUMAN:
            return None if self._human_raw_state is None else self._human_raw_state.last_state
        return None if self._raw_state is None else self._raw_state.last_state

    async def _publish_and_persist_telemetry(self) -> None:
        snapshot = self._controller.snapshot()
        await self._persist_t0_if_charged(snapshot)
        await self._persist_ambient_if_charged(snapshot)
        telemetry = snapshot.telemetry
        raw = self._tick_raw_state()
        if self._controller.authority is ControlAuthority.AUTOMATIC:
            self._warn_once_on_malformed_ambient(raw)
        accepted_post_fc = snapshot.accepted_post_fc_output
        if telemetry is not None:
            self._emitter.emit_telemetry(
                TelemetryEventData(
                    agent_phase=snapshot.phase,
                    bean_temp_c=telemetry.bean_temp_c,
                    env_temp_c=telemetry.env_temp_c,
                    bean_ror_c_per_min=telemetry.bean_ror_c_per_min,
                    env_ror_c_per_min=telemetry.env_ror_c_per_min,
                    heat_percent=snapshot.current_heat,
                    fan_percent=snapshot.current_fan,
                    cooling_on=telemetry.cooling_on,
                    elapsed_seconds=snapshot.roast_elapsed_seconds,
                    charge_elapsed_seconds=snapshot.charge_elapsed_seconds,
                    development_elapsed_seconds=snapshot.development_elapsed_seconds,
                    development_percent=snapshot.development_percent,
                    post_fc_recovery_enabled=snapshot.post_fc_recovery_enabled,
                    post_fc_heat_authority_state=(snapshot.post_fc_heat_authority_state),
                    post_fc_ror_setpoint_c_per_min=(snapshot.post_fc_ror_setpoint_c_per_min),
                    post_fc_smoothed_ror_c_per_min=(snapshot.post_fc_smoothed_ror_c_per_min),
                    post_fc_effective_heat_ceiling_percent=(
                        snapshot.post_fc_effective_heat_ceiling_percent
                    ),
                    t0_detected=telemetry.t0_detected,
                    first_crack_detected=telemetry.first_crack_detected,
                    mic_status=telemetry.mic_status,
                    ambient_temp_c=telemetry.ambient_temp_c,
                    ambient_humidity_pct=telemetry.ambient_humidity_pct,
                    ambient_pressure_hpa=telemetry.ambient_pressure_hpa,
                )
            )
        await self._store.record_telemetry(
            run_id=self._run_id,
            tick=self._counter.value,
            # A missed reading persists no prediction (never last tick's ETAs).
            fc_prediction=None if telemetry is None else snapshot.fc_prediction,
            agent_phase=snapshot.phase,
            elapsed_seconds=snapshot.roast_elapsed_seconds,
            interval_seconds=self._config.controller.telemetry_log_interval_seconds,
            telemetry=telemetry,
            mcp_phase=None if raw is None else raw.phase,
            heat_level_percent=snapshot.current_heat,
            fan_level_percent=snapshot.current_fan,
            # Persist the CONTROLLER's development percent (#308), the single
            # charge/FC-referenced source the advisor also reasons on
            # (snapshot.development_percent ⇐ Controller._development_percent),
            # NOT the MCP raw value. The raw value used the MCP's own FC instant
            # and so disagreed with the advisor's number — the first supervised
            # roast persisted the MCP's ~2 %/5.4 % while the operator-facing dev%
            # must equal what the model sees. The MCP raw figure stays in
            # raw_state_json for diagnosis.
            development_percent=snapshot.development_percent,
            # #308: persist the charge-referenced roast clock alongside the
            # serve-referenced elapsed_seconds so the REST telemetry series can
            # re-origin the chart x-axis at charge on a history/reload read. None
            # before charge; frozen at the drop value in cooling. Display-only.
            charge_elapsed_seconds=snapshot.charge_elapsed_seconds,
            post_fc_recovery_enabled=snapshot.post_fc_recovery_enabled,
            # Retain an output the controller accepted/kept this tick even when
            # a later same-tick drop/fault cleared current DEVELOPMENT authority.
            # SSE above remains phase-gated/current and therefore never re-arms
            # stale live UI state after phase_changed; this fallback is history.
            post_fc_heat_authority_state=(
                snapshot.post_fc_heat_authority_state
                if accepted_post_fc is None
                else accepted_post_fc.heat_authority_state
            ),
            post_fc_ror_setpoint_c_per_min=(
                snapshot.post_fc_ror_setpoint_c_per_min
                if accepted_post_fc is None
                else accepted_post_fc.setpoint_c_per_min
            ),
            post_fc_smoothed_ror_c_per_min=(
                snapshot.post_fc_smoothed_ror_c_per_min
                if accepted_post_fc is None
                else accepted_post_fc.smoothed_ror_c_per_min
            ),
            post_fc_effective_heat_ceiling_percent=(
                snapshot.post_fc_effective_heat_ceiling_percent
                if accepted_post_fc is None
                else accepted_post_fc.effective_ceiling_percent
            ),
            raw_state_json=None if raw is None else raw.model_dump_json(),
        )

    async def _persist_phase_if_changed(self) -> None:
        phase = self._controller.phase
        if phase is self._last_persisted_phase or phase is self._phase_write_unconfirmed:
            return
        try:
            await self._store.update_run_phase(self._run_id, phase)
        except HistoryUnavailable as exc:
            if exc.write_may_have_landed:
                self._last_persisted_phase = None
                self._phase_write_unconfirmed = phase
            raise
        self._phase_write_unconfirmed = None
        self._last_persisted_phase = phase


def _parse_resume_target(value: object) -> RoastPhase | None:
    """Validate a recovery ``resume_to`` payload value: a legal target of the
    ``operator_recovery_required`` transition row (``starting`` excluded)."""
    if not isinstance(value, str):
        return None
    try:
        target = RoastPhase(value)
    except ValueError:
        return None
    if target not in TRANSITION_TABLE[RoastPhase.OPERATOR_RECOVERY_REQUIRED]:
        return None
    return target


class RoastService:
    """Backend authority behind the REST + SSE surface (component plan §6).

    Owns the persistence store, the active-run pointer, and — once wired —
    the MCP child handle used for the health route's liveness field. The
    controller tick loop and live MCP session that advance a roast are
    attached by the E9 vertical slice; the methods here are the seams it
    drives and the read projections the SPA renders from.
    """

    #: Backstop bound on the operator queue. The runner drains the whole queue
    #: every tick, so under normal one-operator use it never approaches this;
    #: the bound only trips on pathological spam, where the offending action is
    #: reported ``failed`` rather than growing memory without limit.
    OPERATOR_QUEUE_MAX = 256

    def __init__(
        self,
        store: RoastStore,
        *,
        config: AppConfig | None = None,
        mcp: MCPServerProcess | None = None,
        sse_heartbeat_seconds: float = 15.0,
        roaster: RoasterControl | None = None,
        advisor: RoastAdvisor | None = None,
        live_serve_mode: bool = False,
        recording_replay_mode: bool = False,
        exporter: LogExporter | None = None,
        raw_state: RawStateSource | None = None,
        run_loop: bool = True,
        clock: Callable[[], float] = time.monotonic,
        authority: ControlAuthority = ControlAuthority.AUTOMATIC,
        _mock_human_start: bool = False,
        _start_enrolment: ConsentSnapshot | None = None,
    ) -> None:
        if _start_enrolment is not None:
            if type(_start_enrolment) is not ConsentSnapshot:
                raise TypeError("invalid enrolment")
            if live_serve_mode or recording_replay_mode or _mock_human_start:
                raise ValueError("enrolment unavailable in this mode")
        self._start_enrolment = _start_enrolment
        if _mock_human_start:
            if (
                roaster is not None
                or mcp is None
                or live_serve_mode
                or recording_replay_mode
                or authority is not ControlAuthority.HUMAN
            ):
                raise ValueError("private mock Start requires exact non-live HUMAN composition")
            roaster = RoasterControlAdapter.from_process(mcp)
        self._mock_human_start = _mock_human_start
        self._mock_start_used = False
        self._mock_start_unresolved: StartAttemptHold | None = None
        self._mock_clear_child: tuple[MCPServerProcess, int] | None = None
        if recording_replay_mode and (
            live_serve_mode
            or mcp is not None
            or run_loop
            or not isinstance(roaster, RecordingReplayControl)
        ):
            raise ValueError(
                "recording replay mode requires the recording replay control with no live serve, "
                "MCP, or controller loop"
            )
        self._store = store
        self._config = config or AppConfig()
        self._mcp = mcp
        #: The live roaster control surface (adapter over the MCP child, or a test
        #: fake). When ``None`` the service is API-only (E7 mode): roasts persist a
        #: ``starting`` row but no controller loop drives them.
        self._roaster = roaster
        # Process restart clearance is a separate live-serve lifecycle gate.
        self._requires_live_restart_clearance = live_serve_mode and roaster is not None
        # The replay composition is the sole recording-only service: it has a
        # simulated control port and must never hydrate durable live fault
        # lease state into its controller cache.
        self._recording_replay_mode = recording_replay_mode
        self._advisor = advisor
        # True only when set by ``build_live_service`` in ``live.py``, meaning both
        # the config and the advisor were produced by the live-serve path and should
        # be refreshed from the reloaded config at each ``start_roast`` (D78
        # apply-next-roast guarantee).  False (default) when the caller injected
        # explicit values — test doubles, replay's custom config + no-advisor None —
        # which must never be replaced on reload.  A single boolean avoids the
        # partial-set footgun of two separate flags (setting one without the other).
        self._live_serve_mode = live_serve_mode
        #: The most recent advisor reachability probe (issue #168), set at
        #: ``serve`` startup via :meth:`set_advisor_health` and surfaced on
        #: ``GET /api/health`` so the dashboard can render an ADVISOR-OFFLINE
        #: state. ``None`` until a probe runs (e.g. the E7 API-only path).
        self._advisor_health: AdvisorHealth | None = None
        self._exporter = exporter
        self._raw_state = raw_state
        self._run_loop = run_loop
        self._clock = clock
        #: Minted ONCE per process, at construction (#516) — never persisted,
        #: never re-minted. See ``HealthResponse.instance_id``'s docstring for
        #: the full port-impostor-defence rationale (#513 follow-up).
        self.instance_id = uuid.uuid4().hex
        # Every freshly constructed Agent process starts gated.  This in-memory
        # conservative value is deliberately set before any store await so a
        # failed initial persistence cannot accidentally admit a Start request.
        self._restart_clearance_state = RestartClearanceState.REQUIRED
        self._restart_epoch_initialized = False
        self._restart_epoch_lock = asyncio.Lock()
        self._restart_clearance_lock = asyncio.Lock()
        self._closure_only_context: _ClosureOnlyContext | None = None
        # Every synchronous emergency admission increments this epoch before
        # it schedules persistence or dispatch. Both D216 and D220 bind their
        # durable proof to it, so an e-stop never waits for their reservations.
        self._emergency_stop_admission_epoch = 0
        # A D220 baseline reserves its generation before any awaited presence
        # read. A later e-stop must allocate strictly above that floor even if
        # the baseline transaction has not committed yet.
        self._fault_control_generation_floor = 0
        self._safety_record_initialization: (
            tuple[_SafetyRecordInitializationContext, asyncio.Task[InitializeSafetyRecordResult]]
            | None
        ) = None
        # A D220 transaction can commit before its process/child/e-stop context
        # is rechecked. Until that exact operation proves current, never let a
        # health read turn its durable CLOSED row into local Start authority.
        self._unconfirmed_safety_record_generation: int | None = None
        self._stranded_fault_retirement: (
            tuple[_StrandedFaultRetirementContext, asyncio.Task[StrandedFaultRetirementResult]]
            | None
        ) = None
        self._unconfirmed_stranded_fault_retirement: _StrandedFaultRetirementContext | None = None
        self._retirement_event_ledger: (
            tuple[int, frozenset[Literal["confirmed", "rejected", "unconfirmed"]]] | None
        ) = None
        self._closure_end_task: tuple[str, asyncio.Task[EndRecoveredRunResult]] | None = None
        self._closure_end_lock = asyncio.Lock()
        # Serializes only recovered-run history mutations with D216's durable
        # End CAS. Controller/MCP work stays outside this lock so a slow write
        # can never delay a synchronous e-stop admission.
        self._recovered_history_mutation_lock = asyncio.Lock()
        self._closure_invalidation_tasks: set[asyncio.Task[None]] = set()
        self._shutdown_started = False
        self._authority = authority
        if authority is ControlAuthority.HUMAN:
            store.enable_human_storage(clock, self._config.controller.tick_interval_seconds)
        self._human_admission = HumanCallAdmissionFence()
        self._human_ownership = HumanRunOwnership()
        self._fault_lease_cache = FaultControlLease(
            generation=0,
            status=FaultLeaseStatus.CLOSED,
            run_id=None,
            mcp_session_id=None,
        )
        # An e-stop is admitted before its SQLite write so dispatch never waits
        # on durable storage.  A rejected or failed write leaves this generation
        # unconfirmed: durable state from a prior process must not replace its
        # UNKNOWN cache entry without an explicit reconciliation procedure.
        self._unconfirmed_fault_lease_generation: int | None = None
        # Teardown must not close SQLite beneath an admitted e-stop's audit
        # write.  The write remains asynchronous on the command path, but the
        # ordered live teardown drains these owned tasks before considering its
        # process epoch clean.
        self._fault_lease_persistence_tasks: set[asyncio.Task[None]] = set()
        self._emergency_stop_dispatch_tasks: set[asyncio.Task[bool]] = set()
        # A bounded terminal-control settle timeout is an unclean teardown
        # outcome. It must prevent a later ordered teardown from claiming this
        # process epoch clean, even though service.shutdown itself stays
        # best-effort and returns normally.
        self._fault_control_audit_shutdown_clean = True
        #: The active run's live loop, attached by :meth:`start_roast` once a
        #: roaster is wired; ``None`` between runs and in API-only mode.
        self.runner: RoastRunner | None = None
        self._loop_task: asyncio.Task[None] | None = None
        # A successful closure-only End atomically removes the old runner from
        # live e-stop dispatch before cancelling its loop.  The task remains
        # here, rather than in ``_loop_task``, solely to fence a later Start
        # until that exact detached loop has settled.
        self._detached_recovery_loop: _DetachedRecoveryLoop | None = None
        self.active_run_id: str | None = None
        # A new run is published before its controller has been constructed.
        # Keep that short window explicit so an e-stop can synchronously fence
        # the pending Start write without treating historical pointers as live.
        self._starting_run_id: str | None = None
        # A run row can commit before ``create_run`` returns and before this
        # process publishes it as ``active_run_id``. Keep that exact local
        # identity so a matching per-run e-stop can revoke the unpublished
        # Start synchronously instead of entering the routine queue.
        self._unpublished_start_run_id: str | None = None
        # A global e-stop with no live/exact-session target must still stop a
        # Start that is preparing or waiting for the start lock.  This is
        # process-only admission state: it deliberately does not mint or alter
        # a historical fault lease when no run can receive a software stop.
        # Each Start captures this generation before its first await.
        self._start_admission_generation = 0
        #: SSE keepalive interval (plan §6: 15 s). Injectable so tests observe
        #: a heartbeat without waiting the full interval.
        self.sse_heartbeat_seconds = sse_heartbeat_seconds
        #: The typed SSE event fan-out. In E9 the controller is constructed
        #: with this as its ``event_emitter`` so every agent event reaches the
        #: stream; the controller also calls ``emit_telemetry`` each tick.
        self.events = EventBroadcaster()
        # Serializes the active_run check + create_run insert: without a UNIQUE
        # "at most one open run" schema constraint, two concurrent POST /roasts
        # could both read no-active-run and both insert. One operator + a 1 s
        # tick makes this rare, but the at-most-one-active invariant is held
        # here, not left to chance.
        self._start_lock = asyncio.Lock()
        self._hardware_clear_request_in_flight = False
        self._last_hardware_clear_attempt_at: float | None = None
        # Whole fetch+extraction tasks admitted while idle. Registration and
        # roast-start preemption both happen under _start_lock, closing the
        # check/register/start race without holding the lock across remote work.
        self._bean_draft_operations: dict[
            asyncio.Task[BeanProfileDraft | CatalogueRankingContext | CatalogueRecommendationList],
            _BeanSourcingOperation,
        ] = {}
        self._bean_draft_expiry_wakeup = asyncio.Event()
        self._bean_draft_expiry_task: asyncio.Task[None] | None = None
        # The phase-validity pre-check shares the run's configured safety
        # limits, so the queue's verdict matches the controller's on drain.
        self._safety = SafetyPolicy(self._config.safety)
        # One service-owned arbiter covers the live controller and terminal
        # exact-session controls.  Lease generation/CAS remains store-owned;
        # this object orders only actual MCP writes.
        self._command_arbiter = CommandArbiter()
        self._fault_control_executor: FaultControlExecutor | None = (
            FaultControlExecutor(
                self._safety,
                cast(FaultControlPort, roaster),
                arbiter=self._command_arbiter,
                trace_sink=store,
                history_deadline=(
                    (
                        lambda: StorageDeadline.start(
                            self._clock,
                            self._config.controller.tick_interval_seconds,
                        )
                    )
                    if authority is ControlAuthority.HUMAN
                    else None
                ),
                audit_child_generation=self._human_fault_audit_child_generation,
                note_history_gap=(
                    (
                        lambda kind, run_id, detail: store.note_human_history_gap(
                            kind,
                            run_id,
                            detail=detail,
                            unverified=True,
                        )
                    )
                    if authority is ControlAuthority.HUMAN
                    else None
                ),
                human_drop_controller=(
                    self._human_fault_drop_controller
                    if authority is ControlAuthority.HUMAN
                    else None
                ),
            )
            if roaster is not None
            and hasattr(roaster, "read_fault_control_state")
            and hasattr(roaster, "read_latest_fault_control_state")
            and hasattr(roaster, "write_fault_control")
            else None
        )
        #: The controller action queue (plan §6: action → operator_actions row
        #: → controller queue → safety → MCP). The API enqueues phase-valid
        #: actions; the controller tick loop drains and executes them (E9).
        #: Bounded (``OPERATOR_QUEUE_MAX``) so a spammy operator cannot grow it
        #: without limit now that the runner drains it.
        self.operator_queue: asyncio.Queue[QueuedOperatorAction] = asyncio.Queue(
            maxsize=self.OPERATOR_QUEUE_MAX
        )
        self._fault_acknowledgement_gate = _FaultAcknowledgementGate()
        # The mcp_device config that the MCP child was most recently spawned
        # with.  Compared against the freshly-reloaded config at each
        # start_roast: when they differ the child is respawned with the new
        # device config so a PUT /api/config mcp_device change applies
        # next-roast without an agent restart (#431).  Initialised to None
        # (service started with no MCP yet); set by set_spawned_mcp_device()
        # once the live-serve path has successfully spawned the child.
        self._spawned_mcp_device: MCPDeviceConfig | None = None

    def mcp_child_status(self) -> MCPChildStatus:
        """Liveness of the coffee-roaster-mcp child for the health route.

        ``not_configured`` is the E7 API-only mode (no child wired yet);
        E9 attaches a real :class:`MCPServerProcess` and this reflects its
        ``running`` flag.
        """
        if self._mcp is None:
            return MCPChildStatus.NOT_CONFIGURED
        return MCPChildStatus.RUNNING if self._mcp.running else MCPChildStatus.STOPPED

    @property
    def advisor(self) -> RoastAdvisor | None:
        """The wired advisor, or ``None`` when none is configured (issue #168).

        Read-only accessor so the ``serve`` entrypoint can run the startup
        reachability probe without reaching into private state; the advisor
        stays advisory-only (the controller still owns the loop).
        """
        return self._advisor

    def set_advisor_health(self, health: AdvisorHealth | None) -> None:
        """Record the startup advisor reachability probe result (issue #168).

        Set once by the ``serve`` entrypoint after :func:`live.probe_advisor_health`
        runs, so ``GET /api/health`` can surface whether the advisor answered
        before charge. Pure observability — the advisor is advisory-only.

        The next-roast config reload and ``PUT /api/config`` can clear this
        readout when the dispatch is stale or unknown: a probe describes the
        model it probed, so a stale REACHABLE would vouch for a slug nothing
        has contacted.

        Args:
            health: The reachability probe result to surface on ``/api/health``,
                or ``None`` when the current dispatch is unknown.
        """
        self._advisor_health = health

    def invalidate_stale_advisor_health(self, incoming: AdvisorConfig) -> bool:
        """Clear a probe when it no longer describes the effective advisor.

        The only possible side effect is a monotonic ``non-None -> None``
        transition.  This method never installs, upgrades, or fabricates a
        health state, so an interleaving start or health poll can only report
        the honest ``not probed`` state.

        The startup probe runs once against the base ``model_slug``.  Since
        D151, a changed saved model can answer a later roast, so retaining a
        reachable probe would vouch for a model nothing contacted.  Clearing,
        rather than re-probing, is deliberate: ``None`` renders as ``not
        probed`` and keeps network calls out of both config persistence and
        roast start.

        The paused ``NOT_CONFIGURED`` status is different: it describes an
        absent advisor, not a contacted dispatch, so a config change cannot
        stale it.  A model-less ``UNREACHABLE`` is still a contacted-dispatch
        claim and must be invalidated when identity changes.

        ``dispatch_identity`` covers the provider, normalised endpoint, API
        key environment-variable name, base slug, and reasoning effort.
        ``advice_models`` also covers phase-pinned advice slots. Temperature
        shapes both healthcheck and live request settings. All must remain
        equal for a probe to describe the incoming configuration.

        The baseline is ``self._config.advisor``; callers must invoke this
        method before committing the incoming configuration.

        Args:
            incoming: The freshly resolved effective advisor configuration.

        Returns:
            ``True`` if a stale probe was cleared, otherwise ``False``.
        """
        probed = self._advisor_health
        if probed is None:
            return False
        if probed.status is AdvisorHealthStatus.NOT_CONFIGURED:
            return False
        if (
            self._config.advisor.dispatch_identity() != incoming.dispatch_identity()
            or advice_models(self._config.advisor) != advice_models(incoming)
            or self._config.advisor.temperature != incoming.temperature
        ):
            self._advisor_health = None
            return True
        return False

    def set_spawned_mcp_device(self, device_config: MCPDeviceConfig) -> None:
        """Record the device config the MCP child was most recently spawned with.

        Called by :func:`~roastpilot_agent.live.build_live_service` after a
        successful initial spawn, and by the between-roast respawn path in
        :meth:`start_roast` after each respawn.  Provides the baseline that
        :meth:`start_roast` compares the reloaded config against to detect
        device-config drift (#431).

        Args:
            device_config: The :class:`~roastpilot_agent.config.MCPDeviceConfig`
                that was rendered into the MCP yaml for the most recent spawn.
        """
        self._spawned_mcp_device = device_config

    def _human_fault_audit_child_generation(
        self, run_id: str | None, session_id: str
    ) -> int | None:
        runner = self.runner
        if runner is None or run_id is None or runner.run_id != run_id:
            return None
        controller = runner.controller_for_human_fault_drop()
        if controller is None:
            return None
        return controller.human_command_child_generation(run_id, session_id)

    def _human_fault_drop_controller(self, run_id: str | None) -> RoastController | None:
        runner = self.runner
        if runner is None or runner.run_id != run_id:
            return None
        controller = runner.controller_for_human_fault_drop()
        if controller is None or controller.human_drop_closed():
            return None
        return controller

    def _guarded_human_drop_allowed(
        self,
        run_id: str | None,
        *,
        session_id: str | None = None,
        phase: RoastPhase | None = None,
    ) -> bool:
        try:
            controller = self._human_fault_drop_controller(run_id)
            return (
                controller is not None
                and (phase is None or controller.phase is phase)
                and controller.human_recovery_drop_allowed(session_id=session_id)
            )
        except Exception:  # noqa: BLE001 - projection failure only disables DROP
            _log.warning("Could not qualify HUMAN drop")
            return False

    def close_human_call_admission(self, reason: AdmissionCloseReason) -> None:
        """Close HUMAN admission synchronously before application cleanup."""
        self._human_admission.close(reason)

    def _human_child_teardown_unconfirmed(self) -> bool:
        return self._mcp is not None and self._mcp.stop_unconfirmed

    def _require_unblocked_human_lifecycle(self) -> None:
        runner = self.runner
        controller = (
            runner.controller_for_human_fault_drop()
            if self._authority is ControlAuthority.HUMAN and runner is not None
            else None
        )
        if self._human_ownership.lifecycle_blocked or (
            controller is not None and controller.has_pending_fault_drop_readback()
        ):
            raise RoastRunConflictError("HUMAN call or run ownership remains unresolved")

    def _require_human_runner_admission(self) -> None:
        self._require_unblocked_human_lifecycle()
        if (
            self._authority is ControlAuthority.HUMAN
            and self._human_admission.closed_reason is AdmissionCloseReason.APPLICATION_TEARDOWN
        ):
            raise RoastRunConflictError("HUMAN runner admission is closed for application teardown")

    async def _respawn_mcp_for_device_config(self, new_device_config: MCPDeviceConfig) -> None:
        """Stop the running MCP child and restart it with *new_device_config* (#431).

        Called from :meth:`start_roast` when a reloaded ``mcp_device`` section
        differs from :attr:`_spawned_mcp_device`, so a ``PUT /api/config``
        device change applies next-roast without an agent restart.

        **Safety invariant (AGENTS.md):** this method is called only when no
        roast is active — the ``active_run()`` guard in :meth:`start_roast`
        (under ``_start_lock``) runs before this.  A between-roast respawn of an
        idle child never auto-resumes heat or fan: the child simply restarts in a
        clean, heat-off state (the MCP's own start-up posture).  The
        ``operator_recovery_required`` invariant applies to an agent RESTART over
        a POSSIBLY-ACTIVE run; this is a deliberate between-roast respawn where
        the agent owns the full lifecycle and knows the state is idle.

        Fail-closed: if stop or re-start raises, the exception propagates out
        of :meth:`start_roast`. The baseline is invalidated before the sequence
        so a failed restart is retried on the next request. An unconfirmed stop
        instead requires physical verification and the explicit, audited
        hardware-clear acknowledgement (#668).
        Only a successful start records the new baseline.

        Args:
            new_device_config: The new device config to render into the MCP yaml
                on the next spawn.
        """
        if self._mcp is None:
            return  # pragma: no cover - only reached with a live _mcp wired
        _log.info(
            "mcp_device config changed since last spawn — respawning MCP child"
            " with new device config"
        )
        # Invalidate before touching the child so a confirmed-stop restart
        # failure is retried rather than hidden by a stale baseline.
        self.close_human_call_admission(AdmissionCloseReason.DEVICE_RESPAWN)
        self._spawned_mcp_device = None
        blocked_on_entry = self._human_ownership.lifecycle_blocked
        # stop() bypasses record_child_stop_unconfirmed intentionally: there
        # is no active run to key a marker to. An uncertain stop remains
        # process-local and blocks start until the explicit acknowledgement.
        await self._mcp.stop()
        # If stop() could not confirm clean teardown, the old process may still
        # be holding the serial port or audio device. Starting a new child into
        # that state risks a resource conflict or a hidden live process. Abort
        # the respawn. After the operator verifies the hardware is inactive,
        # only the explicit hardware-clear endpoint may clear process-local
        # teardown uncertainty.
        if self._mcp.stop_unconfirmed:
            raise MCPConnectionError(
                "old MCP child teardown was unconfirmed; "
                "aborting respawn - verify the roaster and old MCP child resources are inactive, "
                "complete the explicit hardware-clear acknowledgement, then retry"
            )
        if blocked_on_entry:
            raise RoastRunConflictError("HUMAN call or run ownership blocked device replacement")
        self._require_human_runner_admission()
        self._mcp.set_device_config(new_device_config)
        await self._mcp.start()
        self._require_human_runner_admission()
        self._spawned_mcp_device = new_device_config  # success → new baseline
        self._human_admission.reopen_after_respawn(
            child_started=True,
            teardown_unconfirmed=self._mcp.stop_unconfirmed,
            lifecycle_blocked=self._human_ownership.lifecycle_blocked,
            shutdown_started=self._shutdown_started,
        )
        _log.info("MCP child respawned successfully with updated device config")

    async def health(self) -> HealthResponse:
        """Liveness + MCP child status + active run id + advisor health (plan §6).

        Reports the active run from persisted state without mutating the
        in-memory ``active_run_id`` pointer — a GET must not have a write
        side-effect, and once E9 wires the controller loop that pointer is the
        loop's to own, not a health poll's. ``advisor`` carries the startup
        reachability probe (issue #168) when one has run. ``instance_id`` is
        this process's ``self.instance_id`` (#516), minted once at
        construction — see :class:`~roastpilot_agent.models.HealthResponse`'s
        docstring for the port-impostor-defence rationale.
        """
        if self._requires_live_restart_clearance:
            await self._ensure_restart_epoch()
        pre_snapshot_lease = await self._read_fault_lease_fail_closed()
        pre_snapshot_controls_binding = self._capture_fault_controls_projection_binding()
        pre_snapshot_active = await self._store.active_run()
        safety_record_initialization_available = (
            await self._safety_record_initialization_may_be_admitted(
                pre_snapshot_lease, pre_snapshot_active
            )
        )
        # Preserve the established D212 projection while the final D225
        # snapshot proves the inputs have not changed underneath it.
        pre_snapshot_controls = await self._fault_controls_projection(pre_snapshot_lease)
        # This is deliberately the final await sequence for the D225-facing
        # fields: all returned retirement state comes from this one snapshot.
        snapshot = await self._stranded_fault_retirement_snapshot()
        if self._authority is ControlAuthority.HUMAN and snapshot.read_failed:
            raise HistoryUnavailable("HUMAN active-run history is unavailable")
        active = snapshot.active
        lease = snapshot.lease
        restart_clearance = self._restart_clearance_projection(
            lease,
            active=active,
            safety_record_initialization_available=(
                safety_record_initialization_available
                and snapshot.fresh
                and not snapshot.read_failed
                and self._safety_record_initialization_entry_conditions_hold(lease, active)
            ),
            retirement_available=snapshot.available,
        )
        fault_controls = (
            pre_snapshot_controls.model_copy(
                update={
                    "closure_provenance": snapshot.provenance,
                    "physical_stop_operative": snapshot.physical_stop_operative,
                }
            )
            if (
                not snapshot.read_failed
                and pre_snapshot_lease == snapshot.lease
                and self._fault_controls_projection_binding_holds(pre_snapshot_controls_binding)
            )
            else self._fault_controls_snapshot_projection(snapshot)
        )
        return HealthResponse(
            version=__version__,
            instance_id=self.instance_id,
            mcp_child=self.mcp_child_status(),
            mcp_hardware_clear_required=(self._mcp is not None and self._mcp.stop_unconfirmed),
            mcp_teardown_incident_id=(
                None if self._mcp is None else self._mcp.teardown_incident_id
            ),
            active_run_id=None if active is None else active.run_id,
            advisor=self._advisor_health,
            restart_clearance=restart_clearance,
            restart_clearance_required=not restart_clearance.eligible,
            fault_controls=fault_controls,
        )

    async def _ensure_restart_epoch(self) -> None:
        """Persist the required gate for this fresh process, failing closed."""
        if self._restart_epoch_initialized:
            return
        async with self._restart_epoch_lock:
            if self._restart_epoch_initialized:
                return
            try:
                await self._store.begin_process_epoch(self.instance_id)
                await self._store.begin_process_restart_clearance(self.instance_id)
            except Exception:  # noqa: BLE001 - persistence ambiguity blocks Start
                self._restart_clearance_state = RestartClearanceState.UNKNOWN
                _log.exception("could not persist fresh process restart gate")
            else:
                self._restart_clearance_state = RestartClearanceState.REQUIRED
            self._restart_epoch_initialized = True

    async def _read_start_attempt_hold_fail_closed(self) -> StartAttemptHoldRead:
        """Keep bounded-read failure distinct from validated empty evidence."""
        try:
            return await self._store.read_start_attempt_hold()
        except HistoryUnavailable:
            return StartAttemptHoldRead(StartAttemptHoldState.UNKNOWN)

    async def _read_fault_lease_fail_closed(self) -> FaultControlLease:
        """Load the current lease, treating any store failure as UNKNOWN."""
        if self._recording_replay_mode:
            return self._fault_lease_cache
        try:
            lease = await self._store.read_fault_control_lease()
        except Exception:  # noqa: BLE001 - read failure must not permit control
            _log.exception("could not read fault-control lease")
            # A read failure cannot revoke an exact target already admitted or
            # hydrated from the durable OPEN lease. Retain it solely for a
            # guarded repeat e-stop; projection and Start remain UNKNOWN.
            live = self._fault_lease_cache
            lease = FaultControlLease(
                generation=max(1, live.generation),
                status=FaultLeaseStatus.UNKNOWN,
                run_id=live.run_id,
                mcp_session_id=live.mcp_session_id,
            )
        # An admitted e-stop advances this in-memory generation synchronously.
        # Never overwrite it with an older durable row while its persistence
        # task is outstanding or failed: that would reopen Start after admission.
        # The read above can yield while an e-stop synchronously advances the
        # in-memory admission fence.  Compare against the cache *after* that
        # await: using the entry snapshot could otherwise replace a newly
        # admitted OPEN/UNKNOWN generation with an older durable CLOSED row.
        live = self._fault_lease_cache
        if self._unconfirmed_fault_lease_generation == live.generation or (
            live.generation > lease.generation and live.run_id is not None
        ):
            return live
        pending_safety_record = self._unconfirmed_safety_record_generation
        if pending_safety_record is not None:
            if live.generation > pending_safety_record:
                return live
            if lease.generation == pending_safety_record:
                return FaultControlLease(
                    generation=pending_safety_record,
                    status=FaultLeaseStatus.UNKNOWN,
                    run_id=None,
                    mcp_session_id=None,
                )
        retirement_fence = self._unconfirmed_stranded_fault_retirement
        if (
            retirement_fence is not None
            and live.generation <= retirement_fence.expected_lease.generation
            and lease.generation <= retirement_fence.expected_lease.generation
        ):
            return FaultControlLease(
                generation=retirement_fence.expected_lease.generation,
                status=FaultLeaseStatus.UNKNOWN,
                run_id=retirement_fence.expected_lease.run_id,
                mcp_session_id=retirement_fence.expected_lease.mcp_session_id,
            )
        self._fault_lease_cache = lease
        return lease

    async def _safety_record_initialization_may_be_admitted(
        self, lease: FaultControlLease, active: PersistedRun | None
    ) -> bool:
        """Return the fail-closed D220 snapshot eligibility projection."""
        if not self._safety_record_initialization_entry_conditions_hold(lease, active):
            return False
        try:
            return (
                await self._store.probe_fault_control_lease_absence()
                is FaultControlLeaseAbsence.ABSENT_UNTRUSTED
            )
        except Exception:  # noqa: BLE001 - an unreadable absence is never advertised
            return False

    def _safety_record_initialization_entry_conditions_hold(
        self, lease: FaultControlLease, active: PersistedRun | None
    ) -> bool:
        """Return whether D220's local no-await eligibility conditions hold."""
        child = self._mcp
        return not (
            self._shutdown_started
            or not self._restart_epoch_initialized
            or self._restart_clearance_state is not RestartClearanceState.REQUIRED
            or lease.generation != 0
            or lease.status is not FaultLeaseStatus.UNKNOWN
            or self._fault_lease_cache != lease
            or active is not None
            or self.active_run_id is not None
            or self.runner is not None
            or self._starting_run_id is not None
            or self._unpublished_start_run_id is not None
            or self._loop_task is not None
            or self._detached_recovery_loop is not None
            or self._safety_record_initialization is not None
            or child is None
            or not child.running
            or self._roaster is None
        )

    def _restart_clearance_projection(
        self,
        lease: FaultControlLease,
        *,
        active: PersistedRun | None = None,
        safety_record_initialization_available: bool = False,
        retirement_available: bool = False,
    ) -> RestartClearanceProjection:
        """Project the process gate; OPEN/UNKNOWN leases keep Start ineligible."""
        context = self._closure_only_context
        closure_binding_current = (
            context is not None
            and self._closure_only_binding_is_current(context)
            and lease == context.lease
            and lease.status is FaultLeaseStatus.CLOSED
        )
        closure_available = (
            not self._shutdown_started
            and self._restart_clearance_state is RestartClearanceState.REQUIRED
            and lease.status is FaultLeaseStatus.CLOSED
            and active is not None
            and active.completed_at_utc is None
            and active.agent_phase is RoastPhase.OPERATOR_RECOVERY_REQUIRED
            and active.run_id == self.active_run_id
            and self._mcp is not None
            and self._mcp.running
            and self._roaster is not None
        )
        return RestartClearanceProjection(
            state=self._restart_clearance_state,
            eligible=(
                self._restart_clearance_state is RestartClearanceState.CLEARED
                and lease.status is FaultLeaseStatus.CLOSED
            ),
            enabled_actions=(
                [OperatorAction.END_RECOVERED_RUN]
                if closure_binding_current
                else [OperatorAction.INITIALIZE_SAFETY_RECORD]
                if safety_record_initialization_available
                else [OperatorAction.RETIRE_STRANDED_FAULT]
                if retirement_available
                else []
            ),
            closure_only_available=closure_available,
        )

    def _closure_only_binding_is_current(self, context: _ClosureOnlyContext) -> bool:
        """Return whether process-local closure evidence has not gone stale."""
        child = self._mcp
        return (
            not self._shutdown_started
            and self._restart_clearance_state is RestartClearanceState.CLOSURE_ONLY
            and self._closure_only_context == context
            and child is not None
            and child is context.child
            and child.running
            and child.child_epoch == context.child_epoch
            and self._fault_lease_cache == context.lease
            and self._emergency_stop_admission_epoch == context.emergency_stop_admission_epoch
        )

    def _note_emergency_stop_admission(self) -> None:
        """Synchronously invalidate recovery proofs before e-stop admission."""
        self._emergency_stop_admission_epoch += 1
        if self._restart_clearance_state is RestartClearanceState.CLOSURE_ONLY:
            self._closure_only_context = None
            self._restart_clearance_state = RestartClearanceState.UNKNOWN

    def _closure_admission_is_current(
        self,
        *,
        child: MCPServerProcess,
        child_epoch: int,
        lease: FaultControlLease,
        emergency_stop_admission_epoch: int,
    ) -> bool:
        """Return whether closure admission evidence survived an awaited proof."""
        return (
            not self._shutdown_started
            and self._mcp is child
            and child.running
            and child.child_epoch == child_epoch
            and self._fault_lease_cache == lease
            and self._emergency_stop_admission_epoch == emergency_stop_admission_epoch
        )

    def _invalidate_closure_only_clearance(self) -> None:
        """Fail closed after stale or indeterminate closure-only evidence."""
        self._closure_only_context = None
        self._restart_clearance_state = RestartClearanceState.UNKNOWN
        task = asyncio.create_task(
            self._store.mark_process_restart_clearance_unknown(self.instance_id)
        )
        self._closure_invalidation_tasks.add(task)
        task.add_done_callback(self._finish_closure_invalidation)

    def _finish_closure_invalidation(self, task: asyncio.Task[None]) -> None:
        """Retire and observe one best-effort durable closure invalidation."""
        self._closure_invalidation_tasks.discard(task)
        try:
            error = task.exception()
        except asyncio.CancelledError:
            _log.error("closure-only invalidation persistence was cancelled")
            return
        if error is not None:
            _log.error(
                "closure-only invalidation persistence failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    def _finish_closure_end_task(
        self, run_id: str, task: asyncio.Task[EndRecoveredRunResult]
    ) -> None:
        """Clear the exact owned End task and consume an abandoned exception."""
        if self._closure_end_task == (run_id, task):
            self._closure_end_task = None
        try:
            error = task.exception()
        except asyncio.CancelledError:
            self._invalidate_closure_only_clearance()
            _log.warning("closure-only recovered-run end task was cancelled")
            return
        if error is not None:
            _log.error(
                "closure-only recovered-run end task failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    def _finish_detached_recovery_loop(self, detached: _DetachedRecoveryLoop) -> None:
        """Release one retired-loop Start fence after observing its exact task.

        The runner has already been removed from every live-dispatch pointer.
        This callback owns only the independent Start fence and turns an
        unexpected loop failure into a durable UNKNOWN process gate.
        """
        if self._detached_recovery_loop != detached:
            return
        self._detached_recovery_loop = None
        try:
            error = detached.task.exception()
        except asyncio.CancelledError:
            # This is the expected result of the retirement cancellation.
            return
        if error is not None:
            _log.error(
                "detached recovered-run loop failed during retirement",
                exc_info=(type(error), error, error.__traceback__),
            )
            self._invalidate_closure_only_clearance()

    def _retire_current_recovered_runner(self, context: _ClosureOnlyContext) -> bool:
        """Atomically detach a recovered runner after a durably ended run.

        No await may be inserted between the final binding check and loop
        cancellation.  An admitted e-stop advances the closure admission
        epoch synchronously, so any such admission that wins before this
        handoff leaves the live runner and its priority retry path intact.
        """
        if not self._closure_only_binding_is_current(context):
            return False
        loop = self._loop_task
        if loop is not None and loop.done():
            try:
                error = loop.exception()
            except asyncio.CancelledError:
                error = None
            if error is not None:
                self._invalidate_closure_only_clearance()
                raise RoastRunConflictError("recovered-run retirement is unconfirmed") from error

        # This is the all-or-nothing retirement handoff.  Clearing these live
        # pointers first prevents a later e-stop from targeting a detached
        # runner; the exact loop task below is deliberately not dispatchable.
        self._restart_clearance_state = RestartClearanceState.REQUIRED
        self._closure_only_context = None
        self._loop_task = None
        self.runner = None
        self.active_run_id = None
        if loop is not None and not loop.done():
            detached = _DetachedRecoveryLoop(run_id=context.run_id, task=loop)
            self._detached_recovery_loop = detached
            loop.add_done_callback(lambda completed: self._finish_detached_recovery_loop(detached))
            loop.cancel()
        return True

    async def _fault_controls_projection(
        self, lease: FaultControlLease, *, include_human_drop: bool = True
    ) -> FaultControlsProjection:
        """Return a conservative server-owned control projection for one lease."""
        actions: list[OperatorAction] = []
        if (
            self._requires_live_restart_clearance
            and self._restart_clearance_state is not RestartClearanceState.CLEARED
        ):
            # Every fresh process needs a new physical-clearance record before
            # any terminal non-e-stop control.  Keep the independent e-stop
            # visible, but do not imply that a historical terminal lease may
            # be actuated before the process gate is cleared.
            actions = [OperatorAction.EMERGENCY_STOP]
        elif lease.status is FaultLeaseStatus.UNKNOWN:
            actions = [OperatorAction.EMERGENCY_STOP]
        elif lease.status is FaultLeaseStatus.OPEN:
            try:
                active = await self._store.active_run()
            except Exception:  # noqa: BLE001 - uncertain state exposes e-stop only
                _log.exception("could not read active run for fault-control projection")
                return FaultControlsProjection(
                    status=lease.status,
                    generation=None if lease.generation == 0 else lease.generation,
                    enabled_actions=[OperatorAction.EMERGENCY_STOP],
                )
            if (
                active is not None
                and active.run_id == lease.run_id
                and active.agent_phase is not RoastPhase.FAULTED
            ):
                return FaultControlsProjection(
                    status=lease.status,
                    generation=None if lease.generation == 0 else lease.generation,
                    enabled_actions=[OperatorAction.EMERGENCY_STOP],
                )
            # Immutable roast history cannot prove charge/drop/cooling state.
            # Without a fresh exact-session proof, only an e-stop attempt is
            # advertised.  The executor validates again at execution.
            actions = [OperatorAction.EMERGENCY_STOP]
            if lease.mcp_session_id is not None and self._fault_control_executor is not None:
                try:
                    port = cast(FaultControlPort, self._roaster)
                    state = await port.read_fault_control_state(lease.mcp_session_id)
                    latest = await port.read_latest_fault_control_state()
                except Exception:  # noqa: BLE001 - uncertain state exposes e-stop only
                    pass
                else:
                    if (
                        state.session_id == lease.mcp_session_id
                        and state.mcp_phase == "fault"
                        and latest.session_id == lease.mcp_session_id
                        and latest.mcp_phase == "fault"
                    ):
                        # The latest same-session snapshot is the current
                        # admission evidence for every advertised routine
                        # action. The preceding exact read only binds the
                        # retained historical lease to that current session.
                        state = latest
                        cooling_stop_safe = (
                            state.cooling_on
                            and not state.active
                            and state.device_connected
                            and state.heat_level_percent == 0
                        )
                        already_safe_zero = (
                            not state.cooling_on
                            and not state.active
                            and state.device_connected
                            and state.heat_level_percent == 0
                            and state.fan_level_percent == 0
                        )
                        if cooling_stop_safe:
                            actions.append(OperatorAction.STOP_COOLING)
                        elif (
                            not state.active
                            and state.device_connected
                            and state.heat_level_percent == 0
                        ):
                            actions.append(OperatorAction.START_COOLING)
                        if (
                            state.beans_added
                            and not state.beans_dropped
                            and (
                                self._authority is ControlAuthority.AUTOMATIC
                                or (
                                    include_human_drop
                                    and self._guarded_human_drop_allowed(
                                        lease.run_id, session_id=lease.mcp_session_id
                                    )
                                )
                            )
                        ):
                            actions.append(OperatorAction.DROP_BEANS)
                        # D212 is also admissible when a fresh exact-session
                        # read already proves safe-zero controls.  Its terminal
                        # executor takes fresh readback before closing the
                        # lease, so no stop write is needed for that state.
                        if cooling_stop_safe or already_safe_zero:
                            actions.append(OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE)
        return FaultControlsProjection(
            status=lease.status,
            generation=None if lease.generation == 0 else lease.generation,
            enabled_actions=actions,
        )

    async def acknowledge_closure_only_clearance(
        self, request: RestartClearanceRequest
    ) -> ClosureOnlyClearanceResult:
        """Admit process-local authority to end, but never resume, one recovered run."""
        del request
        # Bind this request to the e-stop epoch before waiting for the
        # clearance lock or any durable recovery read. A global no-target
        # e-stop still revokes this process-local End authority.
        expected_estop_epoch = self._emergency_stop_admission_epoch
        async with self._restart_clearance_lock:
            await self._ensure_restart_epoch()
            if self._emergency_stop_admission_epoch != expected_estop_epoch:
                raise RoastRunConflictError("closure-only clearance evidence became stale")
            lease = await self._read_fault_lease_fail_closed()
            if self._emergency_stop_admission_epoch != expected_estop_epoch:
                raise RoastRunConflictError("closure-only clearance evidence became stale")
            active = await self._store.active_run()
            if self._emergency_stop_admission_epoch != expected_estop_epoch:
                raise RoastRunConflictError("closure-only clearance evidence became stale")
            child = self._mcp
            if (
                self._shutdown_started
                or self._restart_clearance_state is not RestartClearanceState.REQUIRED
                or lease.status is not FaultLeaseStatus.CLOSED
                or active is None
                or active.completed_at_utc is not None
                or active.agent_phase is not RoastPhase.OPERATOR_RECOVERY_REQUIRED
                or active.run_id != self.active_run_id
                or child is None
                or not child.running
                or self._roaster is None
            ):
                raise RoastRunConflictError("closure-only clearance is not currently eligible")
            expected_epoch = child.child_epoch
            try:
                presence = await self._roaster.read_session_presence()
            except Exception as exc:  # noqa: BLE001 - a current proof is mandatory
                raise RoastRunConflictError(
                    "current MCP session presence could not be confirmed"
                ) from exc
            if presence != "none" or not self._closure_admission_is_current(
                child=child,
                child_epoch=expected_epoch,
                lease=lease,
                emergency_stop_admission_epoch=expected_estop_epoch,
            ):
                raise RoastRunConflictError("current MCP child has no typed no-session proof")
            context = _ClosureOnlyContext(
                process_id=self.instance_id,
                run_id=active.run_id,
                child=child,
                child_epoch=expected_epoch,
                lease=lease,
                emergency_stop_admission_epoch=expected_estop_epoch,
            )
            try:
                confirmed = await self._store.confirm_process_closure_only_clearance(
                    self.instance_id
                )
            except Exception as exc:  # noqa: BLE001 - uncertainty cannot grant authority
                self._invalidate_closure_only_clearance()
                raise RoastRunConflictError(
                    "closure-only clearance persistence is unconfirmed"
                ) from exc
            if not confirmed or not self._closure_admission_is_current(
                child=child,
                child_epoch=expected_epoch,
                lease=lease,
                emergency_stop_admission_epoch=expected_estop_epoch,
            ):
                self._invalidate_closure_only_clearance()
                raise RoastRunConflictError("closure-only clearance evidence became stale")
            self._restart_clearance_state = RestartClearanceState.CLOSURE_ONLY
            self._closure_only_context = context
            projection = self._restart_clearance_projection(lease, active=active)
            return ClosureOnlyClearanceResult(
                outcome="confirmed",
                closure_only=True,
                restart_clearance=projection,
                fault_controls=await self._fault_controls_projection(lease),
            )

    async def end_recovered_run(self, run_id: str) -> EndRecoveredRunResult:
        """End one closure-only recovered run without a controller or MCP write."""
        async with self._closure_end_lock:
            if self._shutdown_started:
                raise RoastRunConflictError("shutdown has started")
            existing = self._closure_end_task
            if existing is not None and existing[1].done():
                self._finish_closure_end_task(existing[0], existing[1])
                existing = None
            if existing is not None:
                if existing[0] != run_id:
                    raise RoastRunConflictError("a different recovered run is ending")
                task = existing[1]
            else:
                context = self._closure_only_context
                if context is None or context.run_id != run_id:
                    # A stray or repeated End names no current closure-only
                    # authority.  It must not rewrite a later CLEARED/REQUIRED
                    # process gate or a different run's valid binding.
                    raise RoastRunConflictError("closure-only clearance evidence is unavailable")
                if not self._closure_only_binding_is_current(context):
                    # Only a matching closure-only binding can have become
                    # stale.  A later gate state is not evidence that this
                    # caller may durably invalidate it.
                    if self._restart_clearance_state is RestartClearanceState.CLOSURE_ONLY:
                        self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError("closure-only clearance evidence is unavailable")
                active = await self._store.active_run()
                if (
                    active is None
                    or active.run_id != run_id
                    or active.agent_phase is not RoastPhase.OPERATOR_RECOVERY_REQUIRED
                    or active.completed_at_utc is not None
                ):
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError("recovered run is no longer active")
                roaster = self._roaster
                if roaster is None:
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError(
                        "current MCP session presence could not be confirmed"
                    )
                try:
                    presence = await roaster.read_session_presence()
                except Exception as exc:  # noqa: BLE001 - no presence proof means no end
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError(
                        "current MCP session presence could not be confirmed"
                    ) from exc
                durable_lease = await self._read_fault_lease_fail_closed()
                if (
                    presence != "none"
                    or durable_lease != context.lease
                    or not self._closure_only_binding_is_current(context)
                ):
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError("closure-only evidence became stale")
                task = asyncio.create_task(self._end_recovered_run_task(context))
                self._closure_end_task = (run_id, task)
                task.add_done_callback(
                    lambda completed: self._finish_closure_end_task(run_id, completed)
                )
        return await asyncio.shield(task)

    async def _end_recovered_run_task(self, context: _ClosureOnlyContext) -> EndRecoveredRunResult:
        """Own the durable end CAS and retain the live-loop Start fence until settled."""
        if self._shutdown_started or not self._closure_only_binding_is_current(context):
            self._invalidate_closure_only_clearance()
            raise RoastRunConflictError("closure-only evidence became stale")
        async with self._recovered_history_mutation_lock:
            # A normal recovered tick may have been completing its store-only
            # history tail while End waited for this lock. Revalidate before
            # the CAS; the lock never covers controller or MCP work.
            if self._shutdown_started or not self._closure_only_binding_is_current(context):
                self._invalidate_closure_only_clearance()
                raise RoastRunConflictError("closure-only evidence became stale")
            try:
                committed = await self._store.end_closure_only_recovered_run(
                    process_id=context.process_id,
                    run_id=context.run_id,
                    expected_lease=context.lease,
                )
            except Exception as exc:  # noqa: BLE001 - only the exact postcondition can recover ambiguity
                committed = await self._store.closure_only_end_postcondition(
                    process_id=context.process_id,
                    run_id=context.run_id,
                    lease_generation=context.lease.generation,
                )
                if not committed:
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError("recovered-run end is unconfirmed") from exc
            if not committed:
                # A false CAS result is not proof that no concurrent owner
                # reached the exact terminal postcondition. Accept only that
                # durable postcondition; every other result remains fenced.
                committed = await self._store.closure_only_end_postcondition(
                    process_id=context.process_id,
                    run_id=context.run_id,
                    lease_generation=context.lease.generation,
                )
                if not committed:
                    self._invalidate_closure_only_clearance()
                    raise RoastRunConflictError("recovered-run end was not durably recorded")
            if not self._retire_current_recovered_runner(context):
                # The End transaction is already proven, but *any* stale
                # binding can retain this exact runner. It may continue only
                # its existing fail-safe retry, never ordinary history writes.
                runner = self.runner
                if (
                    runner is not None
                    and self.active_run_id == context.run_id
                    and runner.run_id == context.run_id
                ):
                    runner.retain_emergency_stop_retry_after_durable_end()
                if self._restart_clearance_state is RestartClearanceState.CLOSURE_ONLY:
                    self._invalidate_closure_only_clearance()
        lease = await self._read_fault_lease_fail_closed()
        return EndRecoveredRunResult(
            run_id=context.run_id,
            outcome="aborted",
            restart_clearance=self._restart_clearance_projection(lease),
            fault_controls=await self._fault_controls_projection(lease),
        )

    def _private_start_blocks_clearance(self) -> bool:
        run = self._human_ownership._run  # pyright: ignore[reportPrivateUsage]
        return self._mock_human_start and (
            self._mock_start_unresolved is not None
            or (run is not None and run._private_start_retained)  # pyright: ignore[reportPrivateUsage]
        )

    def _require_private_clearance_unblocked(self) -> None:
        if self._private_start_blocks_clearance():
            raise RoastRunConflictError("private Start ownership remains unresolved")

    async def acknowledge_restart_clearance(
        self, request: RestartClearanceRequest
    ) -> RestartClearanceResult:
        """Record physical confirmation after fresh no-session or exact-fault proof.

        This does not close an OPEN fault lease and therefore cannot by itself
        make Start eligible after a fault.  No MCP write occurs here.
        """
        self._require_private_clearance_unblocked()
        del request  # literal validation is the explicit operator confirmation
        # Capture before acquiring a lock or awaiting epoch setup. A global
        # no-target e-stop is still a synchronous safety admission and must
        # stale this confirmation even while it waits to begin.
        expected_emergency_stop_admission_epoch = self._emergency_stop_admission_epoch
        async with self._restart_clearance_lock:
            await self._ensure_restart_epoch()
            self._require_private_clearance_unblocked()
            if self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch:
                raise RoastRunConflictError("restart clearance evidence became stale")
            lease = await self._read_fault_lease_fail_closed()
            self._require_private_clearance_unblocked()
            if self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch:
                raise RoastRunConflictError("restart clearance evidence became stale")
            hold = await self._read_start_attempt_hold_fail_closed()
            self._require_private_clearance_unblocked()
            if self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch:
                raise RoastRunConflictError("restart clearance evidence became stale")
            if hold.state is not StartAttemptHoldState.CLEAR:
                raise RoastRunConflictError("unresolved Start attempt clearance is required")
            active = await self._store.active_run()
            self._require_private_clearance_unblocked()
            if self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch:
                raise RoastRunConflictError("restart clearance evidence became stale")
            expected_cached_lease = self._fault_lease_cache
            expected_active_run_id = None if active is None else active.run_id
            # An OPEN lease follows its separate exact-session proof, but it
            # can still be backed by this child.  Capture its identity before
            # either proof so a replacement during durable confirmation cannot
            # publish a stale process clearance.
            expected_child = self._mcp
            expected_child_epoch = None if expected_child is None else expected_child.child_epoch
            if active is not None and not (
                lease.status is FaultLeaseStatus.OPEN
                and lease.run_id == active.run_id
                and active.agent_phase is RoastPhase.FAULTED
            ):
                raise RoastRunConflictError("restart clearance requires no active run")
            roaster = self._roaster
            if roaster is None:
                raise RoastRunConflictError(
                    "restart clearance requires a current MCP control surface"
                )
            if lease.status is FaultLeaseStatus.UNKNOWN:
                raise RoastRunConflictError(
                    "fault controls are unknown; physical-clear procedure is required"
                )
            try:
                if lease.status is FaultLeaseStatus.OPEN:
                    session_id = lease.mcp_session_id
                    if session_id is None:
                        raise RoastRunConflictError("exact fault session is unavailable")
                    proof = await roaster.read_fault_acknowledgement_state(session_id)
                    if not RoastRunner.fault_acknowledgement_controls_are_safe(proof, session_id):
                        raise RoastRunConflictError(
                            "exact fault session has no safe-zero recovery proof"
                        )
                else:
                    mcp = expected_child
                    if mcp is None:
                        raise RoastRunConflictError(
                            "restart clearance requires a current MCP child"
                        )
                    if not mcp.running:
                        raise RoastRunConflictError(
                            "restart clearance requires a current MCP child"
                        )
                    if (await roaster.read_session_presence()) != "none":
                        raise RoastRunConflictError(
                            "current MCP child has no typed no-session proof"
                        )
                    if (
                        self._mcp is not mcp
                        or not mcp.running
                        or mcp.child_epoch != expected_child_epoch
                    ):
                        raise RoastRunConflictError("MCP child changed during no-session proof")
            except RoastRunConflictError:
                raise
            except Exception as exc:  # noqa: BLE001 - current MCP proof is mandatory
                raise RoastRunConflictError("current MCP state could not be confirmed") from exc
            if not await self._restart_clearance_context_is_current(
                lease,
                expected_active_run_id,
                expected_emergency_stop_admission_epoch,
            ):
                raise RoastRunConflictError("restart clearance evidence became stale")
            private_controls = (
                await self._fault_controls_projection(lease) if self._mock_human_start else None
            )
            if self._mock_human_start and not self._restart_clearance_admission_is_current(
                expected_cached_lease,
                expected_child,
                expected_child_epoch,
                expected_emergency_stop_admission_epoch,
            ):
                raise RoastRunConflictError("restart clearance evidence became stale")
            try:
                confirmed = await self._store.confirm_process_restart_clearance(self.instance_id)
            except Exception as exc:  # noqa: BLE001 - do not retain an uncertain clear
                self._restart_clearance_state = RestartClearanceState.UNKNOWN
                raise RoastRunConflictError("restart clearance persistence is unconfirmed") from exc
            if not confirmed:
                self._restart_clearance_state = RestartClearanceState.UNKNOWN
                raise RoastRunConflictError("restart clearance was not durably recorded")
            # Confirmation itself awaits SQLite.  An e-stop admission advances
            # this cache synchronously and a child replacement updates the
            # process identity while that await is suspended.  Fence both
            # without yielding before publishing this process as cleared.
            if not self._restart_clearance_admission_is_current(
                expected_cached_lease,
                expected_child,
                expected_child_epoch,
                expected_emergency_stop_admission_epoch,
            ):
                self._restart_clearance_state = RestartClearanceState.UNKNOWN
                raise RoastRunConflictError("restart clearance evidence became stale")
            self._restart_clearance_state = RestartClearanceState.CLEARED
            if self._mock_human_start and expected_child is not None:
                self._mock_clear_child = (expected_child, expected_child.child_epoch)
            return RestartClearanceResult(
                outcome="confirmed",
                cleared=True,
                restart_clearance_required=not self._restart_clearance_projection(lease).eligible,
                restart_clearance=self._restart_clearance_projection(lease),
                fault_controls=(
                    private_controls
                    if private_controls is not None
                    else await self._fault_controls_projection(lease)
                ),
            )

    async def initialize_missing_fault_control_safety_record(
        self, request: RestartClearanceRequest
    ) -> InitializeSafetyRecordResult:
        """Create one D220 baseline only from a current stopped-roaster proof.

        This deliberately does not clear restart clearance or grant Start. The
        task is retained after HTTP cancellation so its exact operation-id can
        reconcile only its own ambiguous durable commit.
        """
        if self._private_start_blocks_clearance():
            return await self._safety_record_initialization_result("rejected")
        del request  # strict literal validation is the operator confirmation
        # D220's generation reservation must never begin for a request that
        # predates a global e-stop admission, including while this handler is
        # waiting for its process epoch or active-history read.
        expected_emergency_stop_admission_epoch = self._emergency_stop_admission_epoch
        async with self._restart_clearance_lock:
            existing = self._safety_record_initialization
            if existing is not None:
                if existing[1].done():
                    self._finish_safety_record_initialization(existing[0], existing[1])
                else:
                    return await self._safety_record_initialization_result("rejected")
            await self._ensure_restart_epoch()
            if (
                self._private_start_blocks_clearance()
                or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
            ):
                return await self._safety_record_initialization_result("rejected")
            lease = await self._read_fault_lease_fail_closed()
            if (
                self._private_start_blocks_clearance()
                or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
            ):
                return await self._safety_record_initialization_result("rejected")
            hold = await self._read_start_attempt_hold_fail_closed()
            if (
                self._private_start_blocks_clearance()
                or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
                or hold.state is not StartAttemptHoldState.CLEAR
            ):
                return await self._safety_record_initialization_result("rejected")
            try:
                active = await self._store.active_run()
            except Exception:  # noqa: BLE001 - unreadable durable history blocks D220
                return await self._safety_record_initialization_result("rejected")
            child = self._mcp
            if (
                self._private_start_blocks_clearance()
                or self._shutdown_started
                or not self._restart_epoch_initialized
                or self._restart_clearance_state is not RestartClearanceState.REQUIRED
                or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
                or lease.generation != 0
                or lease.status is not FaultLeaseStatus.UNKNOWN
                or self._fault_lease_cache != lease
                or active is not None
                or self.active_run_id is not None
                or self.runner is not None
                or self._starting_run_id is not None
                or self._unpublished_start_run_id is not None
                or self._loop_task is not None
                or self._detached_recovery_loop is not None
                or child is None
                or not child.running
                or self._roaster is None
            ):
                return await self._safety_record_initialization_result("rejected")
            # Reserve a generation before the task reaches any new await.
            # An e-stop racing the durable probe or current presence read must
            # allocate strictly above this baseline even if it persists first.
            generation = max(
                1,
                lease.generation + 1,
                self._fault_control_generation_floor + 1,
            )
            self._fault_control_generation_floor = generation
            self._unconfirmed_safety_record_generation = generation
            context = _SafetyRecordInitializationContext(
                child=child,
                child_epoch=child.child_epoch,
                expected_lease=lease,
                emergency_stop_admission_epoch=expected_emergency_stop_admission_epoch,
                generation=generation,
                operation_id=uuid.uuid4().hex,
            )
            task = asyncio.create_task(
                self._initialize_missing_fault_control_safety_record_task(context)
            )
            self._safety_record_initialization = (context, task)
            task.add_done_callback(
                lambda completed: self._finish_safety_record_initialization(context, completed)
            )
        return await asyncio.shield(task)

    def _safety_record_initialization_is_current(
        self, context: _SafetyRecordInitializationContext
    ) -> bool:
        """Return whether a D220 proof still has its no-await local fences."""
        return (
            not self._private_start_blocks_clearance()
            and not self._shutdown_started
            and self._restart_epoch_initialized
            and self._restart_clearance_state is RestartClearanceState.REQUIRED
            and self._safety_record_initialization is not None
            and self._safety_record_initialization[0] == context
            and self._mcp is context.child
            and context.child.running
            and context.child.child_epoch == context.child_epoch
            and self._fault_lease_cache == context.expected_lease
            and self._emergency_stop_admission_epoch == context.emergency_stop_admission_epoch
            and self.active_run_id is None
            and self.runner is None
            and self._starting_run_id is None
            and self._unpublished_start_run_id is None
            and self._loop_task is None
            and self._detached_recovery_loop is None
        )

    async def _initialize_missing_fault_control_safety_record_task(
        self, context: _SafetyRecordInitializationContext
    ) -> InitializeSafetyRecordResult:
        """Own one current-presence proof, baseline transaction, and reconciliation."""
        if not self._safety_record_initialization_is_current(context):
            return await self._safety_record_initialization_result("rejected")
        roaster = self._roaster
        if roaster is None:
            return await self._safety_record_initialization_result("rejected")
        try:
            absence = await self._store.probe_fault_control_lease_absence()
        except Exception:  # noqa: BLE001 - durable absence is mandatory
            return await self._safety_record_initialization_result("rejected")
        if (
            absence is not FaultControlLeaseAbsence.ABSENT_UNTRUSTED
            or not self._safety_record_initialization_is_current(context)
        ):
            return await self._safety_record_initialization_result("rejected")
        try:
            presence = await roaster.read_session_presence()
        except Exception:  # noqa: BLE001 - uncertain presence must reject
            return await self._safety_record_initialization_result("rejected")
        if presence != "none" or not self._safety_record_initialization_is_current(context):
            return await self._safety_record_initialization_result("rejected")
        committed = False
        try:
            committed = await self._store.initialize_missing_fault_control_safety_record(
                process_id=self.instance_id,
                generation=context.generation,
                operation_id=context.operation_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - only exact reconciliation can prove a commit
            _log.exception("D220 safety-record baseline transaction failed")
        if not committed and self._safety_record_initialization_is_current(context):
            try:
                committed = await self._store.verify_missing_fault_control_safety_record(
                    process_id=self.instance_id,
                    generation=context.generation,
                    operation_id=context.operation_id,
                )
            except Exception:  # noqa: BLE001 - no exact proof means unconfirmed
                committed = False
        if not committed:
            return await self._safety_record_initialization_result("unconfirmed")
        # No await may occur between this exact local fence and hydration.
        if not self._safety_record_initialization_is_current(context):
            return await self._safety_record_initialization_result("unconfirmed")
        self._fault_lease_cache = FaultControlLease(
            generation=context.generation,
            status=FaultLeaseStatus.CLOSED,
            run_id=None,
            mcp_session_id=None,
        )
        self._unconfirmed_safety_record_generation = None
        return await self._safety_record_initialization_result("confirmed")

    async def _safety_record_initialization_result(
        self, outcome: Literal["confirmed", "rejected", "unconfirmed"]
    ) -> InitializeSafetyRecordResult:
        """Project a D220 outcome without exposing its process-local identity."""
        # Do not rehydrate from SQLite here. A stale context may have committed
        # the baseline but lost its child/e-stop binding; publication must keep
        # the in-memory UNKNOWN fence until an exact in-process reconciliation.
        lease = self._fault_lease_cache
        pending_safety_record = self._unconfirmed_safety_record_generation
        if pending_safety_record is not None and lease.generation <= pending_safety_record:
            lease = FaultControlLease(
                generation=pending_safety_record,
                status=FaultLeaseStatus.UNKNOWN,
                run_id=None,
                mcp_session_id=None,
            )
        return InitializeSafetyRecordResult(
            outcome=outcome,
            restart_clearance=self._restart_clearance_projection(lease),
            fault_controls=await self._fault_controls_projection(lease),
        )

    def _finish_safety_record_initialization(
        self,
        context: _SafetyRecordInitializationContext,
        task: asyncio.Task[InitializeSafetyRecordResult],
    ) -> None:
        """Release exactly one owned D220 reservation and consume detached errors."""
        if self._safety_record_initialization == (context, task):
            self._safety_record_initialization = None
        try:
            error = task.exception()
        except asyncio.CancelledError:
            _log.warning("D220 safety-record initialization task was cancelled")
            return
        if error is not None:
            _log.error(
                "D220 safety-record initialization task failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    def _capture_retirement_identity(self) -> _RetirementIdentity | None:
        """Capture the current child and lease before a D225 await."""
        child = self._mcp
        if (
            not self._requires_live_restart_clearance
            or self._shutdown_started
            or self._recording_replay_mode
            or child is None
            or not child.running
            or child.stop_unconfirmed
            or self._roaster is None
        ):
            return None
        return _RetirementIdentity(
            process_id=self.instance_id,
            child=child,
            child_epoch=child.child_epoch,
            cache_lease=self._fault_lease_cache,
            emergency_stop_admission_epoch=self._emergency_stop_admission_epoch,
        )

    def _retirement_identity_holds(self, identity: _RetirementIdentity) -> bool:
        """Return whether an awaited D225 proof still names this child and lease."""
        child = identity.child
        return (
            self._requires_live_restart_clearance
            and not self._shutdown_started
            and not self._recording_replay_mode
            and self.instance_id == identity.process_id
            and self._mcp is child
            and child.running
            and not child.stop_unconfirmed
            and child.child_epoch == identity.child_epoch
            and self._roaster is not None
            and self._fault_lease_cache == identity.cache_lease
            and self._emergency_stop_admission_epoch == identity.emergency_stop_admission_epoch
            and self._restart_clearance_state is RestartClearanceState.REQUIRED
        )

    def _retirement_conditions_hold(self) -> bool:
        """Return the transient no-run/no-e-stop D225 admission predicate."""
        return (
            self._restart_epoch_initialized
            and self._restart_clearance_state is RestartClearanceState.REQUIRED
            and not self._hardware_clear_request_in_flight
            and not any(not task.done() for task in self._emergency_stop_dispatch_tasks)
            and not self._command_arbiter.emergency_stop_active
            and not self._fault_acknowledgement_gate.fault_finalization_started
            and not self._command_arbiter.close_reservation_is_current(
                self._command_arbiter.generation
            )
            and self._unconfirmed_fault_lease_generation is None
            and not self._fault_lease_persistence_tasks
            and self._safety_record_initialization is None
            and self._unconfirmed_safety_record_generation is None
            and self._closure_end_task is None
            and self._closure_only_context is None
            and self._starting_run_id is None
            and self._unpublished_start_run_id is None
            and self.active_run_id is None
            and self.runner is None
            and self._loop_task is None
            and self._detached_recovery_loop is None
            and self._roaster is not None
        )

    def _retirement_open_admission(
        self, lease: FaultControlLease, identity: _RetirementIdentity
    ) -> bool:
        """Return whether the durable reader and captured cache name one OPEN lease."""
        return (
            lease == identity.cache_lease
            and lease.status is FaultLeaseStatus.OPEN
            and lease.generation > 0
            and lease.run_id is not None
            and lease.mcp_session_id is not None
            and (
                self._unconfirmed_stranded_fault_retirement is None
                or self._unconfirmed_stranded_fault_retirement.expected_lease.generation
                < lease.generation
            )
        )

    def _retirement_context_is_owned(self, context: _StrandedFaultRetirementContext) -> bool:
        """Return whether both D225 reservations still belong to ``context``."""
        reservation = self._stranded_fault_retirement
        return (
            self._unconfirmed_stranded_fault_retirement is context
            and reservation is not None
            and reservation[0] is context
            and reservation[1] is asyncio.current_task()
        )

    def _owned_retirement_fence_for(
        self, identity: _RetirementIdentity
    ) -> _StrandedFaultRetirementContext | None:
        """Return the exact captured fence that may only reconcile read-only.

        A caller that captured a valid identity can lose a local binding while
        waiting for the lock or a later admission read. If it already names its
        own retained uncertainty fence, that is an honest unconfirmed result,
        never a fresh admission rejection. Foreign and newer fences remain
        ordinary rejections.
        """
        fence = self._unconfirmed_stranded_fault_retirement
        if (
            fence is not None
            and fence.identity == identity
            and fence.expected_lease == identity.cache_lease
        ):
            return fence
        return None

    async def _stranded_fault_retirement_snapshot(self) -> _StrandedFaultRetirementSnapshot:
        """Read one current D225 projection without asking the MCP child.

        The entry identity is deliberately captured before the first store
        await.  The ordinary reader may itself hydrate the cache, so its
        post-read cache becomes the expected snapshot cache only when every
        other captured binding still holds.  A later mismatch refreshes solely
        through that ordinary reader; it never fabricates a newer UNKNOWN.
        """
        entry_identity = self._capture_retirement_identity()
        entry_transients = self._retirement_snapshot_transient_marker()
        lease = await self._read_fault_lease_fail_closed()
        expected_cache = self._fault_lease_cache
        expected_emergency_stop_admission_epoch = self._emergency_stop_admission_epoch
        read_failed = False
        try:
            active = await self._store.active_run()
            latest = await self._store.read_latest_run()
            gate = await self._store.read_process_restart_clearance(self.instance_id)
        except Exception:  # noqa: BLE001 - projection never grants on a read error
            read_failed = True
            active = None
            latest = None
            gate = None
        provenance: FaultLeaseClosureProvenance | None = None
        if not read_failed and lease.status is FaultLeaseStatus.CLOSED:
            try:
                candidate = await self._store.read_fault_control_lease_closure_provenance(lease)
            except Exception:  # noqa: BLE001 - provenance is never inferred
                read_failed = True
                candidate = None
            if self._fault_lease_cache == expected_cache:
                provenance = candidate
        binding_current = (
            self._retirement_snapshot_binding_holds(
                entry_identity, expected_cache, entry_transients
            )
            and not read_failed
        )
        if not binding_current:
            # The ordinary reader has the closed precedence order for e-stop,
            # newer live leases and both fences.  It is the only honest refresh.
            lease = await self._read_fault_lease_fail_closed()
            provenance = None
        available = (
            binding_current
            and entry_identity is not None
            and self._retirement_conditions_hold()
            and active is None
            and gate is RestartClearanceState.REQUIRED
            and latest is not None
            and latest.run_id == lease.run_id
            and latest.completed_at_utc is not None
            and latest.outcome == "faulted"
            and latest.agent_phase is RoastPhase.FAULTED
            and self._retirement_open_admission(lease, entry_identity)
            and self._stranded_fault_retirement is None
        )
        # This describes only whether the separately-operated physical stop is
        # the conservative control in a stranded or uncertain lease state.
        physical_stop_operative = (
            lease.status in (FaultLeaseStatus.OPEN, FaultLeaseStatus.UNKNOWN)
            and self.runner is None
            and (
                available
                or self._stranded_fault_retirement is not None
                or self._unconfirmed_stranded_fault_retirement is not None
                or not binding_current
            )
        )
        if not binding_current:
            provenance = None
        return _StrandedFaultRetirementSnapshot(
            lease=lease,
            active=active,
            latest=latest,
            gate=gate,
            provenance=provenance,
            available=available,
            physical_stop_operative=physical_stop_operative,
            fresh=binding_current,
            read_failed=read_failed,
            expected_cache=expected_cache,
            emergency_stop_admission_epoch=expected_emergency_stop_admission_epoch,
        )

    def _capture_fault_controls_projection_binding(self) -> _FaultControlsProjectionBinding:
        """Capture the local state that makes an established D212 projection current.

        D212 can be valid for a legacy terminal lease without a process child.
        That is distinct from D225, whose retirement admission requires a live,
        typed child. The optional child is held by reference so the historical
        controls never survive a process-local replacement or status change.
        """
        child = self._mcp
        return _FaultControlsProjectionBinding(
            process_id=self.instance_id,
            child=child,
            child_epoch=None if child is None else child.child_epoch,
            child_running=None if child is None else child.running,
            child_stop_unconfirmed=None if child is None else child.stop_unconfirmed,
            roaster=self._roaster,
            executor=self._fault_control_executor,
            cache_lease=self._fault_lease_cache,
            emergency_stop_admission_epoch=self._emergency_stop_admission_epoch,
            requires_live_restart_clearance=self._requires_live_restart_clearance,
            restart_clearance_state=self._restart_clearance_state,
            shutdown_started=self._shutdown_started,
            recording_replay_mode=self._recording_replay_mode,
            transients=self._retirement_snapshot_transient_marker(),
        )

    def _fault_controls_projection_binding_holds(
        self, expected: _FaultControlsProjectionBinding
    ) -> bool:
        """Return whether an established D212 projection remains current."""
        child = self._mcp
        return (
            self.instance_id == expected.process_id
            and child is expected.child
            and (child is None or child.child_epoch == expected.child_epoch)
            and (child is None or child.running == expected.child_running)
            and (child is None or child.stop_unconfirmed == expected.child_stop_unconfirmed)
            and self._roaster is expected.roaster
            and self._fault_control_executor is expected.executor
            and self._fault_lease_cache == expected.cache_lease
            and self._emergency_stop_admission_epoch == expected.emergency_stop_admission_epoch
            and self._requires_live_restart_clearance == expected.requires_live_restart_clearance
            and self._restart_clearance_state is expected.restart_clearance_state
            and not self._shutdown_started
            and not self._recording_replay_mode
            and self._shutdown_started == expected.shutdown_started
            and self._recording_replay_mode == expected.recording_replay_mode
            and self._retirement_snapshot_transients_hold(expected.transients)
        )

    def _retirement_snapshot_binding_holds(
        self,
        identity: _RetirementIdentity | None,
        expected_cache: FaultControlLease,
        expected_transients: _RetirementSnapshotTransients,
    ) -> bool:
        """Return whether a projection read retained its non-eligibility binding."""
        if identity is None:
            return False
        child = identity.child
        return (
            self._requires_live_restart_clearance
            and not self._shutdown_started
            and not self._recording_replay_mode
            and self.instance_id == identity.process_id
            and self._mcp is child
            and child.running
            and not child.stop_unconfirmed
            and child.child_epoch == identity.child_epoch
            and self._roaster is not None
            and self._fault_lease_cache == expected_cache
            and self._emergency_stop_admission_epoch == identity.emergency_stop_admission_epoch
            and self._retirement_snapshot_transients_hold(expected_transients)
        )

    def _retirement_snapshot_transient_marker(self) -> _RetirementSnapshotTransients:
        """Capture local state that can stale a D225 projection without a lease move."""
        reservation = self._stranded_fault_retirement
        initialization = self._safety_record_initialization
        return _RetirementSnapshotTransients(
            hardware_clear_request_in_flight=self._hardware_clear_request_in_flight,
            starting_run_id=self._starting_run_id,
            unpublished_start_run_id=self._unpublished_start_run_id,
            active_run_id=self.active_run_id,
            runner=self.runner,
            loop_task=self._loop_task,
            detached_recovery_loop=self._detached_recovery_loop,
            fault_finalization_started=self._fault_acknowledgement_gate.fault_finalization_started,
            emergency_stop_active=self._command_arbiter.emergency_stop_active,
            d212_close_reserved=self._command_arbiter.close_reservation_is_current(
                self._command_arbiter.generation
            ),
            retirement_fence=self._unconfirmed_stranded_fault_retirement,
            retirement_reservation=reservation,
            retirement_reservation_done=False if reservation is None else reservation[1].done(),
            safety_record_initialization=initialization,
            safety_record_initialization_done=(
                False if initialization is None else initialization[1].done()
            ),
            unconfirmed_safety_record_generation=self._unconfirmed_safety_record_generation,
            unconfirmed_fault_lease_generation=self._unconfirmed_fault_lease_generation,
            fault_lease_persistence_count=len(self._fault_lease_persistence_tasks),
            emergency_dispatch_active=any(
                not task.done() for task in self._emergency_stop_dispatch_tasks
            ),
            closure_end_task=self._closure_end_task,
        )

    def _retirement_snapshot_transients_hold(self, expected: _RetirementSnapshotTransients) -> bool:
        """Return whether scalar and reference-bearing snapshot state is unchanged."""
        current = self._retirement_snapshot_transient_marker()
        return (
            current.hardware_clear_request_in_flight == expected.hardware_clear_request_in_flight
            and current.starting_run_id == expected.starting_run_id
            and current.unpublished_start_run_id == expected.unpublished_start_run_id
            and current.active_run_id == expected.active_run_id
            and current.runner is expected.runner
            and current.loop_task is expected.loop_task
            and current.detached_recovery_loop is expected.detached_recovery_loop
            and current.fault_finalization_started == expected.fault_finalization_started
            and current.emergency_stop_active == expected.emergency_stop_active
            and current.d212_close_reserved == expected.d212_close_reserved
            and current.retirement_fence is expected.retirement_fence
            and current.retirement_reservation is expected.retirement_reservation
            and current.retirement_reservation_done == expected.retirement_reservation_done
            and current.safety_record_initialization is expected.safety_record_initialization
            and current.safety_record_initialization_done
            == expected.safety_record_initialization_done
            and current.unconfirmed_safety_record_generation
            == expected.unconfirmed_safety_record_generation
            and current.unconfirmed_fault_lease_generation
            == expected.unconfirmed_fault_lease_generation
            and current.fault_lease_persistence_count == expected.fault_lease_persistence_count
            and current.emergency_dispatch_active == expected.emergency_dispatch_active
            and current.closure_end_task is expected.closure_end_task
        )

    def _fault_controls_snapshot_projection(
        self, snapshot: _StrandedFaultRetirementSnapshot
    ) -> FaultControlsProjection:
        """Project D225 fields without adding an MCP read to a snapshot."""
        lease = snapshot.lease
        actions = (
            [OperatorAction.EMERGENCY_STOP]
            if (
                self._requires_live_restart_clearance
                and self._restart_clearance_state is not RestartClearanceState.CLEARED
            )
            or lease.status in (FaultLeaseStatus.OPEN, FaultLeaseStatus.UNKNOWN)
            else []
        )
        return FaultControlsProjection(
            status=lease.status,
            generation=None if lease.generation == 0 else lease.generation,
            enabled_actions=actions,
            closure_provenance=snapshot.provenance,
            physical_stop_operative=snapshot.physical_stop_operative,
        )

    async def _stranded_fault_retirement_result(
        self,
        outcome: Literal["confirmed", "rejected", "unconfirmed"],
        attempted_generation: int | None,
        snapshot: _StrandedFaultRetirementSnapshot | None = None,
    ) -> StrandedFaultRetirementResult:
        """Build a current public D225 result without exposing operation identities."""
        current = snapshot or await self._stranded_fault_retirement_snapshot()
        controls = self._fault_controls_snapshot_projection(current)
        return StrandedFaultRetirementResult(
            outcome=outcome,
            attempted_generation=attempted_generation,
            restart_clearance=self._restart_clearance_projection(
                current.lease,
                active=current.active,
                retirement_available=current.available,
            ),
            fault_controls=controls,
        )

    async def _emit_stranded_fault_retirement(
        self,
        result: StrandedFaultRetirementResult,
        attempted_generation: int,
        context: _StrandedFaultRetirementContext,
        snapshot: _StrandedFaultRetirementSnapshot | None = None,
    ) -> None:
        """Broadcast one bounded current D225 outcome without durable history writes."""
        ledger = self._retirement_event_ledger
        if ledger is not None and attempted_generation < ledger[0]:
            return
        emitted: frozenset[Literal["confirmed", "rejected", "unconfirmed"]] = (
            frozenset() if ledger is None or attempted_generation > ledger[0] else ledger[1]
        )
        if result.outcome in emitted:
            return
        current = snapshot or await self._stranded_fault_retirement_snapshot()
        # The result and the event use the same snapshot; do not reinterpret a
        # later e-stop as an invented retirement frame.
        child = context.identity.child
        if (
            self._shutdown_started
            or self.instance_id != context.identity.process_id
            or self._mcp is not child
            or not child.running
            or child.stop_unconfirmed
            or child.child_epoch != context.identity.child_epoch
            or self._emergency_stop_admission_epoch
            != context.identity.emergency_stop_admission_epoch
            or self._emergency_stop_admission_epoch != current.emergency_stop_admission_epoch
            or self._fault_lease_cache != current.expected_cache
        ):
            return
        payload = StrandedFaultRetirementEventData(
            generation=None if current.lease.generation == 0 else current.lease.generation,
            status=current.lease.status,
            closure_provenance=current.provenance,
            physical_stop_operative=current.physical_stop_operative,
            retirement=StrandedFaultRetirementEventOutcome(
                attempted_generation=attempted_generation,
                outcome=result.outcome,
                available=current.available,
            ),
        ).model_dump(mode="json")
        self.events.emit(RoastEventKind.FAULT_CONTROLS_CHANGED, payload)
        self._retirement_event_ledger = (
            attempted_generation,
            emitted | frozenset((result.outcome,)),
        )

    async def retire_stranded_fault(
        self, request: StrandedFaultRetirementRequest
    ) -> StrandedFaultRetirementResult:
        """Retire only one verified terminal-faulted lease while restart stays gated."""
        del request
        identity = self._capture_retirement_identity()
        if identity is None:
            return await self._stranded_fault_retirement_result("rejected", None)
        async with self._restart_clearance_lock:
            existing = self._stranded_fault_retirement
            if existing is not None:
                if existing[1].done():
                    self._finish_stranded_fault_retirement(existing[0], existing[1])
                else:
                    return await self._stranded_fault_retirement_result("rejected", None)
            if not self._retirement_identity_holds(identity):
                fence = self._owned_retirement_fence_for(identity)
                if fence is not None:
                    return await self._stranded_fault_retirement_result(
                        "unconfirmed", fence.expected_lease.generation
                    )
                return await self._stranded_fault_retirement_result("rejected", None)
            await self._ensure_restart_epoch()
            if (
                not self._retirement_identity_holds(identity)
                or not self._retirement_conditions_hold()
            ):
                fence = self._owned_retirement_fence_for(identity)
                if fence is not None:
                    return await self._stranded_fault_retirement_result(
                        "unconfirmed", fence.expected_lease.generation
                    )
                return await self._stranded_fault_retirement_result("rejected", None)
            lease = await self._read_fault_lease_fail_closed()
            if (
                not self._retirement_identity_holds(identity)
                or not self._retirement_conditions_hold()
            ):
                fence = self._owned_retirement_fence_for(identity)
                if fence is not None:
                    return await self._stranded_fault_retirement_result(
                        "unconfirmed", fence.expected_lease.generation
                    )
                return await self._stranded_fault_retirement_result("rejected", None)
            fence = self._unconfirmed_stranded_fault_retirement
            if (
                fence is not None
                and fence.expected_lease.generation == identity.cache_lease.generation
            ):
                if (
                    fence.identity != identity
                    or not self._retirement_conditions_hold()
                    or self._stranded_fault_retirement is not None
                    or lease
                    != FaultControlLease(
                        generation=fence.expected_lease.generation,
                        status=FaultLeaseStatus.UNKNOWN,
                        run_id=fence.expected_lease.run_id,
                        mcp_session_id=fence.expected_lease.mcp_session_id,
                    )
                ):
                    return await self._stranded_fault_retirement_result(
                        "unconfirmed", fence.expected_lease.generation
                    )
                try:
                    verified = await self._store.verify_stranded_fault_retirement(
                        process_id=fence.identity.process_id,
                        generation=fence.expected_lease.generation,
                        run_id=cast(str, fence.expected_lease.run_id),
                        mcp_session_id=cast(str, fence.expected_lease.mcp_session_id),
                        operation_id=fence.operation_id,
                    )
                except Exception:  # noqa: BLE001 - only exact proof can clear this fence
                    verified = False
                if (
                    verified
                    and self._unconfirmed_stranded_fault_retirement is fence
                    and self._retirement_identity_holds(identity)
                    and self._retirement_conditions_hold()
                ):
                    self._fault_lease_cache = FaultControlLease(
                        generation=fence.expected_lease.generation,
                        status=FaultLeaseStatus.CLOSED,
                        run_id=fence.expected_lease.run_id,
                        mcp_session_id=fence.expected_lease.mcp_session_id,
                    )
                    self._unconfirmed_stranded_fault_retirement = None
                    retirement_outcome: Literal["confirmed", "unconfirmed"] = "confirmed"
                else:
                    retirement_outcome = "unconfirmed"
                snapshot = await self._stranded_fault_retirement_snapshot()
                result = await self._stranded_fault_retirement_result(
                    retirement_outcome, fence.expected_lease.generation, snapshot
                )
                await self._emit_stranded_fault_retirement(
                    result, fence.expected_lease.generation, fence, snapshot
                )
                return result
            if not self._retirement_open_admission(lease, identity):
                return await self._stranded_fault_retirement_result("rejected", None)
            try:
                active = await self._store.active_run()
                if (
                    not self._retirement_identity_holds(identity)
                    or not self._retirement_conditions_hold()
                ):
                    return await self._stranded_fault_retirement_result("rejected", None)
                latest = await self._store.read_latest_run()
                if (
                    not self._retirement_identity_holds(identity)
                    or not self._retirement_conditions_hold()
                ):
                    return await self._stranded_fault_retirement_result("rejected", None)
                gate = await self._store.read_process_restart_clearance(self.instance_id)
            except Exception:  # noqa: BLE001 - unreadable durable evidence rejects
                return await self._stranded_fault_retirement_result("rejected", None)
            if (
                not self._retirement_identity_holds(identity)
                or not self._retirement_conditions_hold()
                or gate is not RestartClearanceState.REQUIRED
                or active is not None
                or latest is None
                or latest.run_id != lease.run_id
                or latest.completed_at_utc is None
                or latest.outcome != "faulted"
                or latest.agent_phase is not RoastPhase.FAULTED
            ):
                return await self._stranded_fault_retirement_result("rejected", None)
            context = _StrandedFaultRetirementContext(
                identity=identity, expected_lease=lease, operation_id=uuid.uuid4().hex
            )
            self._unconfirmed_stranded_fault_retirement = context
            task = asyncio.create_task(self._retire_stranded_fault_task(context))
            self._stranded_fault_retirement = (context, task)
            task.add_done_callback(
                lambda completed: self._finish_stranded_fault_retirement(context, completed)
            )
        return await asyncio.shield(task)

    async def _retire_stranded_fault_task(
        self, context: _StrandedFaultRetirementContext
    ) -> StrandedFaultRetirementResult:
        """Own the one presence proof and D225 store operation."""
        generation = context.expected_lease.generation
        if (
            not self._retirement_context_is_owned(context)
            or not self._retirement_identity_holds(context.identity)
            or not self._retirement_conditions_hold()
        ):
            return await self._reject_stranded_fault_retirement(context)
        try:
            presence = await cast(RoasterControl, self._roaster).read_session_presence()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - unproven current presence rejects
            return await self._reject_stranded_fault_retirement(context)
        if (
            presence != "none"
            or not self._retirement_context_is_owned(context)
            or not self._retirement_identity_holds(context.identity)
            or not self._retirement_conditions_hold()
        ):
            return await self._reject_stranded_fault_retirement(context)
        try:
            outcome = await self._store.retire_stranded_fault_lease(
                process_id=context.identity.process_id,
                generation=generation,
                run_id=cast(str, context.expected_lease.run_id),
                mcp_session_id=cast(str, context.expected_lease.mcp_session_id),
                operation_id=context.operation_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - exact verification is the only recovery
            outcome = StrandedFaultRetirementCommit.INDETERMINATE
        if outcome is StrandedFaultRetirementCommit.PRECONDITION_REJECTED:
            if self._unconfirmed_stranded_fault_retirement is context:
                self._unconfirmed_stranded_fault_retirement = None
            snapshot = await self._stranded_fault_retirement_snapshot()
            result = await self._stranded_fault_retirement_result("rejected", generation, snapshot)
            await self._emit_stranded_fault_retirement(result, generation, context, snapshot)
            return result
        confirmed = outcome is StrandedFaultRetirementCommit.COMMITTED_VERIFIED
        if (
            not confirmed
            and self._unconfirmed_stranded_fault_retirement is context
            and self._retirement_identity_holds(context.identity)
            and self._retirement_conditions_hold()
        ):
            try:
                confirmed = await self._store.verify_stranded_fault_retirement(
                    process_id=context.identity.process_id,
                    generation=generation,
                    run_id=cast(str, context.expected_lease.run_id),
                    mcp_session_id=cast(str, context.expected_lease.mcp_session_id),
                    operation_id=context.operation_id,
                )
            except Exception:  # noqa: BLE001 - retain uncertainty fence
                confirmed = False
        if (
            confirmed
            and self._retirement_context_is_owned(context)
            and self._retirement_identity_holds(context.identity)
            and self._retirement_conditions_hold()
        ):
            self._fault_lease_cache = FaultControlLease(
                generation=generation,
                status=FaultLeaseStatus.CLOSED,
                run_id=context.expected_lease.run_id,
                mcp_session_id=context.expected_lease.mcp_session_id,
            )
            self._unconfirmed_stranded_fault_retirement = None
            retirement_outcome = "confirmed"
        else:
            retirement_outcome = "unconfirmed"
        snapshot = await self._stranded_fault_retirement_snapshot()
        result = await self._stranded_fault_retirement_result(
            retirement_outcome, generation, snapshot
        )
        await self._emit_stranded_fault_retirement(result, generation, context, snapshot)
        return result

    async def _reject_stranded_fault_retirement(
        self, context: _StrandedFaultRetirementContext
    ) -> StrandedFaultRetirementResult:
        """Release one pre-write fence and report its bounded rejected outcome."""
        if self._unconfirmed_stranded_fault_retirement is context:
            self._unconfirmed_stranded_fault_retirement = None
        snapshot = await self._stranded_fault_retirement_snapshot()
        result = await self._stranded_fault_retirement_result(
            "rejected", context.expected_lease.generation, snapshot
        )
        await self._emit_stranded_fault_retirement(
            result, context.expected_lease.generation, context, snapshot
        )
        return result

    def _finish_stranded_fault_retirement(
        self,
        context: _StrandedFaultRetirementContext,
        task: asyncio.Task[StrandedFaultRetirementResult],
    ) -> None:
        """Release only the finished reservation that still belongs to this task."""
        if (
            self._stranded_fault_retirement is not None
            and self._stranded_fault_retirement[0] is context
            and self._stranded_fault_retirement[1] is task
        ):
            self._stranded_fault_retirement = None
        with contextlib.suppress(asyncio.CancelledError, Exception):
            task.exception()

    def _restart_clearance_admission_is_current(
        self,
        expected_cached_lease: FaultControlLease,
        expected_child: MCPServerProcess | None,
        expected_child_epoch: int | None,
        expected_emergency_stop_admission_epoch: int,
    ) -> bool:
        """Return whether the no-await clearance publication fence still holds.

        The durable process-gate CAS is necessarily awaited.  This check runs
        immediately after it, before the in-memory state can become ``CLEARED``.
        It relies only on admission state updated synchronously by competing
        local operations, especially emergency-stop admission and MCP-child
        replacement.
        """
        if (
            self._private_start_blocks_clearance()
            or not self._restart_epoch_initialized
            or self._restart_clearance_state is not RestartClearanceState.REQUIRED
            or self._fault_lease_cache != expected_cached_lease
            or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
        ):
            return False
        if expected_child is None:
            return True
        return (
            self._mcp is expected_child
            and expected_child.running
            and expected_child_epoch is not None
            and expected_child.child_epoch == expected_child_epoch
        )

    async def _restart_clearance_context_is_current(
        self,
        expected_lease: FaultControlLease,
        expected_active_run_id: str | None,
        expected_emergency_stop_admission_epoch: int,
    ) -> bool:
        """Recheck clearance admission context immediately before durable confirmation."""
        if (
            self._private_start_blocks_clearance()
            or not self._restart_epoch_initialized
            or self._restart_clearance_state is not RestartClearanceState.REQUIRED
            or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
        ):
            return False
        try:
            persisted_state = await self._store.read_process_restart_clearance(self.instance_id)
        except Exception:  # noqa: BLE001 - a failed durable recheck must block
            _log.exception("could not recheck restart gate for clearance")
            return False
        if (
            self._private_start_blocks_clearance()
            or persisted_state is not RestartClearanceState.REQUIRED
            or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
        ):
            return False
        lease = await self._read_fault_lease_fail_closed()
        if (
            self._private_start_blocks_clearance()
            or lease.generation != expected_lease.generation
            or lease.status is not expected_lease.status
            or lease.run_id != expected_lease.run_id
            or lease.mcp_session_id != expected_lease.mcp_session_id
            or self._emergency_stop_admission_epoch != expected_emergency_stop_admission_epoch
        ):
            return False
        try:
            active = await self._store.active_run()
        except Exception:  # noqa: BLE001 - a failed durable recheck must block
            _log.exception("could not recheck active run for restart clearance")
            return False
        if expected_active_run_id is None:
            return (
                not self._private_start_blocks_clearance()
                and active is None
                and self._emergency_stop_admission_epoch == expected_emergency_stop_admission_epoch
            )
        return (
            not self._private_start_blocks_clearance()
            and active is not None
            and active.run_id == expected_active_run_id
            and active.agent_phase is RoastPhase.FAULTED
            and self._emergency_stop_admission_epoch == expected_emergency_stop_admission_epoch
        )

    async def submit_fault_controls_action(
        self, request: FaultControlsActionRequest
    ) -> FaultControlsActionResult:
        """Admit one control against the server-selected current fault lease.

        This endpoint deliberately takes no run or session identifier.  A
        command can be admitted for the controller queue, but that admission is
        never represented as a completed physical action.
        """
        if request.action is OperatorAction.END_RECOVERED_RUN:
            raise RoastRunConflictError(
                "end_recovered_run is available only through the recovered-run end path"
            )
        if request.action is OperatorAction.INITIALIZE_SAFETY_RECORD:
            raise RoastRunConflictError(
                "initialize_safety_record is available only through the safety-record path"
            )
        if request.action is OperatorAction.RETIRE_STRANDED_FAULT:
            raise RoastRunConflictError(
                "retire_stranded_fault is available only through the stranded-fault retirement path"
            )
        if request.action is OperatorAction.EMERGENCY_STOP:
            return await self._submit_fault_controls_emergency_stop()
        if self._fault_acknowledgement_gate.fault_finalization_started:
            return FaultControlsActionResult(
                action=request.action,
                result="failed",
                reason="fault finalization is closing the current exact-session lease",
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        if self._requires_live_restart_clearance:
            await self._ensure_restart_epoch()
            if self._restart_clearance_state is not RestartClearanceState.CLEARED:
                return FaultControlsActionResult(
                    action=request.action,
                    result="rejected",
                    reason="restart clearance is required before routine fault controls",
                    fault_controls=await self._fault_controls_projection(
                        await self._read_fault_lease_fail_closed()
                    ),
                )
        lease = await self._read_fault_lease_fail_closed()
        human_drop = (
            self._authority is ControlAuthority.HUMAN
            and request.action is OperatorAction.DROP_BEANS
        )
        projection = await self._fault_controls_projection(lease, include_human_drop=human_drop)

        async def response_projection() -> FaultControlsProjection:
            if self._authority is ControlAuthority.HUMAN:
                return await self._fault_controls_projection_after_action()
            return projection

        action_enabled = request.action in projection.enabled_actions
        check_closed_human_run = (
            human_drop and lease.status is FaultLeaseStatus.OPEN and lease.run_id is not None
        )
        if not action_enabled and not check_closed_human_run:
            return FaultControlsActionResult(
                action=request.action,
                result="rejected",
                reason="action is not enabled for the current fault controls",
                fault_controls=await response_projection(),
            )
        if (
            request.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE
            and request.confirmation is not True
        ):
            return FaultControlsActionResult(
                action=request.action,
                result="rejected",
                reason="stop_cooling_and_acknowledge requires explicit confirmation",
                fault_controls=await response_projection(),
            )
        if request.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE and (
            request.expected_generation is None
            or lease.status is not FaultLeaseStatus.OPEN
            or request.expected_generation != lease.generation
        ):
            return FaultControlsActionResult(
                action=request.action,
                result="rejected",
                reason="stop_cooling_and_acknowledge requires the current fault lease generation",
                fault_controls=await response_projection(),
            )
        run_id = lease.run_id
        if run_id is None:
            return FaultControlsActionResult(
                action=request.action,
                result="failed",
                reason="current fault lease has no runnable Agent record",
                fault_controls=await response_projection(),
            )
        detail = await self._store.read_run(run_id)
        if detail is not None and detail.completed_at_utc is not None:
            executor = self._fault_control_executor
            session_id = lease.mcp_session_id
            if human_drop or executor is None or session_id is None:
                return FaultControlsActionResult(
                    action=request.action,
                    result="failed",
                    reason="exact terminal fault control is unavailable",
                    fault_controls=await self._fault_controls_projection_after_action(),
                )
            terminal_d212 = request.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE
            close_reservation: int | None = None
            if terminal_d212:
                close_reservation = self._command_arbiter.generation
                terminal_owner = self._fault_acknowledgement_gate.begin_terminal_lease_close()
                if terminal_owner is None or not self._command_arbiter.reserve_close(
                    close_reservation
                ):
                    if terminal_owner is not None:
                        self._fault_acknowledgement_gate.release_terminal_lease_close(
                            terminal_owner
                        )
                    return FaultControlsActionResult(
                        action=request.action,
                        result="failed",
                        reason="fault finalization is closing the current exact-session lease",
                        fault_controls=await self._fault_controls_projection_after_action(),
                    )
                d212 = asyncio.create_task(
                    self._execute_terminal_d212(
                        lease=lease,
                        executor=executor,
                        session_id=session_id,
                        close_reservation=close_reservation,
                        terminal_owner=terminal_owner,
                    )
                )
                try:
                    return await asyncio.shield(d212)
                except asyncio.CancelledError:
                    # The service task owns the exact-session command, typed
                    # proof, atomic close, and release.  A cancelled HTTP
                    # waiter can neither abort it nor release its token.
                    d212.add_done_callback(self._consume_terminal_d212_result)
                    raise
            dispatch = asyncio.create_task(
                executor.execute(
                    request.action,
                    session_id,
                    run_id=run_id,
                    is_current_generation=lambda: (
                        self._fault_lease_cache.generation == lease.generation
                        and self._fault_lease_cache.status is FaultLeaseStatus.OPEN
                    ),
                    close_reservation=close_reservation,
                )
            )
            try:
                state = await asyncio.shield(dispatch)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - no unverified terminal action succeeds
                state = None
            if state is None or not self._terminal_fault_action_readback_confirms(
                request.action, state, session_id
            ):
                if terminal_d212:
                    self._fault_acknowledgement_gate.abort_fault_finalization()
                    assert close_reservation is not None
                    self._command_arbiter.release_close(close_reservation)
                return FaultControlsActionResult(
                    action=request.action,
                    result="failed",
                    reason="terminal fault action was not confirmed",
                    fault_controls=await self._fault_controls_projection_after_action(),
                )
            return FaultControlsActionResult(
                action=request.action,
                result="confirmed",
                reason="terminal fault action has fresh exact-session proof",
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        if not action_enabled:
            return FaultControlsActionResult(
                action=request.action,
                result="rejected",
                reason="action is not enabled for the current fault controls",
                fault_controls=await response_projection(),
            )
        payload: dict[str, Any] = {}
        if request.confirmation is True:
            payload["confirmation"] = True
        if request.expected_generation is not None:
            payload["expected_generation"] = request.expected_generation
        result = await self.submit_operator_action(
            run_id, OperatorActionRequest(action=request.action, payload=payload or None)
        )
        return FaultControlsActionResult(
            action=request.action,
            result="accepted" if result.result == "accepted" else "rejected",
            reason=result.reason,
            queued=result.queued,
            fault_controls=await self._fault_controls_projection_after_action(),
        )

    @staticmethod
    def _terminal_fault_action_readback_confirms(
        action: OperatorAction, state: FaultControlState, session_id: str
    ) -> bool:
        """Require a typed exact-session readback for each terminal action."""
        if (
            state.session_id != session_id
            or state.mcp_phase != "fault"
            or not state.device_connected
        ):
            return False
        if action is OperatorAction.EMERGENCY_STOP:
            return state.heat_level_percent == 0
        if action is OperatorAction.START_COOLING:
            return state.cooling_on
        if action in (OperatorAction.STOP_COOLING, OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE):
            return not state.cooling_on
        if action is OperatorAction.DROP_BEANS:
            return state.beans_dropped
        return False

    async def _execute_terminal_d212(
        self,
        *,
        lease: FaultControlLease,
        executor: FaultControlExecutor,
        session_id: str,
        close_reservation: int,
        terminal_owner: int,
    ) -> FaultControlsActionResult:
        """Own terminal D212 through command, proof, close, and release."""
        result = "failed"
        reason = "terminal fault action was not confirmed"
        try:
            state = await executor.execute(
                OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
                session_id,
                run_id=lease.run_id,
                is_current_generation=lambda: (
                    self._fault_lease_cache.generation == lease.generation
                    and self._fault_lease_cache.status is FaultLeaseStatus.OPEN
                ),
                close_reservation=close_reservation,
            )
            if state is None or not self._terminal_fault_action_readback_confirms(
                OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE, state, session_id
            ):
                return FaultControlsActionResult(
                    action=OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
                    result=result,
                    reason=reason,
                    fault_controls=await self._fault_controls_projection_after_action(),
                )
            safe_zero = RoastRunner.fault_acknowledgement_controls_are_safe(
                FaultAcknowledgementState(
                    session_id=state.session_id,
                    mcp_phase=state.mcp_phase,
                    active=state.active,
                    device_connected=state.device_connected,
                    heat_level_percent=state.heat_level_percent,
                    fan_level_percent=state.fan_level_percent,
                    cooling_on=state.cooling_on,
                ),
                session_id,
            )
            if not safe_zero:
                return FaultControlsActionResult(
                    action=OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
                    result=result,
                    reason="terminal acknowledgement controls are not safely zero",
                    fault_controls=await self._fault_controls_projection_after_action(),
                )
            close = await self._close_current_fault_lease_for_acknowledgement_result(
                lease.generation, None, session_id
            )
            if not close.confirmed:
                reason = "terminal acknowledgement did not close the current lease"
            else:
                result = "confirmed"
                reason = "terminal fault action has fresh exact-session proof"
        except Exception:  # noqa: BLE001 - unverified terminal action fails closed
            _log.exception("terminal D212 task failed")
        finally:
            # Release only the exact owner; a newer e-stop has already revoked
            # this reservation synchronously and must not be disturbed.
            self._fault_acknowledgement_gate.release_terminal_lease_close(terminal_owner)
            self._command_arbiter.release_close(close_reservation)
        projection = await self._fault_controls_projection_after_action()
        # Projection retrieval yields. A later e-stop admission during it must
        # turn this historical terminal close into a truthful failed response.
        if result == "confirmed" and not self._fault_lease_generation_is_closed_current(
            lease.generation
        ):
            result = "failed"
            reason = "terminal acknowledgement was superseded by an emergency stop"
        return FaultControlsActionResult(
            action=OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
            result=result,
            reason=reason,
            fault_controls=projection,
        )

    @staticmethod
    def _consume_terminal_d212_result(dispatch: asyncio.Task[FaultControlsActionResult]) -> None:
        """Consume a shielded terminal D212 result after an HTTP cancellation."""
        with contextlib.suppress(asyncio.CancelledError, Exception):
            dispatch.exception()

    @staticmethod
    def _live_estop_bypasses_terminal_writer(runner: RoastRunner) -> bool:
        try:
            return runner.emergency_stop_must_bypass_terminal_writer() is True
        except Exception:  # noqa: BLE001 - uncertain routing evidence preserves the base route
            _log.warning("Could not qualify direct live emergency dispatch")
            return False

    async def _submit_fault_controls_emergency_stop(
        self, *, expected_run_id: str | None = None
    ) -> FaultControlsActionResult:
        """Synchronously admit a global e-stop before every awaited operation.

        The lease generation is the first write-side arbitration point.  It
        blocks Start while the controller-owned dispatch either confirms an
        exact terminal session or queues the active-run emergency command.
        """
        previous = self._fault_lease_cache
        was_finalizing = self._fault_acknowledgement_gate.fault_finalization_started
        # Select an actionable target before admitting a durable lease or
        # reserving arbiter priority. ``active_run_id`` intentionally remains
        # available after completion for history and recovery projections, so
        # it is not itself proof that a controller can still deliver a stop.
        # A live controller wins. The narrow start-construction window needs
        # the same synchronous admission fence before its first MCP write.
        runner = self.runner
        runner_is_current = (
            self.active_run_id is not None
            and runner is not None
            and getattr(runner, "run_id", self.active_run_id) == self.active_run_id
        )
        live_runner = (
            runner
            # Narrow test runners implement only the priority-dispatch
            # seam.  Production RoastRunner always exposes ``finalized``.
            if (runner_is_current and not getattr(runner, "finalized", False))
            else None
        )
        starting_run_is_current = (
            self._starting_run_id is not None
            and self._starting_run_id == self.active_run_id
            and not runner_is_current
        )
        finalized_runner_has_current_exact_session = (
            runner_is_current
            and getattr(runner, "finalized", False)
            and previous.run_id == self.active_run_id
            and previous.mcp_session_id is not None
            and self._roaster is not None
            and self._roaster.latest_fault_session_id == previous.mcp_session_id
        )
        terminal_lease_is_actionable = (
            previous.run_id is not None
            and previous.mcp_session_id is not None
            and (
                previous.status in (FaultLeaseStatus.OPEN, FaultLeaseStatus.UNKNOWN)
                or (
                    previous.status is FaultLeaseStatus.CLOSED
                    and finalized_runner_has_current_exact_session
                )
            )
        )
        run_id = (
            self.active_run_id
            if live_runner is not None or starting_run_is_current
            else previous.run_id
            if terminal_lease_is_actionable
            else None
        )
        if expected_run_id is not None and run_id != expected_run_id:
            return FaultControlsActionResult(
                action=OperatorAction.EMERGENCY_STOP,
                result="failed",
                reason="no current exact-session fault lease matches this run",
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        # This process-local fence precedes every await on the admitted global
        # path. A rejected run-scoped request above must not cancel an
        # unrelated pending Start. When no target exists the normal no-target
        # result below leaves historical lease/arbiter state untouched.
        self._invalidate_pending_start_admissions_for_emergency_stop()
        if run_id is None:
            return FaultControlsActionResult(
                action=OperatorAction.EMERGENCY_STOP,
                result="failed",
                reason=(
                    "no live controller or exact-session fault lease is available for a "
                    "software e-stop attempt; any earlier pending roast start was revoked; "
                    "use the independent physical stop"
                ),
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        # No store read, telemetry read, or projection read may precede this
        # generation advance. Retain the prior exact session solely for the
        # immediate controller executor; the lease itself stays UNKNOWN until
        # its asynchronous persistence confirms it.
        prior_session_id = previous.mcp_session_id if previous.run_id == run_id else None
        # A terminal run may retain an exact lease while no runner remains.
        # Without that retained identity, do not fall back to latest telemetry:
        # it may name an unrelated run.  Dispatch uses exactly the identity
        # admitted here.
        session_id = prior_session_id
        if session_id is None and live_runner is not None and self._roaster is not None:
            # A current live runner owns this run and has established the
            # adapter's latest identity.  It is safe to bind that identity to
            # its own admitted lease; terminal historical controls never take
            # this fallback.
            session_id = self._roaster.latest_fault_session_id
        admitted = self._admit_fault_control_lease(
            run_id,
            session_id=session_id,
            use_latest_session=False,
        )
        if live_runner is not None:
            # This global route may use the terminal exact-session executor
            # rather than the runner queue.  Fence the runner synchronously
            # before any executor or persistence await can yield.
            live_runner.invalidate_fault_acknowledgement_for_emergency_stop()
            live_runner.admit_emergency_stop()
            emergency_generation = self._command_arbiter.generation
        else:
            self._fault_acknowledgement_gate.invalidate_fault_acknowledgement()
            emergency_generation = self._command_arbiter.admit_emergency_stop()
        # The lease is intentionally persisted only after every synchronous
        # arbitration step.  ``create_task`` may run immediately, so scheduling
        # SQLite first would let a queued routine write observe the task before
        # this e-stop has its shared-arbiter priority reservation.
        lease_audit = self._schedule_admitted_fault_control_lease_persistence(admitted)
        executor = self._fault_control_executor
        qualifies = False
        if was_finalizing and live_runner is not None:
            qualifies = self._live_estop_bypasses_terminal_writer(live_runner)
            if qualifies:
                live_runner.consume_admitted_emergency_stop_for_exact_dispatch()
                session_id = admitted.mcp_session_id
                if executor is None or session_id is None:
                    await self._command_arbiter.cancel_emergency_stop_admission()
                    live_runner.rearm_emergency_stop_fail_safe()
                    await self._settle_emergency_lease_audit(lease_audit)
                    return FaultControlsActionResult(
                        action=OperatorAction.EMERGENCY_STOP,
                        result="failed",
                        reason="software e-stop attempt was not confirmed",
                        fault_controls=await self._fault_controls_projection_after_action(),
                    )
        if (
            executor is not None
            and session_id is not None
            and (live_runner is None or was_finalizing)
        ):
            dispatch = asyncio.create_task(
                self._execute_terminal_emergency_stop(
                    executor=executor,
                    session_id=session_id,
                    admitted_generation=admitted.generation,
                    emergency_generation=emergency_generation,
                    live_runner=live_runner,
                    priority=qualifies,
                )
            )
            self._track_emergency_stop_dispatch(dispatch)
            try:
                confirmed = await asyncio.shield(dispatch)
            except asyncio.CancelledError:
                dispatch.add_done_callback(self._log_cancelled_terminal_estop_dispatch)
                raise
            except Exception:  # noqa: BLE001 - e-stop attempt remains unconfirmed
                confirmed = False
            await self._settle_emergency_lease_audit(lease_audit)
            return FaultControlsActionResult(
                action=OperatorAction.EMERGENCY_STOP,
                result="confirmed" if confirmed else "failed",
                reason=(
                    "terminal emergency stop has fresh exact-session proof"
                    if confirmed
                    else "software e-stop attempt was not confirmed"
                ),
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        # No exact terminal session is available. Only a currently owned live
        # runner may make the controller emergency attempt; a terminal row with
        # no runner would leave a queue item undrained and must never report an
        # admitted software stop. This direct controller route bypasses the
        # bounded routine queue, whose capacity must not starve an e-stop.
        if live_runner is None:
            # This global path reserved its priority synchronously above.  With
            # neither a runner nor an exact session it cannot deliver that
            # token, so release it explicitly rather than stranding routine
            # command arbitration behind an unconfirmable software stop.
            await self._command_arbiter.cancel_emergency_stop_admission()
            await self._settle_emergency_lease_audit(lease_audit)
            return FaultControlsActionResult(
                action=OperatorAction.EMERGENCY_STOP,
                result="failed",
                reason=("no live controller owns this fault; use the independent physical stop"),
                fault_controls=await self._fault_controls_projection_after_action(),
            )
        dispatch = asyncio.create_task(
            self._dispatch_admitted_live_emergency_stop(
                run_id=run_id,
                item=QueuedOperatorAction(run_id=run_id, action=OperatorAction.EMERGENCY_STOP),
                lease=admitted,
                emergency_generation=emergency_generation,
            )
        )
        self._track_emergency_stop_dispatch(dispatch)
        try:
            dispatched = await asyncio.shield(dispatch)
        except asyncio.CancelledError:
            # The global route admits its lease before this controller call.
            # Keep the controller-owned stop alive when its HTTP waiter exits.
            dispatch.add_done_callback(self._log_cancelled_estop_dispatch)
            raise
        await self._settle_emergency_lease_audit(lease_audit)
        return FaultControlsActionResult(
            action=OperatorAction.EMERGENCY_STOP,
            result="accepted" if dispatched else "failed",
            reason=(
                "emergency_stop accepted for controller priority dispatch"
                if dispatched
                else "software e-stop attempt was not confirmed"
            ),
            queued=False,
            fault_controls=await self._fault_controls_projection_after_action(),
        )

    def _log_cancelled_terminal_estop_dispatch(self, dispatch: asyncio.Task[bool]) -> None:
        """Consume and log an owned terminal e-stop result after request cancellation."""
        try:
            error = dispatch.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            _log.error(
                "terminal emergency-stop dispatch failed after request cancellation",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _execute_terminal_emergency_stop(
        self,
        *,
        executor: FaultControlExecutor,
        session_id: str,
        admitted_generation: int,
        emergency_generation: int,
        live_runner: RoastRunner | None,
        priority: bool = False,
    ) -> bool:
        """Own terminal e-stop proof and a failed live fail-safe re-arm.

        An HTTP waiter is deliberately shielded from this task. The task itself
        must therefore restore the controller's typed heat-off attempt whenever
        an exact terminal executor outcome cannot be confirmed.
        """

        def is_current_generation() -> bool:
            return self._fault_lease_cache.generation == admitted_generation

        try:
            if priority:
                state = await executor.execute_priority_emergency_stop(
                    session_id,
                    run_id=self._fault_lease_cache.run_id,
                    is_current_generation=is_current_generation,
                )
            else:
                state = await executor.execute(
                    OperatorAction.EMERGENCY_STOP,
                    session_id,
                    run_id=self._fault_lease_cache.run_id,
                    is_current_generation=is_current_generation,
                    emergency_generation=emergency_generation,
                )
            confirmed = state is not None and self._terminal_fault_action_readback_confirms(
                OperatorAction.EMERGENCY_STOP, state, session_id
            )
        except asyncio.CancelledError:
            if live_runner is not None:
                live_runner.rearm_emergency_stop_fail_safe()
            raise
        except Exception:  # noqa: BLE001 - an unproven stop remains fail-closed
            confirmed = False
        if live_runner is not None:
            if confirmed:
                live_runner.confirm_external_emergency_stop()
            else:
                live_runner.rearm_emergency_stop_fail_safe()
        return confirmed

    async def _fault_controls_projection_after_action(self) -> FaultControlsProjection:
        """Refresh the server-owned lease projection after a control admission."""
        return await self._fault_controls_projection(await self._read_fault_lease_fail_closed())

    def _track_emergency_stop_dispatch(self, task: asyncio.Task[bool]) -> None:
        """Keep an in-flight emergency dispatch visible to D225 admission."""
        self._emergency_stop_dispatch_tasks.add(task)
        task.add_done_callback(self._emergency_stop_dispatch_tasks.discard)

    def _admit_fault_control_lease(
        self,
        run_id: str,
        *,
        session_id: str | None = None,
        use_latest_session: bool = True,
    ) -> FaultControlLease:
        """Synchronously advance the fail-closed in-memory e-stop lease.

        This deliberately creates no task.  Callers must reserve their gate and
        shared-arbiter priority before scheduling
        :meth:`_schedule_admitted_fault_control_lease_persistence`; task
        creation is a scheduler boundary and must never precede e-stop
        admission.  Until persistence succeeds, Start remains blocked by this
        UNKNOWN lease.
        """
        self._note_emergency_stop_admission()
        cached = self._fault_lease_cache
        generation = max(1, cached.generation + 1, self._fault_control_generation_floor + 1)
        if session_id is None and use_latest_session:
            session_id = None if self._roaster is None else self._roaster.latest_fault_session_id
        self._fault_lease_cache = FaultControlLease(
            generation=generation,
            status=FaultLeaseStatus.UNKNOWN,
            run_id=run_id,
            mcp_session_id=session_id,
        )
        self._unconfirmed_fault_lease_generation = generation
        return self._fault_lease_cache

    def _schedule_admitted_fault_control_lease_persistence(
        self, lease: FaultControlLease
    ) -> asyncio.Task[None]:
        """Schedule durable evidence for a fully admitted in-memory lease."""
        if lease.run_id is None:  # pragma: no cover - every admitted lease names its run
            raise RuntimeError("admitted fault-control lease is missing its run id")
        task = asyncio.create_task(
            self._persist_admitted_fault_control_lease(
                lease.run_id, lease.mcp_session_id, lease.generation
            )
        )
        task.add_done_callback(
            lambda completed: self._log_fault_lease_persistence_failure(completed, lease.generation)
        )
        self._fault_lease_persistence_tasks.add(task)
        task.add_done_callback(self._fault_lease_persistence_tasks.discard)
        return task

    async def _settle_emergency_lease_audit(self, task: asyncio.Task[None]) -> None:
        if self._authority is ControlAuthority.HUMAN:
            # Only a post-dispatch waiter observes this audit. The storage
            # adapter owns its native write even if the bounded waiter leaves.
            await asyncio.wait({task}, timeout=self._config.controller.tick_interval_seconds)

    async def settle_fault_lease_persistence_for_teardown(self) -> bool:
        """Drain admitted e-stop lease writes before the live store closes.

        E-stop persistence never delays the safety-evaluated command.  Ordered
        teardown, however, must observe every task's completion before it can
        claim a clean process epoch or close SQLite.  A failed task has already
        changed the current cache to ``UNKNOWN`` in its completion callback;
        returning ``False`` additionally prevents the clean-epoch marker.
        """
        pending = tuple(self._fault_lease_persistence_tasks)
        if not pending:
            return self._unconfirmed_fault_lease_generation is None
        completed, remaining = await asyncio.wait(
            pending,
            timeout=_FAULT_LEASE_TEARDOWN_PERSISTENCE_TIMEOUT_SECONDS,
        )
        if remaining:
            _log.error("timed out draining admitted fault-control lease persistence")
            for task in remaining:
                task.cancel()
            return False
        return (
            all(not task.cancelled() and task.exception() is None for task in completed)
            and self._unconfirmed_fault_lease_generation is None
        )

    async def _dispatch_admitted_live_emergency_stop(
        self,
        *,
        run_id: str,
        item: QueuedOperatorAction,
        lease: FaultControlLease,
        emergency_generation: int,
    ) -> bool:
        """Dispatch one reserved e-stop against the target current at execution.

        The service chooses a live runner synchronously to reserve its priority,
        but that runner can finalise before this owned task receives a turn.  In
        that case transfer the same reservation to the exact-session terminal
        executor.  No branch re-admits the arbiter: exactly one reservation is
        consumed by a controller write, a terminal write, or an explicit
        undeliverable-release.
        """
        runner = self.runner
        if (
            runner is not None
            and self.active_run_id == run_id
            and getattr(runner, "run_id", run_id) == run_id
            and not getattr(runner, "finalized", False)
        ):
            return await runner.dispatch_priority_emergency_stop(item, already_admitted=True)

        current = self._fault_lease_cache
        session_id = current.mcp_session_id
        executor = self._fault_control_executor
        if (
            executor is None
            or session_id is None
            or current.run_id != run_id
            or current.generation != lease.generation
        ):
            await self._command_arbiter.cancel_emergency_stop_admission()
            return False
        try:
            state = await executor.execute(
                OperatorAction.EMERGENCY_STOP,
                session_id,
                run_id=run_id,
                is_current_generation=lambda: (
                    self._fault_lease_cache.run_id == run_id
                    and self._fault_lease_cache.generation == lease.generation
                ),
                emergency_generation=emergency_generation,
            )
        except Exception:  # noqa: BLE001 - an executor attempt remains unconfirmed
            return False
        return state is not None and self._terminal_fault_action_readback_confirms(
            OperatorAction.EMERGENCY_STOP, state, session_id
        )

    async def _persist_admitted_fault_control_lease(
        self, run_id: str, session_id: str | None, generation: int
    ) -> None:
        """Persist an e-stop lease; absent exact identity stays fail-closed UNKNOWN."""
        admitted = FaultControlLease(
            generation=generation,
            status=FaultLeaseStatus.UNKNOWN,
            run_id=run_id,
            mcp_session_id=session_id,
        )
        if self._authority is ControlAuthority.HUMAN and (
            self._fault_lease_cache != admitted
            or self._unconfirmed_fault_lease_generation != generation
        ):
            self._store.note_human_history_gap("superseded_fault_lease", run_id)
            return
        if session_id is None:
            lease = await self._store.replace_fault_control_lease_unknown(
                run_id, generation=generation
            )
        else:
            lease = await self._store.open_fault_control_lease(
                run_id=run_id, mcp_session_id=session_id, generation=generation
            )
        # A newer e-stop won the in-process arbitration, or the local
        # admission was otherwise replaced. Its durable write must be the
        # only one allowed to alter the current projection/event.
        if (
            self._fault_lease_cache != admitted
            or self._unconfirmed_fault_lease_generation != generation
        ):
            return
        expected_status = FaultLeaseStatus.UNKNOWN if session_id is None else FaultLeaseStatus.OPEN
        if (
            lease.generation != generation
            or lease.status is not expected_status
            or lease.run_id != run_id
            or lease.mcp_session_id != session_id
        ):
            # A competing connection can win the same generation with a
            # different identity. That durable row cannot hydrate this local
            # admission or clear its Start fence.
            _log.error(
                "fault-control lease persistence conflicted with durable identity",
                extra={
                    "fault_lease_generation": generation,
                    "durable_fault_lease_generation": lease.generation,
                },
            )
            return
        self._fault_lease_cache = lease
        self._unconfirmed_fault_lease_generation = None
        payload = {
            "generation": lease.generation,
            "status": lease.status.value,
            "outcome": "confirmed",
        }
        await self._store.record_event(
            run_id=run_id,
            kind=RoastEventKind.FAULT_CONTROLS_CHANGED,
            source=RoastEventSource.SAFETY,
            payload=payload,
        )
        self.events.emit(RoastEventKind.FAULT_CONTROLS_CHANGED, payload)

    def _log_fault_lease_persistence_failure(
        self, task: asyncio.Task[None], generation: int
    ) -> None:
        """Keep only the failed current e-stop lease fail-closed.

        A task from an older emergency-stop admission must never erase the
        exact-session controls supplied by a newer generation.
        """
        if task.cancelled():
            _log.error("fault-control lease persistence was cancelled")
            return
        error = task.exception()
        if error is None:
            return
        current = self._fault_lease_cache
        if current.generation != generation:
            _log.error(
                "stale fault-control lease persistence failed",
                exc_info=error,
                extra={"fault_lease_generation": generation},
            )
            return
        self._fault_lease_cache = FaultControlLease(
            generation=generation,
            status=FaultLeaseStatus.UNKNOWN,
            run_id=current.run_id,
            mcp_session_id=current.mcp_session_id,
        )
        _log.error(
            "fault-control lease persistence failed",
            exc_info=error,
            extra={"fault_lease_generation": generation},
        )

    async def _mark_unconfirmed_fault_lease_unknown(
        self, generation: int, lease: FaultControlLease
    ) -> None:
        """Keep an un-audited D212 close fail-closed in memory and SQLite."""
        try:
            await self._store.mark_fault_control_lease_unknown(generation)
        except Exception:  # noqa: BLE001 - the in-memory Start fence still must close
            _log.exception("could not mark unconfirmed fault lease unknown")
        if self._fault_lease_cache.generation == generation:
            self._unconfirmed_fault_lease_generation = generation
            self._fault_lease_cache = FaultControlLease(
                generation=generation,
                status=FaultLeaseStatus.UNKNOWN,
                run_id=lease.run_id,
                mcp_session_id=lease.mcp_session_id,
            )

    async def _close_current_fault_lease_for_acknowledgement(
        self,
        expected_generation: int | None = None,
        fault_reason: str | None = None,
        expected_session_id: str | None = None,
    ) -> bool:
        """Atomically close the exact D212 lease before publishing confirmation.

        The store transaction owns the lease CAS, matching confirmed audit and
        live-run terminalisation.  The service owns the current-generation
        recheck and is the sole publisher of the matching SSE frame.
        """
        return (
            await self._close_current_fault_lease_for_acknowledgement_result(
                expected_generation, fault_reason, expected_session_id
            )
        ).historically_committed

    async def _close_current_fault_lease_for_acknowledgement_result(
        self,
        expected_generation: int | None = None,
        fault_reason: str | None = None,
        expected_session_id: str | None = None,
    ) -> FaultControlCloseResult:
        """Close D212 and distinguish history proof from current acknowledgement."""
        return (
            await self._classify_fault_lease_close(
                expected_generation, fault_reason, expected_session_id
            )
        )[0]

    async def _close_current_fault_lease_for_finalisation(
        self,
        expected_generation: int | None,
        fault_reason: str | None,
        expected_session_id: str | None,
    ) -> _FinalisationCloseEvidence:
        return (
            await self._classify_fault_lease_close(
                expected_generation, fault_reason, expected_session_id
            )
        )[1]

    async def _classify_fault_lease_close(
        self,
        expected_generation: int | None,
        fault_reason: str | None,
        expected_session_id: str | None,
    ) -> tuple[FaultControlCloseResult, _FinalisationCloseEvidence]:
        # The caller must reserve finalization before the D212 write/readback.
        # Starting this guard after a readback creates a scheduling gap where a
        # queued terminal control can issue another MCP write before the CAS.
        not_committed = FaultControlCloseResult(
            historically_committed=False, confirmed=False, run_completed=False
        )
        if not self._fault_acknowledgement_gate.fault_finalization_started:
            return (
                not_committed,
                _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED,
            )
        lease = self._fault_lease_cache
        if lease.status is not FaultLeaseStatus.OPEN or lease.generation < 1:
            return (
                not_committed,
                _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED,
            )
        generation = lease.generation
        if expected_generation is not None and generation != expected_generation:
            return (
                not_committed,
                _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED,
            )
        if (
            lease.run_id is None
            or lease.mcp_session_id is None
            or expected_session_id is None
            or lease.mcp_session_id != expected_session_id
        ):
            return (
                not_committed,
                _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED,
            )
        try:
            close = await self._store.close_fault_control_lease_atomically(
                generation=generation,
                run_id=lease.run_id,
                mcp_session_id=lease.mcp_session_id,
                fault_reason=fault_reason,
            )
        except Exception:  # noqa: BLE001 - durable outcome is uncertain
            close = None
        if close is None:
            await self._mark_unconfirmed_fault_lease_unknown(generation, lease)
            return not_committed, _FinalisationCloseEvidence.UNCERTAIN
        if not close.historically_committed:
            # A normal transaction rollback leaves the same exact OPEN lease
            # usable for an emergency attempt.  Any other durable shape is an
            # ambiguity fence; do not overwrite it with a same-generation read.
            durable = await self._read_fault_lease_fail_closed()
            if (
                durable.generation == generation
                and durable.status is FaultLeaseStatus.OPEN
                and durable.run_id == lease.run_id
                and durable.mcp_session_id == lease.mcp_session_id
            ):
                self._fault_lease_cache = durable
                return not_committed, _FinalisationCloseEvidence.PROVEN_NOT_COMMITTED
            # A failed independent verification is an epistemic failure, not
            # permission to overwrite a potentially durable CLOSED lease.  The
            # in-memory fence remains UNKNOWN until a later fresh read proves
            # the current close; an uncommitted transaction still becomes
            # durably UNKNOWN as before.
            if close.verification_unavailable:
                # The atomic transaction may already have committed while its
                # first proof connection failed.  Make one fresh, independent
                # exact close/audit/history proof attempt before leaving the
                # old runner alive over terminal durable history.
                close = await self._store.verify_fault_control_lease_close(
                    generation=generation,
                    run_id=lease.run_id,
                    mcp_session_id=lease.mcp_session_id,
                    requires_faulted_history=close.requires_faulted_history,
                )
                if close.historically_committed:
                    # Continue through the ordinary current-generation fence
                    # below.  Only a current exact CLOSED lease may publish
                    # acknowledgement success.
                    pass
                else:
                    if self._fault_lease_cache.generation == generation:
                        self._unconfirmed_fault_lease_generation = generation
                        self._fault_lease_cache = FaultControlLease(
                            generation=generation,
                            status=FaultLeaseStatus.UNKNOWN,
                            run_id=lease.run_id,
                            mcp_session_id=lease.mcp_session_id,
                        )
                    return close, _FinalisationCloseEvidence.UNCERTAIN
            else:
                await self._mark_unconfirmed_fault_lease_unknown(generation, lease)
                return not_committed, _FinalisationCloseEvidence.UNCERTAIN
        if self._fault_lease_cache.generation != generation:
            # The transaction closed historical state before a newer e-stop
            # admission.  Do not publish success for the stale generation,
            # but do let the old runner terminate so it cannot service a later
            # run's queue or MCP surface.
            return close.model_copy(
                update={"confirmed": False}
            ), _FinalisationCloseEvidence.COMMITTED
        if not close.confirmed:
            # The store call may have committed before its own result became
            # ambiguous. Re-read only the exact current generation before
            # choosing the fail-closed fence. This path is also where a
            # verified ambiguous COMMIT earns its one matching SSE frame.
            durable = await self._read_fault_lease_fail_closed()
            if (
                durable.generation == generation
                and durable.status is FaultLeaseStatus.CLOSED
                and durable.run_id == lease.run_id
                and durable.mcp_session_id == lease.mcp_session_id
            ):
                self._fault_lease_cache = durable
                self._unconfirmed_fault_lease_generation = None
                close = close.model_copy(update={"confirmed": True})
            else:
                await self._mark_unconfirmed_fault_lease_unknown(generation, lease)
                return close, _FinalisationCloseEvidence.COMMITTED
        self._fault_lease_cache = FaultControlLease(
            generation=generation,
            status=FaultLeaseStatus.CLOSED,
            run_id=lease.run_id,
            mcp_session_id=lease.mcp_session_id,
        )
        payload = {"generation": generation, "status": "closed", "outcome": "confirmed"}
        if (
            self._fault_lease_cache.generation != generation
            or self._fault_lease_cache.status is not FaultLeaseStatus.CLOSED
        ):
            # The immediately preceding CLOSED cache assignment cannot yield.
            return close.model_copy(  # pragma: no cover
                update={"confirmed": False}
            ), _FinalisationCloseEvidence.COMMITTED
        self.events.emit(RoastEventKind.FAULT_CONTROLS_ACKNOWLEDGED, payload)
        return close, _FinalisationCloseEvidence.COMMITTED

    def _closed_fault_lease_generation(self) -> int | None:
        """Return the current generation only when D212 closed it durably."""
        lease = self._fault_lease_cache
        return lease.generation if lease.status is FaultLeaseStatus.CLOSED else None

    def _open_fault_lease_generation(self) -> int | None:
        """Return the current OPEN generation captured before D212 history writes."""
        lease = self._fault_lease_cache
        return lease.generation if lease.status is FaultLeaseStatus.OPEN else None

    def _fault_lease_generation_is_closed_current(self, generation: int) -> bool:
        """Fence a delayed D212 confirmation against a newer e-stop admission."""
        lease = self._fault_lease_cache
        return lease.generation == generation and lease.status is FaultLeaseStatus.CLOSED

    def _invalidate_pending_start_admissions_for_emergency_stop(self) -> None:
        """Synchronously invalidate every Start admitted before an e-stop attempt."""
        self._note_emergency_stop_admission()
        self._start_admission_generation += 1

    def _require_current_start_admission(self, admission_generation: int) -> None:
        """Reject a Start superseded by a later global emergency-stop attempt."""
        if self._mock_human_start or self._mock_start_unresolved:
            raise RoastRunConflictError(
                "ordinary Start is unavailable for private mock composition"
            )
        self._require_human_runner_admission()
        if self._start_admission_generation != admission_generation:
            raise RoastRunConflictError("roast start was superseded by an emergency-stop attempt")

    def _revoke_unpublished_start_for_emergency_stop(self, run_id: str) -> bool:
        """Revoke the exact locally-owned unpublished Start, if one exists."""
        if self._unpublished_start_run_id != run_id:
            return False
        self._invalidate_pending_start_admissions_for_emergency_stop()
        return True

    async def _retire_never_dispatched_start(self, run_id: str) -> None:
        """Terminally retire a row created after its Start admission was revoked.

        The row has no controller, session, or MCP write.  Existing terminal
        persistence records that fact as an aborted ``starting`` run instead of
        publishing a fabricated hardware/session identity.
        """
        await self._store.complete_run(
            run_id=run_id,
            outcome="aborted",
            agent_phase=RoastPhase.STARTING,
        )

    def _mock_start_context_current(
        self,
        generation: int,
        adapter: RoasterControlAdapter,
        child: MCPServerProcess,
        process_id: str,
        epoch: int,
        lease_generation: int,
    ) -> bool:
        return (
            self._mock_human_start
            and self._authority is ControlAuthority.HUMAN
            and not self._live_serve_mode
            and not self._shutdown_started
            and not self._mock_start_unresolved
            and self.instance_id == process_id
            and self._restart_epoch_initialized
            and self._restart_clearance_state is RestartClearanceState.CLEARED
            and self._mock_clear_child == (child, epoch)
            and self._mcp is child
            and self._roaster is adapter
            and adapter._fixed_zero_transport is child  # pyright: ignore[reportPrivateUsage]
            and child.running
            and child.child_epoch == epoch
            and not child.stop_unconfirmed
            and self._human_admission.closed_reason is None
            and self._start_admission_generation == generation
            and self._fault_lease_cache.generation == lease_generation
            and self._fault_lease_cache.status is FaultLeaseStatus.CLOSED
            and not self._fault_acknowledgement_gate.fault_finalization_started
            and not self._command_arbiter.emergency_stop_active
            and not self._command_arbiter.close_reservation_is_current(
                self._command_arbiter.generation
            )
            and self._detached_recovery_loop is None
        )

    async def _start_mock_human_roast(
        self, profile: RoastProfile, *, pre_fc_mock: bool = False
    ) -> RoastDetail:
        """Exercise one isolated mock Start; no production caller may select this seam."""
        if type(pre_fc_mock) is not bool:
            raise ValueError("private pre-FC opt-in must be an exact boolean")
        generation = self._start_admission_generation
        child, adapter, process_id = self._mcp, self._roaster, self.instance_id
        if (
            not self._mock_human_start
            or self._mock_start_used
            or self._mock_start_unresolved
            or child is None
            or not isinstance(adapter, RoasterControlAdapter)
        ):
            raise RoastRunConflictError("private mock Start is unavailable")
        epoch = child.child_epoch
        lease_generation = self._fault_lease_cache.generation

        def context() -> bool:
            return self._mock_start_context_current(
                generation, adapter, child, process_id, epoch, lease_generation
            )

        def no_run() -> None:
            if (
                not context()
                or self._mock_start_used
                or self.active_run_id is not None
                or self._starting_run_id is not None
                or self._unpublished_start_run_id is not None
                or self.runner is not None
                or self._loop_task is not None
                or self._human_ownership.lifecycle_blocked
                or child._human_start_state is not StartAttemptState.UNATTEMPTED  # pyright: ignore[reportPrivateUsage]
            ):
                raise RoastRunConflictError("private no-run admission changed")

        no_run()
        async with self._start_lock:
            no_run()
            lease = await self._read_fault_lease_fail_closed()
            no_run()
            if lease.generation != lease_generation or lease.status is not FaultLeaseStatus.CLOSED:
                raise RoastRunConflictError("private lease is unavailable")
            hold_read = await self._read_start_attempt_hold_fail_closed()
            no_run()
            if hold_read.state is not StartAttemptHoldState.CLEAR:
                raise RoastRunConflictError("unresolved Start attempt clearance is required")
            durable = await self._store.read_process_restart_clearance(process_id)
            no_run()
            if durable is not RestartClearanceState.CLEARED:
                raise RoastRunConflictError("private durable clearance is unavailable")
            active = await self._store.active_run()
            no_run()
            if active is not None:
                raise RoastRunConflictError("a persisted run remains active")
            if pre_fc_mock:
                discovered = await child.discover_timing_evidence()
                no_run()
                if (
                    discovered is not ToolDiscovery.DISCOVERED
                    or child.timing_evidence_discovery is not ToolDiscovery.DISCOVERED
                ):
                    raise RoastRunConflictError("private timing tool is unavailable")
                evidence = await child._read_human_bootstrap(  # pyright: ignore[reportPrivateUsage]
                    inventory=BootstrapInventory.T3A_MANUAL_MOCK
                )
            else:
                evidence = await child._read_human_bootstrap()  # pyright: ignore[reportPrivateUsage]
            no_run()
            proof = child._start_proof  # pyright: ignore[reportPrivateUsage]
            if (
                not isinstance(evidence, HumanBootstrapEvidence)
                or proof is None
                or proof.evidence is not evidence
                or not child._start_proof_current(proof)  # pyright: ignore[reportPrivateUsage]
            ):
                raise RoastRunConflictError("strict current mock bootstrap is required")
            self._require_explicit_ambient_cadence(self._config)
            self._mock_start_used = True
            run_id = uuid.uuid4().hex
            self._unpublished_start_run_id = run_id
            try:
                await self._store.create_run(
                    run_id=run_id,
                    profile=profile,
                    config=self._config,
                    agent_phase=RoastPhase.STARTING,
                )
                if not context() or not child._start_proof_current(proof):  # pyright: ignore[reportPrivateUsage]
                    await self._retire_never_dispatched_start(run_id)
                    raise RoastRunConflictError("private Start was superseded during creation")
                self.active_run_id = run_id
                self._starting_run_id = run_id
            finally:
                self._unpublished_start_run_id = None
        runner: RoastRunner | None = None
        installed = False
        bound = False
        settled = False
        receipt: object = None
        history_interrupted = False
        prepared_owner = None
        preparation_generation = self._command_arbiter.generation
        try:
            runner = await self._build_runner(run_id, profile)
            if runner is None:
                raise RoastRunConflictError("private runner was not constructed")
            prepared_owner = self._human_ownership._run  # pyright: ignore[reportPrivateUsage]
            controller = runner.controller_for_human_fault_drop()
            if controller is None:
                raise RoastRunConflictError("private controller is unavailable")
            run = controller._human_run  # pyright: ignore[reportPrivateUsage]

            if (
                not context()
                or self.runner is not runner
                or self.active_run_id != run_id
                or self._starting_run_id != run_id
                or not child._start_proof_current(proof)  # pyright: ignore[reportPrivateUsage]
            ):
                raise RoastRunConflictError("private runner construction was superseded")
            if not controller._prepare_human_session(adapter, profile):  # pyright: ignore[reportPrivateUsage]
                raise RoastRunConflictError("private preparation was refused")
            frame = controller._prepared_human_session  # pyright: ignore[reportPrivateUsage]
            if frame is None or run is None:
                raise RoastRunConflictError("private preparation frame is unavailable")

            def owned(*, published: bool = False) -> bool:
                if (
                    not context()
                    or self.runner is not runner
                    or self.active_run_id != run_id
                    or self._starting_run_id != run_id
                    or runner.finalized
                    or controller._human_run is not run  # pyright: ignore[reportPrivateUsage]
                    or not self._human_ownership.is_current(run)
                    or not child._start_proof_current(proof)  # pyright: ignore[reportPrivateUsage]
                    or controller._executor is not adapter  # pyright: ignore[reportPrivateUsage]
                    or not controller._human_session_projections_bound(adapter)  # pyright: ignore[reportPrivateUsage]
                    or not self._store.human_storage_quiescent
                ):
                    return False
                if published:
                    return (
                        controller._published_mock_session(adapter, receipt)  # pyright: ignore[reportPrivateUsage]
                        and controller.phase is RoastPhase.PREHEATING
                        and controller._generation_is_current(frame.generation)  # pyright: ignore[reportPrivateUsage]
                        and run.command is CommandDisposition.SETTLED
                    )
                return (
                    run.admission is HumanRunAdmission.PREPARED
                    and self._human_ownership.allows_session_start(run)
                    and controller.phase is RoastPhase.STARTING
                    and controller._prepared_session_conditions(run, frame.generation)  # pyright: ignore[reportPrivateUsage]
                    and controller.phase is RoastPhase.STARTING
                    and controller._executor is adapter  # pyright: ignore[reportPrivateUsage]
                    and context()
                    and not controller._emergency_stop_transition_pending  # pyright: ignore[reportPrivateUsage]
                    and not controller.human_drop_closed()
                )

            if not owned():
                raise RoastRunConflictError("private prepared owner was superseded")
            hold = StartAttemptHold(
                uuid.uuid4().hex, run_id, process_id, epoch, lease_generation, datetime.now(UTC)
            )

            def unresolved(*, unknown: bool) -> None:
                if self._mock_start_unresolved is None:
                    self._mock_start_unresolved = hold
                run._private_start_retained = True  # pyright: ignore[reportPrivateUsage]
                if unknown:
                    run.command = CommandDisposition.UNKNOWN
                controller._routine_inhibited = True  # pyright: ignore[reportPrivateUsage]

            try:
                outcome = await self._store.install_start_attempt_hold(hold)
            except BaseException:
                unresolved(unknown=False)
                raise
            if outcome is StartHoldInstallOutcome.PRECONDITION_REJECTED:
                raise RoastRunConflictError("private hold was not installed")
            run._private_start_retained = True  # pyright: ignore[reportPrivateUsage]
            if outcome is not StartHoldInstallOutcome.INSTALLED_VERIFIED:
                unresolved(unknown=False)
                raise RoastRunConflictError("private hold installation is unresolved")
            installed = True
            if not owned() or child._human_start_state is not StartAttemptState.UNATTEMPTED:  # pyright: ignore[reportPrivateUsage]
                unresolved(unknown=False)
                raise RoastRunConflictError("private installed owner was superseded")
            try:
                number = await self._recording_roast_num(profile)
                if not owned() or child._human_start_state is not StartAttemptState.UNATTEMPTED:  # pyright: ignore[reportPrivateUsage]
                    unresolved(
                        unknown=cast(StartAttemptState, child._human_start_state)  # pyright: ignore[reportPrivateUsage]
                        in (StartAttemptState.CLAIMED, StartAttemptState.ACCEPTED)
                    )
                    raise RoastRunConflictError("private metadata owner was superseded")
                origin = recording_origin_slug(profile) if number is not None else None
                unattempted = child._human_start_state is StartAttemptState.UNATTEMPTED  # pyright: ignore[reportPrivateUsage]
                result = await child._attempt_human_start(  # pyright: ignore[reportPrivateUsage]
                    evidence, gate=owned, origin=origin, roast_num=number if origin else None
                )
                # No await between receipt return, classification and B2 publication.
                receipt = result
                observer_error: BaseException | None = None
                try:
                    binding = controller._bind_prepared_human_session(adapter, result)  # pyright: ignore[reportPrivateUsage]
                except BaseException as exc:
                    observer_error = exc
                    history_interrupted = True
                    binding = (
                        HumanSessionBinding.BOUND
                        if controller._published_mock_session(adapter, receipt)  # pyright: ignore[reportPrivateUsage]
                        else HumanSessionBinding.ENTERED_UNBOUND
                    )
                bound = binding is HumanSessionBinding.BOUND and controller._published_mock_session(  # pyright: ignore[reportPrivateUsage]
                    adapter, receipt
                )
                non_entry = (
                    unattempted
                    and type(result) is HumanStartRefused
                    and result.reason
                    in (
                        StartRefusal.NO_PROOF,
                        StartRefusal.INVALID_METADATA_REQUEST,
                        StartRefusal.DISPLACED_BEFORE_CLAIM,
                        StartRefusal.METADATA_FAILED,
                        StartRefusal.GATE_REFUSED,
                    )
                    and cast(StartAttemptState, child._human_start_state)  # pyright: ignore[reportPrivateUsage]
                    is StartAttemptState.REFUSED_BEFORE_CLAIM  # pyright: ignore[reportPrivateUsage]
                )
                if not bound and not non_entry:
                    unresolved(unknown=True)
                    raise RoastRunConflictError("private Start may have entered without binding")
                if not owned(published=bound):
                    unresolved(unknown=not bound and not non_entry)
                    raise RoastRunConflictError("private settlement owner was superseded")
                settlement = await self._store.settle_start_attempt_hold(
                    hold,
                    disposition=(
                        StartHoldDisposition.ACCEPTED_SESSION
                        if bound
                        else StartHoldDisposition.NON_ENTRY
                    ),
                    session_id=result.session_id
                    if isinstance(result, HumanStartAccepted)
                    else None,
                )
                if settlement is not StartHoldSettlementOutcome.SETTLED_VERIFIED or not owned(
                    published=bound
                ):
                    unresolved(unknown=False)
                    raise RoastRunConflictError("private hold settlement is unresolved")
                settled = True
                if observer_error is not None:
                    controller._routine_inhibited = True  # pyright: ignore[reportPrivateUsage]
                    raise observer_error
                if not bound:
                    raise RoastRunConflictError("private Start was refused before claim")
                history_interrupted = True
                if not await runner._flush_events():  # pyright: ignore[reportPrivateUsage]
                    raise HistoryUnavailable("private Start history is unavailable")
                if not owned(published=True):
                    raise RoastRunConflictError("private history owner was superseded")
                await runner._persist_phase_if_changed()  # pyright: ignore[reportPrivateUsage]
                if not owned(published=True):
                    raise RoastRunConflictError("private phase owner was superseded")
                self._store.note_human_history_pass(run_id)
                history_interrupted = False
                detail = await self._store.read_run(run_id)
                if not owned(published=True) or detail is None:
                    raise RoastRunConflictError("private response owner was superseded")
                if pre_fc_mock and (
                    detail.id != run_id
                    or detail.agent_phase is not RoastPhase.PREHEATING
                    or detail.outcome is not None
                    or detail.completed_at_utc is not None
                ):
                    raise RoastRunConflictError("private persisted Start readback disagrees")
                if self._run_loop:
                    self._supervise_current_failed_human_start(runner, run_id)
                response = detail.model_copy(update={"instance_id": self.instance_id})
                if pre_fc_mock:
                    if not owned(published=True):
                        raise RoastRunConflictError("private grant owner was superseded")
                    controller._grant_private_pre_fc(adapter)  # pyright: ignore[reportPrivateUsage]
                return response
            except BaseException:
                if not settled:
                    unresolved(
                        unknown=not bound
                        and child._human_start_state  # pyright: ignore[reportPrivateUsage]
                        not in (
                            StartAttemptState.UNATTEMPTED,
                            StartAttemptState.REFUSED_BEFORE_CLAIM,
                        )
                    )
                controller._routine_inhibited = True  # pyright: ignore[reportPrivateUsage]
                raise
        except BaseException:
            failed_controller = runner.controller_for_human_fault_drop() if runner else None

            def never_started_owner() -> bool:
                return (
                    not installed
                    and self._mock_start_unresolved is None
                    and context()
                    and self.active_run_id == run_id
                    and self._starting_run_id == run_id
                    and self.runner is runner
                    and self._command_arbiter.generation == preparation_generation
                    and self._human_ownership._run is prepared_owner  # pyright: ignore[reportPrivateUsage]
                    and child._human_start_state is StartAttemptState.UNATTEMPTED  # pyright: ignore[reportPrivateUsage]
                    and (
                        prepared_owner is None
                        or (
                            prepared_owner.run_id == run_id
                            and prepared_owner.admission is HumanRunAdmission.PREPARED
                            and not prepared_owner._private_start_retained  # pyright: ignore[reportPrivateUsage]
                            and self._human_ownership.allows_session_start(prepared_owner)
                        )
                    )
                    and (
                        failed_controller is None
                        or (
                            failed_controller.phase is RoastPhase.IDLE
                            and failed_controller._human_run is prepared_owner  # pyright: ignore[reportPrivateUsage]
                        )
                    )
                )

            try:
                if never_started_owner():
                    await self._retire_never_dispatched_start(run_id)
                    if never_started_owner():
                        if prepared_owner is not None:
                            prepared_owner.durably_closed = True
                        self.runner = None
                        self.active_run_id = None
                elif failed_controller is not None:
                    if (
                        bound
                        and history_interrupted
                        and self.runner is runner
                        and self.active_run_id == run_id
                        and failed_controller._published_mock_session(adapter, receipt)  # pyright: ignore[reportPrivateUsage]
                    ):
                        await failed_controller.contain_unconfirmed_human_start_history()
                    elif not bound:
                        failed_controller._fail_mock_start()  # pyright: ignore[reportPrivateUsage]
            except BaseException:
                # Failure observers cannot replace the original Start exception.
                _log.exception("private Start failure disposition did not complete")
            finally:
                if (
                    runner is not None
                    and failed_controller is not None
                    and failed_controller.phase is not RoastPhase.IDLE
                ):
                    self._supervise_current_failed_human_start(runner, run_id)
            raise
        finally:
            if self._starting_run_id == run_id:
                self._starting_run_id = None

    async def start_roast(
        self, profile: RoastProfile, *, test_run: bool | None = None
    ) -> RoastDetail:
        """Start a roast: reload saved config, respawn MCP if needed, persist the run.

        **Config reload (D76/D78 apply-next-roast guarantee):** the saved config
        is re-read from disk at the start of every roast so that a ``PUT
        /api/config`` made between roasts (to a pre-FC heat/fan target, the
        advisor model, or a device setting) drives the *next* roast without
        requiring an agent restart.  The reload happens inside ``_start_lock``
        and only when no run is active, so a running roast's config is never
        mutated mid-loop.

        **MCP device respawn (#431):** when the reloaded ``mcp_device`` section
        differs from the config used at the most recent spawn, the MCP child is
        stopped and restarted with a fresh YAML rendered from the new device
        config.  This makes serial-port, driver, audio-input, and FC-mode
        changes apply next-roast.  The respawn is between-roast only (the
        active-run guard runs first) and never auto-resumes heat or fan.

        **Bean-draft preemption (#657):** drafts register their whole async
        fetch/extraction task under ``_start_lock``. Before any config reload,
        MCP work, or run persistence, start marks and cancels all unfinished
        drafts and waits briefly for cooperative cleanup. That drain is bounded
        so an uncooperative request cannot recreate the long start delay; a
        timeout is logged as explicit best-effort remote cancellation.

        Safety limits are **env-resolved** by :func:`load_app_config` — the
        :func:`~roastpilot_agent.config_store._inject_saved_as_env` injector
        skips the ``ROASTPILOT_SAFETY__`` prefix unconditionally, so no saved
        config file can change a safety limit.  The :class:`SafetyPolicy` is
        always rebuilt from the reloaded (env-wins) :class:`AppConfig`.

        Returns 409 (``RoastRunConflictError``) when a run is already active —
        the API-level guard the controller's idle-only ``start_run`` transition
        mirrors as the inner guard. The persisted run begins in ``starting``;
        the E9 vertical slice drives the MCP session start and the tick loop
        that advances it. The active-run check reads persisted state, so the
        guard holds across an agent restart.
        """
        if test_run is not None and type(test_run) is not bool:
            raise TypeError("test_run must be bool or None")
        # Capture before the first await, including the restart-epoch and
        # start-lock waits.  A global e-stop advances the process-only fence
        # synchronously even when it has no current target to dispatch to.
        admission_generation = self._start_admission_generation
        self._require_current_start_admission(admission_generation)
        if self._requires_live_restart_clearance:
            await self._ensure_restart_epoch()
            self._require_current_start_admission(admission_generation)
        async with self._start_lock:
            self._require_current_start_admission(admission_generation)
            if self._fault_acknowledgement_gate.fault_finalization_started or (
                self._command_arbiter.close_reservation_is_current(self._command_arbiter.generation)
            ):
                raise RoastRunConflictError(
                    "fault finalization is closing the current exact-session lease"
                )
            lease = await self._read_fault_lease_fail_closed()
            self._require_current_start_admission(admission_generation)
            hold = await self._read_start_attempt_hold_fail_closed()
            self._require_current_start_admission(admission_generation)
            if hold.state is not StartAttemptHoldState.CLEAR:
                raise RoastRunConflictError("unresolved Start attempt clearance is required")
            if self._fault_acknowledgement_gate.fault_finalization_started or (
                self._command_arbiter.close_reservation_is_current(self._command_arbiter.generation)
            ):
                raise RoastRunConflictError(
                    "fault finalization is closing the current exact-session lease"
                )
            if (
                self._requires_live_restart_clearance
                and self._restart_clearance_state is not RestartClearanceState.CLEARED
            ):
                raise RoastRunConflictError("restart clearance is required before starting a roast")
            if lease.status is not FaultLeaseStatus.CLOSED:
                raise RoastRunConflictError(
                    "fault controls are not closed; starting a roast remains blocked"
                )
            if self._loop_task is not None and not self._loop_task.done():
                raise RoastRunConflictError(
                    "the prior roast controller loop is still active; "
                    "starting a roast remains blocked"
                )
            detached = self._detached_recovery_loop
            if detached is not None:
                if detached.task.done():
                    self._finish_detached_recovery_loop(detached)
                    if self._restart_clearance_state is RestartClearanceState.UNKNOWN:
                        raise RoastRunConflictError(
                            "the retired recovered-run controller loop settled with an error; "
                            "starting a roast remains blocked"
                        )
                else:
                    raise RoastRunConflictError(
                        "the retired recovered-run controller loop is still settling; "
                        "starting a roast remains blocked"
                    )
            if self.runner is not None and not self.runner.finalized:
                raise RoastRunConflictError(
                    "the prior roast controller has not finalized; starting a roast remains blocked"
                )
            active = await self._store.active_run()
            self._require_current_start_admission(admission_generation)
            if active is not None:
                raise RoastRunConflictError(
                    f"a roast is already active (run {active.run_id}, phase "
                    f"{active.agent_phase.value}); end it before starting another"
                )
            if self._mcp is not None and self._mcp.stop_unconfirmed:
                raise RoastRunConflictError(
                    "MCP child teardown was unconfirmed; verify the roaster and old MCP "
                    "child resources are inactive, complete the explicit hardware-clear "
                    "acknowledgement, then retry"
                )
            await self._preempt_bean_drafts_for_roast_start()
            self._require_current_start_admission(admission_generation)
            # Reload effective config from the saved file + env (D76/D78).
            # Only in live-serve mode (``_live_serve_mode=True``, set by
            # ``build_live_service`` in live.py): both the config and the advisor
            # were produced from ``load_app_config`` / ``build_advisor`` at startup
            # and should be refreshed from the saved file + env at each roast start
            # so a PUT /api/config made between roasts takes effect without a
            # restart.
            #
            # Skipped for test doubles, API-only mode, and the replay harness,
            # where the caller passed explicit values that must not be replaced.
            if self._live_serve_mode:
                # Run in a thread: load_app_config does sync file I/O + env
                # snapshot/restore under _ENV_INJECTION_LOCK.  Drop the
                # injected_keys return value (only needed by build_config_snapshot
                # for the env-badge UI).
                fresh_config, _ = await asyncio.to_thread(load_app_config)
                self._require_current_start_admission(admission_generation)
                _log.debug(
                    "start_roast: reloaded config (advisor_model_slug=%r)",
                    fresh_config.advisor.model_slug,
                )
                # Validate the config this roast will ACTUALLY run with, which is
                # the reloaded one — and validate it BEFORE any of it is committed
                # or the MCP child is respawned for it. Checking the pre-reload
                # snapshot instead was wrong twice over: a stale-but-explicit
                # cadence let an unset reloaded cadence through (the silent void
                # this whole guard exists to prevent), and a stale-and-invalid one
                # refused the start before the reload could run — so `_config` never
                # refreshed and EVERY later attempt reproduced the same refusal even
                # after the operator had corrected the file, clearable only by
                # restarting the agent.
                self._require_explicit_ambient_cadence(fresh_config)
                # Safety is always env-resolved; rebuild so self._safety matches
                # self._config (the file injector skips ROASTPILOT_SAFETY__ so the
                # SafetyLimits field values are identical to the startup values,
                # but rebuilding keeps the pairing explicit and invariant-safe).
                fresh_safety = SafetyPolicy(fresh_config.safety)
                # Rebuild the advisor from the fresh config so model/prompt changes
                # apply next-roast (D78).  build_advisor handles a missing API key
                # gracefully (logs a warning, returns None → advisory-paused).
                # Imported lazily to break the circular dependency: live.py imports
                # RoastService from api.py at module level, so a top-level import of
                # build_advisor here would form a cycle (api → live → api).
                from roastpilot_agent.live import (
                    build_advisor,  # noqa: PLC0415 (deliberate lazy import — circular dependency)
                )

                fresh_advisor = build_advisor(fresh_config)
                if self.invalidate_stale_advisor_health(fresh_config.advisor):
                    _log.debug("start_roast: invalidated stale advisor health probe")
                # Commit all three atomically so the trio is always consistent
                # (guards against a future raising build_advisor leaving _config
                # ahead of _advisor).
                self._config = fresh_config
                self._safety = fresh_safety
                self._advisor = fresh_advisor
                # MCP device respawn (#431): when the reloaded mcp_device differs
                # from what the child was spawned with, stop and restart the child
                # so hardware changes (serial port, driver, audio input, FC mode,
                # ambient sensor mode/device/poll interval (D85, #474), etc.)
                # take effect next-roast without an agent restart.
                #
                # MCP is only wired (non-None) in live-serve mode
                # (build_live_service), so _mcp is not None is already the
                # live-mode guard.  The baseline (_spawned_mcp_device) is
                # None in two cases:
                #   1. Before the first roast: build_live_service calls
                #      set_spawned_mcp_device() right after spawn, so this
                #      is only reachable if the caller skips that step — which
                #      production never does.  A None baseline with a live _mcp
                #      is treated conservatively as "respawn needed".
                #   2. After a failed respawn: the None baseline re-detects drift.
                #      Unconfirmed teardown requires the explicit #668 acknowledgement.
                # Between-roasts guarantee: the active_run() check above (under
                # _start_lock) confirms no roast is active before this block.
                if self._mcp is not None and (
                    self._spawned_mcp_device is None
                    or fresh_config.mcp_device != self._spawned_mcp_device
                ):
                    await self._respawn_mcp_for_device_config(fresh_config.mcp_device)
                    self._require_current_start_admission(admission_generation)
            else:
                # No reload here (test doubles, API-only mode, the replay harness):
                # the caller's explicit config IS the one the roast runs with.
                self._require_explicit_ambient_cadence(self._config)
            # A recovered run temporarily installs its frozen safety generation
            # so API prechecks and controller evaluation agree. A later fresh run
            # must always return to the process-current, apply-next-roast config.
            self._require_current_start_admission(admission_generation)
            self._safety = SafetyPolicy(self._config.safety)
            run_id = uuid.uuid4().hex
            self._unpublished_start_run_id = run_id
            try:
                await self._store.create_run(
                    run_id=run_id,
                    profile=profile,
                    config=self._config,
                    agent_phase=RoastPhase.STARTING,
                    test_run=test_run,
                    enrolment=self._start_enrolment,
                )
            except BaseException:
                self._unpublished_start_run_id = None
                raise
            try:
                self._require_current_start_admission(admission_generation)
            except RoastRunConflictError:
                try:
                    await self._retire_never_dispatched_start(run_id)
                finally:
                    self._unpublished_start_run_id = None
                raise
            self._unpublished_start_run_id = None
            self.active_run_id = run_id
            self._starting_run_id = run_id
        live_start_completed = False
        try:
            if self._roaster is not None:
                await self._begin_live_run(profile, run_id, lease_generation=lease.generation)
                live_start_completed = True
            detail = await self._store.read_run(run_id)
            if detail is None:  # pragma: no cover — read immediately after create
                raise RuntimeError(f"read_run returned None for just-created run {run_id}")
            # #516: stamp THIS process's instance_id on the 201 response — the
            # start-roast confirm loop's capture point (see HealthResponse's
            # docstring). A store read carries no process identity; the store
            # layer must stay unaware of this process-scoped value.
            return detail.model_copy(update={"instance_id": self.instance_id})
        except HistoryUnavailable as exc:
            runner = self.runner
            if (
                self._authority is ControlAuthority.HUMAN
                and runner is not None
                and runner.run_id == run_id
                and self.active_run_id == run_id
            ):
                controller = runner.controller_for_human_fault_drop()
                if controller is not None and controller.owns_confirmed_human_start():
                    if not live_start_completed:
                        try:
                            await controller.contain_unconfirmed_human_start_history()
                        finally:
                            self._supervise_current_failed_human_start(runner, run_id)
                    raise _OwnedHumanStartHistoryUnavailable(run_id, exc) from exc
            raise
        finally:
            if self._starting_run_id == run_id:
                self._starting_run_id = None

    async def acknowledge_hardware_clear(
        self, request: HardwareClearAcknowledgementRequest
    ) -> HardwareClearAcknowledgementResult:
        """Accept explicit physical-clear confirmation after uncertain teardown.

        The whole decision is serialized with roast start. A persisted or
        process-tracked run blocks it, as does any live/unwinding MCP owner.
        The operator decision is committed to the global audit trail before
        stale process-generation state is cleared. This method never calls an
        MCP tool and never resumes heat, fan, or cooling.

        Args:
            request: Literal hardware-clear confirmation plus required reason.

        Returns:
            Confirmation that a later roast start may attempt one fresh spawn.

        Raises:
            RoastRunConflictError: A run is active/recovering, MCP is absent,
                or its generation is not safe and eligible to clear.
        """
        self._require_private_clearance_unblocked()
        now = self._clock()
        last_attempt = self._last_hardware_clear_attempt_at
        if self._hardware_clear_request_in_flight or (
            last_attempt is not None and now - last_attempt < _HARDWARE_CLEAR_MIN_INTERVAL_SECONDS
        ):
            raise OperatorActionRateLimitError(
                "hardware-clear acknowledgement is rate limited; retry shortly"
            )
        # Set synchronously before the first await: competing requests are
        # rejected instead of queuing behind the roast-start safety lock.
        self._hardware_clear_request_in_flight = True
        self._last_hardware_clear_attempt_at = now
        try:
            async with self._start_lock:
                self._require_private_clearance_unblocked()
                active = await self._store.active_run()
                self._require_private_clearance_unblocked()

                if active is not None:
                    message = (
                        f"run {active.run_id} is active or recovering; "
                        "hardware-clear acknowledgement "
                        "cannot bypass the run recovery flow"
                    )
                    raise RoastRunConflictError(message)
                if self._mcp is None:
                    raise RoastRunConflictError("no MCP child lifecycle is configured")
                blocker = self._mcp.hardware_clear_acknowledgement_blocker(
                    request.teardown_incident_id
                )
                if blocker is not None:
                    raise RoastRunConflictError(blocker)

                await self._store.record_operator_action(
                    action="acknowledge_mcp_hardware_clear",
                    result="accepted",
                    payload={
                        "reason": request.reason,
                        "hardware_clear": request.hardware_clear,
                        "teardown_incident_id": request.teardown_incident_id,
                    },
                )
                self._require_private_clearance_unblocked()
                try:
                    self._mcp.acknowledge_hardware_clear(request.teardown_incident_id)
                except MCPConnectionError as exc:
                    await self._store.record_operator_action(
                        action="acknowledge_mcp_hardware_clear",
                        result="failed",
                        payload={
                            "reason": request.reason,
                            "failure": str(exc),
                            "teardown_incident_id": request.teardown_incident_id,
                        },
                    )
                    raise RoastRunConflictError(str(exc)) from exc
                # Force the next start through the spawn path. This assignment is
                # deliberately after the durable audit and MCP generation cleanup.
                self._spawned_mcp_device = None
                return HardwareClearAcknowledgementResult(
                    teardown_incident_id=request.teardown_incident_id
                )
        finally:
            self._hardware_clear_request_in_flight = False

    def _supervise_current_failed_human_start(
        self, runner: RoastRunner, run_id: str, *, after_start: bool = False
    ) -> bool:
        """Keep the current failed HUMAN Start on its ordinary supervision path."""
        if (
            not self._run_loop
            or self._shutdown_started
            or self._human_admission.closed_reason is AdmissionCloseReason.APPLICATION_TEARDOWN
            or self.runner is not runner
            or self.active_run_id != run_id
            or self._starting_run_id != (None if after_start else run_id)
            or runner.finalized
            or (self._loop_task is not None and not self._loop_task.done())
            or (
                after_start
                and (
                    self._detached_recovery_loop is not None
                    or self._fault_acknowledgement_gate.fault_finalization_started
                )
            )
        ):
            return False
        controller = runner.controller_for_human_fault_drop()
        if controller is None or not controller.owns_human_run(run_id):
            return False
        self._loop_task = asyncio.create_task(runner.run())
        return True

    async def _begin_live_run(
        self, profile: RoastProfile, run_id: str, *, lease_generation: int
    ) -> None:
        """Construct and start the live controller loop for a run (E9).

        Builds a fresh controller bound to this run id, wired to the roaster
        control surface, the store (via the snapshot sink + the runner's
        telemetry/event persistence), the advisor, and the SSE broadcaster. The
        controller's idle→preheating start runs before returning; the per-tick
        loop runs as a background task when ``run_loop`` is set (tests drive
        ``service.runner.tick_once()`` directly with ``run_loop=False``)."""
        start_history_refused = False

        def start_write_permitted() -> bool:
            nonlocal start_history_refused
            if (
                self._fault_lease_cache.generation != lease_generation
                or self._fault_lease_cache.status is not FaultLeaseStatus.CLOSED
            ):
                return False
            if (
                self._authority is ControlAuthority.HUMAN
                and not self._store.human_storage_quiescent
            ):
                start_history_refused = True
                return False
            return True

        runner = await self._build_runner(
            run_id,
            profile,
            start_write_permitted=start_write_permitted,
            _fresh_enrolment=self._start_enrolment,
        )
        if runner is None:  # pragma: no cover — guarded by the caller
            return
        recording_roast_num = await self._recording_roast_num(profile)
        try:
            await runner.start(profile, recording_roast_num=recording_roast_num)
        except (HistoryUnavailable, asyncio.CancelledError) as exc:
            cancelled = isinstance(exc, asyncio.CancelledError)
            if cancelled and not runner.start_history_cancelled:
                raise
            controller = runner.controller_for_human_fault_drop()
            if controller is not None:
                confirmed = controller.owns_confirmed_human_start()
                supervise_now = confirmed if cancelled else start_history_refused
                if supervise_now or (
                    not confirmed and controller.has_pending_emergency_stop_work()
                ):
                    self._supervise_current_failed_human_start(runner, run_id)
                elif not confirmed and controller.phase is RoastPhase.FAULTED:
                    # A later admitted stop can arm the ordinary heat-off retry
                    # after this failed Start request has already returned.
                    runner.defer_failed_start_supervision(
                        lambda: self._supervise_current_failed_human_start(
                            runner, run_id, after_start=True
                        )
                    )
            raise
        # A later successful flush records the fault. It cannot confirm a
        # Start withheld at the controller's dispatch boundary.
        if start_history_refused:
            self._supervise_current_failed_human_start(runner, run_id)
            raise HistoryUnavailable("HUMAN Start was withheld while storage was unresolved")
        if self._run_loop:
            self._loop_task = asyncio.create_task(runner.run())

    async def _recording_roast_num(self, profile: RoastProfile) -> int | None:
        """The store-derived per-origin recording roast number (#385).

        Prior completed roasts of this profile's origin + 1, so the MCP recording
        filename counter is stable and meaningful across agent restarts (the
        per-process counter reset to 0 each restart, colliding same-bean roasts).

        Best-effort: returns ``None`` when the profile yields no origin slug (the
        controller then skips the metadata call) or when the count query fails for
        any reason — the controller falls back to its per-process counter rather
        than blocking the roast on a recording-naming detail.

        Args:
            profile: The roast profile being started.

        Returns:
            The 1-based per-origin roast number, or ``None`` to defer to the
            controller's per-process fallback.
        """
        origin_slug = recording_origin_slug(profile)
        if origin_slug is None:  # pragma: no cover - slug=None tested at the unit level
            return None
        try:
            prior = await self._store.count_completed_runs_for_origin(origin_slug)
        except Exception:  # pragma: no cover - defensive; never block the roast
            _log.warning(
                "count_completed_runs_for_origin failed (origin=%r); "
                "falling back to the per-process recording roast number",
                origin_slug,
                exc_info=True,
            )
            return None
        return prior + 1

    async def _retrieve_reference_for(
        self,
        profile: RoastProfile,
        *,
        controller_config: ControllerConfig | None = None,
    ) -> ReferenceRoast | None:
        """Fail-soft, flag-gated same-bean reference retrieval (#567 Slice B).

        Returns ``None`` immediately when ``reference_curve.enabled`` is
        ``False`` (the default) — no store read happens at all, matching
        today's exact behaviour. When enabled, looks up a completed,
        well-rated past roast of THIS SAME bean (by
        :func:`~roastpilot_agent.models.recording_origin_slug`) via
        :meth:`~roastpilot_agent.store.RoastStore.load_reference_roast`.

        Mirrors :meth:`RoastRunner._persist_t0_if_charged`'s established
        fail-soft shape exactly (design note §6.2, a must-fix, not an
        optional nicety): any store error degrades to ``None`` — the
        pre-#567 behaviour — rather than turning a working ``start_roast``
        (or restart recovery) into a 500. A profile with no derivable
        origin slug (:func:`recording_origin_slug` returns ``None`` — an
        ad-hoc, unsaved profile) is treated the same way, with no store
        call attempted.

        Args:
            profile: The roast profile being started (fresh) or restored
                (recovery) — its identity fields drive the same-bean match
                and its charge weight drives the weight-tolerance filter.
            controller_config: The run-generation controller configuration.
                Recovery supplies the persisted frozen value; fresh starts use
                the process-current configuration.

        Returns:
            The best usable :class:`~roastpilot_agent.models.ReferenceRoast`,
            or ``None`` when the flag is off, no qualifying reference
            exists, or the lookup failed.
        """
        effective_controller = controller_config or self._config.controller
        if not effective_controller.reference_curve.enabled:
            return None
        origin_slug = recording_origin_slug(profile)
        if origin_slug is None:
            return None
        try:
            return await self._store.load_reference_roast(origin_slug, profile.bean_weight_grams)
        except Exception:
            # Fail-safe: a store error on this advisory-only context lookup
            # must never block a roast start or recovery; the only cost is
            # degrading to no-reference (today's behaviour). Exercised
            # directly by
            # ``test_reference_curve_retrieval_fail_soft_never_blocks_start``
            # (a real, non-defensive path — this is the design note §6.2
            # must-fix, not unreachable defensive code).
            _log.warning(
                "load_reference_roast failed (origin=%r); starting/recovering with no reference",
                origin_slug,
                exc_info=True,
            )
            return None

    async def _build_runner(
        self,
        run_id: str,
        profile: RoastProfile,
        *,
        config: AppConfig | None = None,
        safety: SafetyPolicy | None = None,
        configured_doctrine_enabled: bool | None = None,
        start_write_permitted: Callable[[], bool] | None = None,
        recovered_history_mutation_lock: asyncio.Lock | None = None,
        _fresh_enrolment: ConsentSnapshot | None = None,
    ) -> "RoastRunner | None":
        """Construct a controller + runner bound to ``run_id`` (shared by the
        fresh-start and restart-recovery paths). ``None`` in API-only mode.

        **#567 Slice B:** this is the SINGLE common construction point for
        both a fresh start (``_begin_live_run``) and an agent-restart
        recovery (``recover_on_start``), so it is also the single place the
        same-bean reference is retrieved — once, fresh, fail-soft, flag-
        gated (:meth:`_retrieve_reference_for`) — and cached on the new
        controller instance for the run's lifetime. This satisfies the
        design note's resume rule (§6.5): a resumed run re-retrieves fresh
        rather than trying to persist/restore an in-memory cache across the
        restart boundary, because a fresh controller (and so a fresh
        ``self._reference_roast``) is unconditionally built here on every
        restart-recovery path, exactly as it is on every fresh start.
        """
        roaster = self._roaster
        if roaster is None:  # pragma: no cover — guarded by the caller
            return None
        self._require_human_runner_admission()
        if self._authority is ControlAuthority.HUMAN and not isinstance(
            roaster, HumanEvidenceReader
        ):
            raise RoastRunConflictError("the roaster has no HUMAN read capability")
        if isinstance(roaster, NewRunSessionIdentityReset):
            # This is synchronous and precedes every await in construction.
            # A global/per-run e-stop after the runner is published but before
            # start_session can therefore retain only UNKNOWN, never a prior
            # run's adapter-cached exact session.
            roaster.reset_session_identity_for_new_run()
        identity_epoch = None
        identity_source: Callable[[], RunStartIdentity] | None = None
        if _fresh_enrolment is not None and isinstance(roaster, RoasterControlAdapter):
            try:
                identity_epoch = roaster.run_start_identity.epoch

                def read_start_identity() -> RunStartIdentity:
                    return roaster.run_start_identity

                identity_source = read_start_identity
            except Exception:
                pass
        # Gates are per live run: a completed prior run must never reject the
        # independent operator e-stop for a newly constructed runner.
        self._fault_acknowledgement_gate = _FaultAcknowledgementGate()
        run_config = config or self._config
        run_safety = safety or self._safety
        reference_roast = await self._retrieve_reference_for(
            profile, controller_config=run_config.controller
        )
        self._require_human_runner_admission()
        human_raw_state = (
            _HumanTickRawState(self._raw_state)
            if self._authority is ControlAuthority.HUMAN
            else None
        )
        counter = _TickCounter()
        sink = StoreSnapshotSink(self._store, run_id, lambda: counter.value)
        emitter = BufferingEventEmitter(
            self.events,
            clock=self._clock,
            human_run_id=run_id if self._authority is ControlAuthority.HUMAN else None,
        )
        reset_non_finite_telemetry_warnings()
        controller = RoastController(
            config=run_config.controller,
            safety=run_safety,
            state_reader=roaster,
            command_executor=roaster,
            snapshot_sink=sink,
            event_emitter=emitter,
            advisor=self._advisor,
            clock=self._clock,
            reference_roast=reference_roast,
            start_write_permitted=start_write_permitted,
            actuator_arbiter=self._command_arbiter,
            authority=self._authority,
            run_id=run_id,
            human_reader=roaster if isinstance(roaster, HumanEvidenceReader) else None,
            human_ownership=self._human_ownership,
            human_admission=self._human_admission,
            teardown_unconfirmed=self._human_child_teardown_unconfirmed,
            current_session_id=(
                roaster._human_session_id  # pyright: ignore[reportPrivateUsage]
                if self._mock_human_start and isinstance(roaster, RoasterControlAdapter)
                else lambda: roaster.latest_fault_session_id
            ),
            current_child_generation=(
                roaster._human_child_epoch  # pyright: ignore[reportPrivateUsage]
                if self._mock_human_start and isinstance(roaster, RoasterControlAdapter)
                else lambda: None if self._mcp is None else self._mcp.child_epoch
            ),
            _prepare_human_owner=self._mock_human_start,
            containment_discovered=lambda: (
                self._mcp is not None and self._mcp.fixed_zero_discovery is ToolDiscovery.DISCOVERED
            ),
            capture_bound_raw_read=None if human_raw_state is None else human_raw_state.capture,
        )
        runner = RoastRunner(
            controller=controller,
            store=self._store,
            emitter=emitter,
            operator_queue=self.operator_queue,
            counter=counter,
            config=run_config,
            run_id=run_id,
            clock=self._clock,
            exporter=self._exporter,
            raw_state=self._raw_state,
            human_raw_state=human_raw_state,
            fault_acknowledgement=roaster,
            fault_acknowledgement_gate=self._fault_acknowledgement_gate,
            fault_lease_close=self._close_current_fault_lease_for_finalisation,
            current_fault_lease_generation=self._open_fault_lease_generation,
            closed_fault_lease_generation=self._closed_fault_lease_generation,
            fault_lease_generation_is_current=self._fault_lease_generation_is_closed_current,
            routine_fault_lease_is_closed=lambda: (
                self._fault_lease_cache.status is FaultLeaseStatus.CLOSED
            ),
            configured_doctrine_enabled=configured_doctrine_enabled,
            recovered_history_mutation_lock=recovered_history_mutation_lock,
            _start_identity_epoch=identity_epoch,
            _start_identity_source=identity_source,
        )
        if self._authority is ControlAuthority.HUMAN:
            self._store.set_human_history_run(
                run_id,
                recovered=recovered_history_mutation_lock is not None,
            )
        self.runner = runner
        return runner

    def _require_explicit_ambient_cadence(self, config: AppConfig) -> None:
        """Refuse to START a roast on an enabled doctrine with an unknown cadence (#732).

        ``mcp_yaml`` renders ``ambient_poll_interval_seconds`` only when it is
        set, so leaving it unset means the effective cadence comes from a
        hand-authored MCP yaml — including, via
        ``resolve_mcp_yaml_source_path``'s fourth route, a
        ``coffee-roaster-mcp.yaml`` merely sitting in the working directory.
        ``c11`` compares ambient against a freshness bound, so a cadence wider
        than that bound declines every healthy reading and runs the doctrine's
        absent-ambient fallback for the whole roast — green, and meaningless,
        which is the outcome an RP-B arm must not be able to record.

        **Enforced here rather than in ``AppConfig``**, and that placement is
        the finding rather than an implementation detail. As a construction-time
        rule it also fired during recovery, which rebuilds a config for a run
        already in progress: an operator resume then retired the doctrine
        because the *current* cadence was unset, silently changing the fan
        advice mid-run. Starting a roast is the authoring boundary — the moment
        an operator commits to a configuration — so the requirement belongs
        here, where refusing costs a config edit rather than a run.

        The runtime freshness gate remains the backstop for everything this
        cannot see, including a cadence that is stated but wrong.

        **Takes the config explicitly rather than reading ``self._config``**, so
        the caller can only pass the config the roast will actually run with. In
        live-serve mode that is the RELOADED one, and an earlier revision that
        read ``self._config`` from above the D76/D78 reload was wrong in both
        directions: a stale-but-explicit cadence admitted an unset reloaded one,
        and a stale-and-invalid cadence refused the start *before* the reload
        could run, so ``self._config`` never refreshed and every later attempt
        reproduced the identical refusal even after the operator had corrected
        the file. Only an agent restart cleared that. Making the config a
        parameter is what stops the check drifting away from its subject again.

        Args:
            config: The configuration this roast will run under, already
                reloaded in live-serve mode.

        Raises:
            RoastConfigError: If the ambient fan doctrine is enabled while
                ``mcp_device.ambient_poll_interval_seconds`` is unset.
        """
        if not config.controller.ambient_fan_doctrine.enabled:
            return
        if config.mcp_device.ambient_poll_interval_seconds is not None:
            return
        raise RoastConfigError(
            "controller.ambient_fan_doctrine.enabled requires "
            "mcp_device.ambient_poll_interval_seconds to be set explicitly before a roast "
            "can start. Left unset, the effective cadence comes from the hand-authored MCP "
            "yaml, which this process does not read — and a cadence wider than "
            f"{config.controller.ambient_fan_doctrine.max_reading_age_seconds:g} s "
            "declines every healthy reading, so c11 would run its absent-ambient fallback "
            "for the whole roast. Set the interval to the yaml's "
            "ambient.poll_interval_seconds, or disable the doctrine."
        )

    def _build_recovery_config(self, frozen: FrozenRunConfig, *, run_id: str) -> AppConfig:
        """Recombine a run's FROZEN controller/safety with the CURRENT process config.

        This preserves apply-next-roast semantics across a restart: config edits
        made after the run started cannot alter its control, scheduling,
        reference lookup, API prechecks, or safety policy.

        It is also the ONE place a historical controller meets a current device
        config, and #732's cross-section ambient check spans exactly that pair.
        The two can legitimately disagree in a way no edit can now repair — a
        run may have started with the fan doctrine on at a 90 s freshness bound
        while the operator has since widened the ambient poll interval, a save
        the live config accepted because the live controller had the doctrine
        off. Letting that raise here would abort recovery and could strand an
        operator with a possibly-active run and no route into
        ``operator_recovery_required``, which the restart invariant forbids.

        So a clash retires the doctrine for the recovered run and retries. That
        is a strictly fail-safe degradation: flipping the doctrine's master
        ``enabled`` flag off both sends ``c11`` down its absent-ambient branch
        and kills D156/D157 ceiling enforcement through the policy's master
        conjunct. A retired doctrine therefore cannot keep enforcing a ceiling
        the prompt no longer teaches; #498's full fan capability remains intact.

        Precisely, because the shape is NOT identical: retiring also nulls
        ``ambient_fan_threshold_c`` and ``ambient_fan_step_max_pp``, which the
        freshness gate deliberately leaves populated. The resulting context is
        #731's DISABLED shape, not the freshness-declined shape. ``c11``'s
        branch condition treats them the same, so behaviour is unchanged — but
        #732 asserts whole-context equality for the freshness path exactly
        because shape parity is that argument, and this path does not have it.

        What makes the retirement safe is narrower and stronger than shape
        parity: in the clash state the doctrine was ALREADY effectively inert,
        since a bound below the poll cadence means healthy readings
        routinely age past it and get declined tick by tick. Retiring converts
        a flapping, mostly-declined doctrine into a deterministically declined
        one — not an enabled doctrine into a disabled one.

        Any OTHER validation failure is re-raised unchanged, including the
        safety-owned ceiling-guard bound.

        Args:
            frozen: The run's frozen controller/safety generation.
            run_id: The persisted run receiving any retirement diagnostic.

        Returns:
            The recovery application config.
        """
        payload = {
            **self._config.model_dump(mode="python"),
            "controller": frozen.controller,
            "safety": frozen.safety,
        }
        try:
            return AppConfig.model_validate(payload)
        except ValidationError:
            if not frozen.controller.ambient_fan_doctrine.enabled:
                raise
            payload["controller"] = frozen.controller.model_copy(
                update={
                    "ambient_fan_doctrine": frozen.controller.ambient_fan_doctrine.model_copy(
                        update={"enabled": False}
                    )
                }
            )
            # The retry IS the hypothesis test: if the doctrine was not the
            # cause, this re-raises unchanged and nothing is swallowed. Logging
            # only AFTER it succeeds means the message can never claim a cause
            # that was not the cause — the alternative, matching on the error
            # text before retrying, would couple this to validator wording.
            recovered = AppConfig.model_validate(payload)
            _log.warning(
                "Recovered run %s ambient fan doctrine is inconsistent with the current "
                "ambient poll interval; retiring the doctrine for this run (advisory "
                "only — c11 falls back to its absent-ambient branch). #732",
                run_id,
            )
            return recovered

    async def recover_on_start(self) -> None:
        """Restart recovery (orchestration plan § Persistence; architecture
        invariant): a possibly-active persisted run is brought back without ever
        auto-resuming heat or fan and without issuing any MCP write. A terminal
        or idle run needs no recovery. Call once at agent startup before serving;
        a no-op in API-only mode.

        Two non-terminal restart cases, fail-closed both ways:

        * **A persisted ``faulted`` run (#331)** is AUTO-FINALISED to a terminal
          ``faulted`` outcome (``finalize_stale_faulted_run``) rather than restored
          as the active run. A restart is a new session: the fault was already
          handled-or-abandoned last session, the machine was re-initialised, and the
          only in-app action on a restored fault is acknowledge (which just
          finalises it) — so restoring it as active served no operator action and
          stranded the operator on a stale run, blocking a fresh roast (the roast-3
          boot-onto-"test 6" bug). Finalising it lands it in HISTORY (fault_reason
          preserved for diagnosis) and the boot is clean/idle. This resumes nothing
          and issues no MCP write — the restart-never-auto-resumes invariant (about
          actuation) is untouched. (The in-SESSION operable-faulted path, #206 —
          ``recover_faulted`` / ``recover_into_faulted`` — is unchanged; it keeps a
          LIVE fault operable for cooling within a session, distinct from this
          cross-restart stale-fault case.)
        * **An active-roast phase** (preheating / pre-FC / development / cooling)
          enters ``operator_recovery_required`` via :meth:`RoastRunner.recover`,
          where explicit operator action (resume/drop/cool/end) is required and
          emergency stop stays available. UNCHANGED by #331.
        """
        if self._mock_human_start:
            raise RoastRunConflictError("private mock composition cannot recover a runner")
        self._require_human_runner_admission()
        if self._roaster is None:
            return
        if self._requires_live_restart_clearance:
            # Establish predecessor provenance before reading an absent lease.
            # A crash or an upgrade cannot be treated as a fresh closed state.
            await self._ensure_restart_epoch()
        # Hydrate the durable fault-control lease before examining whether a
        # run needs recovery.  A terminal or idle run may still retain an OPEN
        # exact-session lease for an immediate, guarded e-stop.  This startup
        # read is deliberately fail-closed: an ambiguous read caches UNKNOWN
        # and permits no routine control or Start.
        await self._read_fault_lease_fail_closed()
        persisted = await self._store.read_latest_run()
        self._require_human_runner_admission()
        if persisted is None or persisted.completed_at_utc is not None:
            return  # fresh database, or a terminal run — nothing possibly active
        if persisted.agent_phase in (RoastPhase.IDLE, RoastPhase.COMPLETE):
            return
        if (
            persisted.agent_phase is RoastPhase.FAULTED
            and self._authority is ControlAuthority.AUTOMATIC
        ):
            # #331: a prior session's UNFINALISED faulted run must NOT be restored
            # as the active run — that strands the operator on a stale fault (e.g.
            # roast 3 booting onto the 14-Jun "test 6" fault) and blocks a fresh
            # roast. A restart is a NEW session: the machine was re-initialised, the
            # fault was already handled-or-abandoned last session, and the only
            # in-app action on a restored fault is acknowledge (which just finalises
            # it) — so re-entering it as active serves no operator action. Finalise
            # it terminally (outcome ``faulted``, fault_reason PRESERVED for
            # diagnosis) so it lands in HISTORY and the boot is clean/idle, ready for
            # a new roast. This is a store write only — it resumes nothing, issues no
            # MCP write, and never touches heat/fan, so the restart-never-auto-resumes
            # invariant (about actuation) is untouched. NB: the in-SESSION
            # operable-faulted path (#206) is unchanged — that keeps a LIVE fault
            # operable for cooling within the session; this only handles the
            # cross-restart STALE fault.
            await self._store.finalize_stale_faulted_run(persisted.run_id)
            return
        if persisted.frozen_config is None:  # pragma: no cover - store read always supplies it
            raise RuntimeError("active persisted run is missing its frozen config")
        # Restore the active roast's controller/safety generation while retaining
        # process-scoped sections (advisor, MCP, logging, bean sourcing). This
        # preserves apply-next-roast semantics across a process restart: config
        # edits made after this run started cannot alter its control, scheduling,
        # reference lookup, API prechecks, or safety policy.
        recovery_config = self._build_recovery_config(
            persisted.frozen_config, run_id=persisted.run_id
        )
        recovery_safety = SafetyPolicy(recovery_config.safety)
        self._safety = recovery_safety
        runner = await self._build_runner(
            persisted.run_id,
            persisted.profile,
            config=recovery_config,
            safety=recovery_safety,
            configured_doctrine_enabled=(
                persisted.frozen_config.controller.ambient_fan_doctrine.enabled
            ),
            recovered_history_mutation_lock=self._recovered_history_mutation_lock,
        )
        if runner is None:  # pragma: no cover — guarded above
            return
        self.active_run_id = persisted.run_id
        await runner.recover(
            persisted.profile,
            persisted.agent_phase,
            t0_detected_at_utc=persisted.t0_detected_at_utc,
            ambient_captured=persisted.ambient_captured,
        )
        if self._run_loop:
            self._loop_task = asyncio.create_task(runner.run())

    async def safe_shutdown_heat_off(
        self, *, timeout_seconds: float = 5.0
    ) -> ShutdownHeatOffOutcome:
        """Drive heat off through the safety path on graceful shutdown (#142).

        Called by the live-serve teardown **before** the MCP child is stopped —
        the write must land while the child is still alive. Delegates to
        :meth:`RoastRunner.shutdown_heat_off`, which routes through the
        controller's ``operator_emergency_stop`` (heat→0 + a typed
        ``EMERGENCY_STOP`` evaluation). A no-op in API-only mode or when no live
        run is active.

        Bounded and fail-closed: the heat-off write is wrapped in a short
        :func:`asyncio.wait_for` so a wedged MCP child can never hang shutdown.
        On a timeout or error the write is **retried once** before giving up
        (#177): the first attempt's cancellation propagates out of the
        controller before it transitions to ``FAULTED``, so the run is still in
        an active hot phase and the retry meaningfully re-attempts the write. If
        the retry also fails, a 'shutdown heat-off did NOT confirm' marker is
        persisted to the decision trace (:meth:`RoastRunner.record_shutdown_unconfirmed`)
        so post-roast it is unambiguous the commanded stop went unacknowledged.
        Every failure is logged loudly (the operator must know the stop did not
        confirm and may need the power switch) and swallowed so the rest of
        teardown — including ``mcp.stop`` — still runs.

        Args:
            timeout_seconds: Upper bound on EACH heat-off write attempt before
                shutdown proceeds (default 5 s — generous for one MCP call,
                short enough never to wedge a Ctrl-C). Applied to both the first
                attempt and the single retry, so worst-case bound is ~2×.

        Returns:
            ``DISPATCHED`` only if the heat-off e-stop completed at MCP. If the
            MCP ``emergency_stop`` write fails, ``operator_emergency_stop``
            still emits ``COMMAND_FAILED`` and faults the run, but the first
            attempt remains unconfirmed and the bounded retry is required.
            ``NO_RUNNER`` when no live runner exists, ``NOT_ACTIVE`` for a
            runner already in a hardware-off phase, or ``UNCONFIRMED`` when an
            active-attempt timeout/error could not be confirmed after the retry.
        """
        self.close_human_call_admission(AdmissionCloseReason.APPLICATION_TEARDOWN)
        runner = self.runner
        if runner is None:
            return ShutdownHeatOffOutcome.NO_RUNNER
        if runner.controller_snapshot().phase not in ACTIVE_ROAST_PHASES:
            return ShutdownHeatOffOutcome.NOT_ACTIVE
        # A first bounded attempt may transition the controller to FAULTED
        # before its MCP write is cancelled. The retry below therefore uses the
        # runner's explicit emergency-stop retry path, which remains safety
        # evaluated in every phase instead of being suppressed as inactive.
        try:
            self._admit_shutdown_emergency_stop(runner)
            first_outcome = await asyncio.wait_for(
                runner.shutdown_heat_off(already_admitted=True), timeout=timeout_seconds
            )
            if first_outcome is ShutdownHeatOffOutcome.DISPATCHED:
                return first_outcome
            _log.error(
                "SHUTDOWN heat-off did not confirm — retrying once before giving up; "
                "the roaster may still be commanded hot"
            )
        except TimeoutError:
            _log.error(
                "SHUTDOWN heat-off did not confirm within %.1fs — retrying once before "
                "giving up; the roaster may still be commanded hot",
                timeout_seconds,
            )
        except Exception:  # noqa: BLE001 — fail closed: log loudly, never block teardown
            _log.error(
                "SHUTDOWN heat-off failed — retrying once before giving up; "
                "the roaster may still be commanded hot",
                exc_info=True,
            )
        try:
            self._admit_shutdown_emergency_stop(runner)
            retry_outcome = await asyncio.wait_for(
                runner.retry_shutdown_heat_off(already_admitted=True), timeout=timeout_seconds
            )
            if retry_outcome is ShutdownHeatOffOutcome.DISPATCHED:
                return retry_outcome
            return await self._record_shutdown_heat_off_unconfirmed(runner, reason="unconfirmed")
        except TimeoutError:
            _log.error(
                "SHUTDOWN heat-off did not confirm within %.1fs on retry — the roaster may "
                "still be commanded hot; use the Hottop power switch if needed",
                timeout_seconds,
            )
            return await self._record_shutdown_heat_off_unconfirmed(runner, reason="timeout")
        except Exception:  # noqa: BLE001 — fail closed: log loudly, never block teardown
            _log.error(
                "SHUTDOWN heat-off failed on retry — the roaster may still be commanded "
                "hot; use the Hottop power switch if needed",
                exc_info=True,
            )
            return await self._record_shutdown_heat_off_unconfirmed(runner, reason="error")

    def _admit_shutdown_emergency_stop(self, runner: RoastRunner) -> None:
        """Synchronously fence D212 and reserve one graceful-shutdown e-stop.

        A shutdown command is a real controller emergency write.  Its lease
        admission therefore follows the global e-stop ordering before the
        first await: invalidate any pending D212 close, reserve the runner's
        priority token, then schedule a durable OPEN record only where the
        currently owned run retains the same exact MCP session.  Otherwise the
        scheduled record remains UNKNOWN and Start stays fenced.
        """
        run_id = runner.run_id
        if self.active_run_id != run_id:
            raise RuntimeError("shutdown heat-off runner is no longer current")
        cached = self._fault_lease_cache
        latest_session_id = None if self._roaster is None else self._roaster.latest_fault_session_id
        exact_session_id = latest_session_id
        if cached.run_id == run_id and cached.mcp_session_id is not None:
            # A retained identity for this live run is authoritative only when
            # it still agrees with the runner-owned current session.  A changed
            # session cannot inherit the old lease and must remain UNKNOWN.
            exact_session_id = (
                cached.mcp_session_id if cached.mcp_session_id == latest_session_id else None
            )
        admitted = self._admit_fault_control_lease(
            run_id,
            session_id=exact_session_id,
            use_latest_session=False,
        )
        runner.invalidate_fault_acknowledgement_for_emergency_stop()
        runner.admit_emergency_stop()
        # Scheduling is deliberately last: task creation is a scheduler
        # boundary, and the controller priority reservation above must be
        # visible before SQLite work can yield.
        self._schedule_admitted_fault_control_lease_persistence(admitted)

    async def _record_shutdown_heat_off_unconfirmed(
        self, runner: RoastRunner, *, reason: str
    ) -> ShutdownHeatOffOutcome:
        """Persist the shutdown uncertainty marker and retain a typed failure."""
        await runner.record_shutdown_unconfirmed(command="shutdown_heat_off", reason=reason)
        return ShutdownHeatOffOutcome.UNCONFIRMED

    async def shutdown(self) -> None:
        """Stop the live loop and release the background task (clean teardown /
        agent restart). Idempotent; safe in API-only mode."""
        self.close_human_call_admission(AdmissionCloseReason.APPLICATION_TEARDOWN)
        self._shutdown_started = True
        initialization = self._safety_record_initialization
        if initialization is not None and not initialization[1].done():
            initialization[1].cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await initialization[1]
        retirement = self._stranded_fault_retirement
        if retirement is not None and not retirement[1].done():
            retirement[1].cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await retirement[1]
        closure_end = self._closure_end_task
        if closure_end is not None and not closure_end[1].done():
            try:
                await asyncio.shield(closure_end[1])
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                if current_task is not None and current_task.cancelling():
                    raise
            except Exception:  # noqa: BLE001 - teardown continues with safety fences retained
                _log.exception("closure-only recovered-run end failed during shutdown")
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        detached = self._detached_recovery_loop
        if detached is not None:
            if not detached.task.done():
                detached.task.cancel()
                try:
                    await detached.task
                except asyncio.CancelledError:
                    current_task = asyncio.current_task()
                    if current_task is not None and current_task.cancelling():
                        raise
                except Exception:  # noqa: BLE001 - safe shutdown continues after loop failure
                    _log.exception("detached recovered-run loop failed during shutdown")
            self._finish_detached_recovery_loop(detached)
        expiry_task = self._bean_draft_expiry_task
        self._bean_draft_expiry_task = None
        if expiry_task is not None and not expiry_task.done():
            expiry_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await expiry_task
        executor = self._fault_control_executor
        if executor is not None and not await executor.settle_for_shutdown():
            self._fault_control_audit_shutdown_clean = False
            _log.error("fault-control dispatch or audit tasks did not settle during shutdown")
        invalidations = tuple(self._closure_invalidation_tasks)
        if invalidations:
            await asyncio.gather(*invalidations, return_exceptions=True)
        await self._store.clear_unclaimed_bean_sourcing_drafts(owner_instance_id=self.instance_id)

    async def record_child_stop_unconfirmed(self, *, stop_unconfirmed: bool) -> None:
        """Persist a marker if the MCP child stop went unconfirmed (#177).

        Called by the live-serve teardown **after** ``mcp.stop`` (so the
        clean-teardown verdict is known) and **before** ``store.close`` (so the
        store is still open to write to). When
        ``MCPServerProcess.stop_unconfirmed`` is True, the owner exited
        unexpectedly or teardown did not confirm cleanly. This records that
        uncertainty in the decision trace for post-roast diagnosis. A no-op
        when teardown confirmed cleanly or there is no live runner to key the
        marker to (API-only / never started).

        Observability only — never an auto-resume trigger (a restart still
        enters ``operator_recovery_required``). Fail-closed: delegates to the
        runner's swallow-on-error marker write, so it can never abort teardown.

        Args:
            stop_unconfirmed: ``MCPServerProcess.stop_unconfirmed`` after
                ``mcp.stop`` — whether clean child teardown was unconfirmed.
        """
        if not stop_unconfirmed:
            return
        runner = self.runner
        if runner is None:
            return
        _log.error(
            "MCP child teardown went UNCONFIRMED — recording a trace marker; "
            "a restart will enter operator_recovery_required"
        )
        await runner.record_shutdown_unconfirmed(
            command="mcp_stop", reason="child_stop_unconfirmed"
        )

    async def mark_process_epoch_clean_after_ordered_teardown(self) -> None:
        """Record a clean epoch after the ordered teardown proves it safe.

        This method runs after a clean MCP stop and performs no roaster write.
        Any uncertainty leaves the durable marker unclean for the successor.
        """
        if not self._requires_live_restart_clearance or not self._restart_epoch_initialized:
            return
        if self._human_ownership.lifecycle_blocked:
            return
        if not self._fault_control_audit_shutdown_clean or not self._store.human_storage_quiescent:
            return
        if self._restart_clearance_state is not RestartClearanceState.CLEARED:
            return
        try:
            persisted_gate = await self._store.read_process_restart_clearance(self.instance_id)
            if persisted_gate is not RestartClearanceState.CLEARED:
                return
            active = await self._store.active_run()
            lease = await self._read_fault_lease_fail_closed()
            if active is not None or lease.status is not FaultLeaseStatus.CLOSED:
                return
            if self._store.human_storage_enabled:
                await self._store.close()
            if not await self._store.mark_process_epoch_clean(self.instance_id):
                _log.error("could not durably mark clean process epoch")
        except Exception:  # noqa: BLE001 - uncertainty must remain unclean
            _log.exception("could not verify clean process epoch shutdown")

    async def history(self) -> RoastHistory:
        """The roast history list, newest first (plan §6)."""
        return RoastHistory(runs=await self._store.list_runs())

    def _human_recovery_actions(
        self,
        run_id: str,
        phase: RoastPhase,
        actions: list[OperatorAction],
        lease: FaultControlLease,
    ) -> list[OperatorAction]:
        """Qualify the existing recovery action list for server presentation."""
        if lease.run_id == run_id and lease.status is not FaultLeaseStatus.CLOSED:
            return [OperatorAction.EMERGENCY_STOP]
        context = self._closure_only_context
        if (
            context is not None
            and context.run_id == run_id
            and self._closure_only_binding_is_current(context)
            and lease == context.lease
            and lease.status is FaultLeaseStatus.CLOSED
        ):
            return [OperatorAction.END_RECOVERED_RUN, OperatorAction.EMERGENCY_STOP]
        if (
            self._requires_live_restart_clearance
            and self._restart_clearance_state is not RestartClearanceState.CLEARED
        ):
            return [OperatorAction.EMERGENCY_STOP]
        qualified = _without_recovery_drop(actions)
        if self._guarded_human_drop_allowed(run_id, phase=phase):
            qualified.append(OperatorAction.DROP_BEANS)
        return qualified

    def project_stream_event(self, run_id: str, event: SseEvent) -> SseEvent:
        """Project HUMAN recovery actions when delivering a queued phase frame.

        The original frame keeps only phase-owned actions and its private run
        binding. Delivery cannot grant control based on an old or foreign frame,
        and presentation does not run during the publishing emergency operation.
        """
        if not isinstance(event, _HumanRecoveryPhaseEvent) or event.run_id != run_id:
            return event
        runner = self.runner
        if (
            self.active_run_id != run_id
            or runner is None
            or runner.finalized
            or not runner.owns_human_phase_frame(event.id)
        ):
            return event
        controller = runner.controller_for_human_fault_drop()
        if controller is None or controller.phase is not event.phase:
            # Only HUMAN owns this frame, replaced synchronously with its phase.
            return event  # pragma: no cover
        actions = self._human_recovery_actions(
            run_id,
            event.phase,
            enabled_operator_actions(event.phase),
            self._fault_lease_cache,
        )
        return SseEvent(
            event=event.event,
            data={**event.data, "enabled_actions": [action.value for action in actions]},
            id=event.id,
        )

    def human_protection_projection(self, run_id: str) -> HumanProtectionProjection:
        """Read only the controller state that currently belongs to this run."""
        runner = self.runner
        if (
            self._authority is not ControlAuthority.HUMAN
            or self.active_run_id != run_id
            or runner is None
            or runner.run_id != run_id
        ):
            return HumanProtectionProjection()
        controller = runner.controller_for_human_fault_drop()
        if controller is None or not controller.owns_human_run(run_id):
            return HumanProtectionProjection()
        # Durable closure restricts command admission, but the current runner
        # can still own the same run's physical-intervention disclosure.
        snapshot = controller.snapshot()
        endpoint = snapshot.human_endpoint
        command = snapshot.human_command_disposition
        return HumanProtectionProjection(
            human_history_durability=runner.history_durability(),
            human_endpoint=None if endpoint is None else _HUMAN_ENDPOINT_PROJECTION[endpoint],
            human_command_disposition=None
            if command is None
            else _HUMAN_COMMAND_PROJECTION[command],
            physical_intervention_required=snapshot.physical_intervention_required,
            emergency_fallback_disclosure=snapshot.emergency_fallback_disclosure,
        )

    async def detail(self, run_id: str) -> RoastDetail:
        """Run detail, or 404 (plan §6).

        For the *active* run the response is enriched with the live capture-alive
        ``mic_status`` (#197) projected from the MCP first-crack status — the
        store has no persisted mic status (it is transient), so historical runs
        carry ``None``. A pure read-only projection, mirroring the
        ``enabled_actions`` server-derived precedent (D25).

        HUMAN disclosure comes from the current runner after the store reads.
        This endpoint still awaits ``read_run`` before returning any detail.
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        lease = await self._read_fault_lease_fail_closed()
        # Only a live (not-yet-completed) run is enriched. ``active_run_id`` is
        # set on start/recovery and not cleared at finalize, so a just-completed
        # run can still match the active pointer with ``raw_state.last_state``
        # populated; the persisted ``completed_at_utc`` is the authoritative
        # "this run is history" signal and history carries ``None`` (#200/Codex).
        if detail.completed_at_utc is None:
            mic_status = self._live_mic_status(run_id)
            if mic_status is not None:
                detail = detail.model_copy(update={"mic_status": mic_status})
            if self._requires_live_restart_clearance:
                await self._ensure_restart_epoch()
                if self._restart_clearance_state is not RestartClearanceState.CLEARED:
                    # This is the current server admission projection. A
                    # recovered row can retain phase-derived actions from the
                    # prior process, but D213 admits only an e-stop until a
                    # fresh clearance exists.
                    detail = detail.model_copy(
                        update={"enabled_actions": [OperatorAction.EMERGENCY_STOP]}
                    )
                context = self._closure_only_context
                if (
                    context is not None
                    and context.run_id == run_id
                    and self._closure_only_binding_is_current(context)
                    and lease == context.lease
                    and lease.status is FaultLeaseStatus.CLOSED
                ):
                    detail = detail.model_copy(
                        update={
                            "enabled_actions": [
                                OperatorAction.END_RECOVERED_RUN,
                                OperatorAction.EMERGENCY_STOP,
                            ]
                        }
                    )
        if lease.run_id == run_id:
            if lease.status in (FaultLeaseStatus.OPEN, FaultLeaseStatus.UNKNOWN):
                # A process clearance proves its own narrow physical check; it
                # does not reopen controls while this run retains an OPEN or
                # UNKNOWN fault lease. Keep the top-level server projection in
                # step with both submit paths and the dedicated fault panel.
                detail = detail.model_copy(
                    update={"enabled_actions": [OperatorAction.EMERGENCY_STOP]}
                )
            detail = detail.model_copy(
                update={"fault_controls": await self._fault_controls_projection(lease)}
            )
        if (
            self._authority is ControlAuthority.HUMAN
            and detail.completed_at_utc is None
            and detail.agent_phase in _HUMAN_RECOVERY_PHASES
        ):
            actions = self._human_recovery_actions(
                run_id, detail.agent_phase, detail.enabled_actions, lease
            )
            detail = detail.model_copy(update={"enabled_actions": actions})
        # The last storage await may have allowed a different runner to take
        # ownership. Bind this transient disclosure only when returning it.
        return detail.model_copy(update=self.human_protection_projection(run_id).model_dump())

    async def _preempt_bean_drafts_for_roast_start(self) -> None:
        """Cancel idle-admitted bean drafts before a roast is persisted."""
        operations = tuple(
            operation
            for operation in self._bean_draft_operations.values()
            if not operation.task.done()
        )
        for operation in operations:
            operation.preempted_by_start = True
            operation.task.cancel()
        if not operations:
            return

        _, pending = await asyncio.wait(
            tuple(operation.task for operation in operations),
            timeout=_BEAN_DRAFT_CANCELLATION_GRACE_SECONDS,
        )
        if pending:
            _log.error(
                "roast start proceeding after %.3gs bean-draft cancellation grace "
                "with %d local task(s) still pending; cancellation is best-effort "
                "for remote provider work",
                _BEAN_DRAFT_CANCELLATION_GRACE_SECONDS,
                len(pending),
            )

    def _live_mic_status(self, run_id: str) -> MicStatus | None:
        """The active run's live capture-alive mic status, or ``None`` (#197).

        ``None`` for any non-active run, when no roaster/raw-state source is
        wired (API-only mode), or before the first MCP read. Read-only — never
        a write or a safety evaluation. The caller additionally suppresses this
        for completed runs (``completed_at_utc``), since the active pointer is
        not cleared at finalize."""
        if run_id != self.active_run_id or self._raw_state is None:
            return None
        state = self._raw_state.last_state
        if state is None:
            return None
        return project_mic_status(state.first_crack_status)

    async def telemetry(self, run_id: str, *, downsample: int) -> TelemetrySeries:
        """The downsampled telemetry series for a run, or 404 (plan §6)."""
        if await self._store.read_run(run_id) is None:
            raise RoastRunNotFoundError(run_id)
        points = await self._store.read_telemetry_points(run_id, downsample=downsample)
        return TelemetrySeries(
            run_id=run_id,
            downsample=downsample,
            point_count=len(points),
            points=points,
        )

    async def timeline(self, run_id: str) -> RoastTimeline:
        """The decision-trace timeline for a run, or 404 (plan §6)."""
        if await self._store.read_run(run_id) is None:
            raise RoastRunNotFoundError(run_id)
        return await self._store.read_timeline(run_id)

    async def log_manifest(self, run_id: str) -> LogManifest:
        """The export-log manifest for a run.

        404 when the run is unknown *or* has no export manifest yet (the
        export runs at roast completion via the MCP client; an in-progress or
        never-exported run carries none).
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.export_manifest is None:
            raise RoastRunNotFoundError(f"run {run_id} has no export manifest")
        return detail.export_manifest

    async def log_artifact_path(self, run_id: str, artifact: LogArtifactName) -> Path:
        """Resolve a downloadable export artifact to its on-disk path, or 404.

        404 covers every missing case: unknown run, no manifest, the export
        not marked ``ready``, or the file absent on disk — the API never
        streams a half-written or stale export.
        """
        manifest = await self.log_manifest(run_id)
        paths: dict[str, str] = {
            "jsonl": manifest.jsonl_path,
            "csv": manifest.csv_path,
            "summary": manifest.summary_path,
        }
        if artifact not in paths:
            raise RoastRunNotFoundError(f"unknown log artifact {artifact!r}")
        if not manifest.ready:
            raise RoastRunNotFoundError(f"run {run_id} export is not ready")
        path = Path(paths[artifact])
        if not path.is_file():
            raise RoastRunNotFoundError(f"run {run_id} {artifact} file is not available")
        return path

    async def rate(self, run_id: str, rating: OperatorRatingRequest) -> RoastDetail:
        """Record the operator self-rating, or 404/409 (plan §6).

        404 when the run is unknown; 409 when it is still in progress — a
        rating is one of the explicit immutability exceptions the store allows
        only on completed runs, so the API surfaces the in-progress case as a
        conflict rather than letting the store's RuntimeError escape as a 500.
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is None:
            raise RoastRunConflictError(
                f"run {run_id} is still in progress; rate it after completion"
            )
        await self._store.set_operator_rating(
            run_id, rating=rating.stars, notes=rating.notes_edit()
        )
        rated = await self._store.read_run(run_id)
        if rated is None:  # pragma: no cover — immutable once completed
            raise RuntimeError(f"read_run returned None for rated run {run_id}")
        return rated

    async def set_roasted_weight(self, run_id: str, request: RoastedWeightRequest) -> RoastDetail:
        """Record the operator-entered roasted-out weight (#388), or 404/409.

        Mirrors :meth:`rate`: 404 when the run is unknown; 409 when it is still in
        progress — the roasted weight is a completed-run immutability exception
        (entered post-weighing), so the in-progress case surfaces as a conflict
        rather than letting the store's RuntimeError escape as a 500. A roasted
        weight above the EFFECTIVE charge weight is physically impossible (a
        tare/scale error) and is rejected as a 409 too, rather than persisted as
        a row whose derived loss reads as null/"unweighed". The response carries
        the derived ``weight_loss_percent``.

        The bound is against ``corrected_charge_grams`` when present, else the
        frozen ``profile.bean_weight_grams`` (#520 safety review): bounding only
        against the frozen weight would let a charge correction BELOW the
        roasted weight slip through if it landed first (correct charge to 200g
        on an un-weighed run, then weigh 210g — 210 > the frozen 250g default
        passes, but 210 > the effective 200g charge is impossible) — the same
        physical-impossibility guard :meth:`set_charge_weight` enforces in the
        other direction, now symmetric regardless of which correction is
        entered first.

        This pre-check reads ``detail`` and then writes moments later — a
        concurrent :meth:`set_charge_weight` landing in between could move the
        effective charge out from under it. The store's own UPDATE carries
        the identical bound in its ``WHERE`` clause (#520 round-2 P3), so a
        :class:`~roastpilot_agent.store.PhysicallyImpossibleWeightError` from
        that atomic check is the real backstop; this pre-check exists only to
        give the common (non-racing) case a precise 409 message instead of
        the store's generic one.
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is None:
            raise RoastRunConflictError(
                f"run {run_id} is still in progress; record its weight after completion"
            )
        effective_charge_grams = detail.corrected_charge_grams or detail.profile.bean_weight_grams
        if request.roasted_weight_grams > effective_charge_grams:
            raise RoastRunConflictError(
                f"roasted weight {request.roasted_weight_grams} g exceeds the charge "
                f"weight {effective_charge_grams} g (physically impossible)"
            )
        try:
            await self._store.set_roasted_weight(
                run_id, roasted_weight_grams=request.roasted_weight_grams
            )
        except PhysicallyImpossibleWeightError as exc:
            raise RoastRunConflictError(
                f"roasted weight {request.roasted_weight_grams} g exceeds run {run_id}'s "
                f"current charge weight (physically impossible)"
            ) from exc
        weighed = await self._store.read_run(run_id)
        if weighed is None:  # pragma: no cover — immutable once completed
            raise RuntimeError(f"read_run returned None for weighed run {run_id}")
        return weighed

    async def set_charge_weight(self, run_id: str, request: ChargeWeightRequest) -> RoastDetail:
        """Record an operator CHARGE-weight correction (#520), or 404/409.

        Mirrors :meth:`set_roasted_weight`: 404 when the run is unknown; 409
        when it is still in progress — the same completed-run immutability
        exception lifecycle. The frozen ``profile.bean_weight_grams`` is NEVER
        mutated (it is what the controller/advisor actually ran with); the
        corrected value lands in the separate ``corrected_charge_grams``
        column and drives ``weight_loss_percent`` in its place.

        A corrected charge BELOW the roasted-out weight is physically
        impossible (the beans cannot weigh more roasted than they weighed
        green) and is rejected as a 409, mirroring
        :meth:`set_roasted_weight`'s own bound in the other direction. When no
        roasted weight has been entered yet there is nothing to bound
        against, so any positive correction is accepted (the model's own
        ``gt=0`` already guards non-positive input).

        Records an audit event (``operator_actions``, action
        ``"charge_weight_correction"``) with the before/after values — the
        existing free-form ``operator_actions.action`` text column, not a new
        ``RoastEventKind`` member (no D15/enum-CHECK-rebuild surface for a
        one-off audit record).

        Like :meth:`set_roasted_weight`, this pre-check reads ``detail`` and
        writes moments later — a concurrent :meth:`set_roasted_weight` landing
        in between could move ``roasted_weight_grams`` out from under it. The
        store's own UPDATE carries the identical bound in its ``WHERE``
        clause (#520 round-2 P3) as the real, atomic backstop.
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is None:
            raise RoastRunConflictError(
                f"run {run_id} is still in progress; correct its charge weight after completion"
            )
        if (
            detail.roasted_weight_grams is not None
            and request.corrected_charge_grams < detail.roasted_weight_grams
        ):
            raise RoastRunConflictError(
                f"corrected charge weight {request.corrected_charge_grams} g is below the "
                f"roasted-out weight {detail.roasted_weight_grams} g (physically impossible)"
            )
        previous_charge = detail.corrected_charge_grams or detail.profile.bean_weight_grams
        try:
            await self._store.set_corrected_charge(
                run_id, corrected_charge_grams=request.corrected_charge_grams
            )
        except PhysicallyImpossibleWeightError as exc:
            raise RoastRunConflictError(
                f"corrected charge weight {request.corrected_charge_grams} g is below run "
                f"{run_id}'s current roasted-out weight (physically impossible)"
            ) from exc
        await self._store.record_operator_action(
            action="charge_weight_correction",
            run_id=run_id,
            payload={
                "previous_charge_grams": previous_charge,
                "corrected_charge_grams": request.corrected_charge_grams,
            },
            result="accepted",
        )
        corrected = await self._store.read_run(run_id)
        if corrected is None:  # pragma: no cover — immutable once completed
            raise RuntimeError(f"read_run returned None for corrected run {run_id}")
        return corrected

    async def discard_roast(self, run_id: str) -> RoastDetail:
        """Soft-exclude a completed roast as bad-data (#582), or 404/409.

        Mirrors :meth:`rate`: 404 when the run is unknown; 409 when it is
        still in progress — the exclude flag is a completed-run immutability
        exception (a discard-worthy data problem is only knowable once the
        roast has run its course), so the in-progress case surfaces as a
        conflict rather than letting the store's ``RuntimeError`` escape as a
        500. Idempotent: discarding an already-discarded run is a no-op 200,
        not an error (the SPA can call it without first checking state).
        Nothing is deleted — the run row, telemetry, events, and any exported
        audio are untouched; the run simply drops out of
        :meth:`history` / corpus retrieval until :meth:`restore_roast`.
        """
        return await self._set_excluded(run_id, excluded=True)

    async def restore_roast(self, run_id: str) -> RoastDetail:
        """Reverse a discard (#582), or 404/409. See :meth:`discard_roast`."""
        return await self._set_excluded(run_id, excluded=False)

    async def _set_excluded(self, run_id: str, *, excluded: bool) -> RoastDetail:
        """Shared discard/restore body (#582) — the store write + 404/409 mapping
        both :meth:`discard_roast` and :meth:`restore_roast` share."""
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is None:
            verb = "discard" if excluded else "restore"
            raise RoastRunConflictError(
                f"run {run_id} is still in progress; {verb} it after completion"
            )
        await self._store.set_run_excluded(run_id, excluded=excluded)
        updated = await self._store.read_run(run_id)
        if updated is None:  # pragma: no cover — immutable once completed
            raise RuntimeError(f"read_run returned None for updated run {run_id}")
        return updated

    #: Floor on the guard (c) telemetry-recency window (#525), regardless of
    #: the configured ``telemetry_log_interval_seconds``. Scaled UP by
    #: ``_stale_session_recency_window_seconds`` for a longer interval, never
    #: down — a short/default interval still gets a comfortable multi-tick
    #: margin, and a misconfigured LONG interval cannot quietly shrink the
    #: safety margin below this floor.
    STALE_SESSION_RECENCY_FLOOR_SECONDS = 20.0

    def _stale_session_recency_window_seconds(self) -> float:
        """The guard (c) telemetry-recency window: 4 ticks of margin at the
        configured logging cadence, floored at
        :attr:`STALE_SESSION_RECENCY_FLOOR_SECONDS` (#525)."""
        return max(
            self.STALE_SESSION_RECENCY_FLOOR_SECONDS,
            4.0 * self._config.controller.telemetry_log_interval_seconds,
        )

    async def clear_stale_session(
        self, run_id: str, request: ClearStaleSessionRequest
    ) -> ClearStaleSessionResult:
        """Finalise a stranded STALE run (#525), or 404/409.

        A "stale session" is a run row this process does not recognise as its
        own tracked active/recovering run (guard (a)) — the FE's own
        detection is a history row with ``outcome: null`` that the current
        ``/health`` snapshot's ``active_run_id`` does not match (the 12 Jul
        impostor-listener incident signature, ``docs/recent-fixes.md``). This
        is an END/FINALISE action only — never drop, never cool — and issues
        **zero MCP writes**: by the time guard (a) passes, this process's
        controller/MCP session is provably not attached to the row, so there
        is no safety box or live loop for THIS row to command through here.

        **Why no own-process MCP-idle check (#525's original "MCP-state
        gate" ask, safety-reviewer PASS-WITH-CONDITIONS, Condition 2):**
        ``health()``/``store.active_run()`` read the newest UNFINALISED run
        DB-wide, not any one process's in-memory pointer — so a genuinely
        different, live process's run can look "stale" from here even though
        it is being actively driven elsewhere. An own-process
        ``mcp_child_status()`` read cannot observe THAT process's roaster —
        it would be a no-op (this process's MCP child is unrelated to the
        stale row) or actively misleading (reading idle here proves nothing
        about who else might be driving the row). The honest, generalised
        gate is shared DURABLE state: guard (c), a telemetry-recency check
        (:meth:`~roastpilot_agent.store.RoastStore.finalize_orphaned_run`) —
        a live roast persists a telemetry row every controller tick
        (confirmed: the very first tick of a run always writes, throttled
        only by ``telemetry_log_interval_seconds``, never by phase), so any
        row inside the recency window is durable, cross-process proof that
        SOME process is actively ticking this run right now. "Fail closed on
        unknown hardware state" is satisfied by refusing anything with recent
        write evidence; genuine physical verification (is the roaster
        actually hot) is left to the operator, exactly as the existing
        stale-session UI copy already says ("if the roaster is hot, don't
        start a new one... verify the hardware directly").

        Guards, all evaluated atomically against the CURRENT row (never a
        value read moments earlier):
        (a) ``run_id != self.active_run_id`` — this process's own tracked
            run (live OR ``operator_recovery_required``) can NEVER be
            cleared through this action; that path stays in the recovery
            flow. Checked here, before any store write.
        (b) ``completed_at_utc IS NULL`` — the store's own WHERE clause; a
            race with a concurrent finalize is a clean 409, never a silent
            no-op.
        (c) No telemetry within the recency window — the store's own
            ``NOT EXISTS`` subquery; a run some process is actively driving
            is refused with a distinct message, never "already finalized".

        Every outcome — success AND every rejection — is recorded as an
        ``operator_actions`` audit row (#525 requirement 4): a rejected clear
        attempt against what turns out to be a live/recovering run is itself
        a forensically significant event, not a silent 409.

        Args:
            run_id: The stale run to finalise.
            request: The operator's required ``reason`` for the audit trail.

        Returns:
            The finalised run's id, outcome (always ``"aborted"``), and the
            stamped ``completed_at_utc``.

        Raises:
            RoastRunNotFoundError: No run matches ``run_id`` (404) — still
                audited (``operator_actions`` with ``run_id=None``, the
                attempted id in the payload) per requirement 4: every
                rejection is recorded, not just the ones with a real row.
            RoastRunConflictError: One of: this IS the process's tracked
                active/recovering run (guard (a)); the run was already
                finalised (guard (b) race); the run shows recent telemetry —
                some process is actively driving it (guard (c)) (409).
        """

        async def _reject(message: str, *, run_id_for_audit: str | None = run_id) -> None:
            await self._store.record_operator_action(
                action="clear_stale_session",
                run_id=run_id_for_audit,
                payload={
                    "reason": request.reason,
                    "rejection": message,
                    "requested_run_id": run_id,
                },
                result="rejected",
            )

        detail = await self._store.read_run(run_id)
        if detail is None:
            # #525 requirement 4 / PR #548 round-2 P3: an unknown run_id has
            # no FK-valid row to attach the audit to (operator_actions.run_id
            # is `REFERENCES roast_runs(id)` and foreign_keys=ON — passing
            # the bogus id directly would raise an IntegrityError, not
            # record anything). Record with run_id=None (the existing
            # nullable-run_id lifecycle other pre-run actions like
            # emergency_stop already use) and the ATTEMPTED id in the
            # payload, so a 404 clear attempt is still forensically visible
            # — every rejection is audited, not just the ones with a real row.
            message = f"run {run_id} is unknown"
            await _reject(message, run_id_for_audit=None)
            raise RoastRunNotFoundError(run_id)
        if run_id == self.active_run_id:
            message = (
                f"run {run_id} is this process's tracked active/recovering run; "
                "use the recovery or emergency-stop actions instead"
            )
            await _reject(message)
            raise RoastRunConflictError(message)
        try:
            await self._store.finalize_orphaned_run(
                run_id, recency_window_seconds=self._stale_session_recency_window_seconds()
            )
        except RunActivelyDrivenError as exc:
            message = (
                f"run {run_id} appears to be actively driven (recent telemetry) — "
                "verify the hardware / use emergency stop; do not clear"
            )
            await _reject(message)
            raise RoastRunConflictError(message) from exc
        except RuntimeError as exc:
            message = f"run {run_id} is already finalized"
            await _reject(message)
            raise RoastRunConflictError(message) from exc
        await self._store.record_operator_action(
            action="clear_stale_session",
            run_id=run_id,
            payload={"reason": request.reason, "agent_phase_at_clear": detail.agent_phase.value},
            result="accepted",
        )
        cleared = await self._store.read_run(run_id)
        if cleared is None:  # pragma: no cover — immutable once completed
            raise RuntimeError(f"read_run returned None for cleared run {run_id}")
        if cleared.completed_at_utc is None:  # pragma: no cover — just stamped above
            raise RuntimeError(f"cleared run {run_id} has no completed_at_utc")
        return ClearStaleSessionResult(
            run_id=run_id,
            outcome="aborted",
            completed_at_utc=cleared.completed_at_utc,
        )

    async def add_tasting(self, run_id: str, request: TastingEntryRequest) -> TastingList:
        """Record one tasting entry (#522, D91), or 404/409.

        Mirrors :meth:`rate`: 404 when the run is unknown; 409 when it is still
        in progress — a tasting is the same completed-only lifecycle as the
        rating/roasted-weight, so the in-progress case surfaces as a conflict
        rather than a 500. Unlike :meth:`rate`, this ALWAYS appends a new row
        (multiple tastings per run is the point — a revisit tasting is an
        additional entry, never an overwrite), so the response is the full
        updated :class:`TastingList`, not a single entry.

        A ``tasted_at_utc`` earlier than the run's ``completed_at_utc`` is
        physically impossible (the beans cannot be tasted before the roast
        that produced them finished) and would yield a NEGATIVE degassing
        offset — a nonsense corpus label — so it is rejected as a 409 too,
        the same class of guard as :meth:`set_roasted_weight`'s
        roasted-exceeds-charge check. Exactly-at-completion is accepted (a
        tasting timestamped the instant cooling ended is not impossible, just
        unusual, and the >= bound keeps the check simple and symmetric with
        the rest of the completed-run comparisons in this module).

        The comparison is truncated to MINUTE precision (#522 round 4): the
        FE's ``datetime-local`` picker cannot express seconds, so an honest
        "tasted at the completion minute" entry would otherwise 409 against
        ``completed_at_utc``'s own seconds component (e.g. completion at
        ``:45`` seconds, the operator picks that same minute — a real,
        non-impossible entry the seconds-precision compare would wrongly
        reject). Same-minute reads as simultaneous at the input's resolution;
        the guard still catches any offset a human could actually express.

        A same-truncated-minute value that is nonetheless raw-earlier than
        ``completed_at_utc`` (#522 round 5 — the above example: input ``:00``
        against a ``:45`` completion) is CLAMPED to ``completed_at_utc``
        before storage, not stored as given: storing the raw sub-minute-early
        value would compute a small NEGATIVE ``degassing_offset_hours`` in the
        corpus export — exactly the garbage this whole guard chain exists to
        prevent, just shrunk to sub-minute scale. "Same minute" means "at
        completion," so it is stored as at completion.
        """
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is None:
            raise RoastRunConflictError(
                f"run {run_id} is still in progress; taste it after completion"
            )
        tasted_at_utc = request.tasted_at_utc
        if tasted_at_utc is not None:
            if _before_the_minute(tasted_at_utc, detail.completed_at_utc):
                raise RoastRunConflictError(
                    f"tasted_at_utc {tasted_at_utc} is before the run completed "
                    f"at {detail.completed_at_utc} (physically impossible)"
                )
            if tasted_at_utc < detail.completed_at_utc:
                # Admitted only by the minute truncation above: raw-earlier,
                # same minute. Clamp to completed_at_utc so the stored value
                # (and the derived degassing offset) is never negative.
                tasted_at_utc = detail.completed_at_utc
        await self._store.add_tasting(
            run_id,
            stars=request.stars,
            notes=request.notes,
            tasted_at_utc=tasted_at_utc,
            brew_method=request.brew_method,
            grind_note=request.grind_note,
            attributes=request.attributes,
            defects=request.defects,
        )
        return await self.list_tastings(run_id)

    async def list_tastings(self, run_id: str) -> TastingList:
        """The run's tasting entries, oldest first (#522), or 404 when unknown."""
        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        return TastingList(run_id=run_id, tastings=await self._store.list_tastings(run_id))

    async def submit_operator_action(
        self, run_id: str, request: OperatorActionRequest
    ) -> OperatorActionResult:
        """Queue an operator action through safety policy (plan §6).

        The pipeline is: validate the action against the run's current phase
        via the existing command×phase matrix, record an ``operator_actions``
        row with the outcome, and — when accepted — place the action on the
        controller queue. The controller drains the queue each tick and runs
        the *full* safety policy again before any MCP write (E9): this method
        never writes hardware and never bypasses or reimplements safety. The
        phase pre-check exists only so the operator gets immediate feedback
        (e.g. a drop requested during preheating is rejected now, not silently
        held). 404s an unknown run id.

        Control actions with no MCP write (``pause_advisory`` /
        ``resume_advisory`` / ``acknowledge_recovery``) skip the matrix check and
        are accepted for the controller to interpret on drain.
        ``acknowledge_fault`` is accepted only while the persisted run is
        ``faulted`` so a stale queued request cannot be retained for a future
        fault cycle.

        A faulted-but-unacknowledged run (#206) is NOT terminal here — its
        ``completed_at_utc`` is null until the operator acknowledges it — so it is
        NOT 410'd and correctly accepts ``stop_cooling`` / ``start_cooling`` /
        ``emergency_stop`` / ``acknowledge_fault`` so a fault never strands a
        physically-running machine.
        """
        if request.action is OperatorAction.END_RECOVERED_RUN:
            raise RoastRunConflictError(
                "end_recovered_run is available only through the recovered-run end path"
            )
        if request.action is OperatorAction.INITIALIZE_SAFETY_RECORD:
            raise RoastRunConflictError(
                "initialize_safety_record is available only through the safety-record path"
            )
        if request.action is OperatorAction.RETIRE_STRANDED_FAULT:
            raise RoastRunConflictError(
                "retire_stranded_fault is available only through the stranded-fault retirement path"
            )
        if request.action is OperatorAction.EMERGENCY_STOP:
            if self._revoke_unpublished_start_for_emergency_stop(run_id):
                # The exact row is already visible, but this process has not
                # published a controller or session. Revoke first, then audit
                # the accepted cancellation without leasing or queueing an
                # unconfirmable hardware stop.
                await self._record_admitted_action_outcome(run_id, request, "accepted")
                return OperatorActionResult(
                    action=request.action,
                    result="accepted",
                    reason="emergency_stop accepted: pending roast start was revoked",
                    queued=False,
                )
            runner = self.runner
            if self.active_run_id == run_id:
                if runner is not None and not getattr(runner, "finalized", False):
                    return await self._submit_live_emergency_stop(run_id, request)
                # A finalised (or absent) runner owns no further controller
                # dispatches. A current exact-session lease remains actionable
                # only through the terminal executor, including repeat e-stops.
                terminal = await self._submit_fault_controls_emergency_stop(expected_run_id=run_id)
                result: Literal["accepted", "rejected", "failed"] = (
                    "accepted" if terminal.result == "confirmed" else "failed"
                )
                await self._record_admitted_action_outcome(run_id, request, result)
                return OperatorActionResult(
                    action=request.action,
                    result=result,
                    reason=terminal.reason,
                    queued=False,
                )
        if self._fault_acknowledgement_gate.fault_finalization_started:
            raise RoastRunConflictError("fault finalization is closing the current lease")

        if (
            self._requires_live_restart_clearance
            and request.action is not OperatorAction.EMERGENCY_STOP
        ):
            await self._ensure_restart_epoch()
            if self._restart_clearance_state is not RestartClearanceState.CLEARED:
                raise RoastRunConflictError(
                    "restart clearance is required before routine operator actions"
                )

        # Establish the current persisted phase before an OPEN lease can select
        # the terminal executor.  A synthetic/stale lease must never convert a
        # live non-faulted controller action into a historical fault write.
        admission_detail = await self._store.read_run(run_id)
        if admission_detail is None:
            raise RoastRunNotFoundError(run_id)
        if admission_detail.completed_at_utc is not None:
            raise RoastRunGoneError(
                f"run {run_id} is {admission_detail.outcome or 'terminal'}; operator actions "
                "are no longer accepted"
            )

        # A current lease is an ownership boundary, rather than a phase hint.
        # Do not let generic per-run actions queue behind an OPEN/UNKNOWN
        # lease: only the exact-session terminal executor may actuate an OPEN
        # lease, and an UNKNOWN lease admits only a software e-stop attempt.
        lease = await self._read_fault_lease_fail_closed()
        live_d212_continuation = False
        if lease.run_id == run_id and lease.status in (
            FaultLeaseStatus.OPEN,
            FaultLeaseStatus.UNKNOWN,
        ):
            if (
                lease.status is FaultLeaseStatus.OPEN
                and admission_detail.agent_phase is not RoastPhase.FAULTED
                and request.action is not OperatorAction.EMERGENCY_STOP
            ):
                result: Literal["accepted", "rejected", "failed"] = "rejected"
                await self._store.record_operator_action(
                    action=request.action.value,
                    result=result,
                    run_id=run_id,
                    payload=request.payload,
                )
                return OperatorActionResult(
                    action=request.action,
                    result=result,
                    reason=(
                        "current active run is not faulted; terminal fault controls are unavailable"
                    ),
                    queued=False,
                )
            guarded = await self._submit_open_fault_lease_action(run_id, request, lease=lease)
            if isinstance(guarded, OperatorActionResult):
                return guarded
            if guarded is _OpenFaultLeaseActionRoute.LIVE_D212:
                live_d212_continuation = True
            else:
                result: Literal["accepted", "rejected", "failed"] = "rejected"
                reason = (
                    "fault lease is unresolved; only emergency stop remains available"
                    if lease.status is FaultLeaseStatus.UNKNOWN
                    else "current fault lease requires an exact-session fault control"
                )
                await self._store.record_operator_action(
                    action=request.action.value,
                    result=result,
                    run_id=run_id,
                    payload=request.payload,
                )
                return OperatorActionResult(
                    action=request.action, result=result, reason=reason, queued=False
                )

        detail = await self._store.read_run(run_id)
        if detail is None:
            raise RoastRunNotFoundError(run_id)
        if detail.completed_at_utc is not None:
            # Terminal run (completed/aborted/faulted): no live loop drains its
            # queue and no hot hardware to act on — the action is gone (410).
            raise RoastRunGoneError(
                f"run {run_id} is {detail.outcome or 'terminal'}; operator actions "
                f"are no longer accepted"
            )

        if live_d212_continuation:
            # ``read_run`` yielded after the OPEN-lease admission check. An
            # e-stop may have advanced the cache in that interval, so make the
            # final no-await check immediately before normal queue admission.
            # The runner repeats the generation check at its controller dispatch
            # boundary before its policy-evaluated safe-zero sequence.
            current_lease = self._fault_lease_cache
            if (
                current_lease.status is not FaultLeaseStatus.OPEN
                or current_lease.generation != lease.generation
                or current_lease.run_id != lease.run_id
                or current_lease.mcp_session_id != lease.mcp_session_id
            ):
                result = "rejected"
                reason = (
                    "stop_cooling_and_acknowledge requires the current exact-session fault lease"
                )
                await self._store.record_operator_action(
                    action=request.action.value,
                    result=result,
                    run_id=run_id,
                    payload=request.payload,
                )
                return OperatorActionResult(
                    action=request.action, result=result, reason=reason, queued=False
                )

        command = _ACTION_COMMAND.get(request.action)
        if request.action in (
            OperatorAction.ACKNOWLEDGE_FAULT,
            OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE,
        ):
            confirmed = (request.payload or {}).get("confirmation") is True
            if request.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE and not confirmed:
                result = "rejected"
                reason = "stop_cooling_and_acknowledge requires explicit confirmation"
            elif detail.agent_phase is RoastPhase.FAULTED:
                result: Literal["accepted", "rejected", "failed"] = "accepted"
                reason = f"{request.action.value} accepted: queued for the controller"
            else:
                result = "rejected"
                reason = f"{request.action.value} requires a faulted run"
        elif command is None:
            result = "accepted"
            reason = f"{request.action.value} accepted: queued for the controller"
        elif (
            self._authority is ControlAuthority.HUMAN
            and request.action is OperatorAction.DROP_BEANS
            and detail.agent_phase in (RoastPhase.OPERATOR_RECOVERY_REQUIRED, RoastPhase.FAULTED)
        ):
            if self._guarded_human_drop_allowed(run_id):
                result = "accepted"
                reason = "recovery drop accepted: queued for the controller"
            else:
                result = "rejected"
                reason = (
                    "software drop unavailable; physical intervention or reconciliation required"
                )
        else:
            evaluation = self._safety.evaluate_command_phase(
                command=command, phase=detail.agent_phase
            )
            if evaluation.verdict is SafetyVerdict.ALLOW:
                result = "accepted"
                reason = f"{request.action.value} accepted in phase {detail.agent_phase.value}"
            else:
                result = "rejected"
                reason = evaluation.reason

        queued = False
        queued_runner: RoastRunner | None = None
        if result == "accepted":
            # No await occurs from this final check through enqueue + epoch
            # increment, so a fault finalization cannot race an accepted e-stop
            # into a queue that will no longer drain.
            try:
                if request.action is OperatorAction.EMERGENCY_STOP:
                    # No local live runner owns this historical/API-only row.
                    # Preserve the ordinary queue contract; current live and
                    # terminal routes returned above have already synchronously
                    # reserved their own controller or exact-session path.
                    pass
                if result != "accepted":
                    raise asyncio.QueueFull
                self.operator_queue.put_nowait(
                    QueuedOperatorAction(
                        run_id=run_id, action=request.action, payload=request.payload
                    )
                )
                queued = True
                queued_runner = self.runner
            except asyncio.QueueFull:
                # Backstop bound hit (pathological spam). Report failed rather
                # than 500 or silently drop — the operator sees the action did
                # not take. The stored row reflects the final outcome (below).
                if result == "accepted":
                    result = "failed"
                    reason = "operator action queue is full; action not accepted"

        if queued:
            await self._record_admitted_action_outcome(
                run_id, request, result, queued_runner=queued_runner
            )
        else:
            await self._store.record_operator_action(
                action=request.action.value,
                result=result,
                run_id=run_id,
                payload=request.payload,
            )
        return OperatorActionResult(
            action=request.action, result=result, reason=reason, queued=queued
        )

    async def _submit_live_emergency_stop(
        self, run_id: str, request: OperatorActionRequest
    ) -> OperatorActionResult:
        """Admit a per-run e-stop without waiting on the routine queue or SQLite."""
        was_finalizing = self._fault_acknowledgement_gate.fault_finalization_started
        # Admission is deliberately first: an e-stop must invalidate a pending
        # Start reservation even when its audit persistence later fails.
        admitted = self._admit_fault_control_lease(run_id)
        runner = self.runner
        dispatched = False
        confirmed = False
        if (
            runner is not None
            and self.active_run_id == run_id
            and getattr(runner, "run_id", run_id) == run_id
        ):
            # This must precede task creation: a routine writer already waiting
            # on the shared arbiter must see the priority admission before the
            # scheduler gets a chance to run either task.
            runner.invalidate_fault_acknowledgement_for_emergency_stop()
            runner.admit_emergency_stop()
            emergency_generation = self._command_arbiter.generation
            lease_audit = self._schedule_admitted_fault_control_lease_persistence(admitted)
            if was_finalizing and self._live_estop_bypasses_terminal_writer(runner):
                runner.consume_admitted_emergency_stop_for_exact_dispatch()
                session_id = admitted.mcp_session_id
                executor = self._fault_control_executor
                if executor is None or session_id is None:
                    await self._command_arbiter.cancel_emergency_stop_admission()
                    runner.rearm_emergency_stop_fail_safe()
                else:
                    dispatch = asyncio.create_task(
                        self._execute_terminal_emergency_stop(
                            executor=executor,
                            session_id=session_id,
                            admitted_generation=admitted.generation,
                            emergency_generation=emergency_generation,
                            live_runner=runner,
                            priority=True,
                        )
                    )
                    self._track_emergency_stop_dispatch(dispatch)
                    try:
                        confirmed = await asyncio.shield(dispatch)
                    except asyncio.CancelledError:
                        dispatch.add_done_callback(self._log_cancelled_terminal_estop_dispatch)
                        raise
            else:
                dispatch = asyncio.create_task(
                    self._dispatch_admitted_live_emergency_stop(
                        run_id=run_id,
                        item=QueuedOperatorAction(
                            run_id=run_id, action=request.action, payload=request.payload
                        ),
                        lease=admitted,
                        emergency_generation=emergency_generation,
                    )
                )
                self._track_emergency_stop_dispatch(dispatch)
                # An HTTP disconnect only cancels this waiter. The admitted stop
                # remains controller-owned until its dispatch reports an outcome.
                try:
                    dispatched = await asyncio.shield(dispatch)
                except asyncio.CancelledError:
                    dispatch.add_done_callback(self._log_cancelled_estop_dispatch)
                    raise
        else:
            # There is no matching live controller, therefore no controller
            # priority reservation was made.  Persist the fail-closed lease so
            # Start remains fenced, but do not fabricate an arbiter token.
            lease_audit = self._schedule_admitted_fault_control_lease_persistence(admitted)
        await self._settle_emergency_lease_audit(lease_audit)
        result: Literal["accepted", "rejected", "failed"] = (
            "accepted" if confirmed or dispatched else "failed"
        )
        if confirmed:
            reason = "terminal emergency stop has fresh exact-session proof"
        else:
            reason = (
                "emergency_stop accepted for controller priority dispatch"
                if dispatched
                else "software e-stop attempt was not confirmed"
            )
        await self._record_admitted_action_outcome(run_id, request, result)
        return OperatorActionResult(
            action=request.action, result=result, reason=reason, queued=False
        )

    @staticmethod
    def _log_cancelled_estop_dispatch(dispatch: asyncio.Task[bool]) -> None:
        """Consume and log a service-owned stop failure after its HTTP waiter exits."""
        try:
            error = dispatch.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            _log.error(
                "controller-owned emergency-stop dispatch failed after request cancellation",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _record_admitted_action_outcome(
        self,
        run_id: str,
        request: OperatorActionRequest,
        result: Literal["accepted", "rejected", "failed"],
        *,
        queued_runner: RoastRunner | None = None,
    ) -> None:
        try:
            await self._store.record_operator_action(
                action=request.action.value,
                result=result,
                run_id=run_id,
                payload=request.payload,
            )
            return
        except HistoryUnavailable:
            if self._authority is not ControlAuthority.HUMAN:
                raise
        except Exception:  # noqa: BLE001 - admitted action outcomes survive audit failure
            if self._authority is not ControlAuthority.HUMAN:
                raise
            self._store.note_human_history_gap(
                "record_operator_action",
                run_id,
                detail=request.action.value,
                unverified=True,
            )

        if (
            queued_runner is not None
            and self.runner is queued_runner
            and self.active_run_id == run_id == queued_runner.run_id
            and not queued_runner.finalized
        ):
            controller = queued_runner.controller_for_human_fault_drop()
            if controller is not None and controller.owns_human_run(run_id):
                controller.inhibit_human_routine_for_storage_failure()

    async def _submit_open_fault_lease_action(
        self,
        run_id: str,
        request: OperatorActionRequest,
        *,
        lease: FaultControlLease,
    ) -> OperatorActionResult | _OpenFaultLeaseActionRoute | None:
        """Direct ordinary fault actuators through the exact-session executor.

        D212 acknowledgement deliberately remains with the live runner: it owns
        its safe-zero proof, finalisation, and CAS-close sequence.
        """
        if request.action is OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE:
            payload = request.payload or {}
            expected_generation = payload.get("expected_generation")
            if (
                payload.get("confirmation") is not True
                or not isinstance(expected_generation, int)
                or isinstance(expected_generation, bool)
                or expected_generation <= 0
                or lease.status is not FaultLeaseStatus.OPEN
                or expected_generation != lease.generation
            ):
                result: Literal["accepted", "rejected", "failed"] = "rejected"
                await self._store.record_operator_action(
                    action=request.action.value,
                    result=result,
                    run_id=run_id,
                    payload=request.payload,
                )
                return OperatorActionResult(
                    action=request.action,
                    result=result,
                    reason=(
                        "stop_cooling_and_acknowledge requires explicit confirmation "
                        "and the current positive fault lease generation"
                    ),
                    queued=False,
                )
            if lease.mcp_session_id is None:
                result = "rejected"
                await self._store.record_operator_action(
                    action=request.action.value,
                    result=result,
                    run_id=run_id,
                    payload=request.payload,
                )
                return OperatorActionResult(
                    action=request.action,
                    result=result,
                    reason="current fault lease has no exact MCP session",
                    queued=False,
                )
            # The live runner owns the D212 safe-zero proof and atomic close.
            # This typed continuation is distinct from ``None``, which keeps
            # generic ACK and every other disallowed action fail-closed.
            return _OpenFaultLeaseActionRoute.LIVE_D212
        if request.action not in {
            OperatorAction.DROP_BEANS,
            OperatorAction.START_COOLING,
            OperatorAction.STOP_COOLING,
        }:
            return None
        if lease.status is FaultLeaseStatus.UNKNOWN:
            result: Literal["accepted", "rejected", "failed"] = "rejected"
            await self._store.record_operator_action(
                action=request.action.value,
                result=result,
                run_id=run_id,
                payload=request.payload,
            )
            return OperatorActionResult(
                action=request.action,
                result=result,
                reason="fault lease is unresolved; only emergency stop remains available",
                queued=False,
            )
        if lease.status is not FaultLeaseStatus.OPEN:
            return None
        executor = self._fault_control_executor
        session_id = lease.mcp_session_id
        if executor is None or session_id is None:
            result: Literal["accepted", "rejected", "failed"] = "failed"
            reason = "exact fault-session control is unavailable"
            await self._store.record_operator_action(
                action=request.action.value,
                result=result,
                run_id=run_id,
                payload=request.payload,
            )
            return OperatorActionResult(
                action=request.action, result=result, reason=reason, queued=False
            )
        try:
            state = await executor.execute(
                request.action,
                session_id,
                run_id=run_id,
                is_current_generation=lambda: (
                    self._fault_lease_cache.generation == lease.generation
                    and self._fault_lease_cache.status is FaultLeaseStatus.OPEN
                ),
            )
        except Exception:  # noqa: BLE001 - exact-session proof fails closed
            state = None
        result: Literal["accepted", "rejected", "failed"] = (
            "accepted" if state is not None else "failed"
        )
        reason = (
            "fault action accepted through exact-session controller dispatch"
            if state is not None
            else "exact fault-session action was not confirmed"
        )
        await self._record_admitted_action_outcome(run_id, request, result)
        return OperatorActionResult(
            action=request.action, result=result, reason=reason, queued=False
        )

    # --- #303: bean-profile library CRUD (D45) ---
    #
    # The saved-profile library behind the Start-Roast dropdown. Plain REST over
    # the store's CRUD: no MCP, no phase coupling, no SSE — the SPA-renders-from-
    # server invariant holds (profiles come from the API). A roast still starts
    # from a RoastProfile; these endpoints never touch the start-roast path or a
    # frozen roast snapshot.

    async def seed_bean_profiles(self) -> None:
        """Idempotently seed the built-in bean profiles at startup (#303).

        Inserts each :data:`~roastpilot_agent.seed.SEED_BEAN_PROFILES` entry by
        its stable id (``INSERT OR IGNORE``) so the Ethiopia Koke profile is
        selectable for the first roast and a restart never double-inserts.
        """
        for seed in SEED_BEAN_PROFILES:
            await self._store.seed_bean_profile(seed)
        await self._store.reconcile_interrupted_bean_sourcing_attempts()
        await self._store.expire_bean_sourcing_drafts()
        self._ensure_bean_draft_expiry_task()

    def _ensure_bean_draft_expiry_task(self) -> None:
        """Start or wake the service-owned bounded-retention timer (#588)."""
        task = self._bean_draft_expiry_task
        if task is None or task.done():
            self._bean_draft_expiry_task = asyncio.create_task(
                self._bean_draft_expiry_loop(), name="bean-draft-expiry"
            )
        else:
            self._bean_draft_expiry_wakeup.set()

    async def _bean_draft_expiry_loop(self) -> None:
        """Clear successful unsaved draft snapshots at their 24-hour boundary."""
        while True:
            self._bean_draft_expiry_wakeup.clear()
            try:
                await self._store.reconcile_interrupted_bean_sourcing_attempts()
                await self._store.expire_bean_sourcing_drafts()
                next_expiry = await self._store.next_bean_sourcing_expiry()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - retention retries after visible failure
                _log.error("bean-draft expiry pass failed; retrying", exc_info=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._bean_draft_expiry_wakeup.wait(),
                        timeout=_BEAN_DRAFT_EXPIRY_RETRY_SECONDS,
                    )
                continue
            if next_expiry is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._bean_draft_expiry_wakeup.wait(),
                        timeout=_BEAN_DRAFT_EXPIRY_MAX_SLEEP_SECONDS,
                    )
                continue
            delay = min(
                _BEAN_DRAFT_EXPIRY_MAX_SLEEP_SECONDS,
                max(
                    0.0,
                    (datetime.fromisoformat(next_expiry) - datetime.now(UTC)).total_seconds(),
                ),
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._bean_draft_expiry_wakeup.wait(), timeout=delay)

    async def list_bean_profiles(self) -> BeanProfileList:
        """The active saved bean profiles for the dropdown, name-ordered (#303)."""
        return BeanProfileList(profiles=await self._store.list_bean_profiles())

    async def create_bean_profile(
        self,
        profile_input: BeanProfileInput,
        *,
        draft_attempt_id: str | None = None,
    ) -> BeanProfile:
        """Create a saved profile, optionally claiming one drafted attempt."""
        try:
            profile = await self._store.create_bean_profile(
                profile_input, draft_attempt_id=draft_attempt_id
            )
        except BeanDraftAttemptAlreadyClaimedError as exc:
            raise BeanDraftAlreadyClaimedConflictError(str(exc)) from exc
        except BeanDraftAttemptClaimError as exc:
            raise RoastRunConflictError(str(exc)) from exc
        self._ensure_bean_draft_expiry_task()
        return profile

    async def update_bean_profile(
        self, profile_id: str, profile_input: BeanProfileInput
    ) -> BeanProfile:
        """Edit a saved bean profile (future roasts only), or 404 (#303)."""
        try:
            return await self._store.update_bean_profile(profile_id, profile_input)
        except BeanProfileNotFoundError as exc:
            raise RoastRunNotFoundError(str(exc)) from exc

    async def delete_bean_profile(self, profile_id: str) -> None:
        """Archive (soft-delete) a saved bean profile, or 404 (#303)."""
        try:
            await self._store.delete_bean_profile(profile_id)
        except BeanProfileNotFoundError as exc:
            raise RoastRunNotFoundError(str(exc)) from exc

    # --- #573 phase 1: add-bean-from-URL (bean-sourcing assistant) ---
    #
    # Fetch a vendor product URL + LLM-extract a draft profile. Deliberately
    # Returns an unsaved draft. Runtime telemetry retains only a sanitized
    # field-value baseline (no URL/evidence/prose) with a 24-hour claim deadline.
    # It is cleared on claim or orderly shutdown, or at the deadline (including
    # after restart following an abrupt stop). Saving remains explicit.

    @staticmethod
    def _bean_attempt_usage(
        diagnostics: BeanSourcingDiagnostics,
    ) -> tuple[int | None, int | None, Literal["exact", "partial", "unknown"]]:
        """Qualify retry-inclusive usage from provider-response provenance."""
        if diagnostics.usage_reported_requests > 0 and diagnostics.usage_unreported_requests == 0:
            return diagnostics.request_tokens, diagnostics.response_tokens, "exact"
        if diagnostics.usage_reported_requests > 0:
            return diagnostics.request_tokens, diagnostics.response_tokens, "partial"
        return None, None, "unknown"

    async def _start_bean_attempt_bounded(
        self, *, provider: str, model_slug: str, prompt_version: str
    ) -> tuple[str, bool]:
        """Own admission until commit/rollback and report deferred cancellation."""
        admission = asyncio.create_task(
            self._store.start_bean_sourcing_attempt(
                provider=provider,
                model_slug=model_slug,
                prompt_version=prompt_version,
                owner_instance_id=self.instance_id,
            ),
            name="admit-bean-attempt",
        )
        cancellation_received = False
        while not admission.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(admission), timeout=_BEAN_DRAFT_FINALIZE_TIMEOUT_SECONDS
                )
            except asyncio.CancelledError:
                cancellation_received = True
                current = asyncio.current_task()
                if current is not None:
                    current.uncancel()
            except TimeoutError as exc:
                admission.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await admission
                raise RuntimeError("timed out admitting bean-sourcing attempt") from exc
        return admission.result(), cancellation_received

    async def _renew_bean_attempt_lease(self, attempt_id: str) -> None:
        """Keep this process's live attempt from cross-process reconciliation."""
        while True:
            await asyncio.sleep(_BEAN_ATTEMPT_LEASE_HEARTBEAT_SECONDS)
            try:
                renewed = await self._store.renew_bean_sourcing_attempt_lease(
                    attempt_id, owner_instance_id=self.instance_id
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - retry while the request remains live
                _log.error("bean-sourcing lease renewal failed; retrying", exc_info=True)
                continue
            if not renewed:
                return

    async def _finish_bean_attempt_bounded(
        self,
        attempt_id: str,
        *,
        outcome: Literal[
            "success",
            "fetch_error",
            "extraction_error",
            "provider_error",
            "preempted",
            "cancelled",
        ],
        started_monotonic: float,
        diagnostics: BeanSourcingDiagnostics,
        draft: BeanProfileDraft | None = None,
        claimable_draft: bool = True,
        catalogue_discovered_count: int | None = None,
        catalogue_extracted_count: int | None = None,
    ) -> None:
        """Commit terminal telemetry in a separately owned shielded task."""
        request_tokens, response_tokens, evidence = self._bean_attempt_usage(diagnostics)
        finalizer = asyncio.create_task(
            self._store.finish_bean_sourcing_attempt(
                attempt_id,
                outcome=outcome,
                latency_ms=max(0, round((self._clock() - started_monotonic) * 1000)),
                request_tokens=request_tokens,
                response_tokens=response_tokens,
                usage_evidence=evidence,
                timed_out_runs=diagnostics.timed_out_runs,
                draft=draft,
                claimable_draft=claimable_draft,
                catalogue_discovered_count=catalogue_discovered_count,
                catalogue_extracted_count=catalogue_extracted_count,
            ),
            name=f"finish-bean-attempt-{attempt_id}",
        )
        deadline = self._clock() + _BEAN_DRAFT_FINALIZE_TIMEOUT_SECONDS
        cancellation_received = False
        while not finalizer.done():
            remaining = deadline - self._clock()
            if remaining <= 0:
                finalizer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await finalizer
                raise RuntimeError(f"timed out finalizing bean-sourcing attempt {attempt_id}")
            try:
                await asyncio.wait_for(asyncio.shield(finalizer), timeout=remaining)
            except asyncio.CancelledError:
                cancellation_received = True
                current = asyncio.current_task()
                if current is not None:
                    current.uncancel()
            except TimeoutError as exc:
                finalizer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await finalizer
                raise RuntimeError(
                    f"timed out finalizing bean-sourcing attempt {attempt_id}"
                ) from exc
        finalizer.result()
        if cancellation_received:
            raise asyncio.CancelledError

    async def draft_bean_from_url(self, url: str) -> BeanProfileDraft:
        """Draft an unsaved bean profile from a vendor URL (#573 phase 1).

        A sanitized field-value baseline (excluding URL, evidence, and prose)
        has a 24-hour claim deadline for explicit save-time correlation. It is
        cleared on claim or orderly shutdown, or at the deadline (including
        after restart following an abrupt stop). No saved profile is created here.

        Delegates to :func:`roastpilot_agent.bean_sourcing.draft_bean_profile_from_url`
        with this service's configured advisor provider/key (BYOK, a SEPARATE
        LLM call from the roast advisor) and fetch limits. No roaster/MCP
        involvement — this path never touches the roast-control loop.

        Guarded against an active roast (#587 P1): the active-run check uses
        the SAME persisted signal :meth:`start_roast` and :meth:`health`
        already use (``self._store.active_run()``) — not a new state
        source. On a resource-constrained provider (especially the local
        Ollama path, which serialises inference), a bean-extraction call can
        occupy the same backend an active post-FC roast needs for control
        advice; those advice calls then time out at
        ``ControllerConfig.advisory_timeout_seconds`` and 3 consecutive
        availability failures trip the sustained-outage safety fallback.

        The persisted active-run check and task registration share
        :attr:`_start_lock` with :meth:`start_roast`, so a draft cannot pass
        the check while a roast is being created. The lock is released before
        the remote fetch and provider call (#657). If a roast start wins
        later, it marks and cancels every registered draft, briefly drains
        cooperative cancellation, then persists the run. The drain is bounded:
        local cancellation is reliable in this async pipeline, but cannot
        guarantee a remote provider stops processing an accepted request.

        Raises:
            RoastRunConflictError: A roast is currently active (maps to
                HTTP 409 at the route).
        """
        async with self._start_lock:
            active = await self._store.active_run()
            if active is not None:
                raise RoastRunConflictError(
                    "bean drafting is unavailable while a roast is active (run "
                    f"{active.run_id}, phase {active.agent_phase.value}) — it "
                    "would compete with the roast advisor for the same backend; "
                    "try again once the roast ends"
                )
            advisor_config = self._config.advisor
            sourcing_config = self._config.bean_sourcing
            started_monotonic = self._clock()
            diagnostics = BeanSourcingDiagnostics()
            attempt_id, cancelled_during_admission = await self._start_bean_attempt_bounded(
                provider=advisor_config.provider,
                model_slug=resolve_extraction_model_slug(advisor_config, sourcing_config),
                prompt_version=BEAN_EXTRACTION_PROMPT_VERSION,
            )
            if cancelled_during_admission:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                )
                raise asyncio.CancelledError
            lease_heartbeat = asyncio.create_task(
                self._renew_bean_attempt_lease(attempt_id),
                name=f"renew-bean-attempt-{attempt_id}",
            )
            task = asyncio.create_task(
                draft_bean_profile_from_url(
                    url,
                    advisor_config=advisor_config,
                    sourcing_config=sourcing_config,
                    diagnostics=diagnostics,
                )
            )
            operation = _BeanSourcingOperation(task=task)
            self._bean_draft_operations[task] = operation
        try:
            try:
                result = await task
            except asyncio.CancelledError:
                outer_task = asyncio.current_task()
                preempted = operation.preempted_by_start
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted" if preempted else "cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                )
                if outer_task is not None and outer_task.cancelling() == 0 and preempted:
                    raise RoastRunConflictError(
                        "bean drafting was preempted by a roast-start attempt; "
                        "retry once the roast ends, or retry now if the start failed"
                    ) from None
                raise
            except Exception as exc:
                outer_task = asyncio.current_task()
                if outer_task is not None and outer_task.cancelling() > 0:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="cancelled",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                    )
                    raise asyncio.CancelledError from None
                if operation.preempted_by_start:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="preempted",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                    )
                    raise RoastRunConflictError(
                        "bean drafting was preempted by a roast-start attempt; "
                        "retry once the roast ends, or retry now if the start failed"
                    ) from None
                if isinstance(exc, BeanFetchError):
                    outcome = "fetch_error"
                elif isinstance(exc, BeanExtractionUnavailableError):
                    outcome = "provider_error"
                elif isinstance(exc, BeanExtractionError):
                    outcome = "extraction_error"
                else:
                    outcome = "provider_error"
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome=outcome,
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                )
                raise

            outer_task = asyncio.current_task()
            if outer_task is not None and outer_task.cancelling() > 0:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                )
                raise asyncio.CancelledError
            if operation.preempted_by_start:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                )
                raise RoastRunConflictError(
                    "bean drafting was preempted by a roast-start attempt; "
                    "retry once the roast ends, or retry now if the start failed"
                ) from None
            await self._finish_bean_attempt_bounded(
                attempt_id,
                outcome="success",
                started_monotonic=started_monotonic,
                diagnostics=diagnostics,
                draft=result,
            )
            self._ensure_bean_draft_expiry_task()
            return result.model_copy(update={"draft_attempt_id": attempt_id})
        finally:
            if "lease_heartbeat" in locals():
                lease_heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lease_heartbeat
            self._bean_draft_operations.pop(task, None)

    async def _catalogue_ranking_context(self) -> CatalogueRankingContext:
        """Build aggregate local ranking facts without exposing history to the model."""
        profile_axes, rated_axes = await self._store.catalogue_ranking_axes()
        roster_countries = frozenset(
            country.strip().casefold() for country, _ in profile_axes if country
        )
        roster_processes: frozenset[ProcessingMethod] = frozenset(
            processing for _, processing in profile_axes if processing is not None
        )
        roster_pairs: frozenset[tuple[str, ProcessingMethod]] = frozenset(
            (country.strip().casefold(), processing)
            for country, processing in profile_axes
            if country and processing is not None
        )
        return CatalogueRankingContext(
            roster_countries=roster_countries,
            roster_processes=roster_processes,
            roster_pairs=roster_pairs,
            rated_pairs=frozenset(
                (country.strip().casefold(), processing) for country, processing in rated_axes
            ),
        )

    async def recommend_beans_from_catalogue(self, url: str) -> CatalogueRecommendationList:
        """Recommend products from one collection page without saving anything."""
        async with self._start_lock:
            active = await self._store.active_run()
            if active is not None:
                raise RoastRunConflictError(
                    "catalogue recommendations are unavailable while a roast is active "
                    f"(run {active.run_id}, phase {active.agent_phase.value})"
                )
            advisor_config = self._config.advisor
            sourcing_config = self._config.bean_sourcing
            started_monotonic = self._clock()
            diagnostics = BeanSourcingDiagnostics()
            # Admit monitoring before any context work so cancellation,
            # preemption, and local-store failures all reach a terminal ledger
            # outcome rather than disappearing before the provider stage.
            attempt_id, cancelled_during_admission = await self._start_bean_attempt_bounded(
                provider=advisor_config.provider,
                model_slug=resolve_extraction_model_slug(advisor_config, sourcing_config),
                prompt_version=CATALOGUE_EXTRACTION_PROMPT_VERSION,
            )
            if cancelled_during_admission:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise asyncio.CancelledError
            lease_heartbeat = asyncio.create_task(
                self._renew_bean_attempt_lease(attempt_id),
                name=f"renew-catalogue-attempt-{attempt_id}",
            )
            # The lightweight aggregate read still belongs to this admitted
            # request. Register it before releasing the start lock so roast start
            # can preempt even a slow/local context snapshot, not only provider work.
            context_task = asyncio.create_task(
                self._catalogue_ranking_context(),
                name="build-catalogue-ranking-context",
            )
            context_operation = _BeanSourcingOperation(task=context_task)
            self._bean_draft_operations[context_task] = context_operation
        provider_started = False
        task: asyncio.Task[CatalogueRecommendationList] | None = None
        operation: _BeanSourcingOperation | None = None
        try:
            try:
                context = await context_task
            except asyncio.CancelledError:
                outer_task = asyncio.current_task()
                preempted = (
                    outer_task is not None
                    and outer_task.cancelling() == 0
                    and context_operation.preempted_by_start
                )
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted" if preempted else "cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                if preempted:
                    raise RoastRunConflictError(
                        "catalogue recommendation was preempted by a roast-start attempt"
                    ) from None
                raise
            except Exception:
                outer_task = asyncio.current_task()
                if outer_task is not None and outer_task.cancelling() > 0:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="cancelled",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                        claimable_draft=False,
                    )
                    raise asyncio.CancelledError from None
                if context_operation.preempted_by_start:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="preempted",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                        claimable_draft=False,
                    )
                    raise RoastRunConflictError(
                        "catalogue recommendation was preempted by a roast-start attempt"
                    ) from None
                _log.warning(
                    "catalogue recommendation context snapshot failed",
                    exc_info=True,
                )
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="provider_error",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise
            outer_task = asyncio.current_task()
            if outer_task is not None and outer_task.cancelling() > 0:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise asyncio.CancelledError
            if context_operation.preempted_by_start:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise RoastRunConflictError(
                    "catalogue recommendation was preempted by a roast-start attempt"
                )

            try:
                async with self._start_lock:
                    # A roast may have started after the context task completed but
                    # before this lock was acquired. Swap context for provider work
                    # atomically with the final active-run check.
                    self._bean_draft_operations.pop(context_task, None)
                    active = await self._store.active_run()
                    if active is None:
                        task = asyncio.create_task(
                            recommend_from_catalogue(
                                url,
                                context=context,
                                advisor_config=advisor_config,
                                sourcing_config=sourcing_config,
                                diagnostics=diagnostics,
                            )
                        )
                        operation = _BeanSourcingOperation(task=task)
                        self._bean_draft_operations[task] = operation
                        provider_started = True
            except asyncio.CancelledError:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise
            except Exception:
                _log.warning(
                    "catalogue recommendation active-run recheck failed",
                    exc_info=True,
                )
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="provider_error",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise
            if active is not None:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise RoastRunConflictError(
                    "catalogue recommendations are unavailable while a roast is active "
                    f"(run {active.run_id}, phase {active.agent_phase.value})"
                )
        finally:
            self._bean_draft_operations.pop(context_task, None)
            if not provider_started:
                lease_heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lease_heartbeat
        assert task is not None
        assert operation is not None
        try:
            try:
                result = await task
            except asyncio.CancelledError:
                outer_task = asyncio.current_task()
                preempted = operation.preempted_by_start
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted" if preempted else "cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                if outer_task is not None and outer_task.cancelling() == 0 and preempted:
                    raise RoastRunConflictError(
                        "catalogue recommendation was preempted by a roast-start attempt"
                    ) from None
                raise
            except Exception as exc:
                outer_task = asyncio.current_task()
                if outer_task is not None and outer_task.cancelling() > 0:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="cancelled",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                        claimable_draft=False,
                    )
                    raise asyncio.CancelledError from None
                if operation.preempted_by_start:
                    await self._finish_bean_attempt_bounded(
                        attempt_id,
                        outcome="preempted",
                        started_monotonic=started_monotonic,
                        diagnostics=diagnostics,
                        claimable_draft=False,
                    )
                    raise RoastRunConflictError(
                        "catalogue recommendation was preempted by a roast-start attempt"
                    ) from None
                if isinstance(exc, BeanFetchError):
                    outcome = "fetch_error"
                elif isinstance(exc, BeanExtractionUnavailableError):
                    outcome = "provider_error"
                elif isinstance(exc, BeanExtractionError):
                    outcome = "extraction_error"
                else:
                    outcome = "provider_error"
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome=outcome,
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise
            outer_task = asyncio.current_task()
            if outer_task is not None and outer_task.cancelling() > 0:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="cancelled",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise asyncio.CancelledError
            if operation.preempted_by_start:
                await self._finish_bean_attempt_bounded(
                    attempt_id,
                    outcome="preempted",
                    started_monotonic=started_monotonic,
                    diagnostics=diagnostics,
                    claimable_draft=False,
                )
                raise RoastRunConflictError(
                    "catalogue recommendation was preempted by a roast-start attempt"
                )
            await self._finish_bean_attempt_bounded(
                attempt_id,
                outcome="success",
                started_monotonic=started_monotonic,
                diagnostics=diagnostics,
                claimable_draft=False,
                catalogue_discovered_count=result.discovered_count,
                catalogue_extracted_count=result.extracted_count,
            )
            return result
        finally:
            lease_heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await lease_heartbeat
            self._bean_draft_operations.pop(task, None)


def _get_service(request: Request) -> RoastService:
    """Dependency: the app's :class:`RoastService`, or 503 if unconfigured.

    ``create_app()`` with no service (the scaffold smoke app) leaves
    ``app.state`` bare; every store-backed route then fails closed with a
    clear 503 rather than an ``AttributeError`` 500.
    """
    service = getattr(request.app.state, "service", None)
    if not isinstance(service, RoastService):
        raise HTTPException(status_code=503, detail="roast service not configured")
    return service


ServiceDep = Annotated[RoastService, Depends(_get_service)]


async def health(request: Request) -> HealthResponse:
    """``GET /api/health`` — works with or without a configured service.

    Without a service (scaffold app) it still reports liveness and version so
    the probe never depends on a store being wired. ``instance_id`` (#516)
    falls back to the module-level ``_SCAFFOLD_INSTANCE_ID`` — minted once at
    import, not once per request — so the field is never absent, and the
    scaffold path gets the identical "one id per process" guarantee the
    service-backed path gets from ``RoastService.instance_id``.
    """
    service = getattr(request.app.state, "service", None)
    if isinstance(service, RoastService):
        return await service.health()
    return HealthResponse(
        version=__version__,
        instance_id=_SCAFFOLD_INSTANCE_ID,
        mcp_child=MCPChildStatus.NOT_CONFIGURED,
        active_run_id=None,
    )


async def start_roast(request: StartRoastRequest, service: ServiceDep) -> RoastDetail:
    """``POST /api/roasts`` — start a roast (409 if one is active)."""
    try:
        profile, test_run = request.split()
        return await service.start_roast(profile, test_run=test_run)
    except (RoastRunConflictError, RoastConfigError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def list_roasts(service: ServiceDep) -> RoastHistory:
    """``GET /api/roasts`` — roast history list."""
    return await service.history()


async def get_roast(run_id: str, service: ServiceDep) -> RoastDetail:
    """``GET /api/roasts/{run_id}`` — run detail."""
    try:
        return await service.detail(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def get_telemetry(
    run_id: str,
    service: ServiceDep,
    downsample: Annotated[int, Query(ge=1)] = 1,
) -> TelemetrySeries:
    """``GET /api/roasts/{run_id}/telemetry`` — downsampled snapshot series."""
    try:
        return await service.telemetry(run_id, downsample=downsample)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def get_timeline(run_id: str, service: ServiceDep) -> RoastTimeline:
    """``GET /api/roasts/{run_id}/timeline`` — the decision trace."""
    try:
        return await service.timeline(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def get_log_manifest(run_id: str, service: ServiceDep) -> LogManifest:
    """``GET /api/roasts/{run_id}/log`` — the export-log manifest."""
    try:
        return await service.log_manifest(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def download_log(
    run_id: str,
    artifact: str,
    service: ServiceDep,
) -> FileResponse:
    """``GET /api/roasts/{run_id}/log/{artifact}`` — download an export file.

    ``artifact`` is validated in :meth:`RoastService.log_artifact_path` (the
    single artifact-name check), which 404s an unknown name like any other
    missing artifact.
    """
    try:
        path = await service.log_artifact_path(run_id, artifact)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path, filename=path.name)


async def rate_roast(
    run_id: str,
    rating: OperatorRatingRequest,
    service: ServiceDep,
) -> RoastDetail:
    """``POST /api/roasts/{run_id}/rating`` — operator self-rating."""
    try:
        return await service.rate(run_id, rating)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def acknowledge_restart_clearance(
    request: RestartClearanceRequest, service: ServiceDep
) -> RestartClearanceResult:
    """``POST /api/restart-clearance`` — record physical restart clearance.

    The UI must pair this literal confirmation with copy requiring a stopped,
    empty Hottop and an engaged or immediately-ready independent stop.
    """
    try:
        return await service.acknowledge_restart_clearance(request)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def acknowledge_closure_only_clearance(
    request: RestartClearanceRequest, service: ServiceDep
) -> ClosureOnlyClearanceResult:
    """``POST /api/restart-clearance/closure-only`` — admit recovered-run End only."""
    try:
        return await service.acknowledge_closure_only_clearance(request)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def initialize_safety_record(
    request: RestartClearanceRequest, service: ServiceDep
) -> InitializeSafetyRecordResult:
    """``POST /api/restart-clearance/initialize-safety-record`` — D220 only."""
    return await service.initialize_missing_fault_control_safety_record(request)


async def retire_stranded_fault(
    request: StrandedFaultRetirementRequest, service: ServiceDep
) -> StrandedFaultRetirementResult:
    """``POST /api/restart-clearance/retire-stranded-fault`` — D225 only."""
    return await service.retire_stranded_fault(request)


async def end_recovered_run(run_id: str, service: ServiceDep) -> EndRecoveredRunResult:
    """``POST /api/roasts/{run_id}/end-recovered-run`` — close one recovered run."""
    try:
        return await service.end_recovered_run(run_id)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def submit_fault_controls_action(
    request: FaultControlsActionRequest, service: ServiceDep
) -> FaultControlsActionResult:
    """``POST /api/fault-controls/actions`` — act on the current lease only."""
    try:
        return await service.submit_fault_controls_action(request)
    except (RoastRunNotFoundError, RoastRunGoneError) as exc:
        # This global endpoint has no caller-selected run identifier.  A stale
        # durable lease or a terminal race must fail closed without disclosing
        # the lease's run identity or outcome through the HTTP response.
        raise HTTPException(status_code=409, detail="current fault control is unavailable") from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def set_roasted_weight(
    run_id: str,
    request: RoastedWeightRequest,
    service: ServiceDep,
) -> RoastDetail:
    """``POST /api/roasts/{run_id}/roasted-weight`` — operator roasted-out weight (#388)."""
    try:
        return await service.set_roasted_weight(run_id, request)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def set_charge_weight(
    run_id: str,
    request: ChargeWeightRequest,
    service: ServiceDep,
) -> RoastDetail:
    """``POST /api/roasts/{run_id}/charge-weight`` — operator charge-weight correction (#520)."""
    try:
        return await service.set_charge_weight(run_id, request)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def discard_roast(run_id: str, service: ServiceDep) -> RoastDetail:
    """``POST /api/roasts/{run_id}/discard`` — soft-exclude a bad-data roast (#582)."""
    try:
        return await service.discard_roast(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def restore_roast(run_id: str, service: ServiceDep) -> RoastDetail:
    """``POST /api/roasts/{run_id}/restore`` — reverse a discard (#582)."""
    try:
        return await service.restore_roast(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def clear_stale_session(
    run_id: str,
    request: ClearStaleSessionRequest,
    service: ServiceDep,
) -> ClearStaleSessionResult:
    """``POST /api/roasts/{run_id}/clear-stale-session`` — finalise a stranded
    STALE run (#525). See :meth:`RoastService.clear_stale_session` for the
    full guard/gate design."""
    try:
        return await service.clear_stale_session(run_id, request)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def acknowledge_hardware_clear(
    request: HardwareClearAcknowledgementRequest,
    service: ServiceDep,
) -> HardwareClearAcknowledgementResult:
    """``POST /api/mcp/acknowledge-hardware-clear`` (#668)."""
    try:
        return await service.acknowledge_hardware_clear(request)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OperatorActionRateLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(int(_HARDWARE_CLEAR_MIN_INTERVAL_SECONDS))},
        ) from exc


async def add_tasting(
    run_id: str,
    request: TastingEntryRequest,
    service: ServiceDep,
) -> TastingList:
    """``POST /api/roasts/{run_id}/tastings`` — record a tasting entry (#522, D91)."""
    try:
        return await service.add_tasting(run_id, request)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def list_tastings(run_id: str, service: ServiceDep) -> TastingList:
    """``GET /api/roasts/{run_id}/tastings`` — the run's tasting entries (#522)."""
    try:
        return await service.list_tastings(run_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def submit_operator_action(
    run_id: str,
    action: OperatorActionRequest,
    service: ServiceDep,
) -> OperatorActionResult:
    """``POST /api/roasts/{run_id}/operator-actions`` — queue an operator action.

    Always 200 with the typed :class:`OperatorActionResult` for a live run: the
    request was recorded and its policy outcome (``accepted`` / ``rejected`` /
    ``failed``) is in the body, so the SPA renders one shape. 404 when the run is
    unknown; 410 when the run is terminal (completed/faulted); an unknown action
    value is a 422 from request validation.
    """
    try:
        return await service.submit_operator_action(run_id, action)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RoastRunGoneError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def list_bean_profiles(service: ServiceDep) -> BeanProfileList:
    """``GET /api/bean-profiles`` — the saved bean-profile library (#303)."""
    return await service.list_bean_profiles()


async def create_bean_profile(
    profile: BeanProfileInput,
    service: ServiceDep,
    draft_attempt_id: Annotated[
        str | None,
        Header(alias="X-RoastPilot-Draft-Attempt-Id", pattern=r"^[0-9a-f]{32}$"),
    ] = None,
) -> BeanProfile:
    """``POST /api/bean-profiles`` — create and optionally claim a draft."""
    try:
        return await service.create_bean_profile(profile, draft_attempt_id=draft_attempt_id)
    except BeanDraftAlreadyClaimedConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
            headers={"X-RoastPilot-Conflict-Code": "draft_attempt_already_claimed"},
        ) from exc
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def update_bean_profile(
    profile_id: str, profile: BeanProfileInput, service: ServiceDep
) -> BeanProfile:
    """``PUT /api/bean-profiles/{profile_id}`` — edit a saved profile, 404 if
    unknown (#303). Future-roasts-only: a past roast's frozen snapshot is
    unaffected."""
    try:
        return await service.update_bean_profile(profile_id, profile)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def delete_bean_profile(profile_id: str, service: ServiceDep) -> dict[str, str]:
    """``DELETE /api/bean-profiles/{profile_id}`` — archive a saved profile, 404
    if unknown (#303).

    A soft archive, not a hard delete: the profile drops out of the dropdown but
    its row survives so a past roast that referenced it never dangles.
    """
    try:
        await service.delete_bean_profile(profile_id)
    except RoastRunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": profile_id, "result": "archived"}


_DRAFT_BEAN_FROM_URL_PATH = "/api/beans/draft-from-url"
_RECOMMEND_FROM_CATALOGUE_PATH = "/api/beans/recommend-from-catalogue"
_DRAFT_BEAN_FROM_URL_MAX_URL_CHARS = 4096
_DRAFT_BEAN_FROM_URL_MAX_BODY_BYTES = 64 * 1024
_DRAFT_BEAN_FROM_URL_TOO_LONG_DETAIL = (
    f"URL exceeds {_DRAFT_BEAN_FROM_URL_MAX_URL_CHARS}-character limit"
)


class DraftBeanFromUrlRequest(BaseModel):
    """``POST /api/beans/draft-from-url`` request body (#573 phase 1)."""

    url: str = Field(min_length=1, max_length=_DRAFT_BEAN_FROM_URL_MAX_URL_CHARS)
    """The vendor's green-coffee product page URL."""


class RecommendFromCatalogueRequest(BaseModel):
    """``POST /api/beans/recommend-from-catalogue`` request body (D121)."""

    url: str = Field(min_length=1, max_length=_DRAFT_BEAN_FROM_URL_MAX_URL_CHARS)


#: #587 fix 5 (P1 #3353): bounds how many draft-from-url requests can be
#: ADMITTED at once (holding, or queued behind, the semaphore below). Each
#: request is a billable BYOK LLM call (plus a server-side fetch of an
#: operator-supplied URL) with no other rate limit on this route, so an
#: unbounded burst of concurrent requests could both run up the operator's
#: provider bill and tie up the process. Deliberately NOT an authentication
#: control: this app has no authentication anywhere (a single-operator LAN
#: tool, binds ``0.0.0.0`` via ``scripts/roast-live.sh``) — per-endpoint
#: auth would be an app-wide architectural decision, not something to bolt
#: onto one route, and is out of scope here by design.
#:
#: Fixed at 1, not 2 (#587 P2, round 6): only one billable fetch+provider
#: operation may be in flight. A second draft fails fast with 429 instead
#: of silently queuing behind the first. Roast starts do not use this
#: semaphore and therefore retain priority over a slow or abandoned draft
#: (#657).
_DRAFT_BEAN_FROM_URL_CONCURRENCY = 1

#: How long a request waits for a free concurrency slot before it fails
#: closed with 429 rather than queuing indefinitely behind other in-flight
#: LLM calls.
_DRAFT_BEAN_FROM_URL_ACQUIRE_TIMEOUT_SECONDS = 0.1

_draft_bean_from_url_semaphore = asyncio.Semaphore(_DRAFT_BEAN_FROM_URL_CONCURRENCY)


class _RouteBodyLimitMiddleware:
    """Bound one route's body before FastAPI buffers or JSON-decodes it."""

    def __init__(self, app: ASGIApp, *, path: str, max_body_bytes: int) -> None:
        self._app = app
        self._path = path
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != self._path:
            await self._app(scope, receive, send)
            return

        content_length = next(
            (value for name, value in scope["headers"] if name.lower() == b"content-length"),
            None,
        )
        try:
            declared_body_bytes = int(content_length) if content_length is not None else None
        except ValueError:  # pragma: no cover - Uvicorn rejects malformed Content-Length.
            declared_body_bytes = None
        if declared_body_bytes is not None and declared_body_bytes > self._max_body_bytes:
            await self._reject(scope, receive, send)
            return

        captured_messages: list[Message] = []
        received_body_bytes = 0
        while True:
            message = await receive()
            captured_messages.append(message)
            if message["type"] == "http.request":  # pragma: no branch - disconnect passes through.
                received_body_bytes += len(message.get("body", b""))
                if received_body_bytes > self._max_body_bytes:
                    await self._reject(scope, receive, send)
                    return
                if message.get("more_body", False):
                    continue
            break

        replay_position = 0

        async def replay_receive() -> Message:
            nonlocal replay_position
            if replay_position < len(captured_messages):  # pragma: no branch - end stops reads.
                message = captured_messages[replay_position]
                replay_position += 1
                return message
            return await receive()  # pragma: no cover - defensive post-body receive.

        await self._app(scope, replay_receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = FiniteJSONResponse(
            status_code=413,
            content={"detail": f"request body exceeds {self._max_body_bytes}-byte limit"},
        )
        await response(scope, receive, send)


async def _request_validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Keep oversized bean-source URL validation responses constant and secret-free."""
    validation_error = cast(RequestValidationError, exc)
    if request.url.path in {_DRAFT_BEAN_FROM_URL_PATH, _RECOMMEND_FROM_CATALOGUE_PATH} and any(
        error["type"] == "string_too_long" and tuple(error["loc"]) == ("body", "url")
        for error in validation_error.errors()
    ):
        return FiniteJSONResponse(
            status_code=422,
            content={"detail": _DRAFT_BEAN_FROM_URL_TOO_LONG_DETAIL},
        )
    return await request_validation_exception_handler(request, validation_error)


async def draft_bean_from_url(
    body: DraftBeanFromUrlRequest, service: ServiceDep
) -> BeanProfileDraft:
    """``POST /api/beans/draft-from-url`` — draft a bean profile from a vendor
    URL (#573 phase 1).

    Fetches the page, extracts a bean identity via a SEPARATE LLM call from
    the roast advisor, and returns a conservative-target draft — it never
    persists anything (saving is the existing ``POST /api/bean-profiles``
    action, driven by the operator explicitly submitting the reviewed draft).
    A 422 on a bad/unreachable URL or a client-actionable extraction failure
    (the page yielded too little identity to draft from); the detail message
    names which. A 503 when extraction failed for a DEPENDENCY reason — a
    provider/transport timeout, error, or malformed output — rather than the
    page itself (#613: origin-mapped, not a uniform 422 for every
    ``BeanExtractionError``). A 409 while a roast is active (#587 P1) — see
    :meth:`RoastService.draft_bean_from_url`.

    Concurrency-bounded (#587 fix 5; fixed at 1, #587 P2 round 6): at most
    :data:`_DRAFT_BEAN_FROM_URL_CONCURRENCY` (one) request is ADMITTED at a
    time — each is a billable BYOK LLM request, so this is a cost/resource-
    exhaustion mitigation, not an access-control one. The semaphore turns a
    SECOND concurrent request into a fast 429 instead of silently queuing
    it, while roast starts remain independent of this draft-only admission
    control (#657).
    A request that cannot acquire the single slot within
    :data:`_DRAFT_BEAN_FROM_URL_ACQUIRE_TIMEOUT_SECONDS` gets 429. This
    endpoint has NO authentication, matching every other route in this
    single-operator LAN app — that is a deliberate, existing, app-wide
    decision, not something this fix changes or is meant to compensate for.
    """
    try:
        urlsplit(body.url)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                f"not a well-formed http(s) URL: {redact_url_for_error(body.url)!r} "
                "(invalid URL syntax)"
            ),
        ) from exc

    try:
        async with asyncio.timeout(_DRAFT_BEAN_FROM_URL_ACQUIRE_TIMEOUT_SECONDS):
            await _draft_bean_from_url_semaphore.acquire()
    except TimeoutError as exc:
        raise HTTPException(
            status_code=429,
            detail="too many concurrent bean-draft requests in flight; try again shortly",
        ) from exc
    try:
        return await service.draft_bean_from_url(body.url)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BeanFetchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BeanExtractionUnavailableError as exc:
        # Dependency-origin failure (provider timeout/error/malformed
        # output) — the vendor page may have been fine; a 503, not a 422
        # accusing the caller of bad input (#613). Caught BEFORE the base
        # ``BeanExtractionError`` below since it is a subclass.
        raise HTTPException(
            status_code=503,
            detail=f"bean extraction temporarily unavailable (provider error) — try again: {exc}",
        ) from exc
    except BeanExtractionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        _draft_bean_from_url_semaphore.release()


async def recommend_from_catalogue_route(
    body: RecommendFromCatalogueRequest, service: ServiceDep
) -> CatalogueRecommendationList:
    """Recommend at most three products from one bounded vendor catalogue."""
    try:
        urlsplit(body.url)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                f"not a well-formed http(s) URL: {redact_url_for_error(body.url)!r} "
                "(invalid URL syntax)"
            ),
        ) from exc
    try:
        async with asyncio.timeout(_DRAFT_BEAN_FROM_URL_ACQUIRE_TIMEOUT_SECONDS):
            await _draft_bean_from_url_semaphore.acquire()
    except TimeoutError as exc:
        raise HTTPException(
            status_code=429,
            detail="too many concurrent bean-sourcing requests in flight; try again shortly",
        ) from exc
    try:
        return await service.recommend_beans_from_catalogue(body.url)
    except RoastRunConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except BeanFetchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BeanExtractionUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"catalogue extraction temporarily unavailable — try again: {exc}",
        ) from exc
    except BeanExtractionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        _draft_bean_from_url_semaphore.release()


CONFIG_PATH = "/api/config"


async def get_config(request: Request) -> AppConfigSnapshot:
    """``GET /api/config`` — per-field config snapshot (D78, #418).

    Returns the full :class:`~roastpilot_agent.config_store.AppConfigSnapshot`
    for the Config UI: each managed field carries its saved value, effective
    value, schema default, ``env_overridden`` flag, and ``read_only`` flag.

    The effective config is read fresh from disk and env on every request so
    the UI reflects the current operator state.  The live :class:`RoastService`
    holds a snapshot baked at startup; this route reflects *current* env and
    file state, which may differ during a live roast if the operator has edited
    the file without restarting.

    A malformed saved-config file returns 500 — the operator must fix the YAML
    before the Config UI can render.
    """
    # load_app_config and load_saved_raw do sync file I/O; run in a thread
    # to avoid blocking the async event loop on disk reads.
    try:
        effective, injected_keys = await asyncio.to_thread(load_app_config)
        saved_raw = await asyncio.to_thread(load_saved_raw)
    except (ConfigFileError, ValidationError, OSError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return build_config_snapshot(effective, saved_raw, injected_keys)


async def put_config(edit: AppConfigEdit, request: Request) -> AppConfigSnapshot:
    """``PUT /api/config`` — write editable managed fields (D78, #418).

    Accepts an :class:`~roastpilot_agent.config_store.AppConfigEdit` body
    (controller + advisor only; safety is excluded by the type), merges it into
    the saved-config file, and returns the updated
    :class:`~roastpilot_agent.config_store.AppConfigSnapshot`.

    Out-of-range field values are rejected by Pydantic field validators on the
    *edit* body (FastAPI returns 422 automatically).  Schema violations caught
    only after merging (cross-field constraints) raise 422 from
    ``pydantic.ValidationError``; a malformed existing file raises 500.

    The change takes effect for the *next* roast — the running agent's in-memory
    config is not patched.  The FE should note this in the UI (plan §D78).
    """
    # persist_config_edit does sync file I/O (read + lock + write); run it in
    # a thread so the async event loop is not blocked during the write.
    try:
        await asyncio.to_thread(persist_config_edit, edit)
    except ValidationError as exc:
        # Cross-field constraints (e.g. min_trim > max_trim) are only caught
        # after merging the edit with the existing saved config.  Map to 422
        # so the client knows to fix the request body, not retry unchanged.
        # Use str() rather than exc.errors(): the pydantic v2 error ctx dict can
        # include non-JSON-serialisable objects (e.g. ValueError instances from
        # model validators), so .errors() may raise TypeError during serialisation.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConfigFileError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    # Re-read effective config + saved raw after write so the response reflects
    # the just-written state, not a stale snapshot.  Both helpers do sync file
    # I/O (saved-config read + env injection), so run them in a thread too.
    service = getattr(request.app.state, "service", None)
    try:
        effective, injected_keys = await asyncio.to_thread(load_app_config)
    except (ConfigFileError, ValidationError, OSError) as exc:
        if isinstance(service, RoastService):
            # The saved file changed but no effective configuration is available,
            # so retaining any prior readout would make an unknown dispatch look
            # affirmed.  This is deliberately unconditional, including
            # NOT_CONFIGURED, unlike the normal validated-helper path below.
            service.set_advisor_health(None)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    try:
        saved_raw = await asyncio.to_thread(load_saved_raw)
    except (ConfigFileError, ValidationError, OSError) as exc:
        if isinstance(service, RoastService):
            # The effective advisor is known even though the response snapshot
            # cannot be built, so clear only a probe made stale by that identity.
            service.invalidate_stale_advisor_health(effective.advisor)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if isinstance(service, RoastService):
        # D78 applies saved changes to the next roast only: do not patch the
        # running config. A later reverting PUT therefore leaves this probe at
        # the honest terminal ``not probed`` state until a real probe runs.
        service.invalidate_stale_advisor_health(effective.advisor)
    return build_config_snapshot(effective, saved_raw, injected_keys)


# ---------------------------------------------------------------------------
# Device enumeration — GET /api/config/devices (D78 PR(c), #418)
# ---------------------------------------------------------------------------


class DeviceOption(BaseModel):
    """One enumerated device entry returned by ``GET /api/config/devices``.

    Attributes:
        value: The machine-readable identifier to store in the config.  For
            serial devices this is the port path (e.g.
            ``/dev/tty.usbmodem14101``); for audio input devices this is the
            device NAME substring (e.g. ``"USB PnP Sound Device"``), matching
            the ``mcp_device.audio_input_device`` config field which the MCP
            matches case-insensitively.  Note: two audio devices can share a
            name → duplicate values; the ``note`` disambiguates the display.
        label: Human-readable display name for the Config UI dropdown.
        note: Extra detail shown as secondary text (port description / HW id
            for serial; channel count + sample rate for audio input).
    """

    value: str
    label: str
    note: str


class DevicesSnapshot(BaseModel):
    """Response body for ``GET /api/config/devices`` (D78 PR(c), #418).

    Each source (serial / audio_input) is enumerated independently so a
    failure in one source (e.g. PortAudio unavailable) never prevents the
    other from returning results.

    Attributes:
        serial: Enumerated serial port devices, ordered by port path.
        serial_error: Non-``None`` when serial enumeration failed; the value
            is the exception message for operator diagnostics.
        audio_input: Enumerated audio input devices, ordered by device index.
        audio_input_error: Non-``None`` when audio enumeration failed; the
            value is the exception message for operator diagnostics.
    """

    serial: list[DeviceOption]
    serial_error: str | None
    audio_input: list[DeviceOption]
    audio_input_error: str | None


def _enumerate_serial() -> tuple[list[DeviceOption], str | None]:
    """List available serial ports via pyserial (blocking, run in a thread).

    Device enumeration is a between-roasts action. Calling this during an
    active MCP session is safe — ``comports()`` only reads the OS port list
    and does not open any port.

    The import of ``serial.tools.list_ports`` is deferred to this function so
    that a missing or unimportable pyserial wheel never crashes server startup
    — the error is returned as ``serial_error`` instead.

    Returns:
        A 2-tuple of ``(devices, error)``.  ``devices`` is empty on failure;
        ``error`` is ``None`` on success or the exception message on failure.
    """
    try:
        import serial.tools.list_ports as _lp  # noqa: PLC0415

        ports = _lp.comports()
        return (
            [
                DeviceOption(
                    value=p.device,
                    label=p.device,
                    note=p.description or p.hwid or "",
                )
                for p in sorted(ports, key=lambda p: p.device)
            ],
            None,
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("Serial port enumeration failed: %s", exc)
        return [], str(exc)


def _enumerate_audio_inputs() -> tuple[list[DeviceOption], str | None]:
    """List audio input devices via sounddevice (blocking, run in a thread).

    Filters to devices with at least one input channel. The call only queries
    PortAudio device metadata — no audio stream is opened. Device enumeration
    is intended as a between-roasts action; calling it while the MCP child
    holds an open audio stream is safe (PortAudio supports concurrent device
    queries), but the operator should not reconfigure audio mid-capture.

    The import of ``sounddevice`` is deferred to this function so that a
    missing native PortAudio library (common in headless / CI environments)
    never crashes server startup — the ``ImportError`` is caught by the broad
    ``except`` and returned as ``audio_input_error`` instead.

    Returns:
        A 2-tuple of ``(devices, error)``.  ``devices`` is empty on failure;
        ``error`` is ``None`` on success or the exception message on failure.
    """
    try:
        import sounddevice as _sd  # type: ignore[import-untyped]  # noqa: PLC0415

        raw: object = _sd.query_devices()  # type: ignore[reportUnknownMemberType]
        # query_devices() returns a DeviceList (iterable of dicts) when called
        # with no arguments.  Explicitly cast to list[dict[str, object]] for
        # pyright; the runtime type is sounddevice.DeviceList which iterates
        # as dicts.
        all_devices: list[dict[str, object]] = list(raw)  # type: ignore[arg-type]
        options: list[DeviceOption] = []
        for idx, dev in enumerate(all_devices):
            max_in = dev.get("max_input_channels", 0)
            if not isinstance(max_in, int) or max_in <= 0:
                continue
            name = str(dev.get("name", f"Device {idx}"))
            rate = dev.get("default_samplerate", 0)
            rate_str = f"{int(rate):,}" if isinstance(rate, (int, float)) else "?"
            options.append(
                DeviceOption(
                    value=name,
                    label=name,
                    note=f"Input · {max_in} ch · {rate_str} Hz",
                )
            )
        return options, None
    except Exception as exc:  # noqa: BLE001
        _log.warning("Audio input enumeration failed: %s", exc)
        return [], str(exc)


DEVICES_PATH = "/api/config/devices"


async def get_devices(request: Request) -> DevicesSnapshot:
    """``GET /api/config/devices`` — read-only device enumeration (D78 PR(c), #418).

    Returns the available serial ports and audio input devices so the Config
    UI can populate its device-selection dropdowns.  Each source is wrapped in
    its own try/except so a PortAudio failure (common in headless CI) never
    prevents serial ports from being returned, and vice versa.

    This is a **read-only** endpoint — it opens no ports and starts no streams.
    It is intended for use **between roasts**.  Calling it during an active
    MCP capture session is safe (``comports()`` and ``query_devices()`` are
    non-destructive read-only queries), but device lists may be stale if the
    OS enumerates hardware asynchronously after the call returns.

    Both enumeration calls are blocking (native OS / PortAudio calls) and are
    dispatched to a thread via ``asyncio.to_thread`` to avoid blocking the
    async event loop.

    Args:
        request: Injected by FastAPI; unused but required for the route
            decorator signature.

    Returns:
        A :class:`DevicesSnapshot` with per-source device lists and error
        strings.  The response is always 200 — errors are surfaced in the
        ``*_error`` fields rather than as HTTP error codes.
    """
    del request  # unused
    # Both enumerations are blocking (native OS / PortAudio calls with no
    # ordering dependency) — run them in parallel via asyncio.gather so the
    # combined latency is max(serial, audio) rather than serial + audio.
    (serial_devices, serial_error), (audio_devices, audio_error) = await asyncio.gather(
        asyncio.to_thread(_enumerate_serial),
        asyncio.to_thread(_enumerate_audio_inputs),
    )
    return DevicesSnapshot(
        serial=serial_devices,
        serial_error=serial_error,
        audio_input=audio_devices,
        audio_input_error=audio_error,
    )


def _parse_last_event_id(raw: str | None) -> int | None:
    """Parse the SSE ``Last-Event-ID`` header into a sequence int (#339).

    Returns the int when ``raw`` is a clean integer, else ``None`` — a missing or
    malformed header (empty, non-numeric, whitespace) is treated as a fresh
    connection rather than raising on the SSE entry path. A negative value parses
    fine and simply replays the whole buffer, which is harmless (the client
    dedupes by id)."""
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


async def _history_unavailable_response(request: Request, exc: Exception) -> JSONResponse:
    service = getattr(request.app.state, "service", None)
    run_id = request.path_params.get("run_id")
    data: dict[str, object] = {"detail": "HUMAN history is temporarily unavailable"}
    if isinstance(exc, _OwnedHumanStartHistoryUnavailable):
        run_id = exc.run_id
        data.update(detail=str(exc), run_id=run_id, start_owned=True)
    if isinstance(service, RoastService) and isinstance(run_id, str):
        projection = service.human_protection_projection(run_id)
        if projection.human_history_durability is not None:
            data.update(projection.model_dump(mode="json"))
            if projection.human_history_durability is not HumanHistoryDurability.UNKNOWN:
                data["human_history_durability"] = HumanHistoryDurability.UNAVAILABLE.value
    return JSONResponse(data, status_code=503)


async def _stream_event_or_history_update(
    queue: asyncio.Queue[SseEvent],
    signal: asyncio.Event,
    heartbeat: float,
) -> SseEvent | None:
    """Wait for a live frame, history projection update, or idle heartbeat."""
    frame = asyncio.create_task(queue.get())
    notice = asyncio.create_task(signal.wait())
    try:
        await asyncio.wait((frame, notice), timeout=heartbeat, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for pending in (frame, notice):
            if not pending.done():
                pending.cancel()
        await asyncio.gather(frame, notice, return_exceptions=True)
    return None if frame.cancelled() else frame.result()


async def stream_events(
    run_id: str,
    request: Request,
    service: ServiceDep,
) -> StreamingResponse:
    """``GET /api/roasts/{run_id}/events`` — the typed SSE event stream (plan §6).

    Subscribes a fresh queue to the broadcaster and streams typed frames:
    every controller event, the per-tick ``telemetry``, and a ``heartbeat``
    every ``sse_heartbeat_seconds`` of idle. Heartbeats also carry current
    HUMAN disclosure on connection and when it changes during event delivery.
    The disclosure binds to the requested ``run_id``, independently of the
    global controller event broadcaster. On disconnect the generator's ``finally``
    unsubscribes — a UI disconnect removes only that subscriber and never
    touches the controller (no cooling, no state change); backend safety runs
    on with no client attached.

    On reconnect the client's ``Last-Event-ID`` is parsed and passed to
    :meth:`EventBroadcaster.subscribe`, which replays the buffered gap before live
    frames resume (#339). It is read from the ``Last-Event-ID`` request header
    (set natively on EventSource auto-reconnect) and falls back to a
    ``last_event_id`` query param (the hook's explicit-backoff path, where a freshly
    constructed EventSource sends no header). A malformed value is ignored — the
    connection falls back to a fresh stream plus REST re-hydration.
    """
    if service.human_protection_projection(run_id).human_history_durability is None:
        try:
            await service.detail(run_id)  # 404 a stream for an unknown run
        except RoastRunNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    # Header first (native EventSource resume), query param as the explicit-reconnect
    # fallback. Either parses defensively to None on a malformed value. Use an
    # explicit None check (not `or`) so a legitimate id of 0 — replay the whole
    # buffer — is not collapsed to the query-param fallback.
    last_event_id = _parse_last_event_id(request.headers.get("last-event-id"))
    if last_event_id is None:
        last_event_id = _parse_last_event_id(request.query_params.get("last_event_id"))
    queue = service.events.subscribe(last_event_id)
    heartbeat = service.sse_heartbeat_seconds

    def protection_heartbeat(projection: HumanProtectionProjection) -> bytes:
        data = HumanProtectionHeartbeat(run_id=run_id, **projection.model_dump())
        return data.to_sse_event().render().encode()

    async def frames() -> AsyncIterator[bytes]:
        try:
            # An opening comment flushes headers so the client's onopen fires
            # immediately, before the first event or heartbeat.
            yield b": connected\n\n"
            if await request.is_disconnected():
                return
            notice = service.events.human_history_signal
            previous = service.human_protection_projection(run_id)
            loop = asyncio.get_running_loop()
            next_heartbeat = loop.time() + heartbeat
            yield protection_heartbeat(previous)
            while not await request.is_disconnected():
                if previous.human_history_durability is not None:
                    event = await _stream_event_or_history_update(
                        queue, notice, max(0.0, next_heartbeat - loop.time())
                    )
                    idle = loop.time() >= next_heartbeat
                else:
                    idle = False
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                    except TimeoutError:
                        event, idle = None, True
                notice = service.events.human_history_signal
                # Sample after either kind of wake. Queued/replayed events do
                # not carry ownership, and an audit completion cannot hide
                # behind a continuous live event stream.
                current = service.human_protection_projection(run_id)
                if idle or current != previous:
                    previous = current
                    next_heartbeat = loop.time() + heartbeat
                    yield protection_heartbeat(current)
                if event is not None:
                    next_heartbeat = loop.time() + heartbeat
                    yield service.project_stream_event(run_id, event).render().encode()
        finally:
            service.events.unsubscribe(queue)

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        # Keep proxies and browsers from buffering or caching the live stream:
        # without no-cache an edge/browser cache may serve a stale body, and
        # X-Accel-Buffering: no disables Nginx response buffering.
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Startup/teardown for a wired service: on startup classify any
    possibly-active persisted run into recovery (never auto-resuming heat/fan,
    the restart invariant); on shutdown stop the live tick loop cleanly. A no-op
    for the API-only/scaffold app (no service, or no roaster wired)."""
    service = getattr(app.state, "service", None)
    if isinstance(service, RoastService):
        await service.seed_bean_profiles()
        await service.recover_on_start()
    yield
    if isinstance(service, RoastService):
        # Cancel the tick loop on lifespan teardown. The live-serve CLI path then
        # calls service.shutdown() again in _teardown_live (which is idempotent) —
        # that second call is a clean no-op, kept because _teardown_live also owns
        # the safety-critical heat-off-before-mcp.stop ordering (#142) that this
        # lifespan does not. Non-CLI uses of create_app rely on this call.
        await service.shutdown()


#: The app lifespan type: an async context manager over the FastAPI app.
Lifespan = Callable[[FastAPI], contextlib.AbstractAsyncContextManager[None]]


def create_app(
    service: RoastService | None = None,
    *,
    lifespan: Lifespan | None = None,
    spa_dir: Path | None = None,
) -> FastAPI:
    """Create the FastAPI application.

    ``service`` is the backend authority (store + active-run state + MCP
    handle); when omitted, only ``/api/health`` is functional and every
    store-backed route returns 503 — the shape the E1 scaffold smoke test
    relies on. The E9 vertical slice constructs a fully-wired service and
    passes it here; the lifespan then runs restart recovery on startup and
    stops the live loop on shutdown.

    ``lifespan`` overrides that default startup/teardown. The replay harness
    (E10-S1) passes a no-recovery lifespan: it drives the run itself and the
    run is already active, so the restart-recovery startup would wrongly force
    it into ``operator_recovery_required``.

    ``spa_dir`` opts the built SPA in. When set (and it contains an
    ``index.html``), the SPA is mounted at ``/`` *after* every ``/api/*`` route
    so it never shadows the API; unknown ``/api/*`` paths stay JSON 404s and any
    other path falls back to ``index.html`` for the SPA's client-side router
    (see :func:`roastpilot_agent.live.mount_spa`). When ``None``/missing,
    nothing is mounted — the scaffold/API-only shape is unchanged.
    """
    app = FastAPI(
        title="roastpilot-agent",
        version=__version__,
        lifespan=lifespan or _lifespan,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_DRAFT_BEAN_FROM_URL_PATH,
        max_body_bytes=_DRAFT_BEAN_FROM_URL_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_RECOMMEND_FROM_CATALOGUE_PATH,
        max_body_bytes=_DRAFT_BEAN_FROM_URL_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_HARDWARE_CLEAR_PATH,
        max_body_bytes=_HARDWARE_CLEAR_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_RESTART_CLEARANCE_PATH,
        max_body_bytes=_FAULT_CONTROLS_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_CLOSURE_ONLY_CLEARANCE_PATH,
        max_body_bytes=_FAULT_CONTROLS_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_INITIALIZE_SAFETY_RECORD_PATH,
        max_body_bytes=_FAULT_CONTROLS_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_RETIRE_STRANDED_FAULT_PATH,
        max_body_bytes=_FAULT_CONTROLS_MAX_BODY_BYTES,
    )
    app.add_middleware(
        _RouteBodyLimitMiddleware,
        path=_FAULT_CONTROLS_ACTIONS_PATH,
        max_body_bytes=_FAULT_CONTROLS_MAX_BODY_BYTES,
    )
    app.state.service = service
    app.add_exception_handler(RequestValidationError, _request_validation_error_handler)
    app.add_exception_handler(HistoryUnavailable, _history_unavailable_response)
    app.get(HEALTH_PATH)(health)
    app.get(CONFIG_PATH)(get_config)
    app.put(CONFIG_PATH)(put_config)
    app.get(DEVICES_PATH)(get_devices)
    app.post(_RESTART_CLEARANCE_PATH)(acknowledge_restart_clearance)
    app.post(_CLOSURE_ONLY_CLEARANCE_PATH)(acknowledge_closure_only_clearance)
    app.post(_INITIALIZE_SAFETY_RECORD_PATH)(initialize_safety_record)
    app.post(_RETIRE_STRANDED_FAULT_PATH)(retire_stranded_fault)
    app.post(_FAULT_CONTROLS_ACTIONS_PATH)(submit_fault_controls_action)
    app.post("/api/roasts", status_code=201)(start_roast)
    app.get("/api/roasts")(list_roasts)
    app.get("/api/roasts/{run_id}")(get_roast)
    app.get(TELEMETRY_PATH)(get_telemetry)
    app.get("/api/roasts/{run_id}/timeline")(get_timeline)
    app.get("/api/roasts/{run_id}/log")(get_log_manifest)
    app.get("/api/roasts/{run_id}/log/{artifact}")(download_log)
    app.post("/api/roasts/{run_id}/rating")(rate_roast)
    app.post("/api/roasts/{run_id}/roasted-weight")(set_roasted_weight)
    app.post("/api/roasts/{run_id}/charge-weight")(set_charge_weight)
    app.post("/api/roasts/{run_id}/discard")(discard_roast)
    app.post("/api/roasts/{run_id}/restore")(restore_roast)
    app.post("/api/roasts/{run_id}/clear-stale-session")(clear_stale_session)
    app.post(_HARDWARE_CLEAR_PATH)(acknowledge_hardware_clear)
    app.post("/api/roasts/{run_id}/tastings", status_code=201)(add_tasting)
    app.get("/api/roasts/{run_id}/tastings")(list_tastings)
    app.post("/api/roasts/{run_id}/operator-actions")(submit_operator_action)
    app.post("/api/roasts/{run_id}/end-recovered-run")(end_recovered_run)
    app.get("/api/bean-profiles")(list_bean_profiles)
    app.post("/api/bean-profiles", status_code=201)(create_bean_profile)
    app.put("/api/bean-profiles/{profile_id}")(update_bean_profile)
    app.delete("/api/bean-profiles/{profile_id}")(delete_bean_profile)
    app.post(_DRAFT_BEAN_FROM_URL_PATH)(draft_bean_from_url)
    app.post(_RECOMMEND_FROM_CATALOGUE_PATH)(recommend_from_catalogue_route)
    app.get(EVENTS_PATH)(stream_events)
    if spa_dir is not None and (spa_dir / "index.html").is_file():
        # Imported lazily so the API-only/scaffold path carries no static-mount
        # cost and there is no import cycle (live.py imports api.create_app).
        from roastpilot_agent.live import mount_spa

        mount_spa(app, spa_dir)
    return app
