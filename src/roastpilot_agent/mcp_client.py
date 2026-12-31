"""Typed wrapper over the coffee-roaster-mcp stdio server (component plan §2, §4).

E5-S1: Pydantic mirrors of every tool result shape, derived from the
actual coffee-roaster-mcp source (`mcp_server.py` dataclasses, v0.1.3
surface verified in plan §2 — the 13-tool surface held unchanged through
v0.1.5 (0.1.4 added the `mic-check` CLI; 0.1.5 made a transient mic
overflow recoverable, neither touching the tool surface), and v0.1.9 adds
the 14th tool `set_recording_metadata` (#176 — sets the export filename's
origin slug + roast number; the 13 pre-existing tools have zero drift,
mcp-contract-checker confirmed) and validated against the
7 Jun 2026 live-roast exports. The mirrors use ``extra="ignore"`` so new optional
upstream fields never break the agent — drift is detected by the
mcp-contract-checker sub-agent and the contract fixtures (E5-S3), not by
runtime crashes. v0.1.12 adds ``ambient_status`` to ``get_roast_state``'s
session state (#342, D85 — read-only corpus metadata: temperature/humidity/
pressure from an optional Yoctopuce probe; no tool-surface change, hardware-
validated on a live read). #464 (D86, revises D85) additionally projects the
LATEST ambient triad onto ``RoastTelemetry`` every tick (mirroring
``mic_status``) so the live SSE dashboard can show it updating — still no
control/safety coupling, and the one-time charge-instant capture (#342) is
untouched.

E5-S2 adds the transport: the client owns the MCP child process (D6 —
spawn `coffee-roaster-mcp serve`, health, per-call timeouts,
restart → recovery). Until then the client takes an injectable async
tool-caller and owns shape validation only.

Neither the advisor nor the SPA ever sees this client: every write
command arrives via explicit controller methods carrying a
SafetyEvaluation. All temperatures are Celsius; derived metrics are
passed through from MCP, never recomputed.
"""

import asyncio
import contextlib
import importlib
import inspect
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, TypeVar, cast, runtime_checkable

import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ClientRequest,
    ListToolsResult,
    Result,
    Tool,
)
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
)

from roastpilot_agent.config import DEFAULT_MCP_COMMAND, MCPConfig, MCPDeviceConfig
from roastpilot_agent.exact_drop_reply import (
    ExactDropDisposition,
    ExactDropIdentity,
    ExactDropReceipt,
    decode_exact_drop_reply,
)
from roastpilot_agent.human_bootstrap import (
    BOOTSTRAP_READ_ORDER,
    BootstrapInventory,
    BootstrapRead,
    BootstrapRefusal,
    EnvelopeMember,
    HottopSimulationInventory,
    HumanBootstrapEvidence,
    HumanBootstrapReadback,
    HumanBootstrapRefused,
    HumanStartAccepted,
    HumanStartRefused,
    HumanStartResult,
    HumanStartUncertain,
    StartAttemptState,
    StartRefusal,
    StartUncertainty,
    bootstrap_arguments,
    build_bootstrap_evidence,
    check_launch_framing,
    decode_bootstrap_reply,
    decode_metadata_reply,
    decode_start_reply,
    start_arguments,
    valid_start_metadata,
)
from roastpilot_agent.human_pre_fc_permission import (
    LeverReceipt,
    MarkReceipt,
    decode_private_receipt,
)
from roastpilot_agent.human_protection import (
    ContainmentOutcome,
    ContainmentReason,
    ContainmentResult,
    ControlAuthority,
    CounterEvidence,
    HumanReadEvidence,
    RawTemperature,
    ToolDiscovery,
    classify_raw_temperature,
    extract_accepted_counters,
)
from roastpilot_agent.launch_composition import (
    AUTHORITY_ENV_KEY,
    AuthorityClass,
    ChildConfigRead,
    ChildConfigSelection,
    ConfigReadStatus,
    HottopSimulationLaunchRecord,
    LaunchEvidence,
    LaunchProofStatus,
    LaunchRecord,
    LaunchRefusal,
    LaunchRefusalError,
    RequestedCapture,
    bind_launch_record,
    finalize_child_launch,
    prepare_child_launch,
    require_launch_proof,
)
from roastpilot_agent.models import (
    AppliedRoasterState,
    FaultAcknowledgementState,
    FaultControlState,
    FaultCoolingStopResult,
    MicStatus,
    OperatorAction,
    RoastTelemetry,
)
from roastpilot_agent.timing_evidence import (
    TimingEvidencePin,
    TimingEvidenceRead,
    TimingEvidenceReadOutcome,
    admit_record,
    decode_timing_evidence_reply,
)

_log = logging.getLogger(__name__)

#: Dedicated one-shot diagnostics for malformed controller telemetry. This is
#: intentionally separate from every adapter freshness/decline latch: warning
#: suppression must never change whether a reading is accepted or how old it is.
_WARNED_NON_FINITE_TELEMETRY_FIELDS: set[str] = set()


def reset_non_finite_telemetry_warnings() -> None:
    """Restore the per-run warning budget for malformed telemetry fields."""
    _WARNED_NON_FINITE_TELEMETRY_FIELDS.clear()


#: Grace added to ``startup_timeout_seconds`` for the outer ``await ready`` bound
#: in :meth:`MCPServerProcess.start` (#484). The owner task's own
#: ``initialize()`` already carries ``startup_timeout_seconds``, so this outer
#: bound is a backstop against an owner that never reports readiness at all; the
#: margin keeps it from racing the inner timeout on a merely-slow spawn.
_READY_TIMEOUT_MARGIN_SECONDS = 5.0

# --- vocabulary mirrored from coffee_roaster_mcp (session.py / config.py) ---

#: MCP's own phase machine (session.py) — inputs to the agent's phase
#: mapping (plan §3); distinct from the agent's models.RoastPhase.
MCPPhase = Literal[
    "pre_roast",
    "roasting",
    "development",
    "dropped",
    "cooling",
    "complete",
    "fault",
]
SessionPresence = Literal["none", "starting", "active", "stopped"]

FirstCrackMode = Literal["disabled", "audio", "manual"]
FirstCrackRuntimeStatus = Literal[
    "disabled", "manual", "pending", "detected", "faulted", "unavailable"
]
T0RuntimeStatus = Literal["disabled", "pending", "detected", "unavailable"]
EventPayloadValue = str | int | float | bool | None

#: #342 (D85): ambient is MCP-owned corpus metadata — the agent only mirrors and
#: stores the reading, never gates on it.
AmbientMode = Literal["disabled", "yoctopuce"]
AmbientRuntimeStatus = Literal["disabled", "unavailable", "ok"]


class MCPMirror(BaseModel):
    """Base for all mirrors: immutable, tolerant of new upstream fields."""

    model_config = ConfigDict(frozen=True, extra="ignore")


def _admit_inference_count(value: object) -> int | None:
    """Admit a finite, JavaScript-safe nonnegative inference count or ``None``.

    Args:
        value: Untrusted value from the MCP first-crack status payload.

    Returns:
        The admitted count, or ``None`` when the diagnostic is absent or unproven.
    """
    if type(value) is int and 0 <= value <= 2**53 - 1:
        return value
    return None


def _admit_inference_duration_ms(value: object) -> float | None:
    """Admit a finite nonnegative inference duration in milliseconds or ``None``.

    Args:
        value: Untrusted value from the MCP first-crack status payload.

    Returns:
        The admitted duration, or ``None`` when the diagnostic is absent or unproven.
    """
    if type(value) is int:
        if value < 0 or value > 2**53:
            return None
        return float(value)
    if type(value) is float and math.isfinite(value) and value >= 0.0:
        return value
    return None


class EventSnapshot(MCPMirror):
    """Mirror of mcp_server.EventSnapshot.

    ``payload`` is deliberately permissive: a manual ``beans_added`` event
    carries an empty payload while auto-T0 carries source/charge/drop
    metadata (verified against both 7 Jun live-roast sessions).

    With coffee-roaster-mcp v0.1.7 (#169/#170) the event ``monotonic_seconds``
    is **backdated** to the turning-point (``beans_added``) / crack-onset
    (``first_crack_detected``) instant, and the ``payload`` carries the raw
    confirmation moment so a consumer can recover the lag the server corrected:

    - ``beans_added``: ``turning_point_monotonic_seconds`` (== the backdated
      ``monotonic_seconds``) + ``confirmed_at_monotonic_seconds`` +
      ``confirmed_at_utc``.
    - ``first_crack_detected``: ``detected_at_monotonic_seconds`` (== the
      backdated ``monotonic_seconds``) + ``confirmed_at_monotonic_seconds``.

    All three monotonic values live in the **MCP** ``time.monotonic`` domain,
    which is a *different* domain to the agent's clock (the MCP is a separate
    child process, D6). Only the in-domain *difference*
    (``confirmed_at − onset``) is meaningful agent-side — see
    :func:`event_backdate_seconds`.
    """

    kind: str
    recorded_at_utc: str
    monotonic_seconds: float
    payload: dict[str, EventPayloadValue]


class RoasterDeviceState(MCPMirror):
    """Mirror of mcp_server.RoasterDeviceState."""

    driver: str
    connected: bool
    bean_temp_c: float | None
    env_temp_c: float | None
    heat_level_percent: int
    fan_level_percent: int
    cooling_on: bool
    raw_vendor_data: dict[str, EventPayloadValue]


class FirstCrackStatus(MCPMirror):
    """Mirror of mcp_server.FirstCrackStatus (audio pipeline counters feed
    the dashboard diagnostics drawer, plan §7)."""

    mode: FirstCrackMode
    status: FirstCrackRuntimeStatus
    detected_at_utc: str | None
    detected_monotonic_seconds: float | None
    allow_manual_override: bool
    reason: str | None = None
    audio_running: bool = False
    queued_window_count: int = 0
    emitted_window_count: int = 0
    dropped_window_count: int = 0
    processed_window_count: int = 0
    # Overflow diagnostics (MCP 0.1.13, coffee-roaster-mcp#190): capture-side
    # frame-loss visibility. Defaults keep pre-0.1.13 payloads valid.
    overflow_count_last_minute: int = 0
    estimated_lost_audio_ms_last_minute: float = 0.0
    total_overflow_count: int = 0
    # Inference diagnostics (MCP 0.2.4): unknown or malformed values remain
    # unproven rather than being coerced or fabricated as zero.
    max_consecutive_overflow_count: Annotated[
        int | None, BeforeValidator(_admit_inference_count)
    ] = Field(default=None)
    inference_overrun_count: Annotated[int | None, BeforeValidator(_admit_inference_count)] = Field(
        default=None
    )
    last_inference_duration_ms: Annotated[
        float | None, BeforeValidator(_admit_inference_duration_ms)
    ] = Field(default=None)
    max_inference_duration_ms: Annotated[
        float | None, BeforeValidator(_admit_inference_duration_ms)
    ] = Field(default=None)


class T0Status(MCPMirror):
    """Mirror of mcp_server.T0Status."""

    auto_detection_enabled: bool
    status: T0RuntimeStatus
    charge_temperature_c: float | None
    current_drop_c: float | None
    drop_threshold_c: float
    detected_bean_temperature_c: float | None
    reason: str | None = None


class AmbientStatus(MCPMirror):
    """Mirror of mcp_server.AmbientStatus (#342, D85 — 0.1.12).

    Ambient (temperature/humidity/pressure) is MCP-owned corpus metadata: a
    read-only projection the agent mirrors byte-for-byte and, once per run at
    charge, persists onto ``roast_runs`` (:meth:`RoastStore.set_ambient`). It
    carries no safety or control significance — no safety gate, transition, or
    advisor context reads it — so a probe fault degrades to ``"unavailable"``
    and the agent fails soft (nulls persisted, roast unaffected), never a fault
    or a recovery.

    Hardware-validated on a live Yoctopuce Yocto-Meteo-V2-C read (28.49 °C /
    38.6 % / 1008.56 hPa)."""

    mode: AmbientMode
    status: AmbientRuntimeStatus
    reason: str | None = None
    ambient_running: bool = False
    temperature_c: float | None = None
    humidity_percent: float | None = None
    pressure_hpa: float | None = None
    last_reading_monotonic_seconds: float | None = None


class RoastSessionState(MCPMirror):
    """Mirror of mcp_server.RoastSessionState — the get_roast_state result
    the controller's tick consumes (via RoastTelemetry projection)."""

    session_id: str
    active: bool
    phase: MCPPhase
    created_at_utc: str
    stopped_at_utc: str | None
    elapsed_monotonic_seconds: float
    heat_level_percent: int
    fan_level_percent: int
    cooling_on: bool
    beans_added_at_utc: str | None
    first_crack_at_utc: str | None
    beans_dropped_at_utc: str | None
    cooling_started_at_utc: str | None
    cooling_stopped_at_utc: str | None
    faulted_at_utc: str | None
    beans_added_monotonic_seconds: float | None
    first_crack_monotonic_seconds: float | None
    beans_dropped_monotonic_seconds: float | None
    cooling_started_monotonic_seconds: float | None
    cooling_stopped_monotonic_seconds: float | None
    faulted_monotonic_seconds: float | None
    roast_elapsed_seconds: float | None
    development_time_seconds: float | None
    development_percent: float | None
    bean_temp_delta_60s_c: float | None
    env_temp_delta_60s_c: float | None
    bean_ror_c_per_min: float | None
    env_ror_c_per_min: float | None
    device_state: RoasterDeviceState | None
    t0_status: T0Status
    first_crack_status: FirstCrackStatus
    ambient_status: AmbientStatus
    events: tuple[EventSnapshot, ...]
    log_dir: str | None
    session_purpose: Literal["roast", "cold_characterisation"] = "roast"


class ServerInfo(MCPMirror):
    """Frozen mirror of mcp_server.ServerInfo for identity and health reads."""

    product_name: str
    package_name: str
    version: str
    transport: str
    # Deliberately str, not MCPPhase: this is the project/runtime phase
    # label (e.g. "bootstrap" in the captured 0.1.3 fixture), not the
    # roast phase.
    current_phase: str
    roaster_driver: str
    first_crack_mode: str
    bootstrap_safe: bool
    available_bootstrap_tools: tuple[str, ...]
    started_at_utc: str


class SessionPresenceSnapshot(MCPMirror):
    """Typed session-presence projection from a fresh ``get_server_info`` read.

    This is intentionally separate from :class:`ServerInfo`: the latter is a
    frozen cold-characterisation identity component.  The current MCP adds
    this field to the same wire response, while a published older MCP omits it
    and is therefore rejected by this required projection.
    """

    session_presence: SessionPresence


class RuntimeConfigSnapshot(MCPMirror):
    """Mirror of mcp_server.RuntimeConfigSnapshot."""

    config_source: str | None
    roaster_driver: str
    roaster_port: str | None
    roaster_baudrate: int
    temperature_unit: str
    command_interval_seconds: float
    first_crack_mode: str
    model_repo_id: str
    model_precision: str
    allow_manual_override: bool
    log_dir: str
    sample_interval_seconds: float
    auto_t0_detection_enabled: bool
    auto_t0_drop_threshold_c: float


class StartRoastSessionResult(MCPMirror):
    """Mirror of mcp_server.StartRoastSessionResult."""

    session: RoastSessionState


class ControlCommandResult(MCPMirror):
    """Mirror of mcp_server.ControlCommandResult (set_heat / set_fan)."""

    session_id: str
    phase: MCPPhase
    heat_level_percent: int
    fan_level_percent: int
    cooling_on: bool


class SetRecordingMetadataResult(MCPMirror):
    """Mirror of mcp_server.SetRecordingMetadataResult (#176)."""

    origin: str
    roast_num: int


class EventCommandResult(MCPMirror):
    """Mirror of mcp_server.EventCommandResult (mark_*, drop, cooling,
    emergency_stop)."""

    session_id: str
    phase: MCPPhase
    event: EventSnapshot
    event_count: int


class FaultControlDeviceReadback(BaseModel):
    """Strict control fields read from one fault-session device snapshot."""

    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    connected: StrictBool
    heat_level_percent: Annotated[StrictInt, Field(ge=0, le=100)]
    fan_level_percent: Annotated[StrictInt, Field(ge=0, le=100)]
    cooling_on: StrictBool


class FaultControlReadback(BaseModel):
    """Strict minimal projection used only by the fault-control boundary.

    Ordinary roast and cold-characterisation reads intentionally keep using
    :class:`RoastSessionState`, whose tolerant mirror supports compatible MCP
    additions and feeds the cold boundary's independent strict projector.  A
    fault acknowledgement or terminal fault command, however, must not base a
    safe-zero proof on values that Pydantic coerced at the shared mirror.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    session_id: StrictStr
    active: StrictBool
    phase: Literal["fault"]
    heat_level_percent: Annotated[StrictInt, Field(ge=0, le=100)]
    fan_level_percent: Annotated[StrictInt, Field(ge=0, le=100)]
    cooling_on: StrictBool
    beans_added_at_utc: StrictStr | None
    beans_dropped_at_utc: StrictStr | None
    device_state: FaultControlDeviceReadback | None


class FaultControlEvent(BaseModel):
    """Strict event fields from one fault-control command result."""

    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    kind: StrictStr
    recorded_at_utc: StrictStr
    monotonic_seconds: float
    payload: dict[str, object]


class FaultControlCommandResult(BaseModel):
    """Strict result projection used only by exact fault-control writes."""

    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    session_id: StrictStr
    phase: Literal["fault"]
    event: FaultControlEvent
    event_count: StrictInt


_FaultControlModelT = TypeVar("_FaultControlModelT", bound=BaseModel)


def _validate_fault_control_payload(
    model: type[_FaultControlModelT], payload: object
) -> _FaultControlModelT:
    """Validate a safety-critical fault payload without exposing raw values.

    The fixed exception deliberately contains no MCP response fragments.  The
    controller can therefore preserve a fail-closed fault lease without
    propagating private device data into diagnostics.
    """
    try:
        return model.model_validate(payload)
    except ValidationError:
        raise ValueError("fault control MCP evidence is malformed") from None


class ExportRoastLogResult(MCPMirror):
    """Mirror of mcp_server.ExportRoastLogResult."""

    session_id: str
    log_dir: str
    jsonl_path: str
    csv_path: str
    summary_path: str
    ready: bool
    note: str


#: Injectable transport: (tool_name, arguments) -> raw result payload.
#: E5-S2's stdio child-process session implements this with per-call
#: timeouts; tests inject fakes.
ToolCaller = Callable[[str, dict[str, object]], Awaitable[object]]


@dataclass(frozen=True)
class _HumanStateRead:
    state: RoastSessionState
    device_object: bool
    bean: RawTemperature
    env: RawTemperature
    bean_temp_c: int | float | None
    env_temp_c: int | float | None
    counters: CounterEvidence


class RoasterMCPClient:
    """Typed client for the 14 roast tools of the 15-tool MCP surface.

    Every method validates the raw result into its mirror — there is no
    arbitrary tool-execution surface. The cold-only finalisation tool belongs
    to :class:`ColdCharacterisationMCPClient`. Child-process lifecycle (spawn,
    health, restart → recovery, per-call timeouts) lands in E5-S2.
    """

    def __init__(self, call_tool: ToolCaller) -> None:
        self._call = call_tool

    async def get_server_info(self) -> ServerInfo:
        return ServerInfo.model_validate(await self._call("get_server_info", {}))

    async def _get_session_presence(self) -> SessionPresence:
        """Return required typed presence from one fresh server-info response.

        The method intentionally has no generic tool or field-selection input:
        restart clearance can only read the MCP's fixed ``get_server_info``
        response and an omitted field from an older MCP is invalid evidence.
        """
        result = await self._call("get_server_info", {})
        return SessionPresenceSnapshot.model_validate(result).session_presence

    async def get_runtime_config(self) -> RuntimeConfigSnapshot:
        return RuntimeConfigSnapshot.model_validate(await self._call("get_runtime_config", {}))

    async def start_roast_session(self) -> StartRoastSessionResult:
        return StartRoastSessionResult.model_validate(await self._call("start_roast_session", {}))

    async def get_roast_state(self, session_id: str | None = None) -> RoastSessionState:
        # Omit the key entirely when defaulted: JSON-RPC servers commonly
        # treat an explicit null differently from an absent optional arg.
        args: dict[str, object] = {} if session_id is None else {"session_id": session_id}
        return RoastSessionState.model_validate(await self._call("get_roast_state", args))

    async def _read_human_state(self) -> _HumanStateRead:
        """Read once, preserving raw evidence before tolerant mirror validation."""
        payload = await self._call("get_roast_state", {})
        raw = _json_object(payload)
        raw_device = None if raw is None else raw.get("device_state")
        device = _json_object(raw_device)
        raw_bean = None if device is None else device.get("bean_temp_c")
        raw_env = None if device is None else device.get("env_temp_c")
        bean = classify_raw_temperature(raw_bean)
        env = classify_raw_temperature(raw_env)
        bean_temp_c = cast("int | float", raw_bean) if bean is RawTemperature.VALID else None
        env_temp_c = cast("int | float", raw_env) if env is RawTemperature.VALID else None

        mirror_payload = payload
        if raw is not None and (raw_device is None or device is not None):
            mirror_device = (
                None
                if device is None
                else {**device, "bean_temp_c": bean_temp_c, "env_temp_c": env_temp_c}
            )
            mirror_payload = {**raw, "device_state": mirror_device}
        state = RoastSessionState.model_validate(mirror_payload)
        vendor = None if device is None else cast("dict[str, object]", device["raw_vendor_data"])
        return _HumanStateRead(
            state,
            device is not None,
            bean,
            env,
            bean_temp_c,
            env_temp_c,
            extract_accepted_counters(vendor),
        )

    async def set_heat(self, heat_level_percent: int) -> ControlCommandResult:
        return ControlCommandResult.model_validate(
            await self._call("set_heat", {"heat_level_percent": heat_level_percent})
        )

    async def set_fan(self, fan_level_percent: int) -> ControlCommandResult:
        return ControlCommandResult.model_validate(
            await self._call("set_fan", {"fan_level_percent": fan_level_percent})
        )

    async def mark_beans_added(self) -> EventCommandResult:
        return EventCommandResult.model_validate(await self._call("mark_beans_added", {}))

    async def mark_first_crack(self) -> EventCommandResult:
        return EventCommandResult.model_validate(await self._call("mark_first_crack", {}))

    async def drop_beans(self, *, expected_session_id: str | None = None) -> EventCommandResult:
        """Drop beans, optionally bound to the current exact MCP session."""
        args: dict[str, object] = {}
        if expected_session_id is not None:
            args["expected_session_id"] = expected_session_id
        return EventCommandResult.model_validate(await self._call("drop_beans", args))

    async def start_cooling(self, *, expected_session_id: str | None = None) -> EventCommandResult:
        """Start cooling, optionally bound to the current exact MCP session."""
        args: dict[str, object] = {}
        if expected_session_id is not None:
            args["expected_session_id"] = expected_session_id
        return EventCommandResult.model_validate(await self._call("start_cooling", args))

    async def stop_cooling(self, *, expected_session_id: str | None = None) -> EventCommandResult:
        """Stop cooling, optionally bound to the current exact MCP session."""
        args: dict[str, object] = {}
        if expected_session_id is not None:
            args["expected_session_id"] = expected_session_id
        return EventCommandResult.model_validate(await self._call("stop_cooling", args))

    async def export_roast_log(self, session_id: str | None = None) -> ExportRoastLogResult:
        args: dict[str, object] = {} if session_id is None else {"session_id": session_id}
        return ExportRoastLogResult.model_validate(await self._call("export_roast_log", args))

    async def emergency_stop(
        self, reason: str = "manual emergency stop", *, expected_session_id: str | None = None
    ) -> EventCommandResult:
        """Emergency-stop, optionally bound to the current exact MCP session."""
        args: dict[str, object] = {"reason": reason}
        if expected_session_id is not None:
            args["expected_session_id"] = expected_session_id
        return EventCommandResult.model_validate(await self._call("emergency_stop", args))

    async def _get_fault_control_readback(
        self, session_id: str | None = None
    ) -> FaultControlReadback:
        """Return one exact-typed fault-state readback for a guarded action.

        This deliberately bypasses the tolerant session mirror.  It is the
        narrow safety boundary used to prove fault controls, while the regular
        session client remains compatible with raw MCP telemetry used by the
        cold-characterisation projector.
        """
        args: dict[str, object] = {} if session_id is None else {"session_id": session_id}
        return _validate_fault_control_payload(
            FaultControlReadback, await self._call("get_roast_state", args)
        )

    async def _execute_fault_control(
        self,
        tool: Literal["emergency_stop", "start_cooling", "stop_cooling", "drop_beans"],
        arguments: dict[str, object],
    ) -> FaultControlCommandResult:
        """Execute one guarded fault action and require an exact typed result."""
        return _validate_fault_control_payload(
            FaultControlCommandResult, await self._call(tool, arguments)
        )

    async def set_recording_metadata(
        self, origin: str, roast_num: int
    ) -> SetRecordingMetadataResult:
        """Set the export filename's origin slug + roast number (v0.1.9, #176).

        Must be called BEFORE ``start_roast_session``: the MCP applies the
        metadata to the recording filename when the session opens, so calling it
        after the session has started silently falls back to session-id / roast 0
        naming (verified on hardware). The server re-slugifies ``origin``.

        Args:
            origin: A bean/origin slug (e.g. ``"colombia-huila"``); re-slugified
                by the server.
            roast_num: The per-origin roast counter used in the filename.

        Returns:
            The origin + roast number the server recorded.
        """
        return SetRecordingMetadataResult.model_validate(
            await self._call("set_recording_metadata", {"origin": origin, "roast_num": roast_num})
        )


# --- E9: controller-protocol adapter over the typed client ---


def project_mic_status(status: FirstCrackStatus) -> MicStatus:
    """Project an MCP ``FirstCrackStatus`` into the SPA-facing ``MicStatus`` (#197).

    A pure, read-only observability projection — no safety logic, no MCP write.
    It forwards only the capture-alive fields the MCP already computes (the Pi
    performance constraint: no per-window level work, #33) — including the
    overflow diagnostics trio (MCP 0.1.13, coffee-roaster-mcp#190, #539), which
    were parsed into the ``FirstCrackStatus`` mirror by #538 but dropped here
    until this fold — and lets :meth:`MicStatus.from_first_crack_status`
    derive the health the icon maps to.

    Args:
        status: The MCP first-crack status from ``RoastSessionState``.

    Returns:
        The capture-alive mic status with its derived :class:`MicHealth`.
    """
    return MicStatus.from_first_crack_status(
        status=status.status,
        audio_running=status.audio_running,
        queued_window_count=status.queued_window_count,
        emitted_window_count=status.emitted_window_count,
        dropped_window_count=status.dropped_window_count,
        processed_window_count=status.processed_window_count,
        reason=status.reason,
        overflow_count_last_minute=status.overflow_count_last_minute,
        estimated_lost_audio_ms_last_minute=status.estimated_lost_audio_ms_last_minute,
        total_overflow_count=status.total_overflow_count,
        max_consecutive_overflow_count=status.max_consecutive_overflow_count,
        inference_overrun_count=status.inference_overrun_count,
        last_inference_duration_ms=status.last_inference_duration_ms,
        max_inference_duration_ms=status.max_inference_duration_ms,
    )


def ambient_reading_is_live(status: AmbientStatus) -> bool:
    """Whether the MCP's ambient RUNTIME is live (#732, #741).

    Deliberately says nothing about whether a reading exists or is usable: it
    inspects neither the triad nor the stamp, so a runtime that is up but has
    never read anything is "live" here (:func:`ambient_reading_token` returns
    ``None`` for it, and :func:`project_live_ambient` returns an all-``None``
    triad — the composite is what callers should reason about, not this
    predicate alone).

    This is the liveness half of :func:`project_live_ambient`'s gate, named
    separately because two different questions are asked of an ambient status
    and #752 made the difference load-bearing:

    * **Liveness** — is anything still refreshing the reading? A property of the
      *runtime*: a stopped or unavailable probe holds no live reading, and the
      one it preserved will never change again.
    * **Usability** — are the values it published representable? A property of
      *this poll's payload*, and a bad one says nothing about whether the
      runtime is alive.

    :meth:`RoasterControlAdapter._observe_ambient_age` keys its freshness clock
    on liveness alone, deliberately: a malformed payload must not reset the
    clock, because resetting it would re-base a demonstrably unrefreshed
    reading to age ``0.0`` and hand a stale value back as fresh — the exact
    laundering #732/#741/#745 exist to prevent (local Codex pass, pre-open).
    A runtime that genuinely stops still resets it, which is #732's own
    deliberate trade and is unchanged here.

    Args:
        status: The MCP ambient status from ``RoastSessionState``.

    Returns:
        ``True`` when the MCP reports ``"ok"`` **and** its ambient runtime is
        still running.
    """
    return status.status == "ok" and status.ambient_running


def project_live_ambient(status: AmbientStatus) -> tuple[float | None, float | None, float | None]:
    """Project an MCP ``AmbientStatus`` into the live ambient triad (#464, D86).

    A pure, read-only observability projection — no safety logic, no MCP
    write — mirroring :func:`project_mic_status`'s precedent exactly: it
    forwards the MCP's own already-computed ``status`` gate rather than
    re-deriving anything. This is the LATEST/live reading, refreshed every
    tick — distinct from the one-time charge-instant capture
    :meth:`RoastStore.set_ambient` persists (#342, D85), which this function
    does not touch.

    **``ambient_running`` is part of the gate (#732).** ``status == "ok"`` alone
    is *not* sufficient to call a reading live, because the MCP's
    ``AmbientSessionRuntime._stop_locked`` drops its reader (``ambient_running``
    goes ``False``) while deliberately leaving ``status`` at ``"ok"`` and
    *preserving the last reading* — after which
    ``AmbientSessionRuntime.poll``'s ``self._reader is None`` early return means
    that reading can never change again. Forwarding it would hand a permanently
    frozen room temperature to every downstream consumer, indistinguishable from
    a fresh one. This mattered little while ambient was observability-only, but
    ``c11`` (#709) selects a fan regime on it, and a stale *low* reading holds
    the model in the graduated regime after the room has warmed — the direction
    #498 warns about. A stopped runtime therefore degrades to the all-``None``
    absent-ambient triad, which ``c11`` already handles correctly.

    This deliberately changes OBSERVABILITY too, not just the advisor path: the
    dashboard's live "Room" readout (#464, D86) blanks when the runtime stops,
    where it previously showed the frozen reading indefinitely. That is the
    intended reading of the tile — it reports the current room, and once nothing
    is measuring the room there is nothing current to report.

    **A non-finite MEMBER voids the whole triad (#752).** #745 gave the reading's
    identity *stamp* this treatment (:func:`ambient_reading_token`); the measured
    values themselves had no such guard, so **on any transport that delivers a
    non-finite float intact** a ``NaN``/``±inf`` ``temperature_c`` reached
    :class:`RoastTelemetry`, the ``c11`` doctrine, and the corpus column
    unchanged. That qualifier is load-bearing and is spelled out at the end of
    this docstring: today's live child replies on ``structuredContent``, which
    launders a non-finite member to ``null`` before this function ever sees it,
    so on the current live path **this clause alone** is defence in depth rather
    than the thing standing between the doctrine and a bad value — the
    completeness clause below is what catches the laundered form, and the two
    together are what make the guard bite live. The finiteness clause is still
    load-bearing in its own right — the text-content path does deliver a
    non-finite value intact, and the hazard is
    real at the source: the MCP's ``YoctoMeteoAmbientReader._current_value``
    rejects only the Yoctopuce ``CURRENTVALUE_INVALID`` sentinel, with ``==``,
    which ``NaN`` defeats. A ``NaN`` member is producible at the probe; it is
    the transport that currently launders it.

    The failure is quiet rather than loud — ``NaN`` compares ``False``
    against the doctrine's ``threshold_c`` in BOTH directions, so it does not
    raise, it seats the model in whichever fan regime the comparison falls
    through to. The advisor path appears harmless today only by accident:
    ``AdvisorContext.model_dump_json()`` emits ``null`` for non-finite floats
    under pydantic v2's default ``ser_json_inf_nan="null"`` (verified), implicit
    version-dependent protection which ``model_dump()`` in python mode already
    does not provide. The *other* consumers of the same value have no such
    accident: :meth:`SseEvent.render` dumps with ``json.dumps``, which emits a
    bare ``NaN``/``Infinity`` token that a strict ``JSON.parse`` rejects for the
    whole frame (verified), and SQLite round-trips ``±inf`` into the corpus
    column faithfully — which is what ``scripts/rpd_corpus_score.py``'s
    ``_finite_or_none`` normalises. That shim is a reachability guard rather
    than a record of an observed row (it arrived with the scorer itself, from a
    reviewer's reachability argument), so the claim here is capability, not
    history; the capability is enough.

    Three choices worth stating rather than assuming:

    * **The unit is the TRIAD, not the member.** The three values are one poll of
      one device, published with one stamp, and the MCP's own
      ``AmbientRuntimeSnapshot`` nulls them together, so *from the live producer*
      a partially-populated triad is not a shape any consumer has had to
      interpret: a temperature-less reading still rendering humidity on the Room
      tile, or a corpus row claiming "a real, dateable reading of the room" for a
      reading whose room temperature is missing. A member that came back
      unrepresentable is therefore evidence the *reading* is malformed, not that
      one channel is. The cost of over-rejecting is concrete and worth owning:
      the charge capture is once-only and never retried, so a non-finite
      ``pressure_hpa`` on the charge tick discards a perfectly good
      ``temperature_c`` for the whole run. Under-rejecting costs a mislabelled
      RP-B arm (#709), which is worse.
    * **``humidity_percent`` is included on its own merits**, not just by
      atomicity: it reaches the advisor context through
      :meth:`RoastController._doctrine_ambient` exactly as the temperature does.
      ``c11`` tells the model humidity is background only, but "background" text
      in a prompt is still text in the prompt.
    * **``pressure_hpa`` is included even though it is corpus-only**, and that is
      not over-reach: it lands in the same ``roast_runs`` columns and carries the
      same non-finite-through-SQLite / bare-``Infinity``-in-JSON hazard the
      temperature does. Guarding the reading at its boundary is cheaper than one
      downstream normalisation per consumer.

    No type guard is needed alongside ``math.isfinite`` (unlike
    :func:`_payload_float`, which reads an untyped payload mapping): these are
    pydantic-validated ``float | None`` fields, so the only way a value survives
    validation and is still unusable is by being non-finite (pydantic's
    ``allow_inf_nan`` default). ``None`` members are untouched — absent is a
    legitimate state and must not be conflated with malformed.

    **An INCOMPLETE triad is voided too, and the transport is why.** Which of
    the two paths :func:`parse_tool_result` supports a reading arrives on
    decides whether a non-finite value survives to be seen at all
    (``tests/test_mcp_client.py`` pins both):

    * ``structuredContent`` — the MCP serialises it with pydantic, so a
      non-finite member is already ``null`` by the time
      :func:`parse_tool_result` reads it. **This is the live path today**: the
      child's ``get_roast_state`` is a FastMCP ``@mcp.tool()`` returning a
      dataclass, so its reply carries ``structuredContent``, and
      :func:`parse_tool_result` prefers that whenever it is a multi-key dict and
      never reaches the text block.
    * the text content block — parsed with :func:`json.loads`, whose default
      ``parse_constant`` accepts the bare ``Infinity``/``NaN`` tokens, so the
      value does arrive non-finite. It is what an older or non-FastMCP server,
      or the scalar-wrapper shape, would use.

    Guarding non-finite members alone would therefore be a **no-op on the live
    path**, forwarding a partial triad where the finiteness clause was meant to
    void the whole reading. The completeness clause closes that, and it is safe
    to require completeness because a partial triad is not something the pinned
    probe can produce: the development dependency group pins
    ``coffee-roaster-mcp==0.2.4``, whose
    ``build_configured_ambient_reader`` supports exactly one mode, whose
    ``YoctoMeteoAmbientReader.read`` raises for the WHOLE read if any one sensor
    fails, whose ``AmbientReading`` declares all three members as required
    (non-optional) ``float``, and whose ``AmbientRuntimeSnapshot`` nulls the
    triad and the stamp together. All-or-nothing at the source, so a mixed
    present/absent triad can only be the serialisation artifact above — exactly
    what should read as malformed.

    That pin describes the SUPPORTED configuration rather than an enforced one:
    ``MCPConfig.command`` spawns an explicit override verbatim and nothing gates
    ambient on ``ServerInfo.version``. It does not weaken the clause — a foreign
    server that did report a partial triad degrades to absent, which is the
    fail-soft and #498-safe direction — but the premise is worth stating at its
    real strength.

    The all-``None`` triad is of course untouched: that is a probe with no
    reading yet, not an incomplete one.

    Guarding here rather than at each call site follows #745's shape: this is the
    boundary every consumer already goes through, so
    :func:`project_recordable_ambient`, :func:`project_session_state` and the
    freshness tracker inherit it and cannot disagree. A non-finite reading then
    reads as an ABSENT reading — the branch ``c11`` already handles, and the
    #498-safe direction, since declining can only leave the graduated fan regime
    and never enter it.

    Args:
        status: The MCP ambient status from ``RoastSessionState``.

    Returns:
        The ``(temperature_c, humidity_percent, pressure_hpa)`` triad when
        ``status.status == "ok"``, ``status.ambient_running``, and the reading
        is well formed — every member finite, and the three either all present
        or all absent. Else ``(None, None, None)`` — the MCP's own fail-soft
        contract for a disabled/unavailable probe, extended to a
        stopped-but-``ok`` runtime and to a malformed reading.
    """
    if not ambient_reading_is_live(status):
        return None, None, None
    triad = (status.temperature_c, status.humidity_percent, status.pressure_hpa)
    if any(value is not None and not math.isfinite(value) for value in triad):
        return None, None, None
    present = [value is not None for value in triad]
    if any(present) and not all(present):
        return None, None, None
    return triad


def _payload_float(payload: dict[str, EventPayloadValue], key: str) -> float | None:
    """Read a finite numeric payload field as a float, or ``None``.

    Booleans are rejected (``bool`` is an ``int`` subclass but never a valid
    timestamp), as are non-finite values — the result feeds a clock delta, so a
    garbage value must collapse to "absent" rather than poison the origin.
    """
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        return None
    return numeric


def event_backdate_seconds(event: EventSnapshot, *, onset_key: str) -> float | None:
    """Return the MCP-domain backdating delta for a backdated milestone event.

    coffee-roaster-mcp v0.1.7 (#169/#170) backdates the ``beans_added`` /
    ``first_crack_detected`` event ``monotonic_seconds`` to the turning-point /
    crack-onset instant and preserves the confirmation tick in the payload. This
    returns ``confirmed_at_monotonic_seconds − onset`` — a duration computed
    **entirely within the MCP monotonic domain**, so it is safe to subtract from
    the agent's own ``time.monotonic`` receive-tick (the agent receives the event
    at ≈ the confirmation moment). It is *never* an absolute MCP timestamp:
    cross-process monotonic clocks are not comparable, so this only ever returns a
    domain-free delta.

    The onset is read from ``payload[onset_key]`` when present (the in-domain pair
    keeps the subtraction self-consistent) and falls back to the event's own
    backdated ``monotonic_seconds`` (which the server sets equal to that field).

    Args:
        event: The backdated milestone event snapshot.
        onset_key: The payload key holding the backdated onset in the MCP domain
            (``"turning_point_monotonic_seconds"`` for T0,
            ``"detected_at_monotonic_seconds"`` for FC).

    Returns:
        The non-negative backdate delta in seconds, or ``None`` when the v0.1.7
        ``confirmed_at_monotonic_seconds`` field is absent (a manual mark or a
        pre-0.1.7 payload), the onset is unreadable, or the delta is negative /
        non-finite (a malformed payload). ``None`` means "stamp at receive-tick",
        the conservative pre-backdating behaviour.
    """
    confirmed = _payload_float(event.payload, "confirmed_at_monotonic_seconds")
    if confirmed is None:
        return None
    onset = _payload_float(event.payload, onset_key)
    if onset is None:
        onset = event.monotonic_seconds
    delta = confirmed - onset
    if not math.isfinite(delta) or delta < 0.0:
        return None
    return delta


def _latest_backdate_seconds(
    events: Sequence[EventSnapshot], *, kind: str, onset_key: str
) -> float | None:
    """Return the backdate delta of the most recent event of ``kind``.

    Both milestones are singletons in a session, but iterating in reverse keeps
    the helper correct (and cheap) regardless of how many events precede them.
    """
    for event in reversed(events):
        if event.kind == kind:
            return event_backdate_seconds(event, onset_key=onset_key)
    return None


class MalformedCommandResultError(Exception):
    """An MCP command result's event payload is missing an expected field, or
    carries a well-typed but out-of-range one.

    Raised by :func:`applied_state_from_event` when ``heat_level_percent`` /
    ``fan_level_percent`` / ``cooling_on`` are absent, the wrong type, or (for
    the two integers) outside the 0-100 percent bound
    :class:`~roastpilot_agent.models.AppliedRoasterState` enforces — the MCP's
    own contract guarantees all three, in range, on ``beans_dropped`` and
    ``fault`` (`coffee_roaster_mcp.session.complete_reserved_driver_drop_snapshot`
    / `default_emergency_safety_payload`), so this only fires against a
    genuinely malformed or out-of-contract payload. Every caller of this
    function (the adapter's ``_applied_state_or_none``, the replay fallback)
    catches ONLY this one exception type to detect "payload could not be
    parsed" — so a pydantic ``ValidationError`` from an out-of-range value
    must never escape this function directly; it is translated into this type
    (Codex follow-up on #509/#507: an out-of-range value previously escaped as
    a raw ``ValidationError``, bypassing that single choke point and
    recreating the exact treat-drop-as-failed divergence the ``None`` design
    exists to prevent). Never fabricate a guessed applied state from a
    partial/invalid payload.
    """


def applied_state_from_event(event: EventSnapshot) -> AppliedRoasterState:
    """Extract the driver's applied heat/fan/cooling state from a command event.

    ``drop_beans`` and ``emergency_stop`` change heat/fan/cooling as a
    hardware side effect of the MCP command itself (not through a separate
    ``set_targets`` call), so the applied state has to come from the
    command's own result rather than a later telemetry poll. The MCP always
    carries it on the resulting event's payload (``beans_dropped`` /
    ``fault``) — see :class:`MalformedCommandResultError`.

    Args:
        event: The ``EventSnapshot`` returned by the drop/emergency-stop tool
            call (``EventCommandResult.event``).

    Returns:
        The applied roaster state the driver actually set.

    Raises:
        MalformedCommandResultError: A required field is missing, the wrong
            type, or (heat/fan) outside the 0-100 percent bound.
    """
    heat = event.payload.get("heat_level_percent")
    fan = event.payload.get("fan_level_percent")
    cooling_on = event.payload.get("cooling_on")
    if isinstance(heat, bool) or not isinstance(heat, int):
        raise MalformedCommandResultError(
            f"{event.kind!r} event payload missing integer heat_level_percent: {heat!r}"
        )
    if isinstance(fan, bool) or not isinstance(fan, int):
        raise MalformedCommandResultError(
            f"{event.kind!r} event payload missing integer fan_level_percent: {fan!r}"
        )
    if not isinstance(cooling_on, bool):
        raise MalformedCommandResultError(
            f"{event.kind!r} event payload missing boolean cooling_on: {cooling_on!r}"
        )
    try:
        return AppliedRoasterState(
            heat_level_percent=heat,
            fan_level_percent=fan,
            cooling_on=cooling_on,
        )
    except ValidationError as exc:
        # A well-typed-but-out-of-range value (e.g. heat=101 or fan=-1) —
        # AppliedRoasterState's own Field(ge=0, le=100) bounds raise here.
        # Translated into the ONE exception type every caller catches (see
        # MalformedCommandResultError's docstring) rather than letting a raw
        # ValidationError escape this function.
        raise MalformedCommandResultError(
            f"{event.kind!r} event payload has an out-of-range applied state "
            f"(heat_level_percent={heat!r}, fan_level_percent={fan!r}): {exc}"
        ) from exc


def ambient_reading_token(status: AmbientStatus) -> float | None:
    """Return an opaque identity token for the MCP's current ambient reading.

    The token is ``last_reading_monotonic_seconds`` — an absolute ``time.monotonic``
    stamp from the **MCP child process** (D6). It is used **only for equality
    comparison against a previously observed token**, never as a timestamp and
    never in arithmetic against the agent's clock: cross-process monotonic
    clocks are not comparable (the rule :meth:`RoastController._backdated_now`
    states and this module's backdating deltas already observe). A change in the
    token means "the MCP took a new reading"; the elapsed time since that change
    is then measured entirely in the agent's own clock domain by
    :meth:`RoasterControlAdapter.read_telemetry`.

    **A non-finite stamp is not a token (#745b).** Equality is the whole
    mechanism here, and ``NaN`` is unequal to itself under IEEE-754, so a
    malformed MCP or child response carrying ``NaN`` makes every tick look like
    a *new* reading: the derived age is re-based to ``now`` every tick, never
    advances past ``0.0``, and the controller's range check upstream — which is
    written to fail closed on ``NaN``/negative *ages* — never sees anything but
    a perfectly fresh one. A frozen value stays permanently "fresh", which is
    the one thing the freshness clock exists to prevent. ``±inf`` is rejected
    with it: it compares equal to itself and so would not defeat the clock, but
    a non-finite stamp is malformed either way and there is no reason to carry
    one. No type guard is needed alongside it, unlike :func:`_payload_float`:
    that reads an untyped ``EventPayloadValue`` mapping, whereas
    ``AmbientStatus.last_reading_monotonic_seconds`` is a pydantic-validated
    ``float | None``, so the only way a value survives validation and is still
    unusable is by being non-finite (pydantic's ``allow_inf_nan`` default).

    Rejecting here rather than at the call site is deliberate: the token's
    identity semantics are what ``NaN`` breaks, so the guard belongs at the
    boundary every consumer already goes through. An unusable stamp reads as
    "no reading", which the age tracker already treats as age-unknown and the
    controller already fails closed on — the reading is declined and ``c11``
    takes its absent-ambient path, the #498-safe direction.

    Args:
        status: The MCP ambient status from ``RoastSessionState``.

    Returns:
        The reading's identity token, or ``None`` when the runtime holds no
        reading at all (its ``AmbientRuntimeSnapshot`` nulls the stamp and the
        triad together, so an absent token means an absent reading) or when the
        stamp is not a finite number.
    """
    stamp = status.last_reading_monotonic_seconds
    if stamp is None or not math.isfinite(stamp):
        return None
    return stamp


def ambient_reading_is_malformed(status: AmbientStatus) -> bool:
    """Whether a live ambient runtime published an unusable reading (#758).

    This composes the existing liveness and recordability projections rather
    than duplicating their rejection rules.  A live runtime that has not
    sampled yet is absent, not malformed: all four reading fields are ``None``
    in that state.  Unknown and non-live states likewise fail toward "not
    malformed", preserving the existing quiet absent-probe behaviour.

    Args:
        status: The MCP ambient status from ``RoastSessionState``.

    Returns:
        ``True`` only when the runtime is affirmatively live, it published at
        least one reading field, and the recordable projection voids the triad.
    """
    if not ambient_reading_is_live(status):
        return False
    reading = (
        status.temperature_c,
        status.humidity_percent,
        status.pressure_hpa,
        status.last_reading_monotonic_seconds,
    )
    if all(value is None for value in reading):
        return False
    return project_recordable_ambient(status) == (None, None, None)


def project_recordable_ambient(
    status: AmbientStatus,
) -> tuple[float | None, float | None, float | None]:
    """The ambient triad, but only when it is worth RECORDING (#745).

    Strictly narrower than :func:`project_live_ambient`: it additionally
    requires a usable :func:`ambient_reading_token`, i.e. a reading whose
    freshness can even be established. Everything the live projection rejects is
    rejected here too — including a triad with a non-finite member (#752), which
    is guarded there rather than here precisely so this predicate stays a pure
    narrowing. Without that extra clause the two
    #745 fixes leave a hole between them — a ``NaN`` stamp on an otherwise
    ``ok``/running status makes the live advisor DECLINE the reading (the age
    is unknown, and the controller fails closed on that), while the
    charge-instant capture would still have persisted the numeric triad. The
    run would read back as "had ambient", and #737's offline eval would stamp
    that value into every replayed context — reasoning on a reading the live
    advisor rejected, which is precisely the mislabelled RP-B arm (#709) that
    #745 exists to remove. One predicate, so the two cannot disagree **about
    whether a real, dateable reading existed at charge**.

    That is deliberately narrower than "the advisor reasoned on ambient", and
    the difference is worth stating precisely rather than leaving a half-true
    claim in a safety-adjacent docstring. The doctrine applies two further
    clauses this predicate does not (see below), so a run CAN carry a recorded
    triad while every advisory tick declined the reading: a running-but-not-
    polled probe holding a finite, unchanging stamp — the one freeze path
    ``ambient_running`` cannot catch, documented on
    :meth:`RoasterControlAdapter._observe_ambient_age` — or a runtime that stops
    AFTER charge. Today the only signal for that is a run-id-less process log,
    which is the same gap #742 raises for doctrine retirement and is tracked
    there. **A populated ambient column is therefore not evidence that the
    doctrine saw ambient**; scoring a c11 arm needs #742's per-run record.

    It deliberately does **not** apply the doctrine's
    ``max_reading_age_seconds`` bound, and is not gated on the doctrine being
    enabled. Those are c11 policy about what may be REASONED on this tick; this
    answers the different and older question (#342/D85) of whether there is a
    real, dateable reading of the room to record at charge. A corpus that only
    captured ambient while c11 happened to be enabled would be useless for the
    analysis the column was added for.

    :func:`project_live_ambient` is deliberately left alone. The dashboard's
    Room tile reports what the probe last said and #741 already settled when it
    blanks; this column reports the room at charge for later analysis and must
    not carry a reading nothing can date. Different questions, so a stricter
    predicate rather than a change to the shared one.

    Args:
        status: The MCP ambient status from ``RoastSessionState``.

    Returns:
        The ``(temperature_c, humidity_percent, pressure_hpa)`` triad when the
        reading is both live and dateable, else ``(None, None, None)``.
    """
    if ambient_reading_token(status) is None:
        return None, None, None
    return project_live_ambient(status)


def project_session_state(
    state: RoastSessionState,
    *,
    age_seconds: float,
    ambient_age_seconds: float | None = None,
) -> RoastTelemetry | None:
    """Project an MCP ``RoastSessionState`` into the controller's ``RoastTelemetry``.

    Returns ``None`` when no usable reading exists — no device state, or bean/
    environment temperature absent or non-finite (the mock driver reports
    ``connected`` with null temperatures during pre-roast). ``RoastTelemetry``
    requires both usable temperatures, so a partial or malformed reading is
    "no telemetry", not a zero reading. Non-finite derived rates are instead
    projected as ``None`` individually: valid temperatures remain usable while
    existing missing-rate gates decline rate-dependent control for that tick.

    Detection booleans come from the contract-checked Literal status fields
    (``t0_status.status`` / ``first_crack_status.status``), not the latched
    ``*_at_utc`` timestamps. The backdating deltas (#337) come from the matching
    ``beans_added`` / ``first_crack_detected`` event payloads (v0.1.7), surfaced
    as in-domain durations the controller subtracts from its receive-tick clock.
    Finite derived metrics (RoR) are passed through from MCP, never recomputed
    (plan §2).
    ``age_seconds`` is supplied by the caller — the session state carries no
    per-reading wall-clock age. ``ambient_age_seconds`` is likewise
    caller-supplied (#732) for the same reason, and defaults to ``None`` =
    "age unknown", the fail-closed value for callers that do not track it."""
    device = state.device_state
    if device is None or device.bean_temp_c is None or device.env_temp_c is None:
        return None
    malformed_temperatures = [
        field_name
        for field_name, value in (
            ("bean_temp_c", device.bean_temp_c),
            ("env_temp_c", device.env_temp_c),
        )
        if not math.isfinite(value)
    ]
    for field_name in malformed_temperatures:
        _warn_non_finite_telemetry_field(field_name)
    if malformed_temperatures:
        return None
    bean_ror_c_per_min = _finite_derived_metric_or_none(
        "bean_ror_c_per_min", state.bean_ror_c_per_min
    )
    env_ror_c_per_min = _finite_derived_metric_or_none("env_ror_c_per_min", state.env_ror_c_per_min)
    ambient_temp_c, ambient_humidity_pct, ambient_pressure_hpa = project_live_ambient(
        state.ambient_status
    )
    return RoastTelemetry(
        bean_temp_c=device.bean_temp_c,
        env_temp_c=device.env_temp_c,
        age_seconds=age_seconds,
        bean_ror_c_per_min=bean_ror_c_per_min,
        env_ror_c_per_min=env_ror_c_per_min,
        t0_detected=state.t0_status.status == "detected",
        first_crack_detected=state.first_crack_status.status == "detected",
        cooling_on=state.cooling_on,
        mic_status=project_mic_status(state.first_crack_status),
        t0_backdate_seconds=_latest_backdate_seconds(
            state.events,
            kind="beans_added",
            onset_key="turning_point_monotonic_seconds",
        ),
        first_crack_backdate_seconds=_latest_backdate_seconds(
            state.events,
            kind="first_crack_detected",
            onset_key="detected_at_monotonic_seconds",
        ),
        ambient_temp_c=ambient_temp_c,
        ambient_humidity_pct=ambient_humidity_pct,
        ambient_pressure_hpa=ambient_pressure_hpa,
        ambient_age_seconds=None if ambient_temp_c is None else ambient_age_seconds,
    )


def _finite_derived_metric_or_none(field_name: str, value: float | None) -> float | None:
    """Return a finite derived metric, warning once before voiding garbage."""
    if value is None or math.isfinite(value):
        return value
    _warn_non_finite_telemetry_field(field_name)
    return None


def _warn_non_finite_telemetry_field(field_name: str) -> None:
    """Log a field-only warning once, without echoing untrusted wire values."""
    if field_name in _WARNED_NON_FINITE_TELEMETRY_FIELDS:
        return
    _WARNED_NON_FINITE_TELEMETRY_FIELDS.add(field_name)
    _log.warning(
        "MCP telemetry field %s is non-finite; treating the field as absent",
        field_name,
    )


@dataclass(frozen=True)
class RunStartIdentity:
    """Private offline claim from Start, distinct from control identity."""

    epoch: int
    session_id: str | None = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.epoch) is not int or self.epoch < 0:
            raise TypeError("invalid run identity epoch")
        if self.session_id is not None and type(self.session_id) is not str:
            raise TypeError("invalid run identity")


_RUN_IDENTITY_CAPACITY = 4096


@dataclass(frozen=True)
class _IdentitySnapshot:
    generation: int
    started_session_id: str | None
    started_child_epoch: int | None
    transport_child_epoch: int | None


@dataclass(frozen=True)
class _ProjectionAnchors:
    last_elapsed: float | None
    last_change_monotonic: float | None
    last_ambient_token: float | None
    ambient_token_change_monotonic: float | None


def _project_human_view(
    state: RoastSessionState, anchors: _ProjectionAnchors, *, now: float
) -> tuple[RoastTelemetry | None, _ProjectionAnchors]:
    """Project telemetry and propose anchor updates without committing them."""
    elapsed, change = anchors.last_elapsed, anchors.last_change_monotonic
    if elapsed is None or state.elapsed_monotonic_seconds != elapsed:
        elapsed, change = state.elapsed_monotonic_seconds, now
    age = 0.0 if change is None else now - change

    status = state.ambient_status
    token = ambient_reading_token(status) if ambient_reading_is_live(status) else None
    if token is None:
        ambient_token, ambient_change, ambient_age = None, None, None
    else:
        ambient_token = anchors.last_ambient_token
        ambient_change = anchors.ambient_token_change_monotonic
        if ambient_change is None or token != ambient_token:
            ambient_token, ambient_change = token, now
        ambient_age = now - ambient_change

    telemetry = project_session_state(state, age_seconds=age, ambient_age_seconds=ambient_age)
    return telemetry, _ProjectionAnchors(elapsed, change, ambient_token, ambient_change)


class RoasterControlAdapter:
    """Adapts :class:`RoasterMCPClient` to the controller's ``StateReader`` and
    ``CommandExecutor`` protocols (E9 wiring seam).

    Three concerns the raw client does not cover for the tick loop:

    - ``set_targets`` fans a single heat/fan target out to ``set_heat`` then
      ``set_fan``. Heat is the safety-critical lever, applied first: a fail-safe
      heat-off lands even if the paired fan write then fails (the failure raises
      and the controller records ``COMMAND_FAILED``). The real-Hottop ordering
      is confirmed under E12 hardware validation.
    - ``read_telemetry`` projects ``get_roast_state`` and derives the reading's
      **age** from a stalled session clock: ``age_seconds`` grows only while
      ``elapsed_monotonic_seconds`` stops advancing across reads, so the
      stale-telemetry safety fault (``evaluate_telemetry_validity``) can actually
      fire against a wedged-but-alive server — a hardcoded ``0.0`` would make it
      structurally unreachable.
    - It retains the last raw ``RoastSessionState`` (``last_state``) so the runner
      can persist ``raw_state_json`` / ``development_percent`` / ``mcp_phase``,
      which live on the session state, not on the projected ``RoastTelemetry``.

    Transport failures (``MCPConnectionError`` / ``MCPToolTimeoutError``) are
    **not** caught here — they propagate so the controller's consecutive-failure
    rules see them as read/command faults (never a silent reconnect-and-continue)."""

    def __init__(
        self,
        client: RoasterMCPClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        _track_run_identity: bool = False,
    ) -> None:
        if type(_track_run_identity) is not bool:
            raise TypeError("invalid identity tracking choice")
        self._track_run_identity = _track_run_identity
        self._run_identity_epoch = 0
        self._run_identity_claim: str | None = None
        self._run_identity_contradicted = False
        self._run_identity_reason: str | None = None
        self._run_identity_history: dict[str, int] = {}
        self._run_identity_pending = 0
        self._client = client
        self._clock = clock
        self._fixed_zero_transport: MCPServerProcess | None = None
        self._timing_evidence_pin: TimingEvidencePin | None = None
        self._identity_generation: int = 0
        self._started_child_epoch: int | None = None
        self._last_containment_result: ContainmentResult | None = None
        self._last_state: RoastSessionState | None = None
        self._started_session_id: str | None = None
        self._last_elapsed: float | None = None
        self._last_change_monotonic: float | None = None
        self._last_ambient_token: float | None = None
        self._ambient_token_change_monotonic: float | None = None

    @classmethod
    def from_process(
        cls, transport: "MCPServerProcess", *, clock: Callable[[], float] = time.monotonic
    ) -> "RoasterControlAdapter":
        """Bind Start, evidence reads and containment to the same MCP process."""
        adapter = cls(RoasterMCPClient(transport.call_tool), clock=clock)
        adapter._fixed_zero_transport = transport
        return adapter

    @property
    def last_state(self) -> RoastSessionState | None:
        """The most recent raw ``RoastSessionState`` read (``None`` before the
        first read). Source of the persisted ``raw_state_json`` / dev% / MCP
        phase fields the projected telemetry drops."""
        return self._last_state

    @property
    def latest_fault_session_id(self) -> str | None:
        """Return the current telemetry identity or, before telemetry, Start's identity."""
        state = self._last_state
        if state is not None:
            return state.session_id
        return self._started_session_id

    @property
    def run_started_session_id(self) -> str | None:
        """Return the MCP session this run's own Start confirmed (#1150).

        Unlike :attr:`latest_fault_session_id`, this never follows telemetry
        to a later or earlier session: it is set only by a successful Start
        and cleared before each new run.
        """
        return self._started_session_id

    def reset_session_identity_for_new_run(self) -> None:
        """Clear cached session identity before a new Agent run is published.

        A runner may become visible before its ``start_session`` write runs.
        Clearing synchronously prevents an e-stop in that interval from
        attaching a prior run's cached session to the new run.
        """
        self._reset_session_cache()
        try:
            self._advance_run_identity()
        except Exception:
            self._invalidate_run_identity()

    def _advance_run_identity(self) -> None:
        self._run_identity_epoch += 1
        self._run_identity_claim = None
        self._run_identity_contradicted = False

    def _invalidate_run_identity(self) -> None:
        self._run_identity_reason = "invalid identity history"
        self._run_identity_claim = None

    @property
    def run_start_identity(self) -> RunStartIdentity:
        """Return a redacted claim only for an enabled, intact offline tracker."""
        claim = self._run_identity_claim
        if (
            not self._track_run_identity
            or self._run_identity_reason is not None
            or self._run_identity_pending
        ):
            claim = None
        return RunStartIdentity(self._run_identity_epoch, claim)

    def _record_run_start(self, epoch: int, session_id: str) -> None:
        if not self._track_run_identity or self._run_identity_reason is not None:
            return
        if (
            type(session_id) is not str
            or not 1 <= len(session_id) <= 128
            or session_id != session_id.strip()
            or "\x00" in session_id
        ):
            self._invalidate_run_identity()
            return
        session_id.encode("utf-8")
        previous = self._run_identity_history.get(session_id)
        if previous is None:
            if len(self._run_identity_history) >= _RUN_IDENTITY_CAPACITY:
                self._invalidate_run_identity()
                return
            self._run_identity_history[session_id] = epoch
        elif previous != epoch:
            if self._run_identity_claim == session_id or epoch == self._run_identity_epoch:
                self._run_identity_contradicted = True
                self._run_identity_claim = None
            return
        if epoch != self._run_identity_epoch or self._run_identity_contradicted:
            return
        if self._run_identity_claim not in (None, session_id):
            self._run_identity_contradicted = True
            self._run_identity_claim = None
        else:
            self._run_identity_claim = session_id

    def _reset_session_cache(self) -> None:
        self._timing_evidence_pin = None
        self._identity_generation += 1
        self._last_state = None
        self._started_session_id = None
        self._started_child_epoch = None
        self._last_elapsed = None
        self._last_change_monotonic = None
        self._last_ambient_token = None
        self._ambient_token_change_monotonic = None
        self._last_containment_result = None

    def _human_session_id(self) -> str | None:
        """Project the exact adapter identity for private B2 composition."""
        return self.latest_fault_session_id

    def _human_child_epoch(self) -> int | None:
        """Project this adapter's current attached child for private B2 composition."""
        transport = self._fixed_zero_transport
        return None if transport is None else transport.child_epoch

    def _prepare_human_session_identity(self) -> bool:
        """Reset only before this transport's private one-shot Start is attempted."""
        transport = self._fixed_zero_transport
        if transport is None or transport._human_start_state is not StartAttemptState.UNATTEMPTED:  # pyright: ignore[reportPrivateUsage]
            return False
        self._reset_session_cache()
        return (
            self._started_session_id is None
            and self._started_child_epoch is None
            and self._last_state is None
        )

    def _identity_snapshot(self) -> _IdentitySnapshot:
        transport = self._fixed_zero_transport
        return _IdentitySnapshot(
            self._identity_generation,
            self._started_session_id,
            self._started_child_epoch,
            None if transport is None else transport.child_epoch,
        )

    def _projection_anchors(self) -> _ProjectionAnchors:
        return _ProjectionAnchors(
            self._last_elapsed,
            self._last_change_monotonic,
            self._last_ambient_token,
            self._ambient_token_change_monotonic,
        )

    async def read_session_presence(self) -> SessionPresence:
        """Read the current child's typed MCP session-presence snapshot.

        This deliberately calls ``get_server_info`` for every clearance proof;
        the adapter never derives no-session state from cached telemetry or a
        failed ``get_roast_state`` call.  Older MCP responses omit the field
        and therefore fail closed.
        """
        return await self._client._get_session_presence()  # pyright: ignore[reportPrivateUsage]

    async def read_fault_acknowledgement_state(self, session_id: str) -> FaultAcknowledgementState:
        """Read and bind the MCP's current session for a fault acknowledgement proof."""
        # ``stop_cooling`` now binds its recovery write to ``expected_session_id``.
        # Read the current authoritative state first; the runner serializes this
        # proof and its possible exact-session write.
        state = await self._client._get_fault_control_readback()  # pyright: ignore[reportPrivateUsage]
        if state.session_id != session_id:
            raise ValueError("fault acknowledgement session does not match latest state")
        device = state.device_state
        if device is None:
            raise ValueError("fault acknowledgement state has no device state")
        if (
            state.heat_level_percent != device.heat_level_percent
            or state.fan_level_percent != device.fan_level_percent
            or state.cooling_on is not device.cooling_on
        ):
            raise ValueError("fault acknowledgement state controls disagree")
        # FaultControlReadback accepts only Literal["fault"] at parsing.
        if state.phase != "fault":  # pragma: no cover
            raise ValueError("fault acknowledgement state is not faulted")
        return FaultAcknowledgementState(
            session_id=state.session_id,
            mcp_phase=state.phase,
            active=state.active,
            device_connected=device.connected,
            heat_level_percent=device.heat_level_percent,
            fan_level_percent=device.fan_level_percent,
            cooling_on=device.cooling_on,
        )

    async def stop_cooling_for_fault_acknowledgement(
        self, expected_session_id: str
    ) -> FaultCoolingStopResult:
        """Issue one cooling-stop command and project its typed proof."""
        result = await self._client._execute_fault_control(  # pyright: ignore[reportPrivateUsage]
            "stop_cooling", {"expected_session_id": expected_session_id}
        )
        payload = result.event.payload
        recovery_after_fault = payload.get("recovery_after_fault")
        heat_level_percent = payload.get("heat_level_percent")
        fan_level_percent = payload.get("fan_level_percent")
        cooling_on = payload.get("cooling_on")
        if (
            result.phase != "fault"
            or result.event.kind != "cooling_stopped"
            or recovery_after_fault is not True
            or type(heat_level_percent) is not int
            or type(fan_level_percent) is not int
            or cooling_on is not False
        ):
            raise ValueError("fault acknowledgement cooling stop result is malformed")
        return FaultCoolingStopResult(
            session_id=result.session_id,
            phase=result.phase,
            event_kind=result.event.kind,
            recovery_after_fault=recovery_after_fault,
            heat_level_percent=heat_level_percent,
            fan_level_percent=fan_level_percent,
            cooling_on=cooling_on,
        )

    async def read_fault_control_state(self, session_id: str) -> FaultControlState:
        """Read one exact MCP fault session for a terminal lease action."""
        state = await self._client._get_fault_control_readback(  # pyright: ignore[reportPrivateUsage]
            session_id
        )
        if state.session_id != session_id:
            raise ValueError("terminal fault control session does not match a fault state")
        device = state.device_state
        if device is None or not device.connected:
            raise ValueError("terminal fault control state has no connected device")
        if (
            state.heat_level_percent != device.heat_level_percent
            or state.fan_level_percent != device.fan_level_percent
            or state.cooling_on is not device.cooling_on
        ):
            raise ValueError("terminal fault control state controls disagree")
        return FaultControlState(
            session_id=state.session_id,
            mcp_phase=state.phase,
            active=state.active,
            device_connected=device.connected,
            heat_level_percent=device.heat_level_percent,
            fan_level_percent=device.fan_level_percent,
            cooling_on=device.cooling_on,
            beans_added=state.beans_added_at_utc is not None,
            beans_dropped=state.beans_dropped_at_utc is not None,
        )

    async def read_latest_fault_control_state(self) -> FaultControlState:
        """Read the MCP's latest fault session for terminal identity proof."""
        state = await self._client._get_fault_control_readback()  # pyright: ignore[reportPrivateUsage]
        device = state.device_state
        if state.phase != "fault" or device is None or not device.connected:
            raise ValueError("latest terminal fault control state is unavailable")
        if (
            state.heat_level_percent != device.heat_level_percent
            or state.fan_level_percent != device.fan_level_percent
            or state.cooling_on is not device.cooling_on
        ):
            raise ValueError("latest terminal fault control controls disagree")
        return FaultControlState(
            session_id=state.session_id,
            mcp_phase=state.phase,
            active=state.active,
            device_connected=device.connected,
            heat_level_percent=device.heat_level_percent,
            fan_level_percent=device.fan_level_percent,
            cooling_on=device.cooling_on,
            beans_added=state.beans_added_at_utc is not None,
            beans_dropped=state.beans_dropped_at_utc is not None,
        )

    async def write_fault_control(
        self, action: OperatorAction, *, expected_session_id: str
    ) -> None:
        """Issue one exact-session terminal fault write without holding an arbiter for readback."""
        if action is OperatorAction.EMERGENCY_STOP:
            result = await self._client._execute_fault_control(  # pyright: ignore[reportPrivateUsage]
                "emergency_stop",
                {"reason": "terminal fault control", "expected_session_id": expected_session_id},
            )
            if (
                result.session_id != expected_session_id
                or result.phase != "fault"
                or result.event.kind != "fault"
                or result.event.payload.get("driver_safety_method_called") is not True
                or result.event.payload.get("driver_error") is not None
            ):
                raise ValueError("terminal emergency stop is unconfirmed")
        elif action is OperatorAction.START_COOLING:
            result = await self._client._execute_fault_control(  # pyright: ignore[reportPrivateUsage]
                "start_cooling", {"expected_session_id": expected_session_id}
            )
            if (
                result.session_id != expected_session_id
                or result.phase != "fault"
                or result.event.kind != "cooling_started"
            ):
                raise ValueError("terminal start cooling is unconfirmed")
        elif action in (OperatorAction.STOP_COOLING, OperatorAction.STOP_COOLING_AND_ACKNOWLEDGE):
            result = await self._client._execute_fault_control(  # pyright: ignore[reportPrivateUsage]
                "stop_cooling", {"expected_session_id": expected_session_id}
            )
            if (
                result.session_id != expected_session_id
                or result.phase != "fault"
                or result.event.kind != "cooling_stopped"
            ):
                raise ValueError("terminal stop cooling is unconfirmed")
        elif action is OperatorAction.DROP_BEANS:
            result = await self._client._execute_fault_control(  # pyright: ignore[reportPrivateUsage]
                "drop_beans", {"expected_session_id": expected_session_id}
            )
            if (
                result.session_id != expected_session_id
                or result.phase != "fault"
                or result.event.kind != "beans_dropped"
            ):
                raise ValueError("terminal drop is unconfirmed")
        else:
            raise ValueError("unsupported terminal fault action")
        return None

    async def read_telemetry(self) -> RoastTelemetry | None:
        return self._project_telemetry(await self._client.get_roast_state())

    async def read_human_evidence(self) -> HumanReadEvidence:
        """Return one reading with raw temperatures and child-bound freshness evidence."""
        request_admitted_at = self._clock()
        before = self._identity_snapshot()
        read = await self._client._read_human_state()  # pyright: ignore[reportPrivateUsage]
        now = self._clock()
        after = self._identity_snapshot()
        bound = (
            self._fixed_zero_transport is not None
            and before == after
            and type(before.transport_child_epoch) is int
            and before.transport_child_epoch == before.started_child_epoch
            and isinstance(before.started_session_id, str)
            and read.state.session_id == before.started_session_id
        )
        bound_child_epoch = before.transport_child_epoch if bound else None
        telemetry, proposed = _project_human_view(read.state, self._projection_anchors(), now=now)
        evidence = HumanReadEvidence(
            telemetry=(
                telemetry
                if read.bean is RawTemperature.VALID and read.env is RawTemperature.VALID
                else None
            ),
            device_object=read.device_object,
            bean=read.bean,
            env=read.env,
            bean_temp_c=read.bean_temp_c,
            env_temp_c=read.env_temp_c,
            counters=read.counters,
            request_admitted_at=request_admitted_at,
            bound_child_epoch=bound_child_epoch,
        )
        if bound:
            self._last_elapsed = proposed.last_elapsed
            self._last_change_monotonic = proposed.last_change_monotonic
            self._last_ambient_token = proposed.last_ambient_token
            self._ambient_token_change_monotonic = proposed.ambient_token_change_monotonic
            self._last_state = read.state
        return evidence

    def _project_telemetry(self, state: RoastSessionState) -> RoastTelemetry | None:
        now = self._clock()
        if self._last_elapsed is None or state.elapsed_monotonic_seconds != self._last_elapsed:
            self._last_elapsed = state.elapsed_monotonic_seconds
            self._last_change_monotonic = now
        age = 0.0 if self._last_change_monotonic is None else now - self._last_change_monotonic
        self._last_state = state
        return project_session_state(
            state,
            age_seconds=age,
            ambient_age_seconds=self._observe_ambient_age(state.ambient_status, now=now),
        )

    def _observe_ambient_age(self, status: AmbientStatus, *, now: float) -> float | None:
        """Track how long the MCP's current ambient reading has been current (#732).

        Deliberately the same shape as the ``age_seconds`` derivation above, for
        the same reason: the freshness signal must live in the **agent's** clock
        domain. The MCP's ``last_reading_monotonic_seconds`` is used only as an
        opaque identity token (see :func:`ambient_reading_token`) — compared for
        *change*, never subtracted from anything — because cross-process
        ``time.monotonic`` clocks are not comparable.

        Freshness is tracked for a reading the MCP still HOLDS LIVE
        (:func:`ambient_reading_is_live`), not for whatever stamp the status
        happens to carry — one source of truth for "is there a live reading".
        That matters for the stopped-runtime case in particular: the MCP keeps
        reporting the frozen reading's stamp after ``ambient_running`` goes
        ``False``, so a token-only tracker would go on ageing a reading nothing
        consumes, and a runtime that resumed on that same preserved reading
        would inherit an age from before the outage. A reading that is no longer
        live therefore resets the tracker, and a probe that drops out and
        returns is aged from the reading it comes back with.

        **Liveness, NOT usability (#752).** The gate here is deliberately the
        liveness half only, where the projection this feeds applies both halves.
        A live runtime that publishes a non-finite value on one poll has not
        stopped holding its reading — the stamp still identifies the same
        reading — so the clock keeps running against it. Resetting on a
        malformed payload instead would re-base a demonstrably unrefreshed
        reading to ``0.0``, so a single bad tick would launder a stale value
        back into the doctrine's freshness bound and could re-enter the
        graduated fan regime. The age returned during such a tick is never
        consumed: :func:`project_session_state` nulls it along with the triad,
        because that projection applies the usability half too.

        Known and deliberate under-report: the age is measured from the agent's
        *first observation* of a token, so a reading already old when first seen
        reads as 0.0. Two distinct freeze paths bound that residue, and they are
        caught by different mechanisms — worth stating precisely, because the
        obvious reading (that ``ambient_running`` covers freezing generally) is
        wrong:

        * **Runtime stopped** — ``_stop_locked`` drops the reader while leaving
          ``status`` at ``"ok"``. Caught structurally by
          :func:`project_live_ambient`'s ``ambient_running`` gate; the age never
          has to notice.
        * **Runtime running but not polled** — the MCP polls ambient only for an
          active, id-matched session, so with no active session ``poll`` is
          skipped while the reader stays non-``None`` and ``status`` stays
          ``"ok"``. ``ambient_running`` is ``True`` here, so **only the age gate
          catches this one.** Unreachable on today's live path (the agent omits
          the session id, and the adapter is constructed once over a freshly
          spawned child, so first observation cannot predate the session), but
          it is the case that makes the age gate load-bearing rather than
          belt-and-braces.

        While a session IS being polled, an unchanging token means a live probe
        returning the same instant: ``poll`` attempts a read every
        ``poll_interval_seconds`` and demotes ``status`` to ``"unavailable"`` on
        failure.

        Args:
            status: The MCP ambient status from this tick's session state.
            now: The agent-clock instant of this read.

        Returns:
            Seconds since the current reading was first observed, or ``None``
            when the MCP holds no live, dateable reading — "age unknown", the
            fail-closed value.
        """
        token = ambient_reading_token(status) if ambient_reading_is_live(status) else None
        if token is None:
            self._last_ambient_token = None
            self._ambient_token_change_monotonic = None
            return None
        if self._ambient_token_change_monotonic is None or token != self._last_ambient_token:
            self._last_ambient_token = token
            self._ambient_token_change_monotonic = now
        return now - self._ambient_token_change_monotonic

    async def start_session(
        self, *, recording_origin: str | None = None, recording_roast_num: int | None = None
    ) -> None:
        """Start a new MCP roast session, optionally naming the recording.

        When ``recording_origin`` and ``recording_roast_num`` are both supplied,
        ``set_recording_metadata`` is called FIRST (v0.1.9, #176): the MCP only
        applies the origin slug + roast number to the export filename if the
        metadata is set before the session opens — set afterwards it silently
        falls back to session-id / roast 0 naming (verified on hardware). The
        metadata call is best-effort: a failure is logged and the roast proceeds
        (recording naming must never block a roast). When either argument is
        ``None`` the call is skipped and the MCP falls back safely.

        Args:
            recording_origin: A bean/origin slug for the export filename, or
                ``None`` to let the MCP fall back to its default naming.
            recording_roast_num: The per-origin roast counter, or ``None``.
        """
        # A new session must not inherit the previous roast's cached read. Until
        # the first read_telemetry tick lands, last_state (and the age tracking)
        # would otherwise expose the prior session's state — e.g. a stale mic
        # icon on a back-to-back roast (#200/Codex), or a stale raw_state_json /
        # dev% / mcp_phase persisted for the new run's first tick. Reset on start.
        try:
            run_epoch = self._run_identity_epoch
            if self._track_run_identity:
                self._run_identity_pending += 1
        except Exception:
            run_epoch = None
            self._invalidate_run_identity()
        self._reset_session_cache()
        # #732: the ambient tracker is age-tracking state exactly like the two
        # above and must reset with them. The MCP's stop path deliberately
        # PRESERVES the last ambient reading and its stamp, and a stop/start
        # pair need not have an intervening telemetry read — so on back-to-back
        # roasts through one adapter the first state of the new session can
        # carry the previous roast's token. Left unreset, that either ages the
        # new run's first reading from the old run's clock (passing a stale
        # reading as fresh) or declines it immediately and burns the new run's
        # one-shot decline warning on a phantom.
        if recording_origin is not None and recording_roast_num is not None:
            try:
                await self._client.set_recording_metadata(recording_origin, recording_roast_num)
            except Exception:
                # Recording naming is best-effort: never block the roast on it.
                # The MCP falls back to session-id / roast 0 naming.
                _log.warning(
                    "set_recording_metadata failed (origin=%r, roast_num=%r); "
                    "MCP will fall back to default recording naming",
                    recording_origin,
                    recording_roast_num,
                    exc_info=True,
                )
        transport = self._fixed_zero_transport
        child_epoch = transport.child_epoch if transport is not None else None
        result = await self._client.start_roast_session()
        self._started_session_id = result.session.session_id
        self._started_child_epoch = child_epoch
        try:
            if run_epoch is not None:
                self._record_run_start(run_epoch, result.session.session_id)
                if self._track_run_identity:
                    self._run_identity_pending -= 1
        except Exception:
            self._invalidate_run_identity()

    @property
    def last_containment_result(self) -> ContainmentResult | None:
        """Return diagnostic evidence of the latest attempt in this generation."""
        return self._last_containment_result

    async def read_timing_evidence(self) -> TimingEvidenceRead:
        """Read synthetic evidence for the exact started identity, without dispatch."""
        transport = self._fixed_zero_transport
        session_id = self._started_session_id
        outcome = TimingEvidenceReadOutcome
        if (
            transport is None
            or transport.timing_evidence_discovery is not ToolDiscovery.DISCOVERED
            or self._started_child_epoch != transport.child_epoch
            or type(session_id) is not str
            or not 1 <= len(session_id) <= 128
        ):
            return TimingEvidenceRead(outcome.NOT_ATTEMPTED)
        generation = self._identity_generation
        snapshot = self._identity_snapshot()
        result = await transport._read_timing_evidence(session_id)  # pyright: ignore[reportPrivateUsage]
        if generation != self._identity_generation or snapshot != self._identity_snapshot():
            return TimingEvidenceRead(outcome.IDENTITY_REJECTED)
        if result.outcome is outcome.EVIDENCE:
            admitted, pin = admit_record(result.record, self._timing_evidence_pin)
            if admitted is not outcome.EVIDENCE:
                return TimingEvidenceRead(admitted)
            self._timing_evidence_pin = pin
        return result

    async def _drop_beans_exact_session(self, identity: ExactDropIdentity) -> ExactDropReceipt:
        """Send once for an evaluated pin on the private started mock transport."""
        not_sent = ExactDropReceipt(ExactDropDisposition.NOT_SENT)
        transport = self._fixed_zero_transport
        pin = self._timing_evidence_pin
        if (
            type(identity) is not ExactDropIdentity
            or not identity.is_valid()
            or transport is None
            or transport.exact_drop_discovery is not ToolDiscovery.DISCOVERED
            or self._started_child_epoch != transport.child_epoch
            or self._started_session_id != identity.session_id
            or type(pin) is not TimingEvidencePin
        ):
            return not_sent
        record = pin.record
        if admit_record(record, None)[0] is not TimingEvidenceReadOutcome.EVIDENCE:
            return not_sent
        if (
            record.child_epoch != transport.child_epoch
            or record.session_id != identity.session_id
            or record.epoch_id != identity.clock_epoch_id
            or record.session_ownership_sequence != identity.ownership_sequence
            or record.evidence_sequence != identity.timing_evidence_sequence
        ):
            return not_sent
        session = transport._session  # pyright: ignore[reportPrivateUsage]
        if session is None:
            return not_sent
        snapshot = self._identity_snapshot()
        try:
            async with asyncio.timeout(transport._config.call_timeout_seconds):  # pyright: ignore[reportPrivateUsage]
                error, content, structured = await _call_strict_sdk(
                    session, "drop_beans_exact_session", identity.arguments()
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            return ExactDropReceipt(ExactDropDisposition.UNKNOWN)
        if (
            transport is not self._fixed_zero_transport
            or session is not transport._session  # pyright: ignore[reportPrivateUsage]
            or snapshot != self._identity_snapshot()
        ):
            return ExactDropReceipt(ExactDropDisposition.UNKNOWN)
        return decode_exact_drop_reply(error, content, structured, identity)

    async def contain_heat_fixed_zero(self) -> ContainmentResult:
        """Send one safety-approved fixed-zero request for the exact started session."""
        transport = self._fixed_zero_transport
        session_id = self._started_session_id
        if (
            transport is None
            or transport.fixed_zero_discovery is not ToolDiscovery.DISCOVERED
            or self._started_child_epoch != transport.child_epoch
            or not isinstance(session_id, str)
            or not 1 <= len(session_id) <= 128
        ):
            result = ContainmentResult(ContainmentOutcome.NOT_ATTEMPTED)
            self._last_containment_result = result
            return result
        generation = self._identity_generation
        try:
            result = await transport._contain_heat_fixed_zero(session_id)  # pyright: ignore[reportPrivateUsage]
        except asyncio.CancelledError:
            if self._identity_generation == generation:
                self._last_containment_result = ContainmentResult(
                    ContainmentOutcome.UNKNOWN_TRANSPORT
                )
            raise
        if self._identity_generation == generation:
            self._last_containment_result = result
        return result

    async def set_targets(self, *, heat_percent: int, fan_percent: int) -> None:
        await self._client.set_heat(heat_percent)
        await self._client.set_fan(fan_percent)

    async def _private_pre_fc_call(
        self, name: Literal["set_heat", "set_fan", "mark_first_crack"], value: int | None = None
    ) -> LeverReceipt | MarkReceipt:
        """Retain strict acknowledgements on the exact private started child."""
        if type(name) is not str or name not in ("set_heat", "set_fan", "mark_first_crack"):
            raise ValueError("private tool is unavailable")
        if name == "mark_first_crack":
            if value is not None:
                raise ValueError("private mark takes no lever value")
        elif type(value) is not int or not 0 <= value <= 100:
            raise ValueError("private lever requires an exact percentage")
        transport = self._fixed_zero_transport
        session_id = self._started_session_id
        if (
            transport is None
            or session_id is None
            or self._started_child_epoch != transport.child_epoch
            or transport._session is None  # pyright: ignore[reportPrivateUsage]
        ):
            raise MCPConnectionError("private command identity unavailable")
        session = transport._session  # pyright: ignore[reportPrivateUsage]
        snapshot = self._identity_snapshot()
        arguments: dict[str, object] = {}
        if name == "set_heat":
            arguments = {"heat_level_percent": value}
        elif name == "set_fan":
            arguments = {"fan_level_percent": value}
        async with asyncio.timeout(transport._config.call_timeout_seconds):  # pyright: ignore[reportPrivateUsage]
            error, content, structured = await _call_strict_sdk(session, name, arguments)
        if (
            transport is not self._fixed_zero_transport
            or session is not transport._session  # pyright: ignore[reportPrivateUsage]
            or snapshot != self._identity_snapshot()
        ):
            raise MCPConnectionError("private command identity displaced")
        raw = decode_private_receipt(name, error, content, structured, session_id, value)
        if raw is None:
            raise MCPConnectionError("private command acknowledgement invalid")
        if name == "mark_first_crack":
            typed = EventCommandResult.model_validate(raw)
            return MarkReceipt(
                session_id,
                typed.event.monotonic_seconds,
                typed.event_count,
                typed.event.recorded_at_utc,
                tuple(typed.event.payload.items()),
            )
        control = ControlCommandResult.model_validate(raw)
        return LeverReceipt(
            control.session_id,
            control.phase,
            control.heat_level_percent,
            control.fan_level_percent,
            control.cooling_on,
        )

    async def set_heat(self, heat_percent: int) -> None:
        """Set heat as one arbiter-visible MCP command."""
        await self._client.set_heat(heat_percent)

    async def set_fan(self, fan_percent: int) -> None:
        """Set fan as one arbiter-visible MCP command."""
        await self._client.set_fan(fan_percent)

    async def mark_beans_added(self) -> None:
        await self._client.mark_beans_added()

    async def mark_first_crack(self) -> None:
        await self._client.mark_first_crack()

    async def drop_beans(self) -> AppliedRoasterState | None:
        """Drop the beans and return the driver's applied post-drop state.

        ``drop_beans`` sets heat/fan/cooling as a hardware side effect of the
        command itself (mirrors: 0 % heat, 100 % fan, cooling on), so the
        applied state is read from the ``beans_dropped`` event's own payload
        (#507) rather than assumed by the controller.

        Returns ``None`` (rather than raising) when the payload is malformed
        or out-of-contract (#507 safety-review fix): the hardware drop has
        ALREADY happened by this point — the beans are out — so a payload
        parse failure must never surface as a caller-side exception. Every
        drop caller treats an exception as "the write itself failed" (no
        transition, ``COMMAND_FAILED``, safe to retry next tick); if this
        raised on a malformed-but-successful drop, the caller would wrongly
        hold DEVELOPMENT and re-fire ``drop_beans`` on a machine that already
        dropped — an FSM-vs-physical divergence. ``None`` lets every caller
        proceed exactly as it does today (transition, ``COMMAND_EXECUTED``)
        while simply not adopting a value into the commanded-value mirrors —
        stale-but-honest mirrors, never a fabricated value and never a
        spurious failure.
        """
        result = await self._client.drop_beans()
        return self._applied_state_or_none(result.event)

    async def start_cooling(self) -> None:
        await self._client.start_cooling()

    async def stop_cooling(self) -> None:
        await self._client.stop_cooling()

    async def emergency_stop(self, *, reason: str) -> AppliedRoasterState | None:
        """Fire the MCP emergency stop and return the driver's applied state.

        Mirrors :meth:`drop_beans`: ``emergency_stop`` sets heat/fan/cooling as
        a hardware side effect (heat 0 %, safe fan, cooling on), read from the
        resulting ``fault`` event's own payload (#507). Returns ``None`` on a
        malformed payload for the identical reason ``drop_beans`` does — the
        hardware stop already happened, so a parse failure must not surface as
        a caller-side exception (which every e-stop caller would otherwise
        treat as "the stop itself failed", queuing a needless heat-off retry
        on a machine that is already safely stopped)."""
        result = await self._client.emergency_stop(reason)
        if (
            result.event.payload.get("driver_safety_method_called") is not True
            or result.event.payload.get("driver_error") is not None
        ):
            raise ValueError("emergency stop driver confirmation is missing or failed")
        return self._applied_state_or_none(result.event)

    @staticmethod
    def _applied_state_or_none(event: EventSnapshot) -> AppliedRoasterState | None:
        """Parse the applied state, degrading a malformed payload to ``None``.

        Logs at WARNING with the malformed payload's keys (never the values —
        avoid amplifying whatever garbage is in a genuinely malformed
        payload into the log) so a real MCP contract regression is visible,
        without ever fabricating a guessed heat/fan/cooling value.
        """
        try:
            return applied_state_from_event(event)
        except MalformedCommandResultError:
            _log.warning(
                "%s event payload missing/malformed applied-state fields "
                "(keys present: %s); the hardware command already ran — "
                "proceeding without adopting a value into the commanded mirrors",
                event.kind,
                sorted(event.payload.keys()),
                exc_info=True,
            )
            return None

    async def export_roast_log(self) -> ExportRoastLogResult:
        """Export the roast log (the runner's completion step — not a control
        write, so it is outside the ``CommandExecutor`` protocol)."""
        return await self._client.export_roast_log()


# --- E5-S2: stdio child-process transport (D6) ---


class MCPConnectionError(Exception):
    """Typed failure for any MCP transport problem (dead child, broken
    pipe, protocol error). The controller's consecutive-failure rules map
    it to fail-closed — never silent reconnect-and-continue."""


class LaunchCompositionError(MCPConnectionError):
    """A launch refused before the child is spawned (#1078 C1).

    The message names the refusal and at most a key name, never a value or a
    path. It is an :class:`MCPConnectionError`, so it travels the existing
    startup-failure path and :meth:`MCPServerProcess.start` re-raises it
    unchanged.
    """

    def __init__(self, refusal: LaunchRefusal, key: str | None = None) -> None:
        """Build the error.

        Args:
            refusal: The domain refusal reason.
            key: The key name involved, if any.
        """
        super().__init__(refusal.name if key is None else f"{refusal.name}: {key}")
        self.refusal = refusal
        self.key = key


class MCPToolTimeoutError(MCPConnectionError):
    """An MCP call exceeded ``call_timeout_seconds`` — the child is wedged.

    Raising (instead of stalling the tick) is the E4-S2 safety-reviewer
    carry-forward: a hung ``get_roast_state`` — or worse, a hung
    ``emergency_stop`` — must surface as a failure the safety rules see.
    """


class MCPToolError(MCPConnectionError):
    """The server answered with ``isError`` — the call failed server-side."""


class ToolSession(Protocol):
    """The slice of mcp.ClientSession the transport needs (test seam)."""

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> object:
        """Execute one tool call and return the raw result object."""
        ...


class InitializableSession(ToolSession, Protocol):
    """A ToolSession that also supports the MCP initialize handshake."""

    async def initialize(self) -> object:
        """Run the MCP initialization handshake."""
        ...


@runtime_checkable
class ToolDiscoverySession(Protocol):
    """Separate read-only tool inventory capability of an initialized MCP session."""

    async def list_tools(self) -> object:
        """Read one tool inventory page."""
        ...


SessionFactory = Callable[
    [StdioServerParameters], AbstractAsyncContextManager[InitializableSession]
]

#: A best-effort, synchronous force-terminate of the spawned child process
#: tree, invoked whenever the current lifecycle cannot confirm clean teardown.
#: Returns ``True`` if a termination signal was actually delivered (a child was
#: known and alive), ``False`` otherwise. Injectable so fail-closed paths are
#: unit-testable without a real process.
ForceTerminate = Callable[[], bool]


def force_terminate_process_group(pid: int) -> bool:
    """Force-kill the child process *group* by pid (POSIX only).

    The transport spawns the child with ``start_new_session=True`` (the MCP
    SDK's ``_create_platform_compatible_process``), so the child is its own
    session/process-group leader and ``pgid == pid``. Sending ``SIGKILL`` to
    the group atomically reaps the child and anything it forked (the audio
    worker), which is exactly what a wedged-child shutdown needs.

    This is the uncatchable last resort after the owner exits unexpectedly or
    graceful teardown cannot be confirmed. SIGKILL (not a catchable SIGTERM the
    uncertain or wedged child may never service) is deliberate.

    POSIX-only: ``os.killpg``/``os.getpgid`` do not exist on Windows. This
    repo targets darwin/linux; on any other platform the helper is a no-op.

    Args:
        pid: The spawned child's OS process id (also its process-group id).

    Returns:
        ``True`` if ``SIGKILL`` was delivered to the group, ``False`` if the
        platform is unsupported or the process group was already gone.
    """
    if not hasattr(os, "killpg"):  # pragma: no cover - non-POSIX (Windows)
        _log.error("cannot force-terminate MCP child %d: killpg unavailable", pid)
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except ProcessLookupError:
        # Already exited between the timeout and the kill — nothing to do.
        return False
    except OSError as exc:  # pragma: no cover - defensive: permission/race
        _log.error("force-terminate of MCP child %d failed: %s", pid, exc)
        return False
    return True


def resolve_mcp_command(command: str) -> str:
    """Resolve the MCP child command, pinning the default to the agent's own env.

    The advisor never controls hardware, but the *binary the controller spawns*
    is itself a safety surface: it carries the pinned ``coffee-roaster-mcp``
    (and its pinned pydantic / pydantic_core / mcp stack) that the safety and
    telemetry paths are validated against. In production a bare-PATH spawn of
    ``coffee-roaster-mcp`` (the agent was started outside its activated venv)
    resolved to ``/opt/homebrew/bin/coffee-roaster-mcp`` — a *foreign* homebrew
    Python carrying a STALE, mismatched dependency set (pydantic 2.12.3 /
    pydantic_core 2.41.4, mcp 1.19.0 instead of the agent's 2.13.4 / 2.46.4),
    and that stale native stack is exactly where the end-of-roast audio-teardown
    segfault hit. So when the command is left at the default, we never trust a
    bare-PATH lookup to find the right one: we resolve it to the console script
    installed alongside the running interpreter (``sys.executable``), which is
    guaranteed to be the in-venv, pinned install.

    Resolution order for the default command:

    1. The console script next to ``sys.executable`` (``<py-dir>/<name>`` plus
       the platform's executable suffix on Windows), if it exists — the pinned
       in-venv install.
    2. A ``PATH`` lookup via :func:`shutil.which` — a best-effort fallback when
       the script is not co-located with the interpreter (e.g. a pipx/uv shim
       layout) but is still reachable.
    3. The bare name unchanged — let the transport's own spawn report failure.

    An explicit, non-default ``command`` (an operator/config override) is
    ALWAYS returned verbatim: the operator has deliberately chosen a binary and
    that choice must win, including an intentional homebrew or system path.

    Args:
        command: The configured ``MCPConfig.command``.

    Returns:
        The command to spawn — an absolute in-venv path when the default is
        resolvable, otherwise an unchanged string.
    """
    if command != DEFAULT_MCP_COMMAND:
        # Explicit operator/config override — never second-guess it.
        return command
    interpreter_dir = Path(sys.executable).parent
    suffix = Path(sys.executable).suffix  # ".exe" on Windows, "" elsewhere
    candidate = interpreter_dir / f"{DEFAULT_MCP_COMMAND}{suffix}"
    if candidate.exists():
        return str(candidate)
    on_path = shutil.which(DEFAULT_MCP_COMMAND)
    if on_path is not None:
        return on_path
    return DEFAULT_MCP_COMMAND


@asynccontextmanager
async def _spawn_stdio_session(
    params: StdioServerParameters,
    *,
    on_spawn: Callable[[int], None] | None = None,
) -> AsyncGenerator[ClientSession]:
    """Default factory: spawn the child and open a ClientSession over it.

    The MCP SDK's ``stdio_client`` owns the spawn and does not expose the
    child process, but the agent must be able to force-terminate a wedged
    child whose graceful ``aclose`` has overrun (#212). Rather than
    reimplement the transport, this shim briefly wraps the SDK's own
    ``_create_platform_compatible_process`` so it can read the spawned
    child's OS pid and hand it to ``on_spawn``; the wrap is removed before
    the session is yielded. The child is spawned with
    ``start_new_session=True`` (SDK), so that pid is also the process-group
    id used by :func:`force_terminate_process_group`.

    Args:
        params: The stdio spawn parameters (command, args, env).
        on_spawn: Optional callback invoked once with the child pid as soon
            as the process is created — the seam that lets the owning
            :class:`MCPServerProcess` register a force-terminate hook.

    Excluded from unit coverage: this is the thin real-IO shim that only
    runs with the actual coffee-roaster-mcp binary — exercised by
    test_real_child_process_round_trip, which auto-activates at E9.
    """
    import mcp.client.stdio as _stdio  # pragma: no cover - real-IO shim

    original = _stdio._create_platform_compatible_process  # pyright: ignore[reportPrivateUsage]
    # Forward through a permissive signature: this thin wrapper only reads the
    # spawned process's pid and re-emits it, never inspecting the SDK's args.
    spawn = cast("Callable[..., Awaitable[object]]", original)

    async def _capturing_create(*args: object, **kwargs: object) -> object:  # pragma: no cover
        process = await spawn(*args, **kwargs)
        pid = getattr(process, "pid", None)
        if on_spawn is not None and isinstance(pid, int):
            on_spawn(pid)
        return process

    # This save/restore is a PROCESS-WIDE monkeypatch of a module global; it is
    # safe only because the agent starts exactly one MCP child at a time (no
    # concurrent ``start``), so no other spawn can race the patched window.
    _stdio._create_platform_compatible_process = _capturing_create  # type: ignore[assignment]  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage]
    try:  # pragma: no cover
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            yield session
    finally:  # pragma: no cover
        # Restore as soon as the spawn-and-yield scope exits (or raises): the
        # capturing wrap is only needed for the single spawn inside this block.
        _stdio._create_platform_compatible_process = original  # pyright: ignore[reportPrivateUsage]


def parse_tool_result(result: object) -> object:
    """Extract the payload from a CallToolResult-shaped object.

    FastMCP serializes dataclass results into ``structuredContent``
    directly; scalar results arrive wrapped as ``{"result": value}``.
    Falls back to the first text content block parsed as JSON.
    """
    if getattr(result, "isError", False):
        raise MCPToolError(f"tool call failed server-side: {_result_text(result)}")
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        structured_typed = cast("dict[str, object]", structured)
        if set(structured_typed.keys()) == {"result"}:
            # FastMCP wraps non-dict (scalar) tool results as {"result": x}.
            # Invariant this relies on: every real result dataclass has more
            # than one field, so a single-key "result" dict can only be the
            # scalar wrapper. The mcp-contract-checker guards the invariant
            # (a future one-field dataclass named `result` would break it).
            return structured_typed["result"]
        return structured_typed
    text = _result_text(result)
    if text is None:
        raise MCPConnectionError("tool result carried no structured or text content")
    return json.loads(text)


def _result_text(result: object) -> str | None:
    content = getattr(result, "content", None)
    if isinstance(content, Sequence):
        blocks = cast("Sequence[object]", content)
        for block in blocks:
            text = getattr(block, "text", None)
            if isinstance(text, str):
                return text
    return None


_FIXED_ZERO_TOOL = "contain_heat_fixed_zero"
_FIXED_ZERO_PROTOCOL = "fixed_zero/v1"


def _json_object(value: object) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    return cast("dict[str, object]", value)


def _semantic_schema_matches(schema: dict[str, object], fields: set[str]) -> bool:
    return (
        len(schema) <= len(fields) + 2
        and fields <= schema.keys()
        and all(key in fields or key in {"title", "description"} for key in schema)
    )


def _advertises_exact_drop(inventory: object) -> bool:
    """Validate the independent closed Drop schema on the shared inventory."""
    if not isinstance(inventory, ListToolsResult) or inventory.nextCursor is not None:
        return False
    tools: object = inventory.tools
    if type(tools) is not list:
        return False
    entries = cast("list[object]", tools)
    if any(not isinstance(tool, Tool) for tool in entries):
        return False
    matches = [
        tool
        for tool in entries
        if isinstance(tool, Tool) and getattr(tool, "name", None) == "drop_beans_exact_session"
    ]
    if len(matches) != 1:
        return False
    schema = _json_object(getattr(matches[0], "inputSchema", None))
    fields = {"session_id", "clock_epoch_id", "ownership_sequence", "timing_evidence_sequence"}
    if (
        schema is None
        or not _semantic_schema_matches(
            schema, {"type", "additionalProperties", "required", "properties"}
        )
        or type(schema.get("type")) is not str
        or schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        return False
    required = schema.get("required")
    if type(required) is not list:
        return False
    names = cast("list[object]", required)
    if len(names) != 4 or any(type(name) is not str for name in names):
        return False
    if set(cast("list[str]", names)) != fields:
        return False
    properties = _json_object(schema.get("properties"))
    if properties is None or properties.keys() != fields:
        return False
    expected: dict[str, dict[str, object]] = {
        "session_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "clock_epoch_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
        "ownership_sequence": {"type": "integer", "minimum": 1, "maximum": 9_007_199_254_740_991},
        "timing_evidence_sequence": {
            "type": "integer",
            "minimum": 1,
            "maximum": 9_007_199_254_740_991,
        },
    }
    for name, semantics in expected.items():
        prop = _json_object(properties[name])
        if prop is None or not _semantic_schema_matches(prop, set(semantics)):
            return False
        if any(
            type(prop[key]) is not type(value) or prop[key] != value
            for key, value in semantics.items()
        ):
            return False
    return True


def _advertises_timing_evidence(inventory: object) -> bool:
    if not isinstance(inventory, ListToolsResult) or inventory.nextCursor is not None:
        return False
    matches = (tool for tool in inventory.tools if tool.name == "get_timing_evidence")
    match = next(matches, None)
    if match is None or next(matches, None) is not None:
        return False
    schema: dict[str, object] = match.inputSchema
    if (
        not _semantic_schema_matches(
            schema, {"type", "additionalProperties", "required", "properties"}
        )
        or schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        return False
    required = schema.get("required")
    if type(required) is not list or required not in (
        ["expected_session_id", "evidence_protocol"],
        ["evidence_protocol", "expected_session_id"],
    ):
        return False
    properties = _json_object(schema.get("properties"))
    if properties is None or properties.keys() != {"expected_session_id", "evidence_protocol"}:
        return False
    identity = _json_object(properties["expected_session_id"])
    protocol = _json_object(properties["evidence_protocol"])
    return (
        identity is not None
        and _semantic_schema_matches(identity, {"type", "minLength", "maxLength"})
        and identity.get("type") == "string"
        and type(identity.get("minLength")) is int
        and identity.get("minLength") == 1
        and type(identity.get("maxLength")) is int
        and identity.get("maxLength") == 128
        and protocol is not None
        and _semantic_schema_matches(protocol, {"type", "const"})
        and protocol.get("type") == "string"
        and protocol.get("const") == "timing_evidence/v1"
    )


def _advertises_fixed_zero(inventory: object) -> bool:
    if not isinstance(inventory, ListToolsResult) or inventory.nextCursor is not None:
        return False
    matches = (tool for tool in inventory.tools if tool.name == _FIXED_ZERO_TOOL)
    match = next(matches, None)
    if match is None or next(matches, None) is not None:
        return False
    schema: dict[str, object] = match.inputSchema
    if (
        not _semantic_schema_matches(
            schema, {"type", "additionalProperties", "required", "properties"}
        )
        or schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        return False
    required = schema.get("required")
    if type(required) is not list or required not in (
        ["expected_session_id", "containment_protocol"],
        ["containment_protocol", "expected_session_id"],
    ):
        return False
    properties = _json_object(schema.get("properties"))
    if properties is None or properties.keys() != {"expected_session_id", "containment_protocol"}:
        return False
    identity = _json_object(properties["expected_session_id"])
    protocol = _json_object(properties["containment_protocol"])
    return (
        identity is not None
        and _semantic_schema_matches(identity, {"type", "minLength", "maxLength"})
        and identity.get("type") == "string"
        and type(identity.get("minLength")) is int
        and identity.get("minLength") == 1
        and type(identity.get("maxLength")) is int
        and identity.get("maxLength") == 128
        and protocol is not None
        and _semantic_schema_matches(protocol, {"type", "const"})
        and protocol.get("type") == "string"
        and protocol.get("const") == _FIXED_ZERO_PROTOCOL
    )


@dataclass(frozen=True)
class _FixedZeroRow:
    outcome: ContainmentOutcome
    dispatch: str
    validates_identity: bool
    projection: str
    has_commanded_state: bool
    reasons: tuple[ContainmentReason | None, ...]


_FIXED_ZERO_ROWS = {
    row.outcome.value: row
    for row in (
        _FixedZeroRow(
            ContainmentOutcome.REFUSED_IDENTITY,
            "not_invoked",
            False,
            "not_changed",
            False,
            (
                ContainmentReason.UNKNOWN_SESSION,
                ContainmentReason.NOT_LATEST_SESSION,
                ContainmentReason.SESSION_NOT_ACTIVE,
                ContainmentReason.SESSION_FAULTED,
            ),
        ),
        _FixedZeroRow(
            ContainmentOutcome.REFUSED_CAPABILITY,
            "not_invoked",
            True,
            "not_changed",
            False,
            (
                ContainmentReason.CAPABILITY_ABSENT,
                ContainmentReason.CAPABILITY_VERSION_UNSUPPORTED,
                ContainmentReason.CAPABILITY_MALFORMED,
                ContainmentReason.CAPABILITY_UNREADABLE,
                ContainmentReason.CAPABILITY_PORT_MISSING,
            ),
        ),
        _FixedZeroRow(
            ContainmentOutcome.REFUSED_BUSY,
            "not_invoked",
            True,
            "not_changed",
            False,
            (ContainmentReason.FINALISATION_IN_PROGRESS, ContainmentReason.COMMAND_IN_PROGRESS),
        ),
        _FixedZeroRow(
            ContainmentOutcome.COMMAND_STATE_RETURNED,
            "invoked",
            True,
            "recorded_in_memory",
            True,
            (None,),
        ),
        _FixedZeroRow(
            ContainmentOutcome.UNKNOWN_DRIVER_RESULT,
            "invoked",
            True,
            "unknown",
            False,
            (
                ContainmentReason.DRIVER_RAISED,
                ContainmentReason.DRIVER_RESULT_MISSING,
                ContainmentReason.DRIVER_RESULT_INVALID,
            ),
        ),
        _FixedZeroRow(
            ContainmentOutcome.UNKNOWN_COMPLETION,
            "invoked",
            True,
            "unknown",
            True,
            (
                ContainmentReason.COMPLETION_OWNERSHIP_CHANGED,
                ContainmentReason.PROJECTION_UNCONFIRMED,
            ),
        ),
    )
}
_FIXED_ZERO_RESULT_KEYS = {
    "containment_protocol",
    "containment_version",
    "outcome",
    "request_dispatch",
    "automatic_retry_permitted",
    "requested_session_id",
    "validated_session_id",
    "commanded_state",
    "session_projection",
    "durability",
    "reason_code",
}
_FIXED_ZERO_MOTORS = ("drum_motor_on", "cooling_motor_on", "solenoid_open")
_FIXED_ZERO_FANS = ("roast_fan_level_percent", "main_fan_level_percent")
_FIXED_ZERO_STATE_KEYS = {
    "driver",
    "capability_version",
    "heat_level_percent",
    *_FIXED_ZERO_FANS,
    *_FIXED_ZERO_MOTORS,
}


def _valid_fixed_zero_state(value: object) -> bool:
    state = _json_object(value)
    if state is None or state.keys() != _FIXED_ZERO_STATE_KEYS:
        return False
    driver = state["driver"]
    version = state["capability_version"]
    heat = state["heat_level_percent"]
    fans = (state[key] for key in _FIXED_ZERO_FANS)
    return (
        isinstance(driver, str)
        and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", driver, flags=re.ASCII) is not None
        and type(version) is int
        and version == 1
        and type(heat) is int
        and heat == 0
        and all(type(fan) is int and 0 <= fan <= 100 for fan in fans)
        and all(type(state[key]) is bool for key in _FIXED_ZERO_MOTORS)
    )


def _decode_fixed_zero(payload: object, requested_session: str) -> ContainmentResult:
    malformed = ContainmentResult(ContainmentOutcome.UNKNOWN_MALFORMED_RESPONSE)
    data = _json_object(payload)
    if data is None or data.keys() != _FIXED_ZERO_RESULT_KEYS:
        return malformed
    if (
        type(data["containment_protocol"]) is not str
        or data["containment_protocol"] != _FIXED_ZERO_PROTOCOL
        or type(data["containment_version"]) is not int
        or data["containment_version"] != 1
        or data["automatic_retry_permitted"] is not False
        or data["requested_session_id"] != requested_session
        or data["durability"] != "not_provided_by_this_tool"
    ):
        return malformed
    outcome = data["outcome"]
    row = _FIXED_ZERO_ROWS.get(outcome) if isinstance(outcome, str) else None
    if row is None:
        return malformed
    commanded = data["commanded_state"]
    if (
        data["request_dispatch"] != row.dispatch
        or data["validated_session_id"] != (requested_session if row.validates_identity else None)
        or data["session_projection"] != row.projection
        or (commanded is not None) != row.has_commanded_state
        or (row.has_commanded_state and not _valid_fixed_zero_state(commanded))
    ):
        return malformed
    reason_code = data["reason_code"]
    try:
        reason = None if reason_code is None else ContainmentReason(reason_code)
    except ValueError:
        return malformed
    if reason not in row.reasons:
        return malformed
    return ContainmentResult(
        outcome=row.outcome,
        reason=reason,
        evidence_heat_zero_commanded=True if row.has_commanded_state else None,
        evidence_is_pre_fallback=row.outcome is ContainmentOutcome.UNKNOWN_COMPLETION,
    )


class _FixedZeroSDKResult(Result):
    """Keep the actual structured member, including malformed JSON values.

    ClientSession.call_tool validates against the child's output schema and can
    do an implicit tools/list. The fixed-zero call instead uses send_request
    with this envelope, then applies the consumer-owned closed grammar.
    """

    isError: StrictBool = False
    structuredContent: object = None


async def _call_fixed_zero_sdk(session: ToolSession, arguments: dict[str, object]) -> object:
    if isinstance(session, ClientSession):
        return await session.send_request(
            ClientRequest(
                CallToolRequest(
                    params=CallToolRequestParams(name=_FIXED_ZERO_TOOL, arguments=arguments)
                )
            ),
            _FixedZeroSDKResult,
        )
    return await session.call_tool(_FIXED_ZERO_TOOL, arguments)


class _BootstrapSDKResult(Result):
    """Keep the decoded bootstrap envelope members before any child-schema adaptation.

    ``isError`` keeps the MCP protocol default ``False`` when omitted; an
    omitted ``content`` or ``structuredContent`` stays explicitly absent so
    the domain grammar refuses it.
    """

    isError: StrictBool = False
    content: object = EnvelopeMember.ABSENT
    structuredContent: object = EnvelopeMember.ABSENT


async def _call_bootstrap_sdk(
    session: ToolSession, read: BootstrapRead
) -> tuple[object, object, object]:
    """Make one bootstrap read and return its ``(isError, content, structured)`` members.

    A real ClientSession uses send_request (no output-schema adaptation and no
    implicit tools/list). A test double uses the session protocol and must
    return an SDK ``CallToolResult``; anything else yields absent members.
    """
    return await _call_strict_sdk(session, read.value, bootstrap_arguments(read))


async def _call_strict_sdk(
    session: ToolSession, name: str, arguments: dict[str, object]
) -> tuple[object, object, object]:
    """Call the captured SDK session without discovery or output adaptation."""
    if isinstance(session, ClientSession):
        sdk = await session.send_request(
            ClientRequest(
                CallToolRequest(params=CallToolRequestParams(name=name, arguments=arguments))
            ),
            _BootstrapSDKResult,
        )
        return sdk.isError, sdk.content, sdk.structuredContent
    raw = await session.call_tool(name, arguments)
    if not isinstance(raw, CallToolResult):
        return EnvelopeMember.ABSENT, EnvelopeMember.ABSENT, EnvelopeMember.ABSENT
    blocks: list[object] = [
        block.model_dump(by_alias=True, mode="python", exclude_none=True) for block in raw.content
    ]
    structured: object = (
        EnvelopeMember.ABSENT if raw.structuredContent is None else raw.structuredContent
    )
    return raw.isError, blocks, structured


_SIMULATION_FACTORY_SEAL = object()


class HottopSimulationBootstrap:
    """Read-only bootstrap of one locally composed Hottop simulation.

    The repository-owned factory is the sole supported constructor. This owner
    deliberately exposes no general SDK caller, Start claim or actuator method.
    """

    __slots__ = (
        "_session",
        "_record",
        "_composition_identity",
        "_call_timeout_seconds",
        "_read_generation",
    )

    def __init__(
        self,
        *,
        seal: object,
        session: ClientSession,
        record: HottopSimulationLaunchRecord,
        call_timeout_seconds: float,
    ) -> None:
        """Bind a factory-created session and immutable launch identity.

        Args:
            seal: Private composition-root issuer identity.
            session: Exact SDK object owned by the factory context.
            record: Immutable local composition record.
            call_timeout_seconds: Bound for each read.

        Raises:
            TypeError: If the constructor did not receive the factory's seal.
        """
        if (
            seal is not _SIMULATION_FACTORY_SEAL
            or type(record) is not HottopSimulationLaunchRecord
            or type(session) is not ClientSession
        ):
            raise TypeError("Simulation bootstrap requires its composition root")
        self._session: ClientSession | None = session
        self._record = record
        self._composition_identity: object | None = record.composition_identity
        self._call_timeout_seconds = call_timeout_seconds
        self._read_generation = 0

    def _current(
        self, session: ClientSession, record: HottopSimulationLaunchRecord, generation: int
    ) -> bool:
        return (
            type(self) is HottopSimulationBootstrap
            and self._session is session
            and self._record is record
            and self._composition_identity is record.composition_identity
            and record.child_epoch == 1
            and self._read_generation == generation
        )

    def _invalidate(self) -> None:
        self._session = None
        self._composition_identity = None
        self._read_generation += 1

    async def read(self) -> HumanBootstrapReadback:
        """Read three strict replies while retaining exact local ownership.

        Returns:
            Configuration evidence without command authority, or a typed refusal.
        """
        self._read_generation += 1
        generation = self._read_generation
        session, record = self._session, self._record
        if session is None or not self._current(session, record, generation):
            return HumanBootstrapRefused(BootstrapRefusal.MISSING_LAUNCH_FRAMING)
        results: list[dict[str, object]] = []
        for read in BOOTSTRAP_READ_ORDER:
            if not self._current(session, record, generation):
                return HumanBootstrapRefused(BootstrapRefusal.DISPLACED_FRAMING, read)
            try:
                async with asyncio.timeout(self._call_timeout_seconds):
                    is_error, content, structured = await _call_bootstrap_sdk(session, read)
            except ValidationError:
                return HumanBootstrapRefused(BootstrapRefusal.INVALID_PAYLOAD, read)
            except Exception:
                return HumanBootstrapRefused(BootstrapRefusal.READ_FAILED, read)
            if not self._current(session, record, generation):
                return HumanBootstrapRefused(BootstrapRefusal.DISPLACED_FRAMING, read)
            result = decode_bootstrap_reply(
                read,
                is_error=is_error,
                content=content,
                structured=structured,
                config_present=True,
                inventory=HottopSimulationInventory.BOOTSTRAP,
            )
            if result is None:
                return HumanBootstrapRefused(BootstrapRefusal.INVALID_PAYLOAD, read)
            results.append(result)
        return build_bootstrap_evidence(record.child_epoch, *results)


@asynccontextmanager
async def hottop_simulation_bootstrap(
    *,
    config_path: Path,
    clock: Callable[[], float],
    receipt_age_bound_seconds: float,
    call_timeout_seconds: float = 10.0,
) -> AsyncGenerator[HottopSimulationBootstrap, None]:
    """Compose the repository's in-memory producer for read-only bootstrap.

    This explicit in-process entry point has no configuration, CLI or API
    selector. Its optional producer dependency is imported only here, and its
    concrete composition is constructed here rather than accepted from callers.
    The context and its SDK lifetime must be entered and exited in one task.

    Args:
        config_path: Synthetic-only producer configuration path.
        clock: Clock injected into the closed simulation composition.
        receipt_age_bound_seconds: Positive producer receipt age bound.
        call_timeout_seconds: Positive per-read and SDK startup timeout.

    Yields:
        A read-only owner which is invalidated before the SDK context exits.

    Raises:
        ValueError: If either time bound is non-finite or non-positive.
        ImportError: If the optional source-bound producer is unavailable.
    """
    for value in (receipt_age_bound_seconds, call_timeout_seconds):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("Simulation time bounds must be finite and positive")
    simulation = importlib.import_module("coffee_roaster_mcp.hottop_simulation")
    producer = importlib.import_module("coffee_roaster_mcp.mcp_server")
    memory = importlib.import_module("mcp.shared.memory")
    composition = simulation.HottopSimulationComposition(
        clock=clock, receipt_age_bound_seconds=receipt_age_bound_seconds
    )
    if type(composition) is not simulation.HottopSimulationComposition:
        raise TypeError("Simulation composition identity is invalid")
    server = producer.create_hottop_simulation_mcp_server(
        config_path=config_path, composition=composition
    )
    record = HottopSimulationLaunchRecord(composition_identity=composition, child_epoch=1)
    async with memory.create_connected_server_and_client_session(
        server, read_timeout_seconds=timedelta(seconds=call_timeout_seconds)
    ) as session:
        owner = HottopSimulationBootstrap(
            seal=_SIMULATION_FACTORY_SEAL,
            session=session,
            record=record,
            call_timeout_seconds=call_timeout_seconds,
        )
        try:
            yield owner
        finally:
            owner._invalidate()  # pyright: ignore[reportPrivateUsage] -- composition owner closes it


@dataclass(frozen=True, slots=True)
class _StartProof:
    evidence: HumanBootstrapEvidence
    session: ToolSession
    epoch: int
    record: LaunchRecord


def _start_gate(gate: Callable[[], bool]) -> bool:
    try:
        result = gate()
    except Exception:
        return False
    if inspect.iscoroutine(result):
        result.close()
    return result is True


#: Byte bound for the launch-composition read of the child's selected config,
#: matching the cold rendered-config allowance without importing that module.
_MAX_LAUNCH_CONFIG_BYTES = 131_072


@dataclass(frozen=True)
class _ConfigFileOps:
    """The OS seams of the bounded config read (replaceable in tests).

    ``nofollow_flag`` and ``nonblock_flag`` are required; ``None`` means the
    platform lacks the safe-open support and an existing target is unreadable.
    """

    realpath: Callable[[str], str]
    lstat: Callable[[str], os.stat_result]
    open: Callable[[str, int], int]
    fstat: Callable[[int], os.stat_result]
    read: Callable[[int, int], bytes]
    close: Callable[[int], None]
    nofollow_flag: int | None
    nonblock_flag: int | None
    optional_flags: int


def _strict_realpath(path: str) -> str:
    return os.path.realpath(path, strict=True)


_CONFIG_FILE_OPS = _ConfigFileOps(
    realpath=_strict_realpath,
    lstat=os.lstat,
    open=os.open,
    fstat=os.fstat,
    read=os.read,
    close=os.close,
    nofollow_flag=getattr(os, "O_NOFOLLOW", None),
    nonblock_flag=getattr(os, "O_NONBLOCK", None),
    optional_flags=getattr(os, "O_NOCTTY", 0) | getattr(os, "O_CLOEXEC", 0),
)


def _read_bounded_regular_file(path_text: str) -> bytes | ConfigReadStatus:
    """Read one existing regular file through a no-follow, nonblocking descriptor.

    Returns the bytes, or ``MISSING`` when the path does not resolve, or
    ``UNREADABLE`` for a non-regular target, swapped identity, absent safe-open
    support or more than :data:`_MAX_LAUNCH_CONFIG_BYTES`. The descriptor is
    always closed. This is a byte/type/identity admission rule, not a
    wall-clock bound or a guarantee of what the child later reads.
    """
    ops = _CONFIG_FILE_OPS
    try:
        resolved = ops.realpath(path_text)
    except FileNotFoundError:
        return ConfigReadStatus.MISSING
    inspected = ops.lstat(resolved)
    if not stat.S_ISREG(inspected.st_mode):
        return ConfigReadStatus.UNREADABLE
    if ops.nofollow_flag is None or ops.nonblock_flag is None:
        return ConfigReadStatus.UNREADABLE
    flags = os.O_RDONLY | ops.nofollow_flag | ops.nonblock_flag | ops.optional_flags
    fd = ops.open(resolved, flags)
    try:
        opened = ops.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            inspected.st_dev,
            inspected.st_ino,
        ):
            return ConfigReadStatus.UNREADABLE
        data = bytearray()
        while len(data) <= _MAX_LAUNCH_CONFIG_BYTES:
            chunk = ops.read(fd, _MAX_LAUNCH_CONFIG_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > _MAX_LAUNCH_CONFIG_BYTES:
            return ConfigReadStatus.UNREADABLE
        return bytes(data)
    finally:
        ops.close(fd)


def _read_child_config(selection: ChildConfigSelection) -> ChildConfigRead:
    """Read and safe-parse the child's selected config for launch composition.

    Structural validation and every refusal decision stay in
    :mod:`roastpilot_agent.launch_composition`. Errors become ``UNREADABLE``
    with no exception text or contents retained.
    """
    try:
        data = _read_bounded_regular_file(selection.path_text)
        if isinstance(data, ConfigReadStatus):
            return ChildConfigRead(data)
        document: object = yaml.safe_load(data.decode("utf-8"))
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        # ValueError covers UnicodeDecodeError and an embedded-NUL path.
        return ChildConfigRead(ConfigReadStatus.UNREADABLE)
    return ChildConfigRead(ConfigReadStatus.LOADED, document)


@dataclass(frozen=True, slots=True, repr=False)
class _PendingLaunch:
    """Transport-private proof of one base composition (never logged or exposed).

    ``parameters`` is the exact object the base builder returned and
    ``snapshot`` an independent deep copy of all its SDK fields; the owner task
    spawns only when that exact object is still unchanged.
    """

    parameters: StdioServerParameters
    snapshot: StdioServerParameters
    evidence: LaunchEvidence


def _launch_proof_status(
    pending: _PendingLaunch | None, params: StdioServerParameters
) -> LaunchProofStatus:
    """Compare spawn parameters with the base composition proof (identity + all fields)."""
    if pending is None:
        return LaunchProofStatus.ABSENT
    if params is pending.parameters and params == pending.snapshot:
        return LaunchProofStatus.MATCHED
    return LaunchProofStatus.MISMATCHED


class MCPServerProcess:
    """Owns the coffee-roaster-mcp stdio child process (D6, E5-S2).

    One systemd unit: the agent spawns ``coffee-roaster-mcp serve``,
    health-checks it (initialize + get_server_info), bounds every call
    with ``call_timeout_seconds``, and shuts it down cleanly. An agent
    restart therefore means a clean MCP restart into the recovery flow.
    Implements the :data:`ToolCaller` contract for RoasterMCPClient.
    """

    def __init__(
        self,
        config: MCPConfig | None = None,
        *,
        device_config: MCPDeviceConfig | None = None,
        session: ToolSession | None = None,
        session_factory: SessionFactory | None = None,
        force_terminate: ForceTerminate | None = None,
        human_capture: RequestedCapture | None = None,
    ) -> None:
        """Initialize the transport.

        Args:
            config: MCP child settings (command, timeouts). Defaults applied.
            device_config: Managed device/config fields rendered into the MCP
                yaml on each (re)spawn via passthrough-merge (D78-4, #420).
                When ``None`` the yaml render step is skipped and the MCP
                child reads its yaml directly (the pre-S3 behaviour; preserves
                the E9-S2 ``MCPConfig.env`` path used by tests).
            session: A pre-attached ``ToolSession`` (test seam); skips spawn.
            session_factory: Override the real ``stdio_client`` spawn (test
                seam). When omitted, the default factory both spawns the child
                and registers a process-group force-terminate hook used when
                the current lifecycle cannot confirm clean teardown.
            force_terminate: An injectable force-terminate hook (test seam).
                When provided, it is used directly on fail-closed teardown
                instead of the spawned-pid hook, letting uncertain-lifecycle
                paths be unit tested without a real process.
            human_capture: Constructor-injected HUMAN (manual/mock) capture
                request (#1078 C1). ``None`` (the default, and the only value
                any live path passes) launches AUTOMATIC. There is no public
                config, CLI or API selector; a HUMAN launch is non-admitted
                until a later strict post-attach readback.

        Raises:
            TypeError: If ``human_capture`` is not exactly a RequestedCapture.
        """
        if human_capture is not None and type(human_capture) is not RequestedCapture:
            raise TypeError("human_capture must be a RequestedCapture or None")
        self._human_capture: RequestedCapture | None = human_capture
        self._start_proof: _StartProof | None = None
        self._bootstrap_read_generation = 0
        self._human_start_attempt = StartAttemptState.UNATTEMPTED
        self._human_start_receipt: HumanStartAccepted | None = None
        self._human_start_receipt_proof: _StartProof | None = None
        self._human_start_receipt_spent = False
        #: The launch record bound at the current attach epoch (cleared on any
        #: session change); ``None`` for a legacy builder or injected session.
        self._launch_record: LaunchRecord | None = None
        #: Transient proof of the latest base composition; consumed by the owner.
        self._pending_launch: _PendingLaunch | None = None
        self._config = config or MCPConfig()
        self._device_config: MCPDeviceConfig | None = device_config
        self._session: ToolSession | None = session  # injectable test seam
        #: Monotonic in-process identity of the attached child/session.  API
        #: clearance records this before a fresh read and rejects a proof when
        #: a stop or replacement changes it before durable confirmation.
        self._child_epoch = 1 if session is not None else 0
        self._fixed_zero_discovery: ToolDiscovery | None = None
        self._timing_evidence_discovery: ToolDiscovery | None = None
        self._exact_drop_discovery: ToolDiscovery | None = None
        self._session_factory: SessionFactory = (
            session_factory if session_factory is not None else self._default_session_factory
        )
        #: The task that owns the spawned session's context stack for its whole
        #: lifetime (#484).  The ``stdio_client``/``ClientSession`` anyio cancel
        #: scopes MUST be entered and exited in the SAME task, so a single owner
        #: coroutine (:meth:`_run_session`) enters the ``async with`` stack, holds
        #: it open across an :attr:`_stop_requested` wait, and exits it in-task on
        #: request.  :meth:`start` / :meth:`stop` are cross-task REQUESTS to this
        #: owner — they never enter or exit the stack themselves, so a respawn
        #: driven from a request-handler task can no longer trip "exit cancel
        #: scope in a different task".  ``None`` when no spawn is live (injected
        #: session, or before :meth:`start` / after :meth:`stop`).
        self._owner_task: asyncio.Task[None] | None = None
        #: Set by :meth:`stop` to ask the owner task to exit its context stack.
        #: Created per spawn so a fresh start never inherits a set event.
        self._stop_requested: asyncio.Event | None = None
        #: Set when an owner exits unexpectedly or teardown cannot confirm a
        #: clean shutdown. Force-termination is best-effort; #177 persists the
        #: flag so a restart enters ``operator_recovery_required``.
        self._stop_unconfirmed = False
        #: Opaque identity for the current uncertain lifecycle. Acknowledgements
        #: must name this exact incident so a delayed retry cannot clear a later
        #: generation's unrelated teardown failure (#668).
        self._teardown_incident_id: str | None = None
        #: Best-effort force-terminate of the spawned child group, populated by
        #: the default factory once the pid is known (or injected for tests).
        self._force_terminate: ForceTerminate | None = force_terminate
        #: True when ``force_terminate`` was supplied at construction (test seam).
        #: An injected hook must win over the auto-registered hook and must NOT
        #: be cleared between respawns — only the auto-registered (real-IO) hook
        #: is replaced per spawn.  Without this flag, the re-arm logic in
        #: :meth:`start` cannot distinguish "no hook yet" from "hook from prev
        #: pid" and would leave the seam intact on the wrong branch.
        self._force_terminate_injected: bool = force_terminate is not None
        #: Rendered yaml temp dir; created in :meth:`build_server_parameters`
        #: when ``_device_config`` is set, cleaned up in :meth:`stop`.
        self._rendered_yaml_dir: Path | None = None

    def _default_session_factory(
        self, params: StdioServerParameters
    ) -> AbstractAsyncContextManager[InitializableSession]:
        """The real spawn factory: spawn the child and capture its pid.

        Wires :func:`_spawn_stdio_session`'s ``on_spawn`` to
        :meth:`_register_force_terminate` so any unconfirmed current lifecycle
        can force-kill the process group. An explicitly injected
        ``force_terminate`` (test seam) is left untouched; only an unset hook is
        populated by the spawn.

        Args:
            params: The stdio spawn parameters.

        Returns:
            An async context manager yielding the initialized session.
        """
        return _spawn_stdio_session(params, on_spawn=self._register_force_terminate)

    def _register_force_terminate(self, pid: int) -> None:
        """Record the current child's fail-closed process-group kill hook.

        Skips registration if a force-terminate hook was injected at
        construction (test seam): the injected hook must win.

        Args:
            pid: The spawned child's OS pid (also its process-group id).
        """
        if self._force_terminate is None:  # pragma: no cover - real-IO path
            self._force_terminate = lambda: force_terminate_process_group(pid)

    def build_server_parameters(self) -> StdioServerParameters:
        """The spawn argv: ``<command> serve`` (server.json packageArguments).

        The default command is resolved to the in-venv console script before
        spawning (see :func:`resolve_mcp_command`) so a bare-PATH lookup can
        never silently shadow the pinned install with a foreign one — the
        homebrew-stale-deps segfault trap. An explicit operator override is
        passed through verbatim.

        Config ``env`` overrides are merged over the agent's own environment so
        the child keeps ``PATH``/``HOME`` while gaining the requested selectors
        (E9-S2 sets the mock-driver vars). With no overrides, ``env`` stays
        ``None`` and the transport supplies its default safe environment.

        **MCP yaml render (D78-4, #420)** — when a
        :class:`~roastpilot_agent.config.MCPDeviceConfig` was supplied at
        construction, the managed device fields are rendered into a temp yaml
        via passthrough-merge and ``COFFEE_ROASTER_MCP_CONFIG`` is set to that
        file's path in the child's environment.  The temp dir is cleaned up in
        :meth:`stop`.  On each (re)spawn a fresh render is produced so config
        changes between sessions take effect.

        **Source-yaml resolution** (render source = operator's existing yaml):

        1. ``device_config.mcp_yaml_source_path`` — explicit path wins; passed
           to :func:`~roastpilot_agent.mcp_yaml.render_mcp_yaml` as-is (raises
           :class:`FileNotFoundError` if the file is absent — fail closed).
        2. ``COFFEE_ROASTER_MCP_CONFIG`` from ``MCPConfig.env`` — the value
           forwarded by ``forward_coffee_env`` from ``roast-live.sh``.
        3. ``COFFEE_ROASTER_MCP_CONFIG`` from ``os.environ`` — the ambient
           operator environment.  Steps 2–3 also raise if the resolved path
           is missing (same fail-closed guarantee).
        4. ``coffee-roaster-mcp.yaml`` in the current working directory — the
           MCP's own default fallback.  Only used if the file actually exists;
           silently skipped otherwise so a fresh install is not treated as a
           config error.
        5. ``None`` — no existing yaml; render from managed fields only
           (fresh install with no hand-authored config).

        **Skip condition**: if the overlay is entirely empty (all
        ``MCPDeviceConfig`` fields are ``None``) AND no source yaml is
        resolvable at steps 1–5, the render step is skipped and
        ``COFFEE_ROASTER_MCP_CONFIG`` is left exactly as the operator set it —
        so a default all-``None`` ``mcp_device`` on a ``roast-live.sh`` roast
        does not overwrite the operator's proven Hottop yaml with an empty one.

        **Launch composition (#1078 C1)** — the environment is composed by
        :mod:`roastpilot_agent.launch_composition`: an inherited authority
        carrier is withheld from the merge base, incompatible authority
        carriers or configuration are refused before spawn
        (:class:`LaunchCompositionError`), and a constructor-injected HUMAN
        capture pins its 15 keys. This base method remains the public virtual
        spawn seam; it records a transient private proof of the exact returned
        object, which the owner task consumes only for a launch it starts. A
        preview call never binds a launch record.

        Raises:
            LaunchCompositionError: The composition was refused before spawn.
        """
        params, evidence = self._compose_launch()
        self._pending_launch = _PendingLaunch(params, params.model_copy(deep=True), evidence)
        return params

    def _compose_launch(self) -> tuple[StdioServerParameters, LaunchEvidence]:
        """Render managed YAML (unchanged), then compose and validate the launch.

        Returns:
            The spawn parameters and the evidence of their composition.

        Raises:
            LaunchCompositionError: The domain refused the launch; any temp dir
                rendered by this call is removed first.
        """
        import tempfile  # noqa: PLC0415

        from roastpilot_agent.mcp_yaml import (  # noqa: PLC0415
            _device_config_to_overlay,  # pyright: ignore[reportPrivateUsage]
            render_mcp_yaml,
            resolve_mcp_yaml_source_path,
        )

        # Start from the MCPConfig.env overrides (E9-S2 mock-driver path).
        extra_env: dict[str, str] = dict(self._config.env)
        rendered_by_this_call: Path | None = None

        if self._device_config is not None:
            # Resolve the source yaml in priority order (#482: extracted into
            # resolve_mcp_yaml_source_path so GET /api/config's read-only yaml
            # lookup resolves the identical source file — one precedence
            # implementation, not two that could drift):
            #   1. explicit mcp_yaml_source_path
            #   2. COFFEE_ROASTER_MCP_CONFIG from MCPConfig.env (forward_coffee_env)
            #   3. COFFEE_ROASTER_MCP_CONFIG from os.environ
            #   4. ./coffee-roaster-mcp.yaml (the MCP's own CWD default — only if it exists)
            # render_mcp_yaml raises FileNotFoundError when a resolved (non-None)
            # source is missing (fail closed) — resolve_mcp_yaml_source_path itself
            # does not raise; it only resolves the candidate path.
            source = resolve_mcp_yaml_source_path(self._device_config, extra_env)

            # Build the overlay to decide whether we need to render at all.
            overlay = _device_config_to_overlay(self._device_config)

            if not overlay and source is None:
                # Nothing to overlay and no existing yaml to copy — skip the
                # render entirely so COFFEE_ROASTER_MCP_CONFIG is untouched.
                _log.debug("mcp_device: no managed fields and no source yaml — skipping render")
            else:
                # Clean up any leftover dir from a previous spawn.
                if self._rendered_yaml_dir is not None:
                    shutil.rmtree(self._rendered_yaml_dir, ignore_errors=True)
                    self._rendered_yaml_dir = None

                tmp_dir = Path(tempfile.mkdtemp(prefix="rp-mcp-yaml-"))
                self._rendered_yaml_dir = tmp_dir
                dest = tmp_dir / "coffee-roaster-mcp.yaml"
                try:
                    render_mcp_yaml(
                        self._device_config,
                        source_path=source,
                        dest_path=dest,
                    )
                except Exception:
                    # Render failed — clean up so we don't leak the temp dir.
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    self._rendered_yaml_dir = None
                    raise
                rendered_by_this_call = tmp_dir
                extra_env["COFFEE_ROASTER_MCP_CONFIG"] = str(dest)
                _log.debug("rendered MCP yaml → %s (source=%s)", dest, source)

        try:
            prepared = prepare_child_launch(
                explicit_env=extra_env, inherited_env=os.environ, capture=self._human_capture
            )
            composition = finalize_child_launch(prepared, _read_child_config(prepared.selection))
            params = StdioServerParameters(
                command=resolve_mcp_command(self._config.command),
                args=["serve"],
                env=composition.env,
            )
        except Exception as exc:
            if rendered_by_this_call is not None:
                # This call set the pointer synchronously above; drop both.
                shutil.rmtree(rendered_by_this_call, ignore_errors=True)
                self._rendered_yaml_dir = None
            if isinstance(exc, LaunchRefusalError):
                _log.warning(
                    "MCP launch refused before spawn: %s (key: %s)",
                    exc.refusal.name,
                    exc.key or "-",
                )
                raise LaunchCompositionError(exc.refusal, exc.key) from None
            raise
        if composition.evidence.inherited_authority is not AuthorityClass.ABSENT:
            _log.warning(
                "inherited %s withheld from the MCP child merge base (class %s)",
                AUTHORITY_ENV_KEY,
                composition.evidence.inherited_authority.name,
            )
        return params, composition.evidence

    @property
    def device_config(self) -> MCPDeviceConfig | None:
        """The device config currently set for the next (re)spawn, or ``None``.

        Read-only accessor so callers can detect whether the config that was
        used at the most recent :meth:`start` differs from a freshly-loaded
        config — the comparison that drives the between-roast respawn (#431).
        """
        return self._device_config

    def set_device_config(self, device_config: MCPDeviceConfig) -> None:
        """Update the device config rendered into the MCP yaml on the next spawn.

        Safe to call while the child is stopped (between roasts).  The updated
        config is rendered into the MCP yaml by :meth:`build_server_parameters`
        on the *next* :meth:`start` call — calling this while the child is
        running has no effect on the live session (the yaml was already
        rendered; the child reads it only on spawn).

        Args:
            device_config: The new managed device fields to render on the next
                (re)spawn via passthrough-merge (D78-4, #420).
        """
        self._device_config = device_config

    @property
    def running(self) -> bool:
        """Whether a session is attached (spawned or injected)."""
        return self._session is not None

    @property
    def child_epoch(self) -> int:
        """Return the identity epoch of the currently attached MCP child.

        The value changes whenever this transport attaches or detaches a
        session.  It is an in-process freshness fence, never a hardware-state
        assertion or a persistent child identifier.
        """
        return self._child_epoch

    def _replace_session(self, session: ToolSession | None) -> None:
        """Set the attached session and advance its in-process identity.

        Always drops the transient launch proof; a launch record is dropped
        whenever the attached session actually changes, before the epoch moves.
        """
        self._pending_launch = None
        if self._session is session:
            return
        self._launch_record = None
        self._start_proof = None
        self._session = session
        self._child_epoch += 1
        self._fixed_zero_discovery = None
        self._timing_evidence_discovery = None
        self._exact_drop_discovery = None

    def launch_record_for_epoch(self, epoch: object) -> LaunchRecord | None:
        """Return the launch record only for the exact current attach epoch.

        The record is requested/configured composition consumed at that epoch,
        not effective configuration or physical capture (#1078 C1).

        Args:
            epoch: The child epoch the caller is asking about; only an exact
                ``int`` equal to both the record's and the current epoch matches.

        Returns:
            The record, or ``None`` for any other epoch, a detached child, an
            injected session or a legacy builder that produced no proof.
        """
        record = self._launch_record
        if type(epoch) is not int or self._session is None or record is None:
            return None
        if record.child_epoch != epoch or epoch != self._child_epoch:
            return None
        return record

    def _require_launch_proof(
        self, params: StdioServerParameters, pending: _PendingLaunch | None
    ) -> None:
        """Apply the domain proof policy to ``params``; refusals become typed errors."""
        authority = (
            ControlAuthority.AUTOMATIC if self._human_capture is None else ControlAuthority.HUMAN
        )
        status = _launch_proof_status(pending, params)
        try:
            require_launch_proof(authority, status)
        except LaunchRefusalError as exc:
            _log.warning("MCP launch refused before attach: %s", exc.refusal.name)
            raise LaunchCompositionError(exc.refusal, exc.key) from None

    @property
    def fixed_zero_discovery(self) -> ToolDiscovery:
        """Return cached advertisement evidence for the current child."""
        return self._fixed_zero_discovery or ToolDiscovery.ABSENT

    async def discover_fixed_zero(self) -> ToolDiscovery:
        """Check one terminal inventory on the initialized child, before Start."""
        session = self._session
        if session is None or self._fixed_zero_discovery is not None:
            return self.fixed_zero_discovery
        epoch = self._child_epoch
        # Reserve the attempt before awaiting, so overlapping preparation cannot
        # send a second listing. Until evidence arrives callers see ABSENT.
        self._fixed_zero_discovery = ToolDiscovery.ABSENT
        if not isinstance(session, ToolDiscoverySession):
            return ToolDiscovery.ABSENT
        try:
            inventory = await asyncio.wait_for(
                session.list_tools(), timeout=self._config.call_timeout_seconds
            )
        except Exception:
            return ToolDiscovery.ABSENT
        if epoch != self._child_epoch:
            return ToolDiscovery.ABSENT
        if _advertises_fixed_zero(inventory):
            self._fixed_zero_discovery = ToolDiscovery.DISCOVERED
        return self.fixed_zero_discovery

    @property
    def timing_evidence_discovery(self) -> ToolDiscovery:
        """Return the cached timing advertisement for this child."""
        return self._timing_evidence_discovery or ToolDiscovery.ABSENT

    @property
    def exact_drop_discovery(self) -> ToolDiscovery:
        """Return the terminal Drop advertisement for the attached child."""
        return self._exact_drop_discovery or ToolDiscovery.ABSENT

    async def discover_timing_evidence(self) -> ToolDiscovery:
        """Reserve one explicit terminal discovery attempt per child."""
        session = self._session
        if session is None or self._timing_evidence_discovery is not None:
            return self.timing_evidence_discovery
        epoch = self._child_epoch
        self._timing_evidence_discovery = ToolDiscovery.ABSENT
        self._exact_drop_discovery = ToolDiscovery.ABSENT
        if not isinstance(session, ToolDiscoverySession):
            return ToolDiscovery.ABSENT
        try:
            async with asyncio.timeout(self._config.call_timeout_seconds):
                inventory = await session.list_tools()
            if epoch != self._child_epoch or session is not self._session:
                return ToolDiscovery.ABSENT
            if _advertises_exact_drop(inventory):
                self._exact_drop_discovery = ToolDiscovery.DISCOVERED
            if _advertises_timing_evidence(inventory):
                self._timing_evidence_discovery = ToolDiscovery.DISCOVERED
        except Exception:
            return ToolDiscovery.ABSENT
        return self.timing_evidence_discovery

    @property
    def stop_unconfirmed(self) -> bool:
        """Whether the most recent child lifecycle lacked confirmed clean teardown.

        ``True`` means an owner exited unexpectedly or graceful teardown could
        not be confirmed within ``stop_timeout_seconds``. Force-termination is
        attempted when a current child hook is available, but the flag does not
        claim that attempt succeeded. It remains ``True`` until the operator
        acknowledges the matching teardown incident after physical verification;
        :meth:`start` refuses to spawn a new owner while it is set. A confirmed
        clean stop leaves it ``False``. #177 persists this to the decision trace so an unconfirmed
        lifecycle is visible post-roast (observability for diagnosis / recovery
        — never an auto-resume trigger).
        """
        return self._stop_unconfirmed

    @property
    def teardown_incident_id(self) -> str | None:
        """Opaque identity of the current unconfirmed teardown, if any (#668)."""
        return self._teardown_incident_id

    def acknowledge_hardware_clear(self, teardown_incident_id: str) -> None:
        """Clear an idle generation after explicit physical verification (#668).

        This is process-state cleanup only: it never starts a child, opens an
        MCP session, or writes heat/fan/cooling state. The service records the
        operator's durable acknowledgement before calling this method.

        Raises:
            MCPConnectionError: Teardown is not unconfirmed, or a session/owner
                can still be live or unwinding.
        """
        blocker = self.hardware_clear_acknowledgement_blocker(teardown_incident_id)
        if blocker is not None:
            raise MCPConnectionError(blocker)
        owner = self._owner_task

        if owner is not None:
            with contextlib.suppress(BaseException):
                owner.result()
        self._owner_task = None
        self._stop_requested = None
        self._stop_unconfirmed = False
        self._teardown_incident_id = None
        if not self._force_terminate_injected:
            self._force_terminate = None
        if self._rendered_yaml_dir is not None:
            shutil.rmtree(self._rendered_yaml_dir, ignore_errors=True)
            self._rendered_yaml_dir = None

    def hardware_clear_acknowledgement_blocker(self, teardown_incident_id: str) -> str | None:
        """Return why generation state cannot currently be acknowledged (#668)."""
        if not self._stop_unconfirmed:
            return "no unconfirmed MCP teardown requires acknowledgement"
        if self._teardown_incident_id is None:
            return "unconfirmed MCP teardown has no acknowledgement identity"
        if teardown_incident_id != self._teardown_incident_id:
            return "teardown incident does not match the current unconfirmed lifecycle"
        if self._session is not None:
            return "an MCP session is still attached"
        owner = self._owner_task
        if owner is not None and not owner.done():
            return "the MCP owner is still tearing down"
        return None

    async def _run_session(self, ready: asyncio.Future[ToolSession]) -> None:
        """Own the spawned session's context stack for its whole lifetime (#484).

        Entered as a dedicated task by :meth:`start` so the ``stdio_client`` /
        ``ClientSession`` anyio cancel scopes are entered AND exited in ONE task
        — the same-task invariant anyio enforces.  The flow is:

        1. Enter the factory context (spawn the child + open the session),
           initialize it, and health-check it through the public surface.
        2. Resolve ``ready`` with the live session (or its startup error) so the
           awaiting :meth:`start` returns.
        3. Hold the ``async with`` stack open, parked on :attr:`_stop_requested`,
           until :meth:`stop` (from ANY task) asks the owner to shut down.
        4. Exit the stack here, in this task, so no cross-task scope exit occurs.

        A startup failure resolves ``ready`` with the exception and returns
        WITHOUT parking (the context has already unwound in-task), so
        :meth:`start` re-raises it and leaves the process not-running.
        Any BaseException from the owned context body fails closed before
        context unwind begins, while this generation's PID hook is current.
        The outer guard also handles context-enter/exit failures without
        repeating that action. A later :meth:`start` never signals a completed
        owner's PID.

        Args:
            ready: Future the caller (``start``) awaits; resolved with the live
                session on success or the startup exception on failure.
        """
        stop_requested = self._stop_requested
        try:
            if stop_requested is None:  # pragma: no cover - start() always sets it
                # Defensive: start() sets _stop_requested before launching us, so
                # this is unreachable — but never leave ``ready`` dangling, or
                # ``start`` would hang. Fail closed with a clear error.
                raise MCPConnectionError("MCP owner task started without a stop signal")
            async with AsyncExitStack() as stack:
                try:
                    try:
                        # #1078 C1: the public virtual builder stays the spawn
                        # seam (cold override included). Only a proof produced
                        # by THIS call can match; a preview cannot be consumed.
                        self._pending_launch = None
                        params = self.build_server_parameters()
                        pending = self._pending_launch
                        self._pending_launch = None
                        self._require_launch_proof(params, pending)
                        session = await stack.enter_async_context(self._session_factory(params))
                        await asyncio.wait_for(
                            session.initialize(), timeout=self._config.startup_timeout_seconds
                        )
                        # The exact object must still match its snapshot at attach.
                        self._require_launch_proof(params, pending)
                        self._replace_session(session)
                        if pending is not None:
                            self._launch_record = bind_launch_record(
                                pending.evidence, self._child_epoch
                            )
                        # Health check through the public surface before we report ready.
                        await self.call_tool("get_server_info", {})
                    except Exception as exc:  # startup failure: unwind + report to start()
                        self._replace_session(None)
                        # First (and only) resolution on this path — ready is still
                        # pending here (nothing else resolves it), so set directly; a
                        # hypothetical double-set would raise InvalidStateError, which
                        # the outer BaseException guard + the finally backstop catch.
                        ready.set_exception(exc)
                        return  # exits the `async with` here, in THIS task
                    # Startup succeeded: hand the session to start() and park until stop.
                    ready.set_result(session)
                    await stop_requested.wait()
                    # Falls out of the `async with` → stack.aclose() runs IN THIS TASK,
                    # so the stdio_client cancel scope exits where it was entered.
                except BaseException as exc:
                    # Act before AsyncExitStack unwinds. A slow __aexit__ may outlive
                    # the child and make this generation's PID unsafe to signal.
                    if self._owner_task is asyncio.current_task() and not self._stop_unconfirmed:
                        self._fail_closed_teardown(f"MCP owner task exited uncleanly: {exc!r}")
                    raise
        except BaseException as exc:  # noqa: BLE001 — ready must never dangle
            # Fail closed while this owner still identifies the current child
            # generation. Delaying this until a later start() would reuse a PID
            # hook after the child may have exited and its PID been recycled.
            if self._owner_task is asyncio.current_task() and not self._stop_unconfirmed:
                reason = (
                    f"MCP child stop raised during teardown: {exc}"
                    if stop_requested is not None and stop_requested.is_set()
                    else f"MCP owner task exited uncleanly: {exc!r}"
                )
                self._fail_closed_teardown(reason)
            # Any exit path that reaches here (a raise before/after the inner
            # try, a cancellation, an aclose error) MUST resolve ``ready`` or
            # ``start``'s ``await ready`` hangs forever. The inner success/failure
            # paths already resolved it on the common paths, so guard against a
            # double-set here — this fires only when the raise happened BEFORE the
            # inner resolution (e.g. the stop_requested-None guard, or a spawn that
            # raised a BaseException in __aenter__).
            if not ready.done():
                ready.set_exception(
                    exc
                    if isinstance(exc, Exception)
                    else MCPConnectionError(f"MCP owner task aborted: {exc!r}")
                )
            raise
        finally:
            self._replace_session(None)
            # Absolute backstop: if some path left ``ready`` unresolved (should be
            # impossible after the guards above), fail it closed rather than hang.
            if not ready.done():  # pragma: no cover - defensive: unreachable
                ready.set_exception(
                    MCPConnectionError("MCP owner task exited without reporting readiness")
                )

    async def start(self) -> None:
        """Spawn the child, initialize the MCP session, health-check it.

        The spawned session's context stack is owned end-to-end by a dedicated
        :meth:`_run_session` task (#484) so its anyio cancel scopes are entered
        and exited in the SAME task; ``start`` merely launches that task and
        awaits its ``ready`` signal.  This is what lets a respawn driven from a
        request-handler task tear the child down without a cross-task scope exit.

        Within one running agent process, an unconfirmed teardown and its
        incident identity block every new owner until the explicit
        hardware-clear acknowledgement consumes that exact incident (#668).
        ``start`` never clears that process-local verdict itself. A controlled
        full agent restart after physical verification remains the legacy
        recovery boundary; persisting incidents across processes is outside
        this in-process contract.
        A prior owner retained after a bounded teardown attempt must be
        finalized by :meth:`stop` before another child can start, even if the
        owner task has since finished. Otherwise an old stop body/finalizer
        could act on the replacement generation. Unexpected owner failure
        fails closed inside the owner task while its PID hook is still current;
        start never signals a completed generation's potentially stale PID.

        Re-arms the force-terminate hook for each spawn: on the first start the
        auto-registered hook captures the spawned pid via
        :meth:`_register_force_terminate`; on a respawn the previous pid's
        closure would still be held, so the hook is cleared here (before the
        spawn) so :meth:`_register_force_terminate` re-registers with the new
        pid.  An injected hook (test seam, ``_force_terminate_injected=True``)
        is never cleared — it must win and be reused across respawns.
        """
        stop_requested = self._stop_requested
        if self._session is not None and (stop_requested is None or not stop_requested.is_set()):
            return
        previous_owner = self._owner_task
        if previous_owner is not None:
            if not previous_owner.done():
                raise MCPConnectionError(
                    "previous MCP owner is still tearing down; refusing to start a second child"
                )
            raise MCPConnectionError(
                "previous MCP owner is awaiting stop finalization; refusing to start a second child"
            )
        if self._stop_unconfirmed:
            raise MCPConnectionError(
                "previous MCP teardown was unconfirmed; explicit hardware-clear "
                "acknowledgement is required before a fresh child can start"
            )
        # Re-arm: clear the auto-registered hook before each spawn so
        # _register_force_terminate captures the new pid, not the previous one.
        # Injected hooks (test seam) are left untouched.
        if not self._force_terminate_injected:
            self._force_terminate = None
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[ToolSession] = loop.create_future()
        self._stop_requested = asyncio.Event()
        owner = asyncio.create_task(self._run_session(ready))
        self._owner_task = owner
        try:
            # Bound the wait: _run_session resolves ``ready`` on success, on
            # startup failure, and via its own last-resort guards — but a bound
            # here means even a pathological owner that never reports readiness
            # becomes a clean startup failure instead of an unbounded hang.
            #
            # The bound must COVER how the owner composes its own inner bounds
            # before it resolves ``ready`` (Codex #492-2): the owner runs
            # ``initialize()`` (bounded by startup_timeout_seconds) THEN the
            # ``get_server_info`` health check (bounded by call_timeout_seconds),
            # sequentially, so the worst-case time-to-ready is their SUM. Using
            # only startup_timeout_seconds would fire a FALSE startup failure on a
            # deployment with a large call_timeout_seconds. Add both inner bounds
            # plus a small margin so this outer bound only trips on a wholly
            # unresponsive owner, never on a merely-slow-but-progressing one.
            # shield: a wait_for timeout must not cancel ``ready`` out from under
            # the owner — _await_owner_finished reaps the owner on every failure.
            await asyncio.wait_for(
                asyncio.shield(ready),
                timeout=self._ready_timeout_seconds(),
            )
        except MCPConnectionError:
            await self._await_owner_finished()
            raise
        except Exception as exc:
            await self._await_owner_finished()
            raise MCPConnectionError(f"failed to start coffee-roaster-mcp: {exc}") from exc
        except BaseException:
            # A BaseException surfaced via ``ready`` (e.g. a KeyboardInterrupt at
            # spawn) or wait_for's own cancellation must still reap the owner so
            # no child/task is orphaned, then propagate unchanged.
            await self._await_owner_finished()
            raise

    def _ready_timeout_seconds(self) -> float:
        """Outer bound for ``start()``'s ``await ready`` (Codex #492-2).

        ``_run_session`` resolves ``ready`` only after running ``initialize()``
        (bounded by ``startup_timeout_seconds``) and THEN the ``get_server_info``
        health check (bounded by ``call_timeout_seconds``) in sequence, so the
        worst-case time-to-ready is their SUM. Bounding only on
        ``startup_timeout_seconds`` would fire a false startup failure whenever
        ``call_timeout_seconds`` is configured large. The margin keeps this outer
        bound from racing a merely-slow-but-progressing spawn.

        Returns:
            The ``await ready`` timeout in seconds:
            ``startup_timeout_seconds + call_timeout_seconds + margin``.
        """
        return (
            self._config.startup_timeout_seconds
            + self._config.call_timeout_seconds
            + _READY_TIMEOUT_MARGIN_SECONDS
        )

    async def _await_owner_finished(self) -> None:
        """Reap + clear the owner task after a start failure — natural first.

        Ordering matters (Codex #492-1): on the normal startup-failure path
        (``initialize()`` timeout / ``get_server_info`` failure) the owner has
        ALREADY entered the session context and resolved ``ready`` exceptionally
        while its ``async with`` stack is still exiting IN ITS OWN TASK. Cancelling
        it there could abort that in-task child cleanup and orphan the child. So we
        **await the owner's natural completion FIRST, bounded**, and only
        ``cancel()`` if that bound overruns — which is the genuinely-stuck case
        (blocked in the factory ``__aenter__`` after a ``start()`` cancelled
        mid-spawn, where a bare await would hang forever). The task result (of
        ANY type — already delivered via ``ready``) is drained without
        re-raising. Bounded by
        ``stop_timeout_seconds`` so a wedged native child during a startup abort
        bounds this reap call; on overrun the force-kill hook (if armed) reaps the
        child group, mirroring :meth:`stop`. Owner identity is cleared only
        after confirmed task completion; a cancellation-resistant owner remains
        retained so :meth:`start` refuses a replacement until :meth:`stop`
        finalizes it.
        """
        owner = self._owner_task
        if owner is None:  # pragma: no cover - defensive: start() always set it
            return
        # Natural completion first: an already-tearing-down owner must be let
        # finish its in-task child cleanup, not cancelled mid-unwind. ``wait``
        # (not wait_for) does NOT cancel the owner on timeout — it just reports
        # whether it finished — so a still-progressing teardown is never aborted.
        done, _pending = await asyncio.wait({owner}, timeout=self._config.stop_timeout_seconds)
        if owner in done:
            # Completed on its own. Drain the stored exception (of ANY type — it
            # was already delivered to start() via ``ready``) so it is retrieved,
            # never re-raised out of this best-effort reap.
            with contextlib.suppress(BaseException):
                owner.result()
            if self._owner_task is owner:
                self._owner_task = None
                self._stop_requested = None
            return
        # Did NOT complete in time — genuinely stuck (blocked in __aenter__ after
        # a cancelled start, or a wedged native child). NOW cancel to unblock it,
        # fail closed (force-kill + unconfirmed), and bounded-reap; a startup
        # teardown call must stay bounded, so any reap outcome is swallowed.
        if self._owner_task is owner and not self._stop_unconfirmed:
            self._fail_closed_teardown("MCP child did not unwind after start failure")
            owner.cancel()
        done, _pending = await asyncio.wait({owner}, timeout=self._config.stop_timeout_seconds)
        if owner in done:
            with contextlib.suppress(BaseException):
                owner.result()
            if self._owner_task is owner:
                self._owner_task = None
                self._stop_requested = None

    async def stop(self) -> None:
        """Shut the child down, bounded by ``stop_timeout_seconds`` (#212).

        A cross-task-safe REQUEST to the owner task (#484): ``stop`` sets
        :attr:`_stop_requested` and awaits the owner, which exits the session's
        context stack IN ITS OWN task.  Because the stack is never entered or
        exited from ``stop``'s (possibly different) task, a between-roast respawn
        driven from a request handler can no longer trip "exit cancel scope in a
        different task" — the bug #484 fixes.

        Graceful teardown (the owner's ``AsyncExitStack.aclose`` → the SDK's
        stdin-close → SIGTERM → SIGKILL sequence) can stall forever on a wedged
        native child (blocked PortAudio read) or a task group still awaiting an
        open pipe. A hung shutdown drives the operator to ``kill -9`` — the one
        uncatchable path that leaves the roaster commanded-hot — so this method
        NEVER blocks this stop call past the bound and never re-raises; #667 owns
        top-level exit when a retained task suppresses cancellation indefinitely.

        On a clean stop within the bound, ``stop_unconfirmed`` is left ``False``
        (the clean path never sets it) and the force-terminate hook is not invoked — so a
        ``start → stop`` cycle that confirms cleanly always reports
        ``stop_unconfirmed is False``, even after a previous run's stop went
        unconfirmed. **Any UNCERTAIN teardown fails closed identically**: both a
        timeout (the owner overran the bound) and a *raising* ``aclose`` (the
        owner's ``stack.aclose`` re-raised — e.g. ``BrokenResourceError`` /
        ``ClosedResourceError`` after a child segfault broke the stdio pipes,
        roast 2) mean we could NOT confirm the child stopped cleanly, so both
        force-kill the child process group and set ``stop_unconfirmed = True``.
        That keeps the #431 respawn guard and restart→recovery honest: a stop we
        could not confirm must never masquerade as clean. The stop call still
        stays bounded and never re-raises; #667 owns the top-level exit policy.
        """
        owner = self._owner_task
        if owner is None:
            return
        stop_deadline = asyncio.get_running_loop().time() + self._config.stop_timeout_seconds
        stop_requested = self._stop_requested
        try:
            # Ask the owner to exit its context stack (in its own task) and wait
            # for it, bounded. ``asyncio.wait`` observes completion without
            # propagating the owner's stored CancelledError into this task, so an
            # owner cancelled during an earlier bounded reap cannot masquerade as
            # cancellation of this stop() caller.
            if stop_requested is not None:
                stop_requested.set()
            done, _pending = await asyncio.wait({owner}, timeout=self._config.stop_timeout_seconds)
            if owner in done:
                # _run_session fail-closes every cancelled/raising outcome before
                # task completion. A retained completed owner is therefore drain
                # only: its PID hook may already be stale and must not be signalled.
                with contextlib.suppress(BaseException):
                    owner.result()
            else:
                # The owner overran the bound (a wedged native child / open pipe).
                if self._owner_task is owner and not self._stop_unconfirmed:
                    self._fail_closed_teardown(
                        "MCP child did not confirm clean stop within "
                        f"{self._config.stop_timeout_seconds:.1f}s"
                    )
                    # Cancel once: a retry must not inject a second cancellation
                    # into an owner that is already unwinding the first one.
                    owner.cancel()
                # Force-terminate has killed the child, so the aclose it was
                # blocked on should unwind. Bounded reap within the original
                # deadline; even a failed kill cannot unbound this stop call.
                remaining = max(0.0, stop_deadline - asyncio.get_running_loop().time())
                done, _pending = await asyncio.wait({owner}, timeout=remaining)
                if owner in done:
                    with contextlib.suppress(BaseException):
                        owner.result()
        except asyncio.CancelledError:
            # stop()'s OWN task was cancelled mid-wait (Codex #492-3). A
            # cancellation is a BaseException, so it would bypass the handlers
            # below and the finally would wipe our state with the child possibly
            # still alive and NO fail-closed marking — a stop we could not confirm
            # silently recorded as clean. Mark unconfirmed + force-kill first,
            # then cancel and bounded-reap the owner. If it resists cancellation,
            # the finally block retains it so start() cannot create a competing
            # owner. RE-RAISE afterwards: cancellation must always propagate,
            # never be swallowed.
            if self._owner_task is owner and not owner.done() and not self._stop_unconfirmed:
                self._fail_closed_teardown("MCP child stop was cancelled mid-teardown")
                owner.cancel()
            remaining = max(0.0, stop_deadline - asyncio.get_running_loop().time())
            with contextlib.suppress(BaseException):
                done, _pending = await asyncio.wait({owner}, timeout=remaining)
                if owner in done:
                    owner.result()
            raise
        finally:
            # A replacement can start after this owner finishes but before this
            # stop task resumes. Only the stop that still owns the current
            # generation may clear its session or rendered config.
            if self._owner_task is owner:
                if owner.done():
                    self._owner_task = None
                    self._stop_requested = None
                self._replace_session(None)
                # Clean up the rendered yaml temp dir (D78-4, #420); best-effort —
                # a leftover temp dir is harmless, never blocks shutdown.
                if self._rendered_yaml_dir is not None:
                    shutil.rmtree(self._rendered_yaml_dir, ignore_errors=True)
                    self._rendered_yaml_dir = None

    def _fail_closed_teardown(self, reason: str) -> None:
        """Mark an unconfirmed stop and force-kill the child group (#484 MEDIUM).

        Used by the owner task's immediate unexpected-exit path and by bounded
        startup/shutdown cleanup. Whenever the child's state is unknown, fail
        closed: set ``stop_unconfirmed`` (which gates the #431 respawn guard and
        drives restart→``operator_recovery_required``) and best-effort
        force-kill the current process group. Never raises: a buggy
        force-terminate hook is logged and swallowed, because this runs on a
        shutdown path where cleanup failures must not mask the primary error.

        Args:
            reason: Human-readable cause, logged at ERROR for post-roast diagnosis.
        """
        if not self._stop_unconfirmed or self._teardown_incident_id is None:
            self._teardown_incident_id = secrets.token_hex(16)
        self._stop_unconfirmed = True
        _log.error(
            "%s — force-terminating; restart will enter operator_recovery_required",
            reason,
        )
        if self._force_terminate is not None:
            try:
                self._force_terminate()
            except Exception as ft_exc:
                _log.error("force-terminate hook raised unexpectedly: %s", ft_exc)
        else:  # pragma: no cover - defensive: pid never captured
            _log.error(
                "no force-terminate hook registered for wedged MCP child — "
                "child may survive agent exit"
            )

    async def _read_timing_evidence(self, session_id: str) -> TimingEvidenceRead:
        """Perform one strict bounded read, fencing displaced children."""
        session, epoch = self._session, self._child_epoch
        outcome = TimingEvidenceReadOutcome
        if session is None:
            return TimingEvidenceRead(outcome.TRANSPORT_UNAVAILABLE)
        try:
            async with asyncio.timeout(self._config.call_timeout_seconds):
                error, content, structured = await _call_strict_sdk(
                    session,
                    "get_timing_evidence",
                    {"expected_session_id": session_id, "evidence_protocol": "timing_evidence/v1"},
                )
        except ValidationError:
            return TimingEvidenceRead(outcome.MALFORMED_RESPONSE)
        except Exception:
            return TimingEvidenceRead(outcome.TRANSPORT_UNAVAILABLE)
        if session is not self._session or epoch != self._child_epoch:
            return TimingEvidenceRead(outcome.TRANSPORT_UNAVAILABLE)
        return decode_timing_evidence_reply(error, content, structured, session_id, epoch)

    async def _contain_heat_fixed_zero(self, session_id: str) -> ContainmentResult:
        """Classify one bounded SDK call without legacy parsing or cleanup."""
        session = self._session
        epoch = self._child_epoch
        if session is None:
            return ContainmentResult(ContainmentOutcome.UNKNOWN_TRANSPORT)
        try:
            async with asyncio.timeout(self._config.call_timeout_seconds):
                raw = await _call_fixed_zero_sdk(
                    session,
                    {
                        "expected_session_id": session_id,
                        "containment_protocol": _FIXED_ZERO_PROTOCOL,
                    },
                )
        except Exception:
            # Includes typed MCP failures, local timeout and SDK protocol/IO
            # errors. Cancellation propagates for recording by the adapter.
            return ContainmentResult(ContainmentOutcome.UNKNOWN_TRANSPORT)
        if isinstance(raw, (_FixedZeroSDKResult, CallToolResult)):
            if raw.isError:
                return ContainmentResult(ContainmentOutcome.UNKNOWN_TRANSPORT)
            payload: object = raw.structuredContent
        else:
            payload = None
        if epoch != self._child_epoch:
            return ContainmentResult(ContainmentOutcome.UNKNOWN_TRANSPORT)
        return _decode_fixed_zero(payload, session_id)

    def _bootstrap_framed(
        self, session: ToolSession, epoch: int, record: LaunchRecord | None
    ) -> bool:
        """Whether the captured session, epoch and launch record are all still current."""
        return (
            self._session is session
            and self._child_epoch == epoch
            and self.launch_record_for_epoch(epoch) is record
        )

    async def _read_human_bootstrap(
        self, *, inventory: BootstrapInventory = BootstrapInventory.LEGACY
    ) -> HumanBootstrapReadback:
        """Strictly read back one HUMAN manual/mock bootstrap (#1078 C2a).

        The session, epoch and launch record are captured before the first
        await and re-checked at every dispatch boundary and after every await;
        any displacement or refusal stops before the next read and never
        rebinds to a replacement. Each of the three reads is made once, in
        order, bounded by ``call_timeout_seconds`` and without the legacy
        result parser or implicit discovery. The T3a inventory additionally
        requires explicit timing discovery on this child before any read.
        Cancellation propagates.

        Returns:
            Bootstrap evidence (no control permission) or a value-free refusal.
        """
        self._start_proof = None
        self._bootstrap_read_generation += 1
        read_generation = self._bootstrap_read_generation
        if type(inventory) is not BootstrapInventory:
            return HumanBootstrapRefused(
                BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.SERVER_INFO
            )
        session = self._session
        epoch = self._child_epoch
        record = self.launch_record_for_epoch(epoch)
        framing = check_launch_framing(self._human_capture, epoch, record)
        if framing is not None:
            return framing
        # A framed record exists only for an attached session at this epoch.
        assert session is not None and record is not None
        if (
            inventory is BootstrapInventory.T3A_MANUAL_MOCK
            and self.timing_evidence_discovery is not ToolDiscovery.DISCOVERED
        ):
            return HumanBootstrapRefused(BootstrapRefusal.READ_FAILED, BootstrapRead.SERVER_INFO)
        config_present = record.evidence.config_present
        results: list[dict[str, object]] = []
        for read in BOOTSTRAP_READ_ORDER:
            if not self._bootstrap_framed(session, epoch, record):
                return HumanBootstrapRefused(BootstrapRefusal.DISPLACED_FRAMING, read)
            failure: BootstrapRefusal | None = None
            members: tuple[object, object, object] = (
                EnvelopeMember.ABSENT,
                EnvelopeMember.ABSENT,
                EnvelopeMember.ABSENT,
            )
            try:
                async with asyncio.timeout(self._config.call_timeout_seconds):
                    members = await _call_bootstrap_sdk(session, read)
            except ValidationError:
                # The typed envelope refused a member type (e.g. isError).
                failure = BootstrapRefusal.INVALID_PAYLOAD
            except Exception:
                # Typed MCP failures, local timeout and SDK protocol/IO errors;
                # no exception text is retained.
                failure = BootstrapRefusal.READ_FAILED
            if not self._bootstrap_framed(session, epoch, record):
                return HumanBootstrapRefused(BootstrapRefusal.DISPLACED_FRAMING, read)
            if failure is not None:
                return HumanBootstrapRefused(failure, read)
            is_error, content, structured = members
            result = decode_bootstrap_reply(
                read,
                is_error=is_error,
                content=content,
                structured=structured,
                config_present=config_present,
                inventory=inventory,
            )
            if result is None:
                return HumanBootstrapRefused(BootstrapRefusal.INVALID_PAYLOAD, read)
            results.append(result)
        server_info, runtime_config, capture_evidence = results
        evidence = build_bootstrap_evidence(epoch, server_info, runtime_config, capture_evidence)
        if read_generation == self._bootstrap_read_generation:
            self._start_proof = _StartProof(evidence, session, epoch, record)
        return evidence

    @property
    def _human_start_state(self) -> StartAttemptState:
        """Return the monotonic private attempt state, including after cancellation."""
        return self._human_start_attempt

    def _start_proof_current(self, proof: _StartProof) -> bool:
        return (
            self._start_proof is proof
            and proof.evidence.child_epoch == proof.epoch
            and self._bootstrap_framed(proof.session, proof.epoch, proof.record)
        )

    def _consume_human_start_receipt(self, receipt: object) -> tuple[bool, _StartProof | None]:
        """Resolve exact issuer eligibility before any validation or observer.

        A foreign presentation neither spends another issuer's receipt nor
        supplies evidence that its original Start did not enter.
        """
        if self._human_start_receipt is None or receipt is not self._human_start_receipt:
            return False, None
        if self._human_start_receipt_spent:
            return True, None
        self._human_start_receipt_spent = True
        return True, self._human_start_receipt_proof

    async def _attempt_human_start(
        self,
        evidence: HumanBootstrapEvidence,
        *,
        gate: Callable[[], bool],
        origin: str | None = None,
        roast_num: int | None = None,
    ) -> HumanStartResult:
        """Attempt one private mock Start on its original strict bootstrap session."""
        if self._human_start_attempt is not StartAttemptState.UNATTEMPTED:
            return HumanStartRefused(StartRefusal.ALREADY_ATTEMPTED)
        self._human_start_attempt = StartAttemptState.RESERVED
        try:
            return await self._run_human_start(evidence, gate, origin, roast_num)
        finally:
            if self._human_start_attempt is StartAttemptState.RESERVED:
                self._human_start_attempt = StartAttemptState.REFUSED_BEFORE_CLAIM

    async def _run_human_start(
        self,
        evidence: HumanBootstrapEvidence,
        gate: Callable[[], bool],
        origin: str | None,
        roast_num: int | None,
    ) -> HumanStartResult:
        proof = self._start_proof
        if proof is None or proof.evidence is not evidence or not self._start_proof_current(proof):
            return HumanStartRefused(StartRefusal.NO_PROOF)
        if not valid_start_metadata(origin, roast_num):
            return HumanStartRefused(StartRefusal.INVALID_METADATA_REQUEST)
        metadata_ok = True
        if origin is not None and roast_num is not None:
            try:
                async with asyncio.timeout(self._config.call_timeout_seconds):
                    error, content, structured = await _call_strict_sdk(
                        proof.session,
                        "set_recording_metadata",
                        {"origin": origin, "roast_num": roast_num},
                    )
                metadata_ok = decode_metadata_reply(
                    is_error=error,
                    content=content,
                    structured=structured,
                    origin=origin,
                    roast_num=roast_num,
                )
            except Exception:
                metadata_ok = False
        if not self._start_proof_current(proof):
            return HumanStartRefused(StartRefusal.DISPLACED_BEFORE_CLAIM)
        if not metadata_ok:
            return HumanStartRefused(StartRefusal.METADATA_FAILED)
        failed = False
        error: object = EnvelopeMember.ABSENT
        content: object = EnvelopeMember.ABSENT
        structured: object = EnvelopeMember.ABSENT
        try:
            async with asyncio.timeout(self._config.call_timeout_seconds):
                permitted = _start_gate(gate)
                if not self._start_proof_current(proof):
                    return HumanStartRefused(StartRefusal.DISPLACED_BEFORE_CLAIM)
                if not permitted:
                    return HumanStartRefused(StartRefusal.GATE_REFUSED)
                self._human_start_attempt = StartAttemptState.CLAIMED
                error, content, structured = await _call_strict_sdk(
                    proof.session, "start_roast_session", start_arguments()
                )
        except Exception:
            failed = True
        if not self._start_proof_current(proof):
            return HumanStartUncertain(StartUncertainty.DISPLACED_AFTER_CLAIM)
        permitted = _start_gate(gate)
        if not self._start_proof_current(proof):
            return HumanStartUncertain(StartUncertainty.DISPLACED_AFTER_CLAIM)
        if not permitted:
            return HumanStartUncertain(StartUncertainty.AUTHORITY_LOST)
        if failed:
            return HumanStartUncertain(StartUncertainty.TRANSPORT_FAILED)
        if error is True:
            return HumanStartUncertain(StartUncertainty.PRODUCER_ERROR)
        ident = decode_start_reply(is_error=error, content=content, structured=structured)
        if ident is None:
            return HumanStartUncertain(StartUncertainty.INVALID_REPLY)
        self._human_start_attempt = StartAttemptState.ACCEPTED
        receipt = HumanStartAccepted(ident, proof.epoch)
        self._human_start_receipt = receipt
        self._human_start_receipt_proof = proof
        return receipt

    async def call_tool(self, name: str, arguments: dict[str, object]) -> object:
        """ToolCaller implementation: timeout-bounded, typed failures only."""
        session = self._session
        if session is None:
            raise MCPConnectionError("MCP server process is not running")
        try:
            result = await asyncio.wait_for(
                session.call_tool(name, dict(arguments)),
                timeout=self._config.call_timeout_seconds,
            )
            # Parsed inside the try: a malformed text block (JSONDecodeError)
            # must surface as a typed failure too (review finding, E5-S2 PR).
            return parse_tool_result(result)
        except TimeoutError as exc:
            raise MCPToolTimeoutError(
                f"MCP call '{name}' exceeded {self._config.call_timeout_seconds:.1f}s "
                f"— the child is wedged"
            ) from exc
        except MCPConnectionError:
            raise
        except Exception as exc:
            raise MCPConnectionError(f"MCP call '{name}' failed: {exc}") from exc
