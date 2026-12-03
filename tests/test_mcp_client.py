"""E5-S1: MCP mirrors and typed tool wrappers (component plan §2, §8).

Child-process lifecycle (E5-S2) and per-tool captured fixtures (E5-S3)
extend this suite. Mirror shapes are derived from the coffee-roaster-mcp
source and validated here against the 7 Jun 2026 live-roast exports.
"""

import ast
import asyncio
import dataclasses
import importlib.util
import json
import logging
import math
import os
import signal
import subprocess
import sys
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import anyio
import pytest
from anyio import BrokenResourceError, ClosedResourceError
from mcp import ClientSession
from mcp.shared.message import SessionMessage
from mcp.types import CallToolResult, JSONRPCMessage, JSONRPCRequest, JSONRPCResponse
from pydantic import ValidationError

import roastpilot_agent.human_bootstrap as hb
import roastpilot_agent.mcp_client as mcp_client_module
from roastpilot_agent.cold_characterisation.mcp import SessionFinalisationResult, StrictMCPMirror
from roastpilot_agent.config import DEFAULT_MCP_COMMAND, MCPConfig
from roastpilot_agent.human_bootstrap import (
    BootstrapRead,
    BootstrapRefusal,
    EnvelopeMember,
    HumanBootstrapEvidence,
    HumanBootstrapRefused,
)
from roastpilot_agent.human_protection import ControlAuthority, ToolDiscovery
from roastpilot_agent.launch_composition import (
    AudioSourceKind,
    ChildConfigRead,
    ConfigReadStatus,
    LaunchEvidence,
    LaunchRecord,
    RequestedCapture,
    bind_launch_record,
    finalize_child_launch,
    prepare_child_launch,
)
from roastpilot_agent.mcp_client import (
    AmbientStatus,
    ControlCommandResult,
    EventCommandResult,
    EventSnapshot,
    ExportRoastLogResult,
    InitializableSession,
    MalformedCommandResultError,
    MCPConnectionError,
    MCPMirror,
    MCPServerProcess,
    MCPToolError,
    MCPToolTimeoutError,
    RoasterControlAdapter,
    RoasterMCPClient,
    RoastSessionState,
    RuntimeConfigSnapshot,
    ServerInfo,
    SessionPresenceSnapshot,
    SetRecordingMetadataResult,
    StartRoastSessionResult,
    ambient_reading_is_live,
    ambient_reading_is_malformed,
    ambient_reading_token,
    applied_state_from_event,
    event_backdate_seconds,
    force_terminate_process_group,
    parse_tool_result,
    project_live_ambient,
    project_mic_status,
    project_recordable_ambient,
    project_session_state,
    resolve_mcp_command,
)
from roastpilot_agent.models import AppliedRoasterState, MicHealth, OperatorAction

FIXTURES = Path(__file__).parent / "fixtures" / "live-roast-2026-06-07"

SESSION_STATE_PAYLOAD: dict[str, object] = {
    "session_id": "c570768137504d30b6a917b0cba42085",
    "active": True,
    "phase": "development",
    "created_at_utc": "2026-06-07T11:58:31.306365+00:00",
    "stopped_at_utc": None,
    "elapsed_monotonic_seconds": 1200.5,
    "heat_level_percent": 40,
    "fan_level_percent": 60,
    "cooling_on": False,
    "beans_added_at_utc": "2026-06-07T12:09:10.189739+00:00",
    "first_crack_at_utc": "2026-06-07T12:18:11.708550+00:00",
    "beans_dropped_at_utc": None,
    "cooling_started_at_utc": None,
    "cooling_stopped_at_utc": None,
    "faulted_at_utc": None,
    "beans_added_monotonic_seconds": 638.88,
    "first_crack_monotonic_seconds": 1180.4,
    "beans_dropped_monotonic_seconds": None,
    "cooling_started_monotonic_seconds": None,
    "cooling_stopped_monotonic_seconds": None,
    "faulted_monotonic_seconds": None,
    "roast_elapsed_seconds": 561.6,
    "development_time_seconds": 20.1,
    "development_percent": 3.6,
    "bean_temp_delta_60s_c": 8.0,
    "env_temp_delta_60s_c": 6.0,
    "bean_ror_c_per_min": 8.2,
    "env_ror_c_per_min": 6.4,
    "device_state": {
        "driver": "hottop_kn8828b_2k_plus",
        "connected": True,
        "bean_temp_c": 196.0,
        "env_temp_c": 214.0,
        "heat_level_percent": 40,
        "fan_level_percent": 60,
        "cooling_on": False,
        "raw_vendor_data": {"packet_age_ms": 120},
    },
    "t0_status": {
        "auto_detection_enabled": True,
        "status": "detected",
        "charge_temperature_c": 186.0,
        "current_drop_c": 30.0,
        "drop_threshold_c": 25.0,
        "detected_bean_temperature_c": 156.0,
    },
    "first_crack_status": {
        "mode": "audio",
        "status": "detected",
        "detected_at_utc": "2026-06-07T12:18:11.708550+00:00",
        "detected_monotonic_seconds": 1180.4,
        "allow_manual_override": True,
        "audio_running": True,
        "queued_window_count": 0,
        "emitted_window_count": 311,
        "dropped_window_count": 0,
        "processed_window_count": 311,
        # coffee-roaster-mcp#190 (0.1.13): overflow diagnostics. The 7 Jun
        # fixture predates them; added so the payload exercises the current
        # mirror shape (same convention as the ambient_status block below).
        "overflow_count_last_minute": 0,
        "estimated_lost_audio_ms_last_minute": 0.0,
        "total_overflow_count": 3,
    },
    # #342 (D85): the 0.1.12 ambient triad. The 7 Jun 2026 fixture predates
    # ambient (0.1.11-era export); this key is added so the fixture validates
    # against the current (0.1.12) required RoastSessionState shape — it is not
    # part of the original live-roast capture. A hardware-representative "ok"
    # reading (matching the live validation read: 28.49 C / 38.6% / 1008.56 hPa).
    "ambient_status": {
        "mode": "yoctopuce",
        "status": "ok",
        "reason": None,
        "ambient_running": True,
        "temperature_c": 28.49,
        "humidity_percent": 38.6,
        "pressure_hpa": 1008.56,
        "last_reading_monotonic_seconds": 1200.0,
    },
    "events": [
        {
            "kind": "beans_added",
            "recorded_at_utc": "2026-06-07T12:09:10.189739+00:00",
            "monotonic_seconds": 638.88,
            "payload": {},
        }
    ],
    "log_dir": "/var/lib/roastpilot/logs/session",
}

EVENT_RESULT_PAYLOAD: dict[str, object] = {
    "session_id": "abc",
    "phase": "development",
    "event": {
        "kind": "first_crack_detected",
        "recorded_at_utc": "2026-06-07T12:18:11.708550+00:00",
        "monotonic_seconds": 1180.4,
        "payload": {"source": "audio", "confidence": 0.9066},
    },
    "event_count": 2,
}

#: #507: drop_beans/emergency_stop event payloads always carry the driver's
#: applied heat/fan/cooling (coffee_roaster_mcp session.py
#: complete_reserved_driver_drop_snapshot / default_emergency_safety_payload) —
#: unlike the generic EVENT_RESULT_PAYLOAD above (shaped for mark_first_crack),
#: RoasterControlAdapter.drop_beans/emergency_stop parse these fields out of the
#: event, so the canned fixture for those two tools must carry them.
DROP_EVENT_RESULT_PAYLOAD: dict[str, object] = {
    "session_id": "abc",
    "phase": "dropped",
    "event": {
        "kind": "beans_dropped",
        "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
        "monotonic_seconds": 1228.9,
        "payload": {"heat_level_percent": 0, "fan_level_percent": 100, "cooling_on": True},
    },
    "event_count": 3,
}

EMERGENCY_STOP_EVENT_RESULT_PAYLOAD: dict[str, object] = {
    "session_id": "abc",
    "phase": "fault",
    "event": {
        "kind": "fault",
        "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
        "monotonic_seconds": 1228.9,
        "payload": {
            "driver": "mock",
            "driver_safety_method": "emergency_stop",
            "driver_safety_method_called": True,
            "heat_level_percent": 0,
            "fan_level_percent": 100,
            "cooling_on": True,
        },
    },
    "event_count": 3,
}

CANNED: dict[str, object] = {
    "get_server_info": {
        "product_name": "RoastPilot",
        "package_name": "coffee-roaster-mcp",
        "version": "0.1.3",
        "transport": "stdio",
        "current_phase": "bootstrap",
        "roaster_driver": "mock",
        "first_crack_mode": "disabled",
        "bootstrap_safe": True,
        "available_bootstrap_tools": ["get_server_info", "get_runtime_config"],
        "started_at_utc": "2026-06-07T11:00:00+00:00",
    },
    "get_runtime_config": {
        "config_source": None,
        "roaster_driver": "mock",
        "roaster_port": None,
        "roaster_baudrate": 115200,
        "temperature_unit": "celsius",
        "command_interval_seconds": 0.3,
        "first_crack_mode": "disabled",
        "model_repo_id": "syamaner/coffee-first-crack-detection",
        "model_precision": "int8",
        "allow_manual_override": True,
        "log_dir": "logs",
        "sample_interval_seconds": 1.0,
        "auto_t0_detection_enabled": True,
        "auto_t0_drop_threshold_c": 25.0,
    },
    "start_roast_session": {"session": SESSION_STATE_PAYLOAD},
    "get_roast_state": SESSION_STATE_PAYLOAD,
    "set_heat": {
        "session_id": "abc",
        "phase": "development",
        "heat_level_percent": 40,
        "fan_level_percent": 60,
        "cooling_on": False,
    },
    "set_fan": {
        "session_id": "abc",
        "phase": "development",
        "heat_level_percent": 40,
        "fan_level_percent": 70,
        "cooling_on": False,
    },
    "mark_beans_added": EVENT_RESULT_PAYLOAD,
    "mark_first_crack": EVENT_RESULT_PAYLOAD,
    "drop_beans": DROP_EVENT_RESULT_PAYLOAD,
    "start_cooling": EVENT_RESULT_PAYLOAD,
    "stop_cooling": EVENT_RESULT_PAYLOAD,
    "export_roast_log": {
        "session_id": "abc",
        "log_dir": "logs/session",
        "jsonl_path": "logs/session/roast.jsonl",
        "csv_path": "logs/session/roast.csv",
        "summary_path": "logs/session/summary.json",
        "ready": True,
        "note": "export complete",
    },
    "emergency_stop": EMERGENCY_STOP_EVENT_RESULT_PAYLOAD,
    "set_recording_metadata": {"origin": "colombia-huila", "roast_num": 5},
}


class FakeToolCaller:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.responses: dict[str, object] = dict(CANNED)

    async def __call__(self, tool: str, arguments: dict[str, object]) -> object:
        self.calls.append((tool, arguments))
        return self.responses[tool]


@pytest.fixture
def caller() -> FakeToolCaller:
    return FakeToolCaller()


@pytest.fixture
def client(caller: FakeToolCaller) -> RoasterMCPClient:
    return RoasterMCPClient(caller)


@pytest.mark.asyncio
async def test_all_fourteen_tools_typed(client: RoasterMCPClient, caller: FakeToolCaller) -> None:
    """Every verified tool has a typed method; results validate into the
    named mirrors; the wire tool names match plan §2 exactly."""
    assert isinstance(await client.get_server_info(), ServerInfo)
    assert isinstance(await client.get_runtime_config(), RuntimeConfigSnapshot)
    assert isinstance(await client.start_roast_session(), StartRoastSessionResult)
    assert isinstance(await client.get_roast_state(), RoastSessionState)
    assert isinstance(await client.set_heat(40), ControlCommandResult)
    assert isinstance(await client.set_fan(70), ControlCommandResult)
    assert isinstance(await client.mark_beans_added(), EventCommandResult)
    assert isinstance(await client.mark_first_crack(), EventCommandResult)
    assert isinstance(await client.drop_beans(), EventCommandResult)
    assert isinstance(await client.start_cooling(), EventCommandResult)
    assert isinstance(await client.stop_cooling(), EventCommandResult)
    assert isinstance(await client.export_roast_log(), ExportRoastLogResult)
    assert isinstance(await client.emergency_stop("test"), EventCommandResult)
    assert isinstance(
        await client.set_recording_metadata("colombia-huila", 5),
        SetRecordingMetadataResult,
    )
    assert [name for name, _ in caller.calls] == [
        "get_server_info",
        "get_runtime_config",
        "start_roast_session",
        "get_roast_state",
        "set_heat",
        "set_fan",
        "mark_beans_added",
        "mark_first_crack",
        "drop_beans",
        "start_cooling",
        "stop_cooling",
        "export_roast_log",
        "emergency_stop",
        "set_recording_metadata",
    ]


@pytest.mark.asyncio
async def test_arguments_are_passed_through(
    client: RoasterMCPClient, caller: FakeToolCaller
) -> None:
    await client.set_heat(85)
    await client.get_roast_state("abc123")
    await client.emergency_stop("smoke")
    await client.get_roast_state()
    await client.export_roast_log()
    assert caller.calls == [
        ("set_heat", {"heat_level_percent": 85}),
        ("get_roast_state", {"session_id": "abc123"}),
        ("emergency_stop", {"reason": "smoke"}),
        # Defaulted optionals omit the key — never an explicit null
        # (JSON-RPC servers may treat null and absent differently).
        ("get_roast_state", {}),
        ("export_roast_log", {}),
    ]


def test_no_arbitrary_tool_surface() -> None:
    """Exactly the 14 verified tools — nothing generic, nothing extra."""
    public = {
        name
        for name in dir(RoasterMCPClient)
        if not name.startswith("_") and callable(getattr(RoasterMCPClient, name))
    }
    assert public == {
        "get_server_info",
        "get_runtime_config",
        "start_roast_session",
        "get_roast_state",
        "set_heat",
        "set_fan",
        "mark_beans_added",
        "mark_first_crack",
        "drop_beans",
        "start_cooling",
        "stop_cooling",
        "export_roast_log",
        "emergency_stop",
        "set_recording_metadata",
    }


def test_session_state_mirror_round_trips() -> None:
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    assert state.phase == "development"
    assert state.device_state is not None
    assert state.device_state.driver == "hottop_kn8828b_2k_plus"
    assert state.t0_status.status == "detected"
    assert state.first_crack_status.emitted_window_count == 311
    assert state.development_percent == 3.6  # passed through, not recomputed
    assert state.session_purpose == "roast"
    # #342 (D85): the ambient triad mirrors the MCP's 0.1.12 wire shape byte-for-byte.
    assert state.ambient_status.mode == "yoctopuce"
    assert state.ambient_status.status == "ok"
    assert state.ambient_status.temperature_c == 28.49
    assert state.ambient_status.humidity_percent == 38.6
    assert state.ambient_status.pressure_hpa == 1008.56


def test_session_presence_snapshot_is_closed_without_changing_frozen_server_info() -> None:
    """Clearance has a required projection while cold identity stays at v1."""
    server_info = cast("dict[str, object]", CANNED["get_server_info"])
    with_presence = {**server_info, "session_presence": "none"}

    assert "session_presence" not in ServerInfo.model_fields
    assert (
        ServerInfo.model_validate(with_presence).model_dump()
        == ServerInfo.model_validate(server_info).model_dump()
    )
    assert SessionPresenceSnapshot.model_validate(with_presence).session_presence == "none"
    with pytest.raises(ValidationError):
        SessionPresenceSnapshot.model_validate(server_info)
    with pytest.raises(ValidationError):
        SessionPresenceSnapshot.model_validate({**server_info, "session_presence": "unknown"})


@pytest.mark.asyncio
async def test_adapter_reads_presence_from_a_fresh_server_info_call() -> None:
    """Clearance reads one typed server-info snapshot and never cached telemetry."""
    caller = FakeToolCaller()
    server_info = cast("dict[str, object]", CANNED["get_server_info"])
    caller.responses["get_server_info"] = {
        **server_info,
        "session_presence": "none",
    }
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    assert await adapter.read_session_presence() == "none"
    assert caller.calls == [("get_server_info", {})]


@pytest.mark.asyncio
async def test_public_terminal_commands_forward_the_exact_session_guard() -> None:
    """Direct MCP command wrappers preserve the caller's exact-session guard."""
    caller = FakeToolCaller()
    client = RoasterMCPClient(caller)

    await client.drop_beans(expected_session_id="fault-session")
    await client.start_cooling(expected_session_id="fault-session")
    await client.stop_cooling(expected_session_id="fault-session")
    await client.emergency_stop("operator emergency", expected_session_id="fault-session")

    assert caller.calls == [
        ("drop_beans", {"expected_session_id": "fault-session"}),
        ("start_cooling", {"expected_session_id": "fault-session"}),
        ("stop_cooling", {"expected_session_id": "fault-session"}),
        (
            "emergency_stop",
            {"reason": "operator emergency", "expected_session_id": "fault-session"},
        ),
    ]


def test_ambient_status_mirror_round_trips_unavailable() -> None:
    """#342: an unavailable/disabled MCP ambient config round-trips with every
    numeric field null and a human-readable ``reason`` — the fail-soft contract."""
    payload = _state_payload(
        0.0,
        ambient_status={
            "mode": "disabled",
            "status": "disabled",
            "reason": "Ambient sensing is disabled by configuration.",
            "ambient_running": False,
            "temperature_c": None,
            "humidity_percent": None,
            "pressure_hpa": None,
            "last_reading_monotonic_seconds": None,
        },
    )
    state = RoastSessionState.model_validate(payload)
    assert state.ambient_status.mode == "disabled"
    assert state.ambient_status.status == "disabled"
    assert state.ambient_status.reason == "Ambient sensing is disabled by configuration."
    assert state.ambient_status.temperature_c is None
    assert state.ambient_status.humidity_percent is None
    assert state.ambient_status.pressure_hpa is None


def test_mirrors_tolerate_new_upstream_fields() -> None:
    """extra='ignore': a new optional MCP field never breaks the agent —
    drift is the contract checker's job, not a runtime crash."""
    payload = dict(SESSION_STATE_PAYLOAD)
    payload["brand_new_field"] = "future"
    state = RoastSessionState.model_validate(payload)
    assert not hasattr(state, "brand_new_field")


# --- validation against the 7 Jun 2026 live-roast exports (real hardware) ---


def load_events(session: str) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in (FIXTURES / session / "roast.jsonl").read_text().splitlines():
        record = json.loads(line)
        if record.get("type") == "event":
            rows.append(record)
    return rows


@pytest.mark.parametrize("session", ["session-1", "session-2"])
def test_live_roast_events_validate(session: str) -> None:
    events = load_events(session)
    assert events  # both sessions recorded events
    for record in events:
        snapshot = EventSnapshot.model_validate(record)
        assert snapshot.kind
        assert snapshot.recorded_at_utc


def test_manual_and_auto_t0_beans_added_payloads_both_accepted() -> None:
    """Session 1 marked beans manually (empty payload); session 2 used
    auto-T0 (source + charge/drop metadata). The mirror accepts both —
    the upstream source-marker change (plan repo f0e9502) will later make
    the manual case explicit."""
    one = next(e for e in load_events("session-1") if e["kind"] == "beans_added")
    two = next(e for e in load_events("session-2") if e["kind"] == "beans_added")
    manual = EventSnapshot.model_validate(one)
    auto = EventSnapshot.model_validate(two)
    assert manual.payload == {}
    assert auto.payload["source"] == "auto_t0"
    assert auto.payload["drop_threshold_c"] == 25.0


@pytest.mark.parametrize("session", ["session-1", "session-2"])
def test_live_roast_event_kinds_match_plan(session: str) -> None:
    """The latched singleton event kinds from plan §2 — no contract drift."""
    kinds = {e["kind"] for e in load_events(session)}
    assert kinds <= {
        "beans_added",
        "first_crack_detected",
        "beans_dropped",
        "cooling_started",
        "cooling_stopped",
        "fault",
    }


# --- E5-S2: stdio child-process transport (D6) ---


@dataclass
class FakeResult:
    structuredContent: dict[str, object] | None = None  # noqa: N815 (mirrors SDK)
    content: list[object] = field(default_factory=list[object])
    isError: bool = False  # noqa: N815


@dataclass
class FakeTextBlock:
    text: str


class FakeSession:
    def __init__(self, result: object) -> None:
        self._result = result
        self.calls: list[tuple[str, dict[str, object] | None]] = []

    async def call_tool(self, name: str, arguments: dict[str, object] | None = None) -> object:
        self.calls.append((name, arguments))
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class HangingSession:
    async def call_tool(self, name: str, arguments: dict[str, object] | None = None) -> object:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def test_spawn_argv_includes_serve_positional() -> None:
    """server.json packageArguments fix: the spawn args are
    `<resolved-command> serve` — pinned per the E5-S2 criterion. The command
    itself is the default, resolved to the in-venv console script
    (test_default_command_resolves_to_in_venv_script covers that resolution)."""
    params = MCPServerProcess().build_server_parameters()
    assert params.command == resolve_mcp_command(DEFAULT_MCP_COMMAND)
    assert params.args == ["serve"]


def test_default_command_resolves_to_in_venv_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Spawn-hardening (homebrew-stale-deps segfault): when the command is left
    at the default and a console script exists beside ``sys.executable``, the
    spawn uses that ABSOLUTE in-venv path — never a bare-PATH lookup that could
    pick up a foreign install."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    interpreter = fake_bin / "python"
    interpreter.write_text("")  # the running interpreter's location
    script = fake_bin / DEFAULT_MCP_COMMAND
    script.write_text("")  # the in-venv console script next to it
    monkeypatch.setattr("roastpilot_agent.mcp_client.sys.executable", str(interpreter))
    # A PATH entry holding a DIFFERENT (foreign) install that must NOT win.
    foreign = tmp_path / "homebrew"
    foreign.mkdir()
    (foreign / DEFAULT_MCP_COMMAND).write_text("")
    monkeypatch.setenv("PATH", str(foreign))

    assert resolve_mcp_command(DEFAULT_MCP_COMMAND) == str(script)
    assert MCPServerProcess().build_server_parameters().command == str(script)


def test_explicit_command_is_used_verbatim(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An explicit operator/config override always wins, unchanged — even when
    an in-venv default script exists beside ``sys.executable``. The operator's
    deliberate binary choice is never second-guessed."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    interpreter = fake_bin / "python"
    interpreter.write_text("")
    (fake_bin / DEFAULT_MCP_COMMAND).write_text("")  # default script present...
    monkeypatch.setattr("roastpilot_agent.mcp_client.sys.executable", str(interpreter))

    override = "/opt/homebrew/bin/coffee-roaster-mcp"
    assert resolve_mcp_command(override) == override  # ...but the override wins
    params = MCPServerProcess(MCPConfig(command=override)).build_server_parameters()
    assert params.command == override


def test_default_command_falls_back_to_path_then_bare(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no in-venv script beside the interpreter, the default resolves via a
    PATH lookup; with nothing on PATH either, it falls back to the bare name and
    lets the transport's own spawn report the failure."""
    empty_bin = tmp_path / "bin"
    empty_bin.mkdir()
    interpreter = empty_bin / "python"
    interpreter.write_text("")  # no console script beside it
    monkeypatch.setattr("roastpilot_agent.mcp_client.sys.executable", str(interpreter))

    path_dir = tmp_path / "onpath"
    path_dir.mkdir()
    on_path = path_dir / DEFAULT_MCP_COMMAND
    on_path.write_text("")
    on_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(path_dir))
    assert resolve_mcp_command(DEFAULT_MCP_COMMAND) == str(on_path)

    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    assert resolve_mcp_command(DEFAULT_MCP_COMMAND) == DEFAULT_MCP_COMMAND


def test_spawn_env_is_none_without_overrides() -> None:
    """No config env → inherit the transport's default safe environment."""
    assert MCPServerProcess().build_server_parameters().env is None


def test_spawn_env_merges_overrides_over_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Config env overrides are merged over the agent's own environment (so the
    child keeps PATH) — E9-S2 selects the mock driver this way."""
    monkeypatch.setenv("PATH", "/usr/bin")
    process = MCPServerProcess(MCPConfig(env={"COFFEE_ROASTER_DRIVER": "mock"}))
    env = process.build_server_parameters().env
    assert env is not None
    assert env["COFFEE_ROASTER_DRIVER"] == "mock"
    assert env["PATH"] == "/usr/bin"  # inherited, not dropped


@pytest.mark.parametrize(
    "field", ["call_timeout_seconds", "startup_timeout_seconds", "stop_timeout_seconds"]
)
@pytest.mark.parametrize("non_finite", [float("inf"), float("-inf"), float("nan")])
def test_mcp_timeouts_reject_non_finite_values(field: str, non_finite: float) -> None:
    """T6: process timeout bounds cannot be disabled with non-finite values."""
    with pytest.raises(ValidationError) as raised:
        MCPConfig.model_validate({field: non_finite})
    assert any(
        error["type"] == "finite_number" and error["loc"] == (field,)
        for error in raised.value.errors()
    )


@pytest.mark.asyncio
async def test_calls_are_timeout_bounded() -> None:
    """E4-S2 carry-forward: a hung call raises a typed timeout instead of
    stalling the tick — including emergency_stop."""
    process = MCPServerProcess(MCPConfig(call_timeout_seconds=0.05), session=HangingSession())
    with pytest.raises(MCPToolTimeoutError):
        await asyncio.wait_for(process.call_tool("emergency_stop", {}), timeout=1.0)


@pytest.mark.asyncio
async def test_unbounded_call_timeout_would_defeat_the_emergency_stop_bound() -> None:
    """T6: model_construct demonstrates why finite config validation is required."""
    process = MCPServerProcess(
        MCPConfig.model_construct(call_timeout_seconds=float("inf")), session=HangingSession()
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(process.call_tool("emergency_stop", {}), timeout=0.2)


@pytest.mark.asyncio
async def test_dead_child_surfaces_as_typed_failure() -> None:
    """A crashed child raises MCPConnectionError — the controller's
    consecutive-failure rules map it to fail-closed; never a silent
    reconnect-and-continue."""
    process = MCPServerProcess(session=FakeSession(RuntimeError("broken pipe")))
    with pytest.raises(MCPConnectionError):
        await process.call_tool("get_roast_state", {})


@pytest.mark.asyncio
async def test_call_without_start_is_a_typed_failure() -> None:
    with pytest.raises(MCPConnectionError):
        await MCPServerProcess().call_tool("get_server_info", {})


@pytest.mark.asyncio
async def test_server_side_error_result_raises() -> None:
    result = FakeResult(isError=True, content=[FakeTextBlock("boom")])
    process = MCPServerProcess(session=FakeSession(result))
    with pytest.raises(MCPToolError):
        await process.call_tool("set_heat", {"heat_level_percent": 50})


@pytest.mark.asyncio
async def test_timeout_errors_are_connection_errors() -> None:
    """One except-clause in the controller catches every transport fault."""
    assert issubclass(MCPToolTimeoutError, MCPConnectionError)
    assert issubclass(MCPToolError, MCPConnectionError)


def test_parse_structured_dataclass_result() -> None:
    payload: dict[str, object] = {"session_id": "abc", "ready": True}
    assert parse_tool_result(FakeResult(structuredContent=payload)) == payload


def test_parse_structured_scalar_unwraps() -> None:
    assert parse_tool_result(FakeResult(structuredContent={"result": 42})) == 42


def test_parse_falls_back_to_text_json() -> None:
    result = FakeResult(content=[FakeTextBlock('{"session_id": "abc"}')])
    assert parse_tool_result(result) == {"session_id": "abc"}


def test_parse_empty_result_is_typed_failure() -> None:
    with pytest.raises(MCPConnectionError):
        parse_tool_result(FakeResult())


@pytest.mark.asyncio
async def test_transport_feeds_the_typed_client() -> None:
    """MCPServerProcess.call_tool satisfies ToolCaller: the typed client
    validates what the transport returns."""
    from typing import cast

    payload = cast("dict[str, object]", CANNED["export_roast_log"])
    result = FakeResult(structuredContent=dict(payload))
    process = MCPServerProcess(session=FakeSession(result))
    client = RoasterMCPClient(process.call_tool)
    export = await client.export_roast_log()
    assert export.ready is True


@pytest.mark.serial(
    reason="real MCP startup deadline must not contend with installer subprocess load"
)
@pytest.mark.skipif(
    not os.path.isfile(resolve_mcp_command(DEFAULT_MCP_COMMAND)),
    reason=(
        "coffee-roaster-mcp not installed where the spawn resolves it "
        "(resolve_mcp_command prefers the in-venv console script, then PATH; "
        "E9 adds it for the vertical slice)"
    ),
)
@pytest.mark.asyncio
async def test_real_child_process_round_trip() -> None:
    """Integration: spawn the real server (bootstrap-safe mock defaults),
    health-check, one typed call, clean shutdown."""
    process = MCPServerProcess()
    await process.start()
    try:
        client = RoasterMCPClient(process.call_tool)
        info = await client.get_server_info()
        assert info.package_name == "coffee-roaster-mcp"
        assert info.bootstrap_safe is True
    finally:
        await process.stop()
    assert not process.running


@pytest.mark.serial(
    reason="real MCP startup deadline must not contend with installer subprocess load"
)
@pytest.mark.asyncio
async def test_real_child_process_confirms_cold_session_purpose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pinned mock MCP confirms cold purpose before beans-added activation."""
    monkeypatch.chdir(tmp_path)
    process = MCPServerProcess()
    await process.start()
    try:
        started = StartRoastSessionResult.model_validate(
            await process.call_tool("start_roast_session", {"purpose": "cold_characterisation"})
        )
        assert started.session.session_purpose == "cold_characterisation"
        marked = EventCommandResult.model_validate(await process.call_tool("mark_beans_added", {}))
        assert marked.session_id == started.session.session_id
    finally:
        await process.stop()
    assert not process.running


@pytest.mark.asyncio
async def test_real_child_process_confirms_session_presence_and_guarded_fault_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mock child proves 0.2.3's presence and exact fault-recovery contract."""
    monkeypatch.chdir(tmp_path)
    process = MCPServerProcess()
    await process.start()
    try:
        client = RoasterMCPClient(process.call_tool)
        adapter = RoasterControlAdapter(client)

        assert await adapter.read_session_presence() == "none"
        started = await client.start_roast_session()
        session_id = started.session.session_id
        assert await adapter.read_session_presence() == "active"

        stopped = await client.emergency_stop(reason="test session-presence transition")
        assert stopped.session_id == session_id
        assert stopped.phase == "fault"
        assert await adapter.read_session_presence() == "stopped"

        await adapter.write_fault_control(
            OperatorAction.START_COOLING, expected_session_id=session_id
        )
        readback = await adapter.read_fault_control_state(session_id)
        assert readback.session_id == session_id
        assert readback.mcp_phase == "fault"
        assert readback.active is False
        assert readback.device_connected is True
        assert readback.heat_level_percent == 0
        assert readback.fan_level_percent == 100
        assert readback.cooling_on is True

        stopped_cooling = await adapter.stop_cooling_for_fault_acknowledgement(session_id)
        assert stopped_cooling.session_id == session_id
        assert stopped_cooling.event_kind == "cooling_stopped"
        assert stopped_cooling.recovery_after_fault is True
        assert stopped_cooling.heat_level_percent == 0
        assert stopped_cooling.fan_level_percent == 0
        assert stopped_cooling.cooling_on is False

        safe_zero = await adapter.read_fault_control_state(session_id)
        assert safe_zero.session_id == session_id
        assert safe_zero.mcp_phase == "fault"
        assert safe_zero.active is False
        assert safe_zero.device_connected is True
        assert safe_zero.heat_level_percent == 0
        assert safe_zero.fan_level_percent == 0
        assert safe_zero.cooling_on is False
    finally:
        await process.stop()
    assert not process.running


# --- E5-S2 follow-up: lifecycle coverage via injected session factory ---


class FakeInitializableSession(FakeSession):
    def __init__(
        self,
        result: object,
        *,
        init_hangs: bool = False,
        init_error: Exception | None = None,
    ) -> None:
        super().__init__(result)
        self._init_hangs = init_hangs
        self._init_error = init_error
        self.initialized = False

    async def initialize(self) -> object:
        if self._init_hangs:
            await asyncio.Event().wait()
        if self._init_error is not None:
            raise self._init_error
        self.initialized = True
        return None


class FactoryProbe:
    """Session factory recording spawn params and context teardown."""

    def __init__(self, session: FakeInitializableSession) -> None:
        self.session = session
        self.params: object | None = None
        self.exited = False

    def __call__(self, params: object) -> "FactoryProbe._Context":
        self.params = params
        return FactoryProbe._Context(self)

    class _Context:
        def __init__(self, probe: "FactoryProbe") -> None:
            self._probe = probe

        async def __aenter__(self) -> FakeInitializableSession:
            return self._probe.session

        async def __aexit__(self, *exc_info: object) -> None:
            self._probe.exited = True


def info_result() -> FakeResult:
    from typing import cast

    return FakeResult(structuredContent=dict(cast("dict[str, object]", CANNED["get_server_info"])))


@pytest.mark.asyncio
async def test_start_initializes_health_checks_and_stops_cleanly() -> None:
    session = FakeInitializableSession(info_result())
    probe = FactoryProbe(session)
    process = MCPServerProcess(session_factory=probe)
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    await process.start()
    assert process.running
    assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
    assert session.initialized
    assert session.calls == [("get_server_info", {})]  # health check
    params = probe.params
    # The default command is resolved to the in-venv console script before
    # spawning (spawn-hardening); the bare-name case is covered by
    # test_default_command_falls_back_to_path_then_bare.
    assert getattr(params, "command", None) == resolve_mcp_command(DEFAULT_MCP_COMMAND)
    await process.stop()
    assert not process.running
    assert probe.exited  # child torn down cleanly


@pytest.mark.asyncio
async def test_start_unwinds_on_initialize_timeout() -> None:
    session = FakeInitializableSession(info_result(), init_hangs=True)
    probe = FactoryProbe(session)
    process = MCPServerProcess(MCPConfig(startup_timeout_seconds=0.05), session_factory=probe)
    with pytest.raises(MCPConnectionError):
        await asyncio.wait_for(process.start(), timeout=1.0)
    assert not process.running
    assert probe.exited  # the wedged child is not left dangling


@pytest.mark.asyncio
async def test_start_unwinds_on_failed_health_check() -> None:
    session = FakeInitializableSession(RuntimeError("server broken"))
    probe = FactoryProbe(session)
    process = MCPServerProcess(session_factory=probe)
    with pytest.raises(MCPConnectionError):
        await process.start()
    assert not process.running
    assert probe.exited


class _OwnerAbort(BaseException):
    """A non-``Exception`` used to model an owner-task abort before ready.

    A plain ``BaseException`` subclass (not ``KeyboardInterrupt``, which pytest
    hijacks) slips past ``_run_session``'s inner ``except Exception`` and thus
    past ``start()``'s ``except Exception`` — exercising the #484 backstop that
    resolves ``ready`` and reaps the owner so ``start()`` never hangs.
    """


class _BaseExceptionAtEnterFactory:
    """A session factory whose context ``__aenter__`` raises a BaseException."""

    class _Context:
        async def __aenter__(self) -> FakeInitializableSession:
            raise _OwnerAbort("spawn aborted before ready")

        async def __aexit__(self, *exc_info: object) -> None:
            return None

    def __call__(self, params: object) -> "_BaseExceptionAtEnterFactory._Context":
        return _BaseExceptionAtEnterFactory._Context()


@pytest.mark.asyncio
async def test_start_does_not_hang_when_owner_dies_before_ready() -> None:
    """#484 Low-1: an owner task that exits without the normal startup-failure
    path must still resolve ``ready`` — ``start()`` fails closed within the bound
    rather than hanging forever, the owner is reaped, and the process is left
    not-running.

    The ``_run_session`` backstop resolves ``ready`` for ANY exit path; a
    non-``Exception`` abort (like this ``_OwnerAbort``) is normalised to a clean
    ``MCPConnectionError`` so the operator gets a fail-closed startup error, not a
    raw ``BaseException`` or a hang.
    """
    process = MCPServerProcess(session_factory=_BaseExceptionAtEnterFactory())
    # Bound the whole call so a regression to an unbounded await fails loudly (a
    # wait_for TimeoutError), not hangs — proving start() actually returned.
    with pytest.raises(MCPConnectionError):
        await asyncio.wait_for(process.start(), timeout=1.0)
    assert not process.running
    # The owner task was reaped, not orphaned (no leftover per-spawn state).
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    assert process._stop_requested is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_start_bounds_an_owner_that_never_reports_ready() -> None:
    """#484 Low-1: the outer ``await ready`` is bounded, so an owner wedged
    before it can report readiness becomes a clean startup failure, not a hang."""
    session = FakeInitializableSession(info_result(), init_hangs=True)
    probe = FactoryProbe(session)
    # Tiny startup timeout so the inner initialize() bound (and thus the outer
    # ready bound = startup + margin) trips fast; the outer wait_for guards
    # against a hang if the inner bound were ever removed.
    process = MCPServerProcess(MCPConfig(startup_timeout_seconds=0.05), session_factory=probe)
    with pytest.raises(MCPConnectionError):
        await asyncio.wait_for(process.start(), timeout=1.0)
    assert not process.running


class _BlockingEnterFactory:
    """A factory whose context ``__aenter__`` blocks forever, so ``start()``
    parks on ``await ready`` — lets a test cancel ``start()`` mid-flight."""

    def __init__(self) -> None:
        self.exited = False

    def __call__(self, params: object) -> "_BlockingEnterFactory._Context":
        return _BlockingEnterFactory._Context(self)

    class _Context:
        def __init__(self, probe: "_BlockingEnterFactory") -> None:
            self._probe = probe

        async def __aenter__(self) -> FakeInitializableSession:
            await asyncio.Event().wait()  # never returns
            raise AssertionError("unreachable")  # pragma: no cover

        async def __aexit__(self, *exc_info: object) -> None:
            self._probe.exited = True


@pytest.mark.asyncio
async def test_start_cancelled_mid_flight_reaps_the_owner() -> None:
    """#484 Low-1: cancelling ``start()`` while it awaits ``ready`` (e.g. Ctrl-C
    during a slow spawn) must reap the owner task and clear per-spawn state, not
    orphan it. Exercises ``start()``'s ``except BaseException`` reap path.

    The short stop bound is test configuration, not the behaviour under test.
    """
    factory = _BlockingEnterFactory()
    process = MCPServerProcess(MCPConfig(stop_timeout_seconds=0.05), session_factory=factory)
    start_task = asyncio.create_task(process.start())
    # Let start() reach its `await ready` (the owner is blocked in __aenter__).
    await asyncio.sleep(0.05)
    start_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start_task
    # The owner was reaped and per-spawn state cleared — nothing orphaned.
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    assert process._stop_requested is None  # pyright: ignore[reportPrivateUsage]
    assert not process.running


@pytest.mark.asyncio
async def test_start_cancellation_retains_owner_that_delays_cancel() -> None:
    """A cancellation-resistant startup owner blocks replacement until stop."""
    release = asyncio.Event()
    force_terminate_calls: list[int] = []

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    class CancellationResistantEnter:
        async def __aenter__(self) -> FakeInitializableSession:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise
            raise AssertionError("unreachable")  # pragma: no cover

        async def __aexit__(self, *exc_info: object) -> None:
            return None

    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=lambda _params: CancellationResistantEnter(),
        force_terminate=force_terminate,
    )
    start_task = asyncio.create_task(process.start())
    await asyncio.sleep(0.01)
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None
    start_task.cancel()

    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start_task, timeout=0.5)
        assert not owner.done()
        assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
        assert process.stop_unconfirmed is True
        assert force_terminate_calls == [1]
        with pytest.raises(MCPConnectionError, match="still tearing down"):
            await process.start()
    finally:
        release.set()
        done, _pending = await asyncio.wait({owner}, timeout=0.5)
        assert owner in done
        assert owner.cancelled()

    await process.stop()
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    assert force_terminate_calls == [1]


class _SlowExitOnHealthFailFactory:
    """A factory whose ``__aenter__`` SUCCEEDS but the health check fails, and
    whose ``__aexit__`` is SLOW (models an in-task child cleanup mid-unwind).

    The session's ``get_server_info`` raises → ``_run_session`` unwinds its
    ``async with`` (running this slow ``__aexit__`` IN THE OWNER TASK) after
    resolving ``ready`` exceptionally. The reap must let that exit COMPLETE, not
    cancel it mid-way (Codex #492-1). ``exit_completed`` records that it did."""

    def __init__(self, exit_delay: float) -> None:
        self._exit_delay = exit_delay
        self.exit_started = False
        self.exit_completed = False

    def __call__(self, params: object) -> "_SlowExitOnHealthFailFactory._Context":
        return _SlowExitOnHealthFailFactory._Context(self)

    class _Context:
        def __init__(self, probe: "_SlowExitOnHealthFailFactory") -> None:
            self._probe = probe

        async def __aenter__(self) -> FakeInitializableSession:
            # health check (get_server_info) raises → startup failure after enter.
            return FakeInitializableSession(RuntimeError("health check fails"))

        async def __aexit__(self, *exc_info: object) -> None:
            self._probe.exit_started = True
            await asyncio.sleep(self._probe._exit_delay)  # in-task cleanup
            self._probe.exit_completed = True


@pytest.mark.asyncio
async def test_start_failure_lets_owner_teardown_complete_not_cancelled() -> None:
    """#484 Codex-P1: when startup fails AFTER the context is entered, the owner
    is mid-teardown (aclose running in its own task). The reap must AWAIT its
    natural completion, not cancel it — cancelling mid-unwind could abort the
    in-task child cleanup and orphan the child.

    A slow ``__aexit__`` (0.1 s) models that cleanup; the reap's
    ``stop_timeout_seconds`` bound is comfortably larger, so the exit must run to
    completion. ``start()`` still raises a clean ``MCPConnectionError``."""
    factory = _SlowExitOnHealthFailFactory(exit_delay=0.1)
    # stop_timeout_seconds (the reap bound) >> exit_delay so natural completion wins.
    process = MCPServerProcess(MCPConfig(stop_timeout_seconds=5.0), session_factory=factory)
    with pytest.raises(MCPConnectionError):
        await asyncio.wait_for(process.start(), timeout=2.0)
    assert factory.exit_started
    # The load-bearing assertion: the owner's teardown COMPLETED (was not
    # cancelled mid-unwind by the reap).
    assert factory.exit_completed, "owner teardown was cancelled mid-unwind (orphan risk)"
    assert not process.running
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    # A clean startup failure never force-terminates (the teardown completed).
    assert process.stop_unconfirmed is False


@pytest.mark.asyncio
async def test_start_failure_reap_tolerates_concurrent_stop_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A concurrent stop may clear a naturally completed failed owner."""
    real_wait = asyncio.wait
    reap_observed_completion = asyncio.Event()
    allow_reap_to_finish = asyncio.Event()
    pause_next_wait = True

    async def pausing_wait(
        tasks: set[asyncio.Task[None]],
        *,
        timeout: float | None = None,
    ) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
        nonlocal pause_next_wait
        result = await real_wait(tasks, timeout=timeout)
        if pause_next_wait:
            pause_next_wait = False
            reap_observed_completion.set()
            await allow_reap_to_finish.wait()
        return result

    monkeypatch.setattr(asyncio, "wait", pausing_wait)
    process = MCPServerProcess(
        session_factory=FactoryProbe(FakeInitializableSession(RuntimeError("server broken")))
    )
    start_task = asyncio.create_task(process.start())
    try:
        await asyncio.wait_for(reap_observed_completion.wait(), timeout=0.5)
        owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
        assert owner is not None
        assert owner.done()

        await process.stop()
        assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]

        allow_reap_to_finish.set()
        with pytest.raises(MCPConnectionError):
            await asyncio.wait_for(start_task, timeout=0.5)
    finally:
        monkeypatch.setattr(asyncio, "wait", real_wait)
        allow_reap_to_finish.set()
        if not start_task.done():
            start_task.cancel()
        with suppress(BaseException):
            await asyncio.wait_for(start_task, timeout=0.5)


@pytest.mark.asyncio
async def test_start_failure_reap_tolerates_concurrent_cancel_and_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent owner cancellation/finalization cannot duplicate fail-close."""
    real_wait = asyncio.wait
    reap_observed_pending = asyncio.Event()
    allow_reap_to_finish = asyncio.Event()
    force_terminate_calls: list[int] = []
    pause_next_wait = True

    class PendingFailureExit:
        async def __aenter__(self) -> FakeInitializableSession:
            return FakeInitializableSession(RuntimeError("server broken"))

        async def __aexit__(self, *exc_info: object) -> None:
            await asyncio.Event().wait()

    async def pausing_wait(
        tasks: set[asyncio.Task[None]],
        *,
        timeout: float | None = None,
    ) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
        nonlocal pause_next_wait
        result = await real_wait(tasks, timeout=timeout)
        if pause_next_wait:
            pause_next_wait = False
            assert not result[0]
            reap_observed_pending.set()
            await allow_reap_to_finish.wait()
        return result

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    monkeypatch.setattr(asyncio, "wait", pausing_wait)
    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.01),
        session_factory=lambda _params: PendingFailureExit(),
        force_terminate=force_terminate,
    )
    start_task = asyncio.create_task(process.start())
    try:
        await asyncio.wait_for(reap_observed_pending.wait(), timeout=0.5)
        owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
        assert owner is not None
        assert not owner.done()

        owner.cancel()
        done, _pending = await real_wait({owner}, timeout=0.5)
        assert owner in done
        await process.stop()
        assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]

        allow_reap_to_finish.set()
        with pytest.raises(MCPConnectionError):
            await asyncio.wait_for(start_task, timeout=0.5)
        assert force_terminate_calls == [1]
    finally:
        monkeypatch.setattr(asyncio, "wait", real_wait)
        allow_reap_to_finish.set()
        if not start_task.done():
            start_task.cancel()
        with suppress(BaseException):
            await asyncio.wait_for(start_task, timeout=0.5)


@pytest.mark.asyncio
async def test_ready_timeout_bound_includes_call_timeout() -> None:
    """#484 Codex-P2: the ``await ready`` bound must cover BOTH inner bounds the
    owner composes before resolving ready — ``initialize()`` (startup_timeout) and
    ``get_server_info`` (call_timeout) run in sequence, so the bound is at least
    their sum. Bounding on startup_timeout alone would false-fail a large
    call_timeout deployment."""
    process = MCPServerProcess(MCPConfig(startup_timeout_seconds=15.0, call_timeout_seconds=30.0))
    bound = process._ready_timeout_seconds()  # pyright: ignore[reportPrivateUsage]
    # The bound must cover BOTH inner bounds (their sum), plus a non-negative margin.
    assert bound >= 15.0 + 30.0

    # Raising ONLY call_timeout must widen the bound by exactly that delta — proof
    # the call timeout is a term of the sum, the regression Codex flagged.
    wider = MCPServerProcess(MCPConfig(startup_timeout_seconds=15.0, call_timeout_seconds=120.0))
    wider_bound = wider._ready_timeout_seconds()  # pyright: ignore[reportPrivateUsage]
    assert wider_bound - bound == pytest.approx(120.0 - 30.0)


@pytest.mark.asyncio
async def test_start_with_injected_session_is_a_noop() -> None:
    process = MCPServerProcess(session=FakeSession(info_result()))
    await process.start()  # already attached: nothing to spawn
    assert process.running


@pytest.mark.asyncio
async def test_stop_without_start_is_safe() -> None:
    process = MCPServerProcess()
    await process.stop()
    assert not process.running
    assert process.stop_unconfirmed is False


@pytest.mark.asyncio
async def test_clean_stop_does_not_force_terminate() -> None:
    """A graceful stop within the bound leaves stop_unconfirmed False and
    never invokes the force-terminate hook (#212)."""
    calls: list[int] = []

    def force_terminate() -> bool:
        calls.append(1)
        return True

    session = FakeInitializableSession(info_result())
    probe = FactoryProbe(session)
    process = MCPServerProcess(session_factory=probe, force_terminate=force_terminate)
    await process.start()
    await process.stop()
    assert not process.running
    assert probe.exited  # graceful teardown ran
    assert process.stop_unconfirmed is False
    assert calls == []  # force-terminate never reached


@pytest.mark.asyncio
async def test_stop_with_owner_but_no_stop_event_still_reaps() -> None:
    """Defensive-arm coverage (#492 codecov): ``stop()`` guards ``_stop_requested``
    with ``if stop_requested is not None`` before signalling. ``start()`` always
    sets both the owner task and the event together, so the ``is None`` arm is
    unreachable in normal flow — but it must still reap the owner cleanly if some
    future path ever leaves the event unset. Drive the arm directly: an owner task
    that is already complete + ``_stop_requested = None`` → ``stop()`` skips the
    ``.set()``, awaits the (done) owner, and returns a clean, cleared state."""

    async def _finished_owner() -> None:
        return None

    process = MCPServerProcess()
    owner = asyncio.create_task(_finished_owner())
    await owner  # ensure it is DONE so the reap await returns immediately
    process._owner_task = owner  # pyright: ignore[reportPrivateUsage]
    process._stop_requested = None  # pyright: ignore[reportPrivateUsage] — the arm under test

    await process.stop()

    # Clean reap: no force-terminate, not unconfirmed, per-spawn state cleared.
    assert process.stop_unconfirmed is False
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    assert not process.running


class WedgedContext:
    """A session context whose teardown blocks forever — models a wedged MCP
    child whose graceful ``aclose`` never returns (#212)."""

    def __init__(self, probe: "WedgedFactoryProbe") -> None:
        self._probe = probe

    async def __aenter__(self) -> FakeInitializableSession:
        return self._probe.session

    async def __aexit__(self, *exc_info: object) -> None:
        self._probe.exited = True
        await asyncio.sleep(100)  # never returns within the test


class WedgedFactoryProbe:
    """A session factory that hands back a :class:`WedgedContext`."""

    def __init__(self, session: FakeInitializableSession) -> None:
        self.session = session
        self.params: object | None = None
        self.exited = False

    def __call__(self, params: object) -> WedgedContext:
        self.params = params
        return WedgedContext(self)


@pytest.mark.asyncio
async def test_stop_bounds_a_wedged_child_and_force_terminates() -> None:
    """The headline #212 guarantee: a wedged-child teardown does not hang
    stop() past stop_timeout_seconds; it force-terminates exactly once, sets
    stop_unconfirmed, and returns cleanly so the agent can always exit."""
    calls: list[int] = []

    def force_terminate() -> bool:
        calls.append(1)
        return True

    session = FakeInitializableSession(info_result())
    probe = WedgedFactoryProbe(session)
    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=probe,
        force_terminate=force_terminate,
    )
    await process.start()
    # Outer guard: if stop() failed to bound the wedged aclose, this raises
    # rather than hanging the suite — proving the bound, not just observing it.
    await asyncio.wait_for(process.stop(), timeout=1.0)
    assert process.stop_unconfirmed is True
    assert calls == [1]  # force-terminate invoked exactly once
    assert not process.running  # state cleared even on the timeout path


class RaisingExitContext:
    """A session context whose ``aclose`` RAISES — models a broken-pipe teardown
    after a child segfault (roast 2): ``stack.aclose()`` re-raises
    ``BrokenResourceError`` / ``ClosedResourceError`` / ``RuntimeError`` rather
    than returning cleanly. A NORMAL event on this rig, not an unreachable one."""

    def __init__(self, probe: "RaisingExitFactoryProbe") -> None:
        self._probe = probe

    async def __aenter__(self) -> FakeInitializableSession:
        return self._probe.session

    async def __aexit__(self, *exc_info: object) -> None:
        self._probe.exited = True
        raise self._probe.exit_error


class RaisingExitFactoryProbe:
    """A session factory that hands back a :class:`RaisingExitContext`."""

    def __init__(self, session: FakeInitializableSession, exit_error: BaseException) -> None:
        self.session = session
        self.exit_error = exit_error
        self.exited = False

    def __call__(self, params: object) -> RaisingExitContext:
        return RaisingExitContext(self)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exit_error",
    [
        pytest.param(BrokenResourceError(), id="broken-resource"),
        pytest.param(ClosedResourceError(), id="closed-resource"),
        pytest.param(RuntimeError("aclose blew up"), id="runtime-error"),
    ],
)
async def test_stop_fails_closed_when_aclose_raises(
    exit_error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    """#484 MEDIUM: a RAISING ``aclose`` (broken pipes after a child segfault) is
    an UNCONFIRMED stop, not a clean one — stop() must fail closed exactly like
    the wedged-child timeout: force-terminate the child group, set
    ``stop_unconfirmed = True``, log the error, and still return without raising.

    Recording it as a confirmed clean stop (the old ``except Exception: log``
    behaviour) would let a subsequent respawn sail past the #431 unconfirmed-stop
    guard and let a restart skip ``operator_recovery_required``."""
    calls: list[int] = []

    def force_terminate() -> bool:
        calls.append(1)
        return True

    session = FakeInitializableSession(info_result())
    probe = RaisingExitFactoryProbe(session, exit_error)
    process = MCPServerProcess(session_factory=probe, force_terminate=force_terminate)
    await process.start()
    with caplog.at_level(logging.ERROR, logger="roastpilot_agent.mcp_client"):
        # Bound so a regression that re-raises would fail loudly, not hang.
        await asyncio.wait_for(process.stop(), timeout=1.0)
    assert probe.exited  # the raising aclose actually ran
    # Fail closed: unconfirmed + force-terminated exactly once.
    assert process.stop_unconfirmed is True
    assert calls == [1]
    assert not process.running
    # The teardown error is logged for post-roast diagnosis.
    assert any("stop raised during teardown" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_stop_cancelled_mid_wait_fails_closed_and_reraises() -> None:
    """#484 Codex-P3: if stop()'s OWN task is cancelled during the shielded wait,
    the CancelledError (a BaseException) must NOT silently wipe state with the
    child possibly alive. stop() must fail closed first — force-terminate +
    ``stop_unconfirmed = True`` — and then RE-RAISE the cancellation (mark then
    propagate; a cancellation is never swallowed)."""
    calls: list[int] = []

    def force_terminate() -> bool:
        calls.append(1)
        return True

    session = FakeInitializableSession(info_result())
    # A wedged __aexit__ (sleeps 100 s) keeps stop() parked on the shielded wait
    # long enough for the test to cancel it mid-wait.
    probe = WedgedFactoryProbe(session)
    process = MCPServerProcess(session_factory=probe, force_terminate=force_terminate)
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None

    stop_task: asyncio.Task[None] | None = None
    try:
        stop_task = asyncio.create_task(process.stop())
        # Let stop() reach its shielded `await` (the owner is wedged in __aexit__).
        await asyncio.sleep(0.05)
        with pytest.raises(MCPConnectionError, match="still tearing down"):
            await process.start()
        stop_task.cancel()
        # The cancellation must PROPAGATE to the caller — never be swallowed.
        with pytest.raises(asyncio.CancelledError):
            await stop_task

        # ...but first it failed closed: force-terminate fired, unconfirmed marked.
        assert calls == [1], "cancelled stop() did not force-terminate the child"
        assert process.stop_unconfirmed is True
        assert not process.running
        assert owner.done(), "cancelled stop() leaked its MCP owner task"
    finally:
        if stop_task is not None and not stop_task.done():
            stop_task.cancel()
        if stop_task is not None:
            with suppress(BaseException):
                await asyncio.wait_for(stop_task, timeout=0.5)
        if not owner.done():
            owner.cancel()
            with suppress(BaseException):
                await asyncio.wait_for(owner, timeout=0.5)
        await process.stop()


@pytest.mark.asyncio
async def test_stop_cancelled_after_clean_owner_completion_does_not_force_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caller cancellation cannot signal a completed owner's stale PID hook."""
    real_wait = asyncio.wait
    owner_completion_observed = asyncio.Event()
    allow_wait_to_return = asyncio.Event()
    force_terminate_calls: list[int] = []
    pause_next_wait = True

    async def pausing_wait(
        tasks: set[asyncio.Task[None]],
        *,
        timeout: float | None = None,
    ) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
        nonlocal pause_next_wait
        result = await real_wait(tasks, timeout=timeout)
        if pause_next_wait:
            pause_next_wait = False
            assert result[0]
            owner_completion_observed.set()
            await allow_wait_to_return.wait()
        return result

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    monkeypatch.setattr(asyncio, "wait", pausing_wait)
    process = MCPServerProcess(
        session_factory=FactoryProbe(FakeInitializableSession(info_result())),
        force_terminate=force_terminate,
    )
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None
    stop_task = asyncio.create_task(process.stop())
    try:
        await asyncio.wait_for(owner_completion_observed.wait(), timeout=0.5)
        assert owner.done()
        stop_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stop_task, timeout=0.5)
        assert force_terminate_calls == []
        assert process.stop_unconfirmed is False
        assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    finally:
        monkeypatch.setattr(asyncio, "wait", real_wait)
        allow_wait_to_return.set()
        if not stop_task.done():
            stop_task.cancel()
        with suppress(BaseException):
            await asyncio.wait_for(stop_task, timeout=0.5)
        if process._owner_task is not None:  # pyright: ignore[reportPrivateUsage]
            await process.stop()


@pytest.mark.asyncio
async def test_stop_cancellation_reap_stays_bounded_when_owner_delays_cancel() -> None:
    """A cancellation-resistant owner cannot overrun stop's teardown bound."""
    release = asyncio.Event()
    force_terminate_calls: list[int] = []

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    class CancellationResistantContext:
        async def __aenter__(self) -> FakeInitializableSession:
            return FakeInitializableSession(info_result())

        async def __aexit__(self, *exc_info: object) -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise

    clean_probe = FactoryProbe(FakeInitializableSession(info_result()))
    spawn_count = 0

    def session_factory(
        params: object,
    ) -> AbstractAsyncContextManager[InitializableSession]:
        nonlocal spawn_count
        spawn_count += 1
        if spawn_count == 1:
            return CancellationResistantContext()
        return clean_probe(params)

    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=session_factory,
        force_terminate=force_terminate,
    )
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None
    stop_task = asyncio.create_task(process.stop())
    await asyncio.sleep(0.01)
    stop_task.cancel()

    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stop_task, timeout=0.5)
        assert not owner.done()
        assert process.stop_unconfirmed is True
        assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(MCPConnectionError, match="still tearing down"):
            await process.start()
        await process.stop()
        assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
        assert force_terminate_calls == [1]
        retry_stop = asyncio.create_task(process.stop())
        await asyncio.sleep(0.01)
        retry_stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await retry_stop
        assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
        assert force_terminate_calls == [1]
    finally:
        release.set()
        done, _pending = await asyncio.wait({owner}, timeout=0.5)
        assert owner in done
        assert owner.cancelled()

    await process.stop()
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
    assert force_terminate_calls == [1]
    incident_id = process.teardown_incident_id
    assert incident_id is not None
    with pytest.raises(MCPConnectionError, match="hardware-clear acknowledgement"):
        await process.start()
    process.acknowledge_hardware_clear(incident_id)
    await process.start()
    replacement_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert replacement_owner is not None
    assert replacement_owner is not owner
    await process.stop()
    await asyncio.wait_for(replacement_owner, timeout=0.5)
    assert replacement_owner.done()
    await process.stop()
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_start_refuses_completed_owner_until_stop_finalizes_it() -> None:
    """Only stop may drain a completed retained owner before respawn."""
    process = MCPServerProcess(
        session_factory=FactoryProbe(FakeInitializableSession(info_result()))
    )

    async def cancelled_owner() -> None:
        raise asyncio.CancelledError

    previous_owner = asyncio.create_task(cancelled_owner())
    done, _pending = await asyncio.wait({previous_owner}, timeout=0.5)
    assert previous_owner in done
    assert previous_owner.cancelled()
    process._owner_task = previous_owner  # pyright: ignore[reportPrivateUsage]
    process._stop_requested = asyncio.Event()  # pyright: ignore[reportPrivateUsage]
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]
    process._teardown_incident_id = "a" * 32  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(MCPConnectionError, match="awaiting stop finalization"):
        await process.start()
    assert process._owner_task is previous_owner  # pyright: ignore[reportPrivateUsage]
    await process.stop()
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(MCPConnectionError, match="hardware-clear acknowledgement"):
        await process.start()
    process.acknowledge_hardware_clear("a" * 32)
    await process.start()
    replacement_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert replacement_owner is not None
    assert replacement_owner is not previous_owner
    assert process.stop_unconfirmed is False
    await process.stop()


@pytest.mark.asyncio
async def test_hardware_clear_acknowledgement_permits_one_fresh_spawn() -> None:
    """A completed uncertain generation is cleared without any MCP write."""
    session = FakeInitializableSession(info_result())
    probe = FactoryProbe(session)
    process = MCPServerProcess(session_factory=probe)

    async def cancelled_owner() -> None:
        raise asyncio.CancelledError

    previous_owner = asyncio.create_task(cancelled_owner())
    done, _pending = await asyncio.wait({previous_owner}, timeout=0.5)
    assert previous_owner in done
    process._owner_task = previous_owner  # pyright: ignore[reportPrivateUsage]
    process._stop_requested = asyncio.Event()  # pyright: ignore[reportPrivateUsage]
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]
    process._teardown_incident_id = "a" * 32  # pyright: ignore[reportPrivateUsage]

    process.acknowledge_hardware_clear("a" * 32)
    assert process.stop_unconfirmed is False
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]

    await process.start()
    replacement_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert replacement_owner is not None
    await process.start()
    assert process._owner_task is replacement_owner  # pyright: ignore[reportPrivateUsage]
    assert session.calls == [("get_server_info", {})]
    await process.stop()

    with pytest.raises(MCPConnectionError, match="no unconfirmed"):
        process.acknowledge_hardware_clear("a" * 32)


@pytest.mark.asyncio
async def test_hardware_clear_acknowledgement_rejects_owner_in_flight() -> None:
    """Physical confirmation cannot erase an owner that is still unwinding."""
    release = asyncio.Event()

    async def running_owner() -> None:
        await release.wait()

    owner = asyncio.create_task(running_owner())
    process = MCPServerProcess()
    process._owner_task = owner  # pyright: ignore[reportPrivateUsage]
    process._stop_requested = asyncio.Event()  # pyright: ignore[reportPrivateUsage]
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]
    process._teardown_incident_id = "a" * 32  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(MCPConnectionError, match="still tearing down"):
            process.acknowledge_hardware_clear("a" * 32)
        assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]
        assert process.stop_unconfirmed is True
    finally:
        release.set()
        await owner


def test_hardware_clear_acknowledgement_rejects_attached_session() -> None:
    """Physical confirmation cannot discard a still-attached MCP session."""
    session = FakeInitializableSession(info_result())
    process = MCPServerProcess(session=session)
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]
    process._teardown_incident_id = "a" * 32  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(MCPConnectionError, match="session is still attached"):
        process.acknowledge_hardware_clear("a" * 32)

    assert process.running is True
    assert process.stop_unconfirmed is True
    assert process.teardown_incident_id == "a" * 32


def test_hardware_clear_acknowledgement_requires_incident_identity() -> None:
    """Legacy/corrupt uncertain state without an incident remains blocked."""
    process = MCPServerProcess()
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(MCPConnectionError, match="no acknowledgement identity"):
        process.acknowledge_hardware_clear("a" * 32)

    assert process.stop_unconfirmed is True


def test_hardware_clear_acknowledgement_removes_rendered_generation_config(
    tmp_path: Path,
) -> None:
    """Acknowledgement discards the uncertain generation's rendered config."""
    rendered = tmp_path / "rendered-config"
    rendered.mkdir()
    process = MCPServerProcess()
    process._stop_unconfirmed = True  # pyright: ignore[reportPrivateUsage]
    process._teardown_incident_id = "a" * 32  # pyright: ignore[reportPrivateUsage]
    process._rendered_yaml_dir = rendered  # pyright: ignore[reportPrivateUsage]

    process.acknowledge_hardware_clear("a" * 32)

    assert not rendered.exists()
    assert process._rendered_yaml_dir is None  # pyright: ignore[reportPrivateUsage]


def test_unconfirmed_teardown_mints_a_distinct_incident_per_lifecycle() -> None:
    """A delayed acknowledgement token cannot name a later teardown incident."""
    process = MCPServerProcess(force_terminate=lambda: True)

    process._fail_closed_teardown("incident A")  # pyright: ignore[reportPrivateUsage]
    first = process.teardown_incident_id
    assert first is not None
    assert len(first) == 32
    process._fail_closed_teardown("same incident")  # pyright: ignore[reportPrivateUsage]
    assert process.teardown_incident_id == first

    process.acknowledge_hardware_clear(first)
    process._fail_closed_teardown("incident B")  # pyright: ignore[reportPrivateUsage]
    second = process.teardown_incident_id
    assert second is not None
    assert second != first


@pytest.mark.asyncio
async def test_stop_fails_closed_for_a_newly_cancelled_owner() -> None:
    """An owner cancelled outside stop is newly unconfirmed and force-killed."""
    calls: list[int] = []

    def force_terminate() -> bool:
        calls.append(1)
        return True

    process = MCPServerProcess(
        session_factory=FactoryProbe(FakeInitializableSession(info_result())),
        force_terminate=force_terminate,
    )
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None
    owner.cancel()
    done, _pending = await asyncio.wait({owner}, timeout=0.5)
    assert owner in done
    assert owner.cancelled()

    assert process.stop_unconfirmed is True
    assert calls == [1]
    with pytest.raises(MCPConnectionError, match="awaiting stop finalization"):
        await process.start()
    assert process._owner_task is owner  # pyright: ignore[reportPrivateUsage]

    await process.stop()
    assert calls == [1]
    assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_owner_cancellation_fails_closed_before_context_exit() -> None:
    """Owner cancellation signals its PID hook before a slow context exit."""
    exit_started = asyncio.Event()
    release_exit = asyncio.Event()
    force_terminate_calls: list[int] = []

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    class SlowCancellationExit:
        async def __aenter__(self) -> FakeInitializableSession:
            return FakeInitializableSession(info_result())

        async def __aexit__(self, *exc_info: object) -> None:
            exit_started.set()
            await release_exit.wait()

    process = MCPServerProcess(
        session_factory=lambda _params: SlowCancellationExit(),
        force_terminate=force_terminate,
    )
    await process.start()
    owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert owner is not None

    try:
        owner.cancel()
        await asyncio.wait_for(exit_started.wait(), timeout=0.5)
        assert force_terminate_calls == [1]
        assert process.stop_unconfirmed is True
        assert not owner.done()
    finally:
        release_exit.set()
        done, _pending = await asyncio.wait({owner}, timeout=0.5)
        if owner in done:
            with suppress(BaseException):
                owner.result()
        await process.stop()

    assert owner.done()
    assert owner.cancelled()
    assert force_terminate_calls == [1]


@pytest.mark.asyncio
async def test_old_stop_finalizer_cannot_clobber_a_concurrent_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A completed owner blocks start, and an old finalizer cannot clear its replacement."""
    real_wait = asyncio.wait
    old_wait_returned = asyncio.Event()
    allow_old_stop_to_finish = asyncio.Event()
    pause_next_wait = True

    async def pausing_wait(
        tasks: set[asyncio.Task[None]],
        *,
        timeout: float | None = None,
    ) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
        nonlocal pause_next_wait
        result = await real_wait(tasks, timeout=timeout)
        if pause_next_wait:
            pause_next_wait = False
            old_wait_returned.set()
            await allow_old_stop_to_finish.wait()
        return result

    monkeypatch.setattr(asyncio, "wait", pausing_wait)
    process = MCPServerProcess(
        session_factory=FactoryProbe(FakeInitializableSession(info_result()))
    )
    old_stop: asyncio.Task[None] | None = None
    replacement_owner: asyncio.Task[None] | None = None
    try:
        await process.start()
        old_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
        assert old_owner is not None
        old_stop = asyncio.create_task(process.stop())
        await asyncio.wait_for(old_wait_returned.wait(), timeout=0.5)
        assert old_owner.done()

        with pytest.raises(MCPConnectionError, match="awaiting stop finalization"):
            await process.start()
        assert process._owner_task is old_owner  # pyright: ignore[reportPrivateUsage]

        # A second stop finalizes the completed owner while the first stop is
        # paused after observing the same generation.
        await process.stop()
        assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]

        await process.start()
        replacement_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
        assert replacement_owner is not None
        assert replacement_owner is not old_owner
        assert process.running

        allow_old_stop_to_finish.set()
        await asyncio.wait_for(old_stop, timeout=0.5)
        old_stop = None
        assert process._owner_task is replacement_owner  # pyright: ignore[reportPrivateUsage]
        assert process.running
    finally:
        monkeypatch.setattr(asyncio, "wait", real_wait)
        allow_old_stop_to_finish.set()
        if old_stop is not None:
            with suppress(BaseException):
                await asyncio.wait_for(old_stop, timeout=0.5)
        if process._owner_task is not None:  # pyright: ignore[reportPrivateUsage]
            await process.stop()

    assert replacement_owner is not None
    assert replacement_owner.done()


@pytest.mark.asyncio
async def test_old_stop_body_cannot_fail_close_a_concurrent_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An old retry cannot use a replacement generation's PID hook."""
    release_old_owner = asyncio.Event()
    force_terminate_calls: list[int] = []

    def force_terminate() -> bool:
        force_terminate_calls.append(1)
        return True

    class DelayedCancellationContext:
        async def __aenter__(self) -> FakeInitializableSession:
            return FakeInitializableSession(info_result())

        async def __aexit__(self, *exc_info: object) -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release_old_owner.wait()
                raise

    clean_probe = FactoryProbe(FakeInitializableSession(info_result()))
    spawn_count = 0

    def session_factory(
        params: object,
    ) -> AbstractAsyncContextManager[InitializableSession]:
        nonlocal spawn_count
        spawn_count += 1
        if spawn_count == 1:
            return DelayedCancellationContext()
        return clean_probe(params)

    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=session_factory,
        force_terminate=force_terminate,
    )
    await process.start()
    old_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
    assert old_owner is not None
    real_wait = asyncio.wait
    retry_wait_returned = asyncio.Event()
    allow_retry_stop_to_finish = asyncio.Event()
    pause_next_wait = True

    async def pausing_wait(
        tasks: set[asyncio.Task[None]],
        *,
        timeout: float | None = None,
    ) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
        nonlocal pause_next_wait
        result = await real_wait(tasks, timeout=timeout)
        if pause_next_wait:
            pause_next_wait = False
            retry_wait_returned.set()
            await allow_retry_stop_to_finish.wait()
        return result

    first_stop: asyncio.Task[None] | None = None
    retry_stop: asyncio.Task[None] | None = None
    replacement_owner: asyncio.Task[None] | None = None
    try:
        first_stop = asyncio.create_task(process.stop())
        await asyncio.sleep(0.01)
        first_stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_stop
        assert process.stop_unconfirmed is True
        assert force_terminate_calls == [1]

        monkeypatch.setattr(asyncio, "wait", pausing_wait)
        retry_stop = asyncio.create_task(process.stop())
        release_old_owner.set()
        await asyncio.wait_for(retry_wait_returned.wait(), timeout=0.5)
        assert old_owner.cancelled()

        with pytest.raises(MCPConnectionError, match="awaiting stop finalization"):
            await process.start()
        assert process._owner_task is old_owner  # pyright: ignore[reportPrivateUsage]
        assert process.stop_unconfirmed is True

        # A second stop finalizes the retained owner while this retry is paused
        # after observing the same generation.
        await process.stop()
        assert process._owner_task is None  # pyright: ignore[reportPrivateUsage]
        assert force_terminate_calls == [1]

        incident_id = process.teardown_incident_id
        assert incident_id is not None
        with pytest.raises(MCPConnectionError, match="hardware-clear acknowledgement"):
            await process.start()
        process.acknowledge_hardware_clear(incident_id)
        await process.start()
        replacement_owner = process._owner_task  # pyright: ignore[reportPrivateUsage]
        assert replacement_owner is not None
        assert replacement_owner is not old_owner
        assert process.running
        assert process.stop_unconfirmed is False
        assert force_terminate_calls == [1]

        allow_retry_stop_to_finish.set()
        await asyncio.wait_for(retry_stop, timeout=0.5)
        retry_stop = None
        assert process._owner_task is replacement_owner  # pyright: ignore[reportPrivateUsage]
        assert process.running
        assert process.stop_unconfirmed is False
        assert force_terminate_calls == [1]
    finally:
        monkeypatch.setattr(asyncio, "wait", real_wait)
        release_old_owner.set()
        allow_retry_stop_to_finish.set()
        for task in (first_stop, retry_stop):
            if task is not None and not task.done():
                task.cancel()
            if task is not None:
                with suppress(BaseException):
                    await asyncio.wait_for(task, timeout=0.5)
        if process._owner_task is not None:  # pyright: ignore[reportPrivateUsage]
            await process.stop()

    assert replacement_owner is not None
    assert replacement_owner.done()


@pytest.mark.asyncio
async def test_stop_swallows_a_raising_force_terminate_hook() -> None:
    """Contract-hardening (#212/#365): a buggy force-terminate hook that
    raises must NOT propagate out of teardown — stop() still returns, sets
    stop_unconfirmed, and clears state, because it is on the fail-closed
    shutdown path that must always let the agent exit."""

    def force_terminate() -> bool:
        raise RuntimeError("hook blew up")

    session = FakeInitializableSession(info_result())
    probe = WedgedFactoryProbe(session)
    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=probe,
        force_terminate=force_terminate,
    )
    await process.start()
    await asyncio.wait_for(process.stop(), timeout=1.0)  # no raise escapes
    assert process.stop_unconfirmed is True
    assert not process.running


@pytest.mark.asyncio
async def test_start_requires_acknowledgement_after_unconfirmed_teardown() -> None:
    """A reused process cannot discard an unaudited teardown incident (#668)."""
    session = FakeInitializableSession(info_result())
    process = MCPServerProcess(
        MCPConfig(stop_timeout_seconds=0.05),
        session_factory=WedgedFactoryProbe(session),
        force_terminate=lambda: True,
    )
    await process.start()
    await asyncio.wait_for(process.stop(), timeout=1.0)
    assert process.stop_unconfirmed is True  # first teardown went unconfirmed

    incident_id = process.teardown_incident_id
    assert incident_id is not None
    with pytest.raises(MCPConnectionError, match="hardware-clear acknowledgement"):
        await process.start()
    assert process.stop_unconfirmed is True

    process.acknowledge_hardware_clear(incident_id)
    await process.start()
    try:
        assert process.stop_unconfirmed is False
    finally:
        await asyncio.wait_for(process.stop(), timeout=1.0)


@pytest.mark.skipif(
    not hasattr(os, "killpg"), reason="POSIX process-group kill only (#212 targets darwin/linux)"
)
def test_force_terminate_process_group_kills_a_real_child() -> None:
    """The real force-kill: spawn a child in its own session (as the MCP
    transport does, ``start_new_session=True``) and assert the helper
    SIGKILLs the group, returning True (#212)."""
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        assert force_terminate_process_group(child.pid) is True
        # The child is reaped within a beat; -9 is SIGKILL on POSIX.
        assert child.wait(timeout=5.0) == -signal.SIGKILL
    finally:
        if child.poll() is None:  # pragma: no cover - defensive cleanup
            child.kill()
            child.wait(timeout=5.0)


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX process-group kill only")
def test_force_terminate_process_group_returns_false_when_already_gone() -> None:
    """An already-exited child yields False (ProcessLookupError path) — the
    hook reports it delivered no signal so callers don't over-claim (#212)."""
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", ""],
        start_new_session=True,
    )
    child.wait(timeout=5.0)
    # Give the OS a beat to release the now-dead group before we target it.
    for _ in range(50):
        if not _pgid_alive(child.pid):
            break
        time.sleep(0.02)
    assert force_terminate_process_group(child.pid) is False


def _pgid_alive(pid: int) -> bool:
    """Whether the process group led by ``pid`` still exists (test helper)."""
    try:
        os.killpg(os.getpgid(pid), 0)
    except (ProcessLookupError, OSError):
        return False
    return True


@pytest.mark.asyncio
async def test_malformed_text_result_is_typed_failure() -> None:
    """Review finding (E5-S2 PR): a JSONDecodeError from a malformed text
    block must surface as MCPConnectionError, not escape raw."""
    result = FakeResult(content=[FakeTextBlock("not valid json")])
    process = MCPServerProcess(session=FakeSession(result))
    with pytest.raises(MCPConnectionError):
        await process.call_tool("get_roast_state", {})


# --- E5-S3: per-tool contract fixtures (captured from the real server) ---


TOOL_RESULT_FIXTURES = Path(__file__).parent / "fixtures" / "mcp-tool-results"

#: tool fixture file → the mirror that must validate it. Re-capture via
#: scripts/capture_mcp_fixtures.py on coffee-roaster-mcp dependency bumps;
#: the mcp-contract-checker sub-agent re-derives the upstream surface and
#: diffs it against these mirrors + fixtures.
FIXTURE_MIRRORS: dict[str, type[MCPMirror] | type[StrictMCPMirror]] = {
    "get_server_info": ServerInfo,
    "get_runtime_config": RuntimeConfigSnapshot,
    "start_roast_session": StartRoastSessionResult,
    "get_roast_state": RoastSessionState,
    "set_heat": ControlCommandResult,
    "set_fan": ControlCommandResult,
    "mark_beans_added": EventCommandResult,
    "mark_first_crack": EventCommandResult,
    "drop_beans": EventCommandResult,
    "start_cooling": EventCommandResult,
    "stop_cooling": EventCommandResult,
    "export_roast_log": ExportRoastLogResult,
    "emergency_stop": EventCommandResult,
    "set_recording_metadata": SetRecordingMetadataResult,
    "finalise_cold_characterisation_session": SessionFinalisationResult,
}


def test_every_tool_has_a_captured_fixture() -> None:
    """One example per tool result shape (E5-S3 criterion) — all 15 fixtures, no strays."""
    captured = {path.stem for path in TOOL_RESULT_FIXTURES.glob("*.json")}
    assert captured == set(FIXTURE_MIRRORS)


def test_mcp_startup_deadline_default_is_fifteen_seconds() -> None:
    """The SDK initialisation deadline remains the existing 15-second bound."""
    assert MCPConfig().startup_timeout_seconds == 15.0


def test_captured_server_info_pins_022_bootstrap_inventory() -> None:
    """The fixture records published 0.2.2's 14-tool plus finalisation inventory."""
    payload = json.loads((TOOL_RESULT_FIXTURES / "get_server_info.json").read_text())
    assert payload["version"] == "0.2.2"
    tools = set(payload["available_bootstrap_tools"])
    assert tools == set(FIXTURE_MIRRORS)


def test_captured_normal_state_keeps_null_cold_observation() -> None:
    """The normal tolerant fixture records the additive cold field as JSON null."""
    payload = json.loads((TOOL_RESULT_FIXTURES / "get_roast_state.json").read_text())
    assert "cold_characterisation_observation" in payload
    assert payload["cold_characterisation_observation"] is None
    start = json.loads((TOOL_RESULT_FIXTURES / "start_roast_session.json").read_text())
    session = start["session"]
    assert "cold_characterisation_observation" in session
    assert session["cold_characterisation_observation"] is None


def test_captured_sessions_are_normal_roasts_and_unknown_purpose_is_rejected() -> None:
    """The additive default remains closed to unknown session purposes."""
    for name in ("start_roast_session", "get_roast_state"):
        payload = json.loads((TOOL_RESULT_FIXTURES / f"{name}.json").read_text())
        state = payload["session"] if name == "start_roast_session" else payload
        assert state["session_purpose"] == "roast"
    invalid = dict(SESSION_STATE_PAYLOAD, session_purpose="unknown")
    with pytest.raises(ValidationError):
        RoastSessionState.model_validate(invalid)


@pytest.mark.asyncio
async def test_capture_script_behaviourally_captures_all_fifteen_tools(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real mock capture includes metadata before normal and cold sessions."""
    path = Path(__file__).parents[1] / "scripts" / "capture_mcp_fixtures.py"
    spec = importlib.util.spec_from_file_location("capture_mcp_fixtures_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    vars(module)["OUT_DIR"] = tmp_path
    await module.capture(resolve_mcp_command(DEFAULT_MCP_COMMAND))

    captured = {item.stem for item in tmp_path.glob("*.json")}
    assert captured == set(FIXTURE_MIRRORS)
    lines = capsys.readouterr().out.splitlines()
    assert next(i for i, line in enumerate(lines) if "set_recording_metadata" in line) < next(
        i for i, line in enumerate(lines) if "start_roast_session" in line
    )
    assert "confirmed cold_characterisation start, activation, and finalisation" in lines
    finalisation = SessionFinalisationResult.model_validate(
        json.loads((tmp_path / "finalise_cold_characterisation_session.json").read_text())
    )
    assert finalisation.status == "clean"
    assert finalisation.clean is True
    assert finalisation.final_driver_evidence is not None
    assert finalisation.final_driver_evidence.evidence is not None
    assert finalisation.final_driver_evidence.evidence.command_streaming_required is False


@pytest.mark.asyncio
async def test_finalisation_only_capture_is_cold_only_and_preserves_normal_fixtures(
    tmp_path: Path,
) -> None:
    """Finalisation-only capture never enters the normal roast command sequence."""
    path = Path(__file__).parents[1] / "scripts" / "capture_mcp_fixtures.py"
    spec = importlib.util.spec_from_file_location("capture_mcp_fixtures_cold_only", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    finalisation_tool = "finalise_cold_characterisation_session"
    finalisation_payload = json.loads(
        (TOOL_RESULT_FIXTURES / f"{finalisation_tool}.json").read_text()
    )
    finalisation_payload["session_id"] = "cold-session"
    normal_fixture_bytes = {
        fixture.name: fixture.read_bytes()
        for fixture in TOOL_RESULT_FIXTURES.glob("*.json")
        if fixture.stem != finalisation_tool
    }
    for name, contents in normal_fixture_bytes.items():
        (tmp_path / name).write_bytes(contents)

    class FakeProcess:
        """Cold-only MCP process fake recording every attempted tool call."""

        instances: list["FakeProcess"] = []

        def __init__(self, config: MCPConfig) -> None:
            self.config = config
            self.calls: list[tuple[str, dict[str, object]]] = []
            FakeProcess.instances.append(self)

        async def start(self) -> None:
            """Record no-op fake process startup."""

        async def stop(self) -> None:
            """Record no-op fake process shutdown."""

        async def call_tool(self, tool: str, args: dict[str, object]) -> object:
            """Return only the three cold capture results."""
            self.calls.append((tool, args))
            if tool == "start_roast_session":
                return {
                    "session": {
                        "session_id": "cold-session",
                        "session_purpose": "cold_characterisation",
                    }
                }
            if tool == "mark_beans_added":
                return {
                    "session_id": "cold-session",
                    "phase": "roasting",
                    "event": {"kind": "beans_added"},
                }
            if tool == finalisation_tool:
                return finalisation_payload
            raise AssertionError(f"unexpected tool call: {tool}")

    vars(module)["OUT_DIR"] = tmp_path
    vars(module)["MCPServerProcess"] = FakeProcess
    await module.capture("fake-mcp", finalisation_only=True)

    assert len(FakeProcess.instances) == 1
    assert FakeProcess.instances[0].calls == [
        ("start_roast_session", {"purpose": "cold_characterisation"}),
        ("mark_beans_added", {}),
        (finalisation_tool, {"session_id": "cold-session"}),
    ]
    assert {
        name: (tmp_path / name).read_bytes() for name in normal_fixture_bytes
    } == normal_fixture_bytes
    assert json.loads((tmp_path / f"{finalisation_tool}.json").read_text()) == finalisation_payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "rejected",
        "malformed",
        "wrong_session",
        "wrong_purpose",
        "nonfinite",
        "unsafe_driver",
        "capability",
        "disconnect",
        "missing_event",
        "non_mapping_event",
        "wrong_event_kind",
        "blank_start",
        "first_crack_running",
        "driver_read_error",
    ],
)
async def test_finalisation_only_capture_rejects_bad_evidence_without_overwriting_fixture(
    tmp_path: Path, failure: str
) -> None:
    """Rejected or malformed finalisation output preserves every existing fixture byte."""
    path = Path(__file__).parents[1] / "scripts" / "capture_mcp_fixtures.py"
    spec = importlib.util.spec_from_file_location("capture_mcp_fixtures_bad_finalisation", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    finalisation_tool = "finalise_cold_characterisation_session"
    fixture_bytes = {
        fixture.name: fixture.read_bytes() for fixture in TOOL_RESULT_FIXTURES.glob("*.json")
    }
    for name, contents in fixture_bytes.items():
        (tmp_path / name).write_bytes(contents)
    if failure == "malformed":
        finalisation: object = {"malformed": "payload"}
    else:
        finalisation: object = json.loads(
            (TOOL_RESULT_FIXTURES / f"{finalisation_tool}.json").read_text()
        )
        invalid = cast("dict[str, object]", finalisation)
        invalid["session_id"] = "cold-session"
        if failure == "rejected":
            invalid["status"] = "rejected"
            invalid["clean"] = False
            invalid["rejection_reason"] = "unknown_session"
        elif failure == "wrong_session":
            invalid["session_id"] = "other-session"
        elif failure == "wrong_purpose":
            invalid["session_purpose"] = "roast"
        elif failure == "nonfinite":
            invalid["first_started_session_elapsed_seconds"] = float("nan")
        elif failure == "unsafe_driver":
            driver_read = cast("dict[str, object]", invalid["final_driver_evidence"])
            driver = cast("dict[str, object]", driver_read["evidence"])
            driver["safe_zero"] = False
        elif failure == "capability":
            driver_read = cast("dict[str, object]", invalid["final_driver_evidence"])
            driver = cast("dict[str, object]", driver_read["evidence"])
            driver["command_streaming_required"] = True
        elif failure == "first_crack_running":
            runtime = cast("dict[str, object]", invalid["first_crack_runtime"])
            final_status = cast("dict[str, object]", runtime["final_status"])
            final_status["audio_running"] = True
        elif failure == "driver_read_error":
            cast("dict[str, object]", invalid["final_driver_evidence"])["error"] = "read failed"
        else:
            disconnect = cast("dict[str, object]", invalid["disconnect"])
            disconnect["last_error"] = "disconnect failure"

    marked: object = {
        "session_id": "cold-session",
        "phase": "roasting",
        "event": {"kind": "beans_added"},
    }
    if failure == "missing_event":
        marked = {"session_id": "cold-session", "phase": "roasting"}
    elif failure == "non_mapping_event":
        marked = {"session_id": "cold-session", "phase": "roasting", "event": []}
    elif failure == "wrong_event_kind":
        marked = {
            "session_id": "cold-session",
            "phase": "roasting",
            "event": {"kind": "first_crack_detected"},
        }

    class FakeProcess:
        """Cold-only MCP process fake returning invalid finalisation evidence."""

        instances: list["FakeProcess"] = []

        def __init__(self, config: MCPConfig) -> None:
            self.config = config
            self.calls: list[tuple[str, dict[str, object]]] = []
            FakeProcess.instances.append(self)

        async def start(self) -> None:
            """Record no-op fake process startup."""

        async def stop(self) -> None:
            """Record no-op fake process shutdown."""

        async def call_tool(self, tool: str, args: dict[str, object]) -> object:
            """Return the three cold calls, ending in invalid evidence."""
            self.calls.append((tool, args))
            if tool == "start_roast_session":
                return {
                    "session": {
                        "session_id": "   " if failure == "blank_start" else "cold-session",
                        "session_purpose": "cold_characterisation",
                    }
                }
            if tool == "mark_beans_added":
                return marked
            if tool == finalisation_tool:
                return finalisation
            raise AssertionError(f"unexpected tool call: {tool}")

    vars(module)["OUT_DIR"] = tmp_path
    vars(module)["MCPServerProcess"] = FakeProcess
    with pytest.raises((ValidationError, ValueError)):
        await module.capture("fake-mcp", finalisation_only=True)

    expected_calls: list[tuple[str, dict[str, object]]] = [
        ("start_roast_session", {"purpose": "cold_characterisation"})
    ]
    if failure != "blank_start":
        expected_calls.append(("mark_beans_added", {}))
    if failure not in {"missing_event", "non_mapping_event", "wrong_event_kind", "blank_start"}:
        expected_calls.append((finalisation_tool, {"session_id": "cold-session"}))
    assert FakeProcess.instances[0].calls == expected_calls
    assert {name: (tmp_path / name).read_bytes() for name in fixture_bytes} == fixture_bytes


@pytest.mark.parametrize("tool", sorted(FIXTURE_MIRRORS))
def test_captured_fixture_validates_into_mirror(tool: str) -> None:
    payload = json.loads((TOOL_RESULT_FIXTURES / f"{tool}.json").read_text())
    mirror = FIXTURE_MIRRORS[tool]
    instance = mirror.model_validate(payload)
    assert isinstance(instance, mirror)


@pytest.mark.parametrize(
    ("cold_start", "message"),
    [
        (None, "cold start result must be a mapping"),
        ({}, "cold start did not return a session mapping"),
        ({"session": {}}, "cold start did not confirm cold_characterisation purpose"),
        (
            {"session": {"session_purpose": "roast", "session_id": "session"}},
            "cold start did not confirm cold_characterisation purpose",
        ),
        (
            {"session": {"session_purpose": "cold_characterisation"}},
            "cold start did not provide a session id",
        ),
    ],
)
def test_capture_script_rejects_invalid_cold_start_payloads(
    cold_start: object, message: str
) -> None:
    """AC24: capture cannot silently accept a malformed cold start result."""
    path = Path(__file__).parents[1] / "scripts" / "capture_mcp_fixtures.py"
    spec = importlib.util.spec_from_file_location("capture_mcp_fixtures_validation", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with pytest.raises((TypeError, ValueError), match=message):
        module._cold_capture_session_id(cold_start)


@pytest.mark.parametrize(
    "marked",
    [
        None,
        {"session_id": "other", "phase": "roasting"},
        {"session_id": "session", "phase": "fault"},
        {"session_id": "session", "phase": "roasting"},
        {"session_id": "session", "phase": "roasting", "event": []},
        {
            "session_id": "session",
            "phase": "roasting",
            "event": {"kind": "first_crack_detected"},
        },
    ],
)
def test_capture_script_rejects_invalid_cold_activation_payloads(marked: object) -> None:
    """AC24: capture rejects non-mappings, wrong sessions, and unexpected phases."""
    path = Path(__file__).parents[1] / "scripts" / "capture_mcp_fixtures.py"
    spec = importlib.util.spec_from_file_location("capture_mcp_fixtures_activation", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with pytest.raises((TypeError, ValueError)):
        module._validate_cold_capture_activation(marked, "session")


def test_captured_state_is_bootstrap_safe_mock() -> None:
    """The fixtures were captured from the real server's bootstrap-safe
    defaults: mock driver, FC disabled — no hardware, no model download."""
    info = ServerInfo.model_validate(
        json.loads((TOOL_RESULT_FIXTURES / "get_server_info.json").read_text())
    )
    assert info.roaster_driver == "mock"
    assert info.first_crack_mode == "disabled"
    assert info.bootstrap_safe is True


def test_captured_emergency_stop_records_fault() -> None:
    result = EventCommandResult.model_validate(
        json.loads((TOOL_RESULT_FIXTURES / "emergency_stop.json").read_text())
    )
    assert result.event.kind == "fault"
    assert result.phase == "fault"


# --- E9: controller-protocol adapter + RoastSessionState projection ---


def _state_payload(elapsed: float, **overrides: object) -> dict[str, object]:
    payload = dict(SESSION_STATE_PAYLOAD)
    payload["elapsed_monotonic_seconds"] = elapsed
    payload.update(overrides)
    return payload


def _start_result_payload(session_id: str) -> dict[str, object]:
    """Build a typed start result with a distinct session identity."""
    return {"session": _state_payload(0.0, session_id=session_id)}


class _SequenceCaller:
    """Returns the next payload per call; the last one repeats."""

    def __init__(self, payloads: list[dict[str, object]]) -> None:
        self._payloads = payloads
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def __call__(self, tool: str, arguments: dict[str, object]) -> object:
        self.calls.append((tool, arguments))
        index = min(len(self.calls) - 1, len(self._payloads) - 1)
        return self._payloads[index]


class _StepClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_project_session_state_maps_detection_and_passthrough() -> None:
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    telemetry = project_session_state(state, age_seconds=2.5)
    assert telemetry is not None
    assert (telemetry.bean_temp_c, telemetry.env_temp_c) == (196.0, 214.0)
    assert telemetry.age_seconds == 2.5
    assert telemetry.bean_ror_c_per_min == 8.2  # passthrough, never recomputed
    assert telemetry.t0_detected is True  # t0_status.status == "detected"
    assert telemetry.first_crack_detected is True


def test_project_session_state_none_without_usable_reading() -> None:
    """A genuinely absent temperature remains an absent reading, not malformed."""
    no_device = RoastSessionState.model_validate({**SESSION_STATE_PAYLOAD, "device_state": None})
    assert project_session_state(no_device, age_seconds=0.0) is None
    null_temp_device = {
        **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
        "bean_temp_c": None,
    }
    null_temp = RoastSessionState.model_validate(
        {**SESSION_STATE_PAYLOAD, "device_state": null_temp_device}
    )
    assert project_session_state(null_temp, age_seconds=0.0) is None


@pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("member", ["bean_temp_c", "env_temp_c"])
def test_project_session_state_voids_non_finite_temperature(member: str, non_finite: float) -> None:
    """The shared reading boundary declines every non-finite temperature."""
    device = {
        **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
        member: non_finite,
    }
    state = RoastSessionState.model_validate({**SESSION_STATE_PAYLOAD, "device_state": device})

    assert project_session_state(state, age_seconds=0.0) is None


@pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("member", ["bean_ror_c_per_min", "env_ror_c_per_min"])
def test_project_session_state_voids_only_non_finite_ror(member: str, non_finite: float) -> None:
    """A malformed derived rate is absent while valid temperatures survive."""
    state = RoastSessionState.model_validate({**SESSION_STATE_PAYLOAD, member: non_finite})

    telemetry = project_session_state(state, age_seconds=0.0)

    assert telemetry is not None
    assert getattr(telemetry, member) is None
    assert telemetry.bean_temp_c == 196.0
    assert telemetry.env_temp_c == 214.0


@pytest.mark.parametrize(
    "member",
    ["bean_temp_c", "env_temp_c", "bean_ror_c_per_min", "env_ror_c_per_min"],
)
def test_non_finite_telemetry_warning_is_field_only_and_one_shot(
    member: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed telemetry names its field once without logging its value."""
    monkeypatch.setattr(mcp_client_module, "_WARNED_NON_FINITE_TELEMETRY_FIELDS", set[str]())
    caplog.set_level(logging.WARNING, logger="roastpilot_agent.mcp_client")
    if member in {"bean_temp_c", "env_temp_c"}:
        device = {
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
            member: float("inf"),
        }
        payload = {**SESSION_STATE_PAYLOAD, "device_state": device}
    else:
        payload = {**SESSION_STATE_PAYLOAD, member: float("inf")}
    state = RoastSessionState.model_validate(payload)

    project_session_state(state, age_seconds=0.0)
    project_session_state(state, age_seconds=0.0)

    records = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(records) == 1
    assert member in records[0].getMessage()
    assert "Infinity" not in records[0].getMessage()
    assert records[0].args == (member,)


def test_non_finite_telemetry_warnings_remain_one_shot_per_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One malformed field must not silence a different field in the same run."""
    mcp_client_module.reset_non_finite_telemetry_warnings()
    caplog.set_level(logging.WARNING, logger="roastpilot_agent.mcp_client")
    bad_device = {
        **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
        "bean_temp_c": float("inf"),
    }
    bad_temperature = RoastSessionState.model_validate(
        {**SESSION_STATE_PAYLOAD, "device_state": bad_device}
    )
    bad_ror = RoastSessionState.model_validate(
        {**SESSION_STATE_PAYLOAD, "bean_ror_c_per_min": float("inf")}
    )

    project_session_state(bad_temperature, age_seconds=0.0)
    project_session_state(bad_ror, age_seconds=0.0)

    records = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert [record.args for record in records] == [
        ("bean_temp_c",),
        ("bean_ror_c_per_min",),
    ]


def test_temperature_transport_preserves_then_projection_voids_nan() -> None:
    """Text preserves bare NaN; structured content nulls it before projection."""
    mcp_types = pytest.importorskip("mcp.types")
    device = {
        **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
        "bean_temp_c": float("nan"),
    }
    body = {**SESSION_STATE_PAYLOAD, "device_state": device}
    text_block = mcp_types.TextContent(type="text", text=json.dumps(body))
    structured = mcp_types.CallToolResult.model_validate_json(
        mcp_types.CallToolResult(content=[text_block], structuredContent=body).model_dump_json()
    )
    text_only = mcp_types.CallToolResult.model_validate_json(
        mcp_types.CallToolResult(content=[text_block]).model_dump_json()
    )

    structured_state = RoastSessionState.model_validate(parse_tool_result(structured))
    assert structured_state.device_state is not None
    assert structured_state.device_state.bean_temp_c is None
    assert project_session_state(structured_state, age_seconds=0.0) is None

    text_state = RoastSessionState.model_validate(parse_tool_result(text_only))
    assert text_state.device_state is not None
    assert text_state.device_state.bean_temp_c is not None
    assert math.isnan(text_state.device_state.bean_temp_c)
    assert project_session_state(text_state, age_seconds=0.0) is None


def test_project_session_state_pending_detection_is_false() -> None:
    payload = _state_payload(
        100.0,
        t0_status={
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["t0_status"]),
            "status": "pending",
        },
        first_crack_status={
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["first_crack_status"]),
            "status": "pending",
        },
    )
    state = RoastSessionState.model_validate(payload)
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.t0_detected is False
    assert telemetry.first_crack_detected is False


def _state_with_fc(**fc_overrides: object) -> RoastSessionState:
    """A session state with the first-crack status fields overridden (#197)."""
    payload = _state_payload(
        100.0,
        first_crack_status={
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["first_crack_status"]),
            **fc_overrides,
        },
    )
    return RoastSessionState.model_validate(payload)


# --- #337: backdating-delta projection (coffee-roaster-mcp v0.1.7) ---


def _beans_added_event(payload: dict[str, object]) -> dict[str, object]:
    """A backdated ``beans_added`` event snapshot dict with ``monotonic_seconds``
    at the turning point (the v0.1.7 server sets the event time to the onset)."""
    return {
        "kind": "beans_added",
        "recorded_at_utc": "2026-06-07T12:09:10.189739+00:00",
        "monotonic_seconds": 638.88,
        "payload": payload,
    }


def _first_crack_event(payload: dict[str, object]) -> dict[str, object]:
    return {
        "kind": "first_crack_detected",
        "recorded_at_utc": "2026-06-07T12:18:11.708550+00:00",
        "monotonic_seconds": 1180.4,
        "payload": payload,
    }


def test_event_backdate_seconds_t0_from_payload_pair() -> None:
    """The T0 delta is ``confirmed_at − turning_point``, both MCP-domain — a
    duration, never an absolute timestamp."""
    event = EventSnapshot.model_validate(
        _beans_added_event(
            {
                "turning_point_monotonic_seconds": 638.88,
                "confirmed_at_monotonic_seconds": 655.88,
            }
        )
    )
    assert event_backdate_seconds(
        event, onset_key="turning_point_monotonic_seconds"
    ) == pytest.approx(17.0)


def test_event_backdate_seconds_fc_from_payload_pair() -> None:
    event = EventSnapshot.model_validate(
        _first_crack_event(
            {
                "detected_at_monotonic_seconds": 1180.4,
                "confirmed_at_monotonic_seconds": 1195.4,
            }
        )
    )
    assert event_backdate_seconds(
        event, onset_key="detected_at_monotonic_seconds"
    ) == pytest.approx(15.0)


def test_event_backdate_seconds_falls_back_to_event_monotonic_for_onset() -> None:
    """With no onset key in the payload the event's own (backdated)
    ``monotonic_seconds`` supplies the onset."""
    event = EventSnapshot.model_validate(
        _beans_added_event({"confirmed_at_monotonic_seconds": 650.88})
    )
    assert event_backdate_seconds(
        event, onset_key="turning_point_monotonic_seconds"
    ) == pytest.approx(12.0)


def test_event_backdate_seconds_none_without_confirmation_field() -> None:
    """A manual mark / pre-0.1.7 payload has no ``confirmed_at_monotonic_seconds``
    ⇒ no delta (the controller stamps at receive-tick)."""
    event = EventSnapshot.model_validate(_beans_added_event({}))
    assert event_backdate_seconds(event, onset_key="turning_point_monotonic_seconds") is None


def test_event_backdate_seconds_none_for_negative_delta() -> None:
    """A confirmation EARLIER than the onset is malformed ⇒ no delta (never
    fabricate a future-referenced anchor)."""
    event = EventSnapshot.model_validate(
        _beans_added_event(
            {
                "turning_point_monotonic_seconds": 700.0,
                "confirmed_at_monotonic_seconds": 650.0,
            }
        )
    )
    assert event_backdate_seconds(event, onset_key="turning_point_monotonic_seconds") is None


def test_event_backdate_seconds_none_for_non_numeric_confirmation() -> None:
    """A bool / non-numeric confirmation value is rejected (a delta must be a real
    duration)."""
    event = EventSnapshot.model_validate(
        _beans_added_event({"confirmed_at_monotonic_seconds": True})
    )
    assert event_backdate_seconds(event, onset_key="turning_point_monotonic_seconds") is None


def test_event_backdate_seconds_none_for_non_finite_confirmation() -> None:
    """A non-finite confirmation value (inf/NaN) collapses to no delta — the
    ``_payload_float`` finiteness guard, so a garbage timestamp never poisons the
    clock origin."""
    event = EventSnapshot.model_validate(
        _beans_added_event(
            {
                "turning_point_monotonic_seconds": 638.88,
                "confirmed_at_monotonic_seconds": float("inf"),
            }
        )
    )
    assert event_backdate_seconds(event, onset_key="turning_point_monotonic_seconds") is None


def test_event_backdate_seconds_none_for_non_finite_event_monotonic_fallback() -> None:
    """When the onset key is absent AND the event's own ``monotonic_seconds`` is
    non-finite, the fallback collapses to no delta rather than subtracting inf."""
    event = EventSnapshot.model_validate(
        {
            "kind": "beans_added",
            "recorded_at_utc": "2026-06-07T12:09:10.189739+00:00",
            "monotonic_seconds": float("inf"),
            "payload": {"confirmed_at_monotonic_seconds": 650.0},
        }
    )
    assert event_backdate_seconds(event, onset_key="turning_point_monotonic_seconds") is None


def test_project_session_state_surfaces_backdate_deltas() -> None:
    """The projection surfaces both deltas from the matching events so the
    controller can read them typed off ``RoastTelemetry``."""
    state = RoastSessionState.model_validate(
        _state_payload(
            1200.5,
            events=[
                _beans_added_event(
                    {
                        "turning_point_monotonic_seconds": 638.88,
                        "confirmed_at_monotonic_seconds": 655.88,
                    }
                ),
                _first_crack_event(
                    {
                        "detected_at_monotonic_seconds": 1180.4,
                        "confirmed_at_monotonic_seconds": 1195.4,
                    }
                ),
            ],
        )
    )
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.t0_backdate_seconds == pytest.approx(17.0)
    assert telemetry.first_crack_backdate_seconds == pytest.approx(15.0)


def test_project_session_state_backdate_none_for_legacy_empty_payload() -> None:
    """The default fixture's ``beans_added`` event carries an empty payload (the
    pre-0.1.7 / manual shape) ⇒ both deltas project as None."""
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.t0_backdate_seconds is None
    assert telemetry.first_crack_backdate_seconds is None


# --- #507: applied_state_from_event -----------------------------------------


def _drop_event(payload: dict[str, object]) -> EventSnapshot:
    return EventSnapshot.model_validate(
        {
            "kind": "beans_dropped",
            "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
            "monotonic_seconds": 1228.9,
            "payload": payload,
        }
    )


def test_applied_state_from_event_extracts_driver_reported_values() -> None:
    """The applied state comes from whatever the event payload actually
    carries — proving the extraction is a real read, not a hardcoded 0/100
    (#507's "never hardcode the driver's post-drop constants" direction)."""
    event = _drop_event({"heat_level_percent": 12, "fan_level_percent": 55, "cooling_on": True})
    assert applied_state_from_event(event) == AppliedRoasterState(
        heat_level_percent=12, fan_level_percent=55, cooling_on=True
    )


def test_applied_state_from_event_raises_for_missing_heat() -> None:
    event = _drop_event({"fan_level_percent": 100, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError, match="heat_level_percent"):
        applied_state_from_event(event)


def test_applied_state_from_event_raises_for_missing_fan() -> None:
    event = _drop_event({"heat_level_percent": 0, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError, match="fan_level_percent"):
        applied_state_from_event(event)


def test_applied_state_from_event_raises_for_missing_cooling_on() -> None:
    event = _drop_event({"heat_level_percent": 0, "fan_level_percent": 100})
    with pytest.raises(MalformedCommandResultError, match="cooling_on"):
        applied_state_from_event(event)


def test_applied_state_from_event_rejects_bool_heat() -> None:
    """``bool`` is an ``int`` subclass — must not silently pass as heat."""
    event = _drop_event({"heat_level_percent": True, "fan_level_percent": 100, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError, match="heat_level_percent"):
        applied_state_from_event(event)


def test_applied_state_from_event_rejects_non_bool_cooling_on() -> None:
    event = _drop_event({"heat_level_percent": 0, "fan_level_percent": 100, "cooling_on": "true"})
    with pytest.raises(MalformedCommandResultError, match="cooling_on"):
        applied_state_from_event(event)


# --- Codex follow-up on #509/#507: a well-typed-but-out-of-range value (int,
# but outside AppliedRoasterState's 0-100 bound) must translate into
# MalformedCommandResultError too, not escape as a raw pydantic
# ValidationError — the single choke point every caller (the adapter,
# the replay fallback) catches only MalformedCommandResultError.


def test_applied_state_from_event_raises_malformed_for_heat_above_100() -> None:
    event = _drop_event({"heat_level_percent": 101, "fan_level_percent": 100, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError, match="heat_level_percent"):
        applied_state_from_event(event)


def test_applied_state_from_event_raises_malformed_for_fan_below_0() -> None:
    event = _drop_event({"heat_level_percent": 0, "fan_level_percent": -1, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError, match="fan_level_percent"):
        applied_state_from_event(event)


def test_applied_state_from_event_raises_malformed_for_both_out_of_range() -> None:
    """Both heat and fan out of range together — a single
    MalformedCommandResultError still fires (pydantic reports both
    violations; the wrapping error need not enumerate each one, only never
    let the raw ValidationError itself escape)."""
    event = _drop_event({"heat_level_percent": 250, "fan_level_percent": -5, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError):
        applied_state_from_event(event)


def test_applied_state_from_event_out_of_range_error_chains_the_validation_error() -> None:
    """The translated error keeps the original ``ValidationError`` as its
    cause (``raise ... from exc``) — never silently swallows the pydantic
    detail, just re-types it into the one exception callers catch."""
    event = _drop_event({"heat_level_percent": 101, "fan_level_percent": 100, "cooling_on": True})
    with pytest.raises(MalformedCommandResultError) as excinfo:
        applied_state_from_event(event)
    assert isinstance(excinfo.value.__cause__, ValidationError)


# --- #507 safety-review MEDIUM: the adapter degrades a malformed payload to
# None (never raises) — the hardware command already succeeded by the time
# this parsing runs, so a payload parse failure must not surface as a
# caller-side exception (which every drop/e-stop caller treats as "the write
# itself failed").


@pytest.mark.asyncio
async def test_adapter_drop_beans_returns_none_on_malformed_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``RoasterControlAdapter.drop_beans()`` degrades a malformed
    ``beans_dropped`` payload to ``None`` (never raises) and logs a WARNING
    naming the malformed event's payload KEYS (never fabricating a value)."""
    caller = FakeToolCaller()
    caller_calls_payload = {
        "session_id": "abc",
        "phase": "dropped",
        "event": {
            "kind": "beans_dropped",
            "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
            "monotonic_seconds": 1228.9,
            # Malformed: cooling_on missing entirely.
            "payload": {"heat_level_percent": 0, "fan_level_percent": 100},
        },
        "event_count": 3,
    }

    async def caller_fn(tool: str, arguments: dict[str, object]) -> object:
        if tool == "drop_beans":
            return caller_calls_payload
        return await caller(tool, arguments)

    adapter = RoasterControlAdapter(RoasterMCPClient(caller_fn))
    with caplog.at_level(logging.WARNING, logger="roastpilot_agent.mcp_client"):
        result = await adapter.drop_beans()
    assert result is None
    assert any(
        "beans_dropped" in record.message and "cooling_on" not in record.message
        for record in caplog.records
        if record.levelno == logging.WARNING
    ), "WARNING must name the malformed event kind, not fabricate a cooling_on value"
    # The log carries only PAYLOAD KEYS, never values — the keys present here
    # are heat_level_percent/fan_level_percent (cooling_on absent).
    warning_messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("fan_level_percent" in m and "heat_level_percent" in m for m in warning_messages)


@pytest.mark.asyncio
async def test_adapter_emergency_stop_returns_none_on_malformed_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mirrors the drop test above for ``emergency_stop`` — a malformed
    ``fault`` event payload degrades to ``None``, not an exception."""

    async def caller_fn(tool: str, arguments: dict[str, object]) -> object:
        if tool == "emergency_stop":
            return {
                "session_id": "abc",
                "phase": "fault",
                "event": {
                    "kind": "fault",
                    "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
                    "monotonic_seconds": 1228.9,
                    # Malformed: heat_level_percent is a bool, not an int.
                    "payload": {
                        "driver_safety_method_called": True,
                        "heat_level_percent": True,
                        "fan_level_percent": 100,
                        "cooling_on": True,
                    },
                },
                "event_count": 3,
            }
        raise AssertionError(f"unexpected tool call: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(caller_fn))
    with caplog.at_level(logging.WARNING, logger="roastpilot_agent.mcp_client"):
        result = await adapter.emergency_stop(reason="test")
    assert result is None
    assert any(
        record.levelno == logging.WARNING and "fault" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("driver_called", "driver_error"), [(False, None), (True, "driver rejected")]
)
async def test_adapter_emergency_stop_rejects_unconfirmed_driver_result(
    driver_called: bool, driver_error: str | None
) -> None:
    """A safe-looking fallback state cannot confirm a live e-stop."""

    async def caller_fn(tool: str, arguments: dict[str, object]) -> object:
        assert tool == "emergency_stop"
        payload: dict[str, object] = {
            "driver_safety_method_called": driver_called,
            "heat_level_percent": 0,
            "fan_level_percent": 100,
            "cooling_on": True,
        }
        if driver_error is not None:
            payload["driver_error"] = driver_error
        return {
            "session_id": "abc",
            "phase": "fault",
            "event": {
                "kind": "fault",
                "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
                "monotonic_seconds": 1228.9,
                "payload": payload,
            },
            "event_count": 3,
        }

    adapter = RoasterControlAdapter(RoasterMCPClient(caller_fn))
    with pytest.raises(ValueError, match="driver confirmation"):
        await adapter.emergency_stop(reason="test")


def test_applied_state_or_none_returns_parsed_state_on_a_well_formed_payload() -> None:
    """The happy path still returns the real parsed state (not always None) —
    proves ``_applied_state_or_none`` only degrades on genuine malformation."""
    event = _drop_event({"heat_level_percent": 12, "fan_level_percent": 55, "cooling_on": True})
    result = RoasterControlAdapter._applied_state_or_none(  # pyright: ignore[reportPrivateUsage]
        event
    )
    assert result == AppliedRoasterState(
        heat_level_percent=12, fan_level_percent=55, cooling_on=True
    )


def test_applied_state_or_none_degrades_out_of_range_heat_to_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Codex follow-up: an out-of-range (but well-typed) heat value must
    degrade to ``None`` + WARNING through the adapter, exactly like a
    missing/wrong-type field — never let the pydantic ``ValidationError``
    escape ``_applied_state_or_none``."""
    event = _drop_event({"heat_level_percent": 101, "fan_level_percent": 100, "cooling_on": True})
    with caplog.at_level(logging.WARNING, logger="roastpilot_agent.mcp_client"):
        result = RoasterControlAdapter._applied_state_or_none(  # pyright: ignore[reportPrivateUsage]
            event
        )
    assert result is None
    assert any(
        record.levelno == logging.WARNING and "beans_dropped" in record.getMessage()
        for record in caplog.records
    )


def test_project_mic_status_running_and_detecting_is_ok() -> None:
    """audio_running + pending/detected → OK (green), counters forwarded (#197)."""
    state = _state_with_fc(status="detected", audio_running=True, emitted_window_count=311)
    mic = project_mic_status(state.first_crack_status)
    assert mic.mic_health is MicHealth.OK
    assert mic.audio_running is True
    assert mic.fc_status == "detected"
    assert mic.emitted_window_count == 311  # forwarded, not recomputed

    pending = _state_with_fc(status="pending", audio_running=True)
    assert project_mic_status(pending.first_crack_status).mic_health is MicHealth.OK


def test_project_mic_status_faulted_or_unavailable_is_error() -> None:
    """faulted / unavailable → ERROR (red), regardless of audio_running (#197)."""
    faulted = _state_with_fc(status="faulted", audio_running=False, reason="device busy")
    error = project_mic_status(faulted.first_crack_status)
    assert error.mic_health is MicHealth.ERROR
    assert error.reason == "device busy"

    # ERROR wins even if the capture loop reports running but the status faulted.
    unavailable = _state_with_fc(status="unavailable", audio_running=True)
    assert project_mic_status(unavailable.first_crack_status).mic_health is MicHealth.ERROR


def test_project_mic_status_disabled_or_manual_is_idle() -> None:
    """disabled / manual mode, or capture not yet running → IDLE (amber) (#197)."""
    disabled = _state_with_fc(mode="disabled", status="disabled", audio_running=False)
    assert project_mic_status(disabled.first_crack_status).mic_health is MicHealth.IDLE

    manual = _state_with_fc(mode="manual", status="manual", audio_running=False)
    assert project_mic_status(manual.first_crack_status).mic_health is MicHealth.IDLE

    # pending but capture not yet alive is IDLE, not OK (audio_running gates OK).
    not_running = _state_with_fc(status="pending", audio_running=False)
    assert project_mic_status(not_running.first_crack_status).mic_health is MicHealth.IDLE


def test_project_session_state_carries_mic_status() -> None:
    """The telemetry projection rides mic_status alongside detection (#197)."""
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.mic_status is not None
    assert telemetry.mic_status.mic_health is MicHealth.OK


def test_project_mic_status_forwards_the_overflow_diagnostics_trio() -> None:
    """#539: project_mic_status forwards the MCP 0.1.13 overflow diagnostics
    (coffee-roaster-mcp#190) 1:1 — this was the exact gap #538 left (the
    fields were parsed into the FirstCrackStatus mirror but dropped here)."""
    state = _state_with_fc(
        status="detected",
        audio_running=True,
        overflow_count_last_minute=4,
        estimated_lost_audio_ms_last_minute=96.5,
        total_overflow_count=17,
    )
    mic = project_mic_status(state.first_crack_status)
    assert mic.overflow_count_last_minute == 4
    assert mic.estimated_lost_audio_ms_last_minute == 96.5
    assert mic.total_overflow_count == 17


def test_project_mic_status_forwards_inference_diagnostics() -> None:
    """#1069: retained MCP inference diagnostics are a pure read-only projection."""
    state = _state_with_fc(
        max_consecutive_overflow_count=2,
        inference_overrun_count=3,
        last_inference_duration_ms=12.5,
        max_inference_duration_ms=640.0,
    )
    mic = project_mic_status(state.first_crack_status)
    assert mic.max_consecutive_overflow_count == 2
    assert mic.inference_overrun_count == 3
    assert mic.last_inference_duration_ms == 12.5
    assert mic.max_inference_duration_ms == 640.0


def test_project_mic_status_overflow_diagnostics_default_to_zero_pre_0_1_13() -> None:
    """#539: a pre-0.1.13 MCP payload (all-zero overflow fields, the mirror's
    own defaults — see test_first_crack_status_overflow_fields_default_for_
    pre_0113_payloads) projects cleanly through to MicStatus's matching
    defaults, never a validation failure."""
    state = _state_with_fc(
        status="detected",
        audio_running=True,
        overflow_count_last_minute=0,
        estimated_lost_audio_ms_last_minute=0.0,
        total_overflow_count=0,
    )
    mic = project_mic_status(state.first_crack_status)
    assert mic.overflow_count_last_minute == 0
    assert mic.estimated_lost_audio_ms_last_minute == 0.0
    assert mic.total_overflow_count == 0


def test_project_live_ambient_ok_status_passes_through_triad() -> None:
    """#464 (D86): an ``"ok"`` ambient status yields the live triad verbatim."""
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    assert project_live_ambient(state.ambient_status) == (28.49, 38.6, 1008.56)


def _ambient_status_with(**overrides: object) -> AmbientStatus:
    """The fixture ambient status with ``overrides`` applied to its fields.

    Shared by the #745 predicate/token tests so the merge-into-SESSION_STATE_
    PAYLOAD pattern lives once (claude-review low, folded pre-ready).
    """
    payload = {
        **SESSION_STATE_PAYLOAD,
        "ambient_status": {
            **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[dict-item]
            **overrides,
        },
    }
    return RoastSessionState.model_validate(payload).ambient_status


def test_project_recordable_ambient_is_strictly_narrower_than_live() -> None:
    """#745: the recordable predicate adds a dateability clause to the live one.

    "Strictly narrower" is the load-bearing property — it is what closes the hole
    between #745's two fixes, where a reading the live advisor declines could
    still be persisted as the run's corpus breadcrumb. Asserted directly here
    rather than only through the two api-level capture tests, so the relationship
    between the two predicates is pinned rather than inferred (safety-reviewer
    finding 1, folded pre-open).

    The four cases are the full cross-product that matters: the healthy one, and
    each way a reading can be unusable.
    """

    triad = (28.49, 38.6, 1008.56)
    nulls = (None, None, None)

    # ok + running + a finite stamp: both predicates agree on the triad.
    healthy = _ambient_status_with()
    assert project_live_ambient(healthy) == triad
    assert project_recordable_ambient(healthy) == triad

    # ok + running but UNDATEABLE: this is the narrowing. The live projection
    # still forwards it (the controller declines it on the age instead); the
    # recordable one must not persist it.
    undateable = _ambient_status_with(last_reading_monotonic_seconds=float("nan"))
    assert project_live_ambient(undateable) == triad
    assert project_recordable_ambient(undateable) == nulls

    # Stopped-but-"ok" runtime: both reject, inherited from project_live_ambient.
    stopped = _ambient_status_with(ambient_running=False)
    assert project_live_ambient(stopped) == nulls
    assert project_recordable_ambient(stopped) == nulls

    # No reading at all: the MCP nulls the stamp and the triad together.
    absent = _ambient_status_with(last_reading_monotonic_seconds=None)
    assert project_recordable_ambient(absent) == nulls


@pytest.mark.parametrize("member", ["temperature_c", "humidity_percent", "pressure_hpa"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_project_live_ambient_voids_the_whole_triad_on_a_non_finite_member(
    member: str, bad: float
) -> None:
    """#752: a malformed MEASURED value reads as an absent reading, like the stamp.

    #745 guarded the reading's identity stamp; the values themselves went
    through unchanged, so a ``NaN`` room temperature reached ``RoastTelemetry``,
    the c11 doctrine and the corpus column. The failure is quiet rather than
    loud — ``NaN`` compares ``False`` against ``threshold_c`` in BOTH
    directions, so the model is seated in whichever fan regime the comparison
    falls through to.

    The unit under test is the **triad**, not the member: all three values are
    one poll of one device published under one stamp, so a member that came back
    unrepresentable is evidence the reading is malformed rather than that one
    channel is. Each member is driven independently here to prove the whole
    triad is voided whichever one is bad — including ``pressure_hpa``, which no
    advisor path reads but which lands in the same corpus row.
    """
    status = _ambient_status_with(**{member: bad})
    # Only the named member is malformed: the other two must still be present,
    # or the assertion below would pass for the wrong reason.
    intact = [
        getattr(status, name)
        for name in ("temperature_c", "humidity_percent", "pressure_hpa")
        if name != member
    ]
    assert all(value is not None for value in intact)
    assert status.status == "ok" and status.ambient_running
    assert status.last_reading_monotonic_seconds is not None

    assert project_live_ambient(status) == (None, None, None)
    # And the recordable predicate stays a pure narrowing of it (#745).
    assert project_recordable_ambient(status) == (None, None, None)


def test_project_live_ambient_keeps_finite_zeroes_and_the_wholly_absent_triad() -> None:
    """#752: the guard rejects MALFORMED, never merely zero or wholly absent.

    ``0.0`` is a real reading (0 °C, 0 %RH) that ``math.isfinite`` accepts — the
    same distinction :func:`ambient_reading_token` already draws for a ``0.0``
    stamp. An all-``None`` triad is a live runtime that has not read yet, which
    is absent rather than incomplete.

    Note the all-``None`` half documents intent rather than guarding a
    reachable regression: that triad IS ``(None, None, None)``, so the
    completeness clause returns the same value whether or not its ``any(present)``
    conjunct is there (safety-reviewer finding 2 on the fold commit — the
    conjunct is kept because it states what the clause is FOR, not because
    dropping it would change behaviour). The ``0.0`` half is load-bearing.
    """
    zeroed = _ambient_status_with(temperature_c=0.0, humidity_percent=0.0)
    assert project_live_ambient(zeroed) == (0.0, 0.0, 1008.56)

    not_read_yet = _ambient_status_with(
        temperature_c=None, humidity_percent=None, pressure_hpa=None
    )
    assert project_live_ambient(not_read_yet) == (None, None, None)


@pytest.mark.parametrize("absent", ["temperature_c", "humidity_percent", "pressure_hpa"])
def test_project_live_ambient_voids_a_partially_populated_triad(absent: str) -> None:
    """#752 / #758(b), post-open Codex P2: a MIXED triad is malformed too.

    An earlier revision of this PR forwarded a partial triad and deferred this
    case, on the grounds that some ambient probe might legitimately report fewer
    than three members. It cannot: the development dependency group pins
    ``coffee-roaster-mcp==0.2.1``,
    whose ``build_configured_ambient_reader`` supports exactly one mode, whose
    ``YoctoMeteoAmbientReader.read`` raises for the WHOLE read if any one sensor
    fails, whose ``AmbientReading`` declares all three members as required
    ``float``, and whose ``AmbientRuntimeSnapshot`` nulls the triad together.

    So a mixed present/absent triad can only be the serialisation artifact on
    the live transport — pydantic nulling a **non-finite** member during
    ``structuredContent`` serialisation, before this function ever sees it (see
    ``test_which_mcp_transport_path_preserves_a_non_finite_ambient_member``).
    Without this clause the finiteness guard is a no-op on the live path, which
    is precisely the reading it exists to void.
    """
    status = _ambient_status_with(**{absent: None})
    intact = [
        getattr(status, name)
        for name in ("temperature_c", "humidity_percent", "pressure_hpa")
        if name != absent
    ]
    assert all(value is not None for value in intact), "only the named member is absent"
    assert status.status == "ok" and status.ambient_running

    assert project_live_ambient(status) == (None, None, None)
    assert project_recordable_ambient(status) == (None, None, None)


def test_project_session_state_declines_a_non_finite_ambient_reading() -> None:
    """#752 end-to-end on the telemetry projection: a malformed reading arrives
    at the controller as an ABSENT one, age and all.

    The age going with it matters as much as the triad: the doctrine's range
    check is what declines the reading, and it declines on an unknown age. This
    is the #498-safe direction — the absent branch can only leave the graduated
    fan regime, never enter it.
    """
    state = RoastSessionState.model_validate(
        _state_payload(
            100.0,
            ambient_status={
                **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[dict-item]
                "temperature_c": float("inf"),
            },
        )
    )
    telemetry = project_session_state(state, age_seconds=0.0, ambient_age_seconds=1.0)
    assert telemetry is not None
    assert telemetry.ambient_temp_c is None
    assert telemetry.ambient_humidity_pct is None
    assert telemetry.ambient_pressure_hpa is None
    assert telemetry.ambient_age_seconds is None


@pytest.mark.asyncio
async def test_adapter_ambient_age_is_unknown_for_a_non_finite_reading() -> None:
    """#752: a malformed reading reaches the controller with NO age to reason on.

    Deliberately an assertion about the PROJECTION, not the tracker: the tracker
    keeps its clock running against a live-but-malformed reading on purpose (see
    ``test_a_malformed_ambient_tick_does_not_relaunder_a_wedged_reading_as_fresh``,
    which is where that behaviour is pinned), and
    :func:`project_session_state` is what nulls the age alongside the triad. The
    controller fails closed on an unknown age, so this is the assertion that
    matters at the seam: two reads a second apart both arrive age-unknown,
    exactly as they do for a probe that has never reported.

    An earlier revision claimed this test proved the *tracker* declined the
    reading. It never could: the age is doubly determined here, and a tracker
    mutation leaves it green (safety-reviewer finding 4, folded pre-open).
    """
    clock = _StepClock()
    nan_reading = {
        **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[dict-item]
        "temperature_c": float("nan"),
    }
    adapter = RoasterControlAdapter(
        RoasterMCPClient(
            _SequenceCaller(
                [
                    _state_payload(100.0, ambient_status=nan_reading),
                    _state_payload(101.0, ambient_status=nan_reading),
                ]
            )
        ),
        clock=clock,
    )
    first = await adapter.read_telemetry()
    clock.now = 1.0
    second = await adapter.read_telemetry()

    assert first is not None and first.ambient_age_seconds is None
    assert second is not None and second.ambient_age_seconds is None


@pytest.mark.parametrize(
    "bad_member",
    [
        pytest.param({"temperature_c": float("nan")}, id="non-finite"),
        pytest.param({"humidity_percent": None}, id="incomplete"),
    ],
)
@pytest.mark.asyncio
async def test_a_malformed_ambient_tick_does_not_relaunder_a_wedged_reading_as_fresh(
    bad_member: dict[str, object],
) -> None:
    """#752, the local Codex pass: declining must not RESET the freshness clock.

    The trap the obvious implementation walks into. If the freshness tracker
    keyed on the projection's whole gate, a single malformed tick would clear
    its token — and the very next tick, carrying a well-formed reading but the
    SAME unchanged stamp, would be re-based to ``0.0`` and read as brand new. A
    reading the doctrine had already declined as too old would be handed back
    inside the bound, able to re-enter the graduated fan regime: exactly the
    laundering of a frozen reading that #732/#741/#745 exist to prevent, and
    the #498 direction the doctrine must never take on stale data.

    So the tracker keys on LIVENESS (:func:`ambient_reading_is_live`) while the
    projection applies liveness AND usability. The stamp is deliberately
    IDENTICAL in all three reads — the running-but-not-polled freeze path, the
    one ``ambient_running`` cannot catch — so a tracker that reset would report
    ``0.0`` on the third read and prove nothing if the stamp changed.

    **Parametrised over BOTH malformed shapes**, which is what keeps this
    invariant pinned where it matters: the non-finite shape only occurs on the
    text transport, while the *incomplete* shape is the one the live
    ``structuredContent`` path produces. With the non-finite case alone,
    relocating the completeness clause into :func:`ambient_reading_is_live`
    leaves ``project_live_ambient`` behaviourally identical, passes the entire
    suite, and silently re-opens the laundering this test exists to prevent
    (safety-reviewer finding 1 on the fold commit, verified as a real kill).
    """
    clock = _StepClock()
    ok_ambient = dict(SESSION_STATE_PAYLOAD["ambient_status"])  # type: ignore[call-overload]
    malformed = {**ok_ambient, **bad_member}
    adapter = RoasterControlAdapter(
        RoasterMCPClient(
            _SequenceCaller(
                [
                    _state_payload(100.0),
                    _state_payload(101.0, ambient_status=malformed),
                    _state_payload(102.0),
                ]
            )
        ),
        clock=clock,
    )

    first = await adapter.read_telemetry()
    clock.now = 45.0
    bad = await adapter.read_telemetry()
    clock.now = 90.0
    recovered = await adapter.read_telemetry()

    assert first is not None and first.ambient_age_seconds == 0.0
    # The malformed tick itself is declined outright, age and all.
    assert bad is not None and bad.ambient_temp_c is None
    assert bad.ambient_age_seconds is None
    # And the reading that comes back is the SAME one, aged from first sight —
    # not a fresh 0.0.
    assert recovered is not None and recovered.ambient_temp_c == 28.49
    assert recovered.ambient_age_seconds == 90.0


def test_which_mcp_transport_path_preserves_a_non_finite_ambient_member() -> None:
    """#752, the local Codex pass: pin WHERE the guard is load-bearing.

    The guard reads a pydantic-validated ``AmbientStatus``, so what reaches it
    depends on how the child's reply crossed the wire — and the two paths
    :func:`parse_tool_result` supports disagree. Asserted against a real
    ``CallToolResult`` round-trip rather than a dict fake, because a dict fake
    cannot show the disagreement at all.

    * ``structuredContent`` is serialised by pydantic, which nulls non-finite
      floats. The value is already ``None`` before the guard sees it, so the
      triad arrives partially populated rather than malformed and the guard is
      a no-op on that path — which is the LIVE path today, since the child's
      ``get_roast_state`` is a FastMCP tool returning a dataclass.
    * The text content block is parsed with :func:`json.loads`, whose default
      ``parse_constant`` accepts the bare ``Infinity``/``NaN`` tokens. The value
      arrives non-finite, and this is the path the guard actually catches.

    Both halves are pinned so a future MCP or pydantic change that flips either
    one reddens here rather than silently turning the guard into dead code (or,
    worse, silently re-opening the malformed path).
    """
    mcp_types = pytest.importorskip("mcp.types")
    ambient = {
        **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[call-overload]
        "humidity_percent": float("inf"),
    }
    body = {"ambient_status": ambient}
    text_block = mcp_types.TextContent(type="text", text=json.dumps(body))

    structured = mcp_types.CallToolResult.model_validate_json(
        mcp_types.CallToolResult(content=[text_block], structuredContent=body).model_dump_json()
    )
    text_only = mcp_types.CallToolResult.model_validate_json(
        mcp_types.CallToolResult(content=[text_block]).model_dump_json()
    )

    via_structured = cast("dict[str, object]", parse_tool_result(structured))
    laundered = AmbientStatus.model_validate(via_structured["ambient_status"])
    assert laundered.humidity_percent is None  # nulled by the transport, not by us
    # The finiteness clause cannot see it — the COMPLETENESS clause is what
    # voids this reading, which is why the guard is not a live-path no-op.
    assert project_live_ambient(laundered) == (None, None, None)

    via_text = cast("dict[str, object]", parse_tool_result(text_only))
    malformed = AmbientStatus.model_validate(via_text["ambient_status"])
    assert malformed.humidity_percent == float("inf")  # survives the wire intact
    assert project_live_ambient(malformed) == (None, None, None)


def test_ambient_reading_is_live_asks_only_the_runtime_question() -> None:
    """#752: liveness is a property of the RUNTIME, usability of the PAYLOAD.

    Split out because the freshness tracker keys on liveness alone while
    :func:`project_live_ambient` applies both halves — if this predicate ever
    grew a value clause, a malformed tick would start resetting the freshness
    clock again and could re-launder a wedged reading as fresh.
    """
    assert ambient_reading_is_live(_ambient_status_with()) is True
    # A malformed VALUE says nothing about whether the runtime is alive.
    assert ambient_reading_is_live(_ambient_status_with(temperature_c=float("nan"))) is True
    # A stopped or non-ok runtime is not live, whatever it preserved.
    assert ambient_reading_is_live(_ambient_status_with(ambient_running=False)) is False
    # BOTH non-"ok" members of AmbientRuntimeStatus, and note the helper leaves
    # ambient_running True — so the status half is genuinely what is under test.
    # Every other test in this file pairs "disabled" with ambient_running=False,
    # which cannot distinguish `== "ok"` from `!= "unavailable"`: a real
    # surviving mutation (safety-reviewer finding 3, second pass, folded
    # pre-open).
    assert ambient_reading_is_live(_ambient_status_with(status="unavailable")) is False
    assert ambient_reading_is_live(_ambient_status_with(status="disabled")) is False


_MALFORMED_AMBIENT_CASES = (
    ("infinite member", _ambient_status_with(temperature_c=float("inf")), True),
    ("nan member", _ambient_status_with(humidity_percent=float("nan")), True),
    ("partial triad", _ambient_status_with(pressure_hpa=None), True),
    (
        "nan stamp",
        _ambient_status_with(last_reading_monotonic_seconds=float("nan")),
        True,
    ),
    ("triad without stamp", _ambient_status_with(last_reading_monotonic_seconds=None), True),
    (
        "stamp without triad",
        _ambient_status_with(temperature_c=None, humidity_percent=None, pressure_hpa=None),
        True,
    ),
    ("healthy", _ambient_status_with(), False),
    (
        "live never sampled",
        _ambient_status_with(
            temperature_c=None,
            humidity_percent=None,
            pressure_hpa=None,
            last_reading_monotonic_seconds=None,
        ),
        False,
    ),
    ("stopped with frozen reading", _ambient_status_with(ambient_running=False), False),
    ("unavailable with preserved reading", _ambient_status_with(status="unavailable"), False),
    ("disabled with preserved reading", _ambient_status_with(status="disabled"), False),
)


@pytest.mark.parametrize(
    ("_description", "status", "expected"),
    _MALFORMED_AMBIENT_CASES,
    ids=[case[0] for case in _MALFORMED_AMBIENT_CASES],
)
def test_ambient_reading_is_malformed_only_for_a_live_unusable_reading(
    _description: str, status: AmbientStatus, expected: bool
) -> None:
    """#758: malformed means live, published, and voided; absence stays quiet."""
    assert ambient_reading_is_malformed(status) is expected


@pytest.mark.parametrize(
    ("_description", "status"),
    [
        (description, status)
        for description, status, expected in _MALFORMED_AMBIENT_CASES
        if expected
    ],
    ids=[case[0] for case in _MALFORMED_AMBIENT_CASES if case[2]],
)
def test_malformed_implies_recordable_voids(_description: str, status: AmbientStatus) -> None:
    """#758: the diagnostic predicate never disagrees with recordability."""
    assert ambient_reading_is_malformed(status) is True
    assert project_recordable_ambient(status) == (None, None, None)


def test_project_live_ambient_non_ok_status_is_none() -> None:
    """#464 (D86): disabled/unavailable ambient degrades to an all-None triad,
    mirroring the MCP's own fail-soft contract (#342, D85) — never a fault."""
    disabled_payload = _state_payload(
        100.0,
        ambient_status={
            "mode": "disabled",
            "status": "disabled",
            "reason": "Ambient sensing is disabled by configuration.",
            "ambient_running": False,
        },
    )
    disabled = RoastSessionState.model_validate(disabled_payload)
    assert project_live_ambient(disabled.ambient_status) == (None, None, None)

    unavailable_payload = _state_payload(
        100.0,
        ambient_status={
            "mode": "yoctopuce",
            "status": "unavailable",
            "reason": "Yoctopuce probe not detected.",
            "ambient_running": False,
        },
    )
    unavailable = RoastSessionState.model_validate(unavailable_payload)
    assert project_live_ambient(unavailable.ambient_status) == (None, None, None)


def test_project_session_state_carries_live_ambient_when_ok() -> None:
    """#464 (D86): the telemetry projection rides the live ambient triad
    alongside mic_status, mirroring the same precedent (#197)."""
    state = RoastSessionState.model_validate(SESSION_STATE_PAYLOAD)
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.ambient_temp_c == 28.49
    assert telemetry.ambient_humidity_pct == 38.6
    assert telemetry.ambient_pressure_hpa == 1008.56


def test_project_session_state_ambient_none_when_disabled() -> None:
    """#464 (D86): a disabled/unavailable ambient config projects to None on
    RoastTelemetry — fail-soft, never a crash or a fault."""
    payload = _state_payload(
        100.0,
        ambient_status={
            "mode": "disabled",
            "status": "disabled",
            "reason": "Ambient sensing is disabled by configuration.",
            "ambient_running": False,
        },
    )
    state = RoastSessionState.model_validate(payload)
    telemetry = project_session_state(state, age_seconds=0.0)
    assert telemetry is not None
    assert telemetry.ambient_temp_c is None
    assert telemetry.ambient_humidity_pct is None
    assert telemetry.ambient_pressure_hpa is None


def test_project_live_ambient_none_when_the_runtime_has_stopped() -> None:
    """#732: ``status == "ok"`` alone does NOT mean the reading is live.

    The MCP's ``AmbientSessionRuntime._stop_locked`` drops its reader
    (``ambient_running`` -> ``False``) while deliberately leaving ``status`` at
    ``"ok"`` and preserving the last reading — and ``poll``'s
    ``self._reader is None`` early return then means that reading can never
    change again. The old status-only gate forwarded that frozen room
    temperature for the rest of the roast, indistinguishable from a fresh one.

    Bounded while ambient was observability-only; not bounded once c11 (#709)
    selects a fan regime on it."""
    payload = _state_payload(
        100.0,
        ambient_status={
            "mode": "yoctopuce",
            "status": "ok",
            "reason": "Ambient sensing stopped: session ended.",
            "ambient_running": False,
            "temperature_c": 23.1,
            "humidity_percent": 35.0,
            "pressure_hpa": 1011.0,
            "last_reading_monotonic_seconds": 1200.0,
        },
    )
    state = RoastSessionState.model_validate(payload)

    assert project_live_ambient(state.ambient_status) == (None, None, None)

    telemetry = project_session_state(state, age_seconds=0.0, ambient_age_seconds=1.0)
    assert telemetry is not None
    assert telemetry.ambient_temp_c is None
    # The age goes with the reading: no reading, no age to report.
    assert telemetry.ambient_age_seconds is None


@pytest.mark.asyncio
async def test_adapter_ambient_age_grows_while_the_reading_does_not_change() -> None:
    """#732: the adapter derives ambient freshness the same way it already
    derives ``age_seconds`` — and for the same reason.

    The MCP's ``last_reading_monotonic_seconds`` is an absolute stamp from
    ANOTHER PROCESS, so it is compared for CHANGE only and never subtracted
    from anything; the elapsed time is measured in the agent's own clock. Three
    reads: the first observes a reading, the second sees the same stamp (the
    probe has not refreshed — age grows), the third sees a new stamp (age
    resets)."""
    clock = _StepClock()
    unchanged = _state_payload(101.0)
    refreshed = _state_payload(
        102.0,
        ambient_status={
            **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[dict-item]
            "temperature_c": 24.0,
            "last_reading_monotonic_seconds": 1230.0,
        },
    )
    adapter = RoasterControlAdapter(
        RoasterMCPClient(_SequenceCaller([_state_payload(100.0), unchanged, refreshed])),
        clock=clock,
    )

    first = await adapter.read_telemetry()
    clock.now = 1.0
    second = await adapter.read_telemetry()
    clock.now = 2.0
    third = await adapter.read_telemetry()

    assert first is not None and first.ambient_age_seconds == 0.0
    # Same reading on the second read: it has now been current for one step.
    assert second is not None and second.ambient_age_seconds == 1.0
    # A genuinely new reading resets the age, and carries the new value.
    assert third is not None and third.ambient_age_seconds == 0.0
    assert third.ambient_temp_c == 24.0


@pytest.mark.asyncio
async def test_adapter_ambient_age_is_unknown_for_a_nan_reading_stamp() -> None:
    """#745b: a NaN stamp must not read as a permanently-fresh reading.

    The stamp is an opaque IDENTITY token compared with ``!=``, and NaN is
    unequal to itself under IEEE-754 — so an unguarded token makes every tick
    look like a brand-new reading: the age is re-based to ``now`` each tick and
    never leaves 0.0. The controller's range check is written to fail closed on
    a NaN *age*, but it never sees one; a frozen value stays "fresh" forever,
    which is the single thing the freshness clock exists to prevent.

    Rejecting the stamp makes it read as "no reading", so the age is ``None``
    (age-unknown) and the controller declines — ``c11`` takes its absent-ambient
    path, the #498-safe direction.

    Two reads with the SAME NaN stamp: an unguarded token would report 0.0 twice
    (each read looking new); a token-with-guard reports unknown twice.
    """
    clock = _StepClock()
    nan_stamp = {
        **dict(SESSION_STATE_PAYLOAD["ambient_status"]),  # type: ignore[dict-item]
        "last_reading_monotonic_seconds": float("nan"),
    }
    adapter = RoasterControlAdapter(
        RoasterMCPClient(
            _SequenceCaller(
                [
                    _state_payload(100.0, ambient_status=nan_stamp),
                    _state_payload(101.0, ambient_status=nan_stamp),
                ]
            )
        ),
        clock=clock,
    )

    first = await adapter.read_telemetry()
    clock.now = 1.0
    second = await adapter.read_telemetry()

    assert first is not None and first.ambient_age_seconds is None
    assert second is not None and second.ambient_age_seconds is None


def test_ambient_reading_token_rejects_non_finite_stamps() -> None:
    """#745b at the boundary every consumer goes through.

    NaN is the one that defeats the equality mechanism; ``±inf`` compares equal
    to itself and so would not, but a non-finite stamp is malformed either way
    and there is no reason to carry one. A finite stamp — including ``0.0``,
    which must not be confused with absent — passes through unchanged.
    """

    assert (
        ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=float("nan")))
        is None
    )
    assert (
        ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=float("inf")))
        is None
    )
    assert (
        ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=float("-inf")))
        is None
    )
    assert ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=None)) is None
    # 0.0 is a legitimate stamp and must not be confused with absent.
    assert ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=0.0)) == 0.0
    assert (
        ambient_reading_token(_ambient_status_with(last_reading_monotonic_seconds=1230.0)) == 1230.0
    )


@pytest.mark.asyncio
async def test_adapter_ambient_age_resets_on_a_new_session() -> None:
    """#732, post-open Codex P2: the ambient tracker is per-SESSION state.

    ``start_session`` resets the telemetry-age trackers; the ambient ones were
    added beside them and initially were not. That leaks across back-to-back
    roasts through one adapter, and the MCP makes the leak reachable rather
    than theoretical: its stop path deliberately PRESERVES the last reading and
    its stamp, and a stop/start pair need not have an intervening telemetry
    read. So the new session's first state can carry the previous roast's
    token — which either ages the new run's first reading from the old run's
    clock (passing a stale reading as fresh) or declines it at once and burns
    the new run's one-shot decline warning on a phantom.

    The stamp is deliberately IDENTICAL either side of the restart; a test that
    changed it would pass without the reset and prove nothing."""
    clock = _StepClock()

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        # The restart itself goes through the real ``start_roast_session`` path,
        # so the reset under test is exercised where it actually lives.
        return CANNED[tool] if tool == "start_roast_session" else _state_payload(100.0)

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool), clock=clock)

    first = await adapter.read_telemetry()
    assert first is not None and first.ambient_age_seconds == 0.0

    # Time passes within the first roast, so a leaked tracker would report it.
    clock.now = 300.0
    await adapter.start_session()
    after_restart = await adapter.read_telemetry()

    assert after_restart is not None
    assert after_restart.ambient_temp_c == 28.49
    assert after_restart.ambient_age_seconds == 0.0


@pytest.mark.asyncio
async def test_adapter_ambient_age_resets_across_an_outage_on_the_same_reading() -> None:
    """#732: freshness is tracked for the reading the projection FORWARDS, not
    for whatever stamp the status carries.

    The sharp case is the stopped runtime, because ``_stop_locked`` PRESERVES
    the last reading: the MCP reports the same ``last_reading_monotonic_seconds``
    right through the outage. A tracker keyed on the stamp alone would keep
    ageing a reading nothing consumes, and on resume would hand back an age
    measured from before the outage — so a probe reporting a perfectly good
    reading would be declined by the controller's bound for as long as the gap
    lasted. Keyed on the forwarded reading, the outage resets it.

    The stamp is deliberately IDENTICAL in all three reads; a test that changed
    it would pass without the reset and prove nothing."""
    clock = _StepClock()
    running = dict(SESSION_STATE_PAYLOAD["ambient_status"])  # type: ignore[call-overload]
    stopped = _state_payload(
        101.0,
        ambient_status={
            **running,
            "ambient_running": False,
            "reason": "Ambient sensing stopped: session ended.",
        },
    )
    adapter = RoasterControlAdapter(
        RoasterMCPClient(_SequenceCaller([_state_payload(100.0), stopped, _state_payload(102.0)])),
        clock=clock,
    )

    await adapter.read_telemetry()
    clock.now = 45.0
    outage = await adapter.read_telemetry()
    clock.now = 90.0
    back = await adapter.read_telemetry()

    assert outage is not None and outage.ambient_temp_c is None
    assert outage.ambient_age_seconds is None
    assert back is not None and back.ambient_temp_c == 28.49
    assert back.ambient_age_seconds == 0.0


@pytest.mark.asyncio
async def test_adapter_age_resets_on_advance_grows_on_stall() -> None:
    """The stale-telemetry safety fault depends on a real age: it stays ~0 while
    the session clock advances and grows once it stalls."""
    clock = _StepClock()
    caller = _SequenceCaller([_state_payload(100.0), _state_payload(101.0), _state_payload(101.0)])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller), clock=clock)

    first = await adapter.read_telemetry()
    assert first is not None and first.age_seconds == 0.0

    clock.now = 5.0
    second = await adapter.read_telemetry()  # elapsed advanced 100→101 → fresh
    assert second is not None and second.age_seconds == 0.0

    clock.now = 8.0
    third = await adapter.read_telemetry()  # elapsed stalled at 101 → ages
    assert third is not None and third.age_seconds == 3.0
    assert adapter.last_state is not None
    assert adapter.last_state.development_percent == 3.6


@pytest.mark.asyncio
async def test_adapter_set_targets_writes_heat_then_fan() -> None:
    caller = _SequenceCaller([CANNED["set_heat"], CANNED["set_fan"]])  # type: ignore[list-item]
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))
    await adapter.set_targets(heat_percent=55, fan_percent=45)
    assert caller.calls == [
        ("set_heat", {"heat_level_percent": 55}),
        ("set_fan", {"fan_level_percent": 45}),
    ]


@pytest.mark.asyncio
async def test_adapter_projects_fault_acknowledgement_state_for_exact_session() -> None:
    """The fault-ack capability reads the caller-bound session and hides MCP types."""
    session_id = "fault-session"
    state = {
        **SESSION_STATE_PAYLOAD,
        "session_id": session_id,
        "phase": "fault",
        "active": False,
        "heat_level_percent": 0,
        "fan_level_percent": 0,
        "cooling_on": True,
        "device_state": {
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
            "connected": True,
            "heat_level_percent": 0,
            "fan_level_percent": 0,
            "cooling_on": True,
        },
    }
    stop_result = {
        **EVENT_RESULT_PAYLOAD,
        "session_id": session_id,
        "phase": "fault",
        "event": {
            "kind": "cooling_stopped",
            "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
            "monotonic_seconds": 1228.9,
            "payload": {
                "recovery_after_fault": True,
                "heat_level_percent": 0,
                "fan_level_percent": 0,
                "cooling_on": False,
            },
        },
    }
    caller = _SequenceCaller([state, state, stop_result])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    await adapter.read_telemetry()
    assert adapter.latest_fault_session_id == session_id
    proof = await adapter.read_fault_acknowledgement_state(session_id)
    stopped = await adapter.stop_cooling_for_fault_acknowledgement(session_id)

    assert proof.session_id == session_id
    assert proof.mcp_phase == "fault"
    assert proof.active is False
    assert proof.device_connected is True
    assert proof.heat_level_percent == 0
    assert proof.fan_level_percent == 0
    assert proof.cooling_on is True
    assert stopped.session_id == session_id
    assert stopped.event_kind == "cooling_stopped"
    assert caller.calls == [
        ("get_roast_state", {}),
        ("get_roast_state", {}),
        ("stop_cooling", {"expected_session_id": session_id}),
    ]


@pytest.mark.asyncio
async def test_fault_acknowledgement_rejects_latest_session_change_before_stop() -> None:
    """An unscoped latest-state read cannot validate a historical fault session."""
    expected = {
        **SESSION_STATE_PAYLOAD,
        "session_id": "fault-a",
        "phase": "fault",
        "active": False,
        "heat_level_percent": 0,
        "fan_level_percent": 100,
        "cooling_on": True,
        "device_state": {
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
            "connected": True,
            "heat_level_percent": 0,
            "fan_level_percent": 100,
            "cooling_on": True,
        },
    }
    latest_other = {**expected, "session_id": "fault-b"}
    caller = _SequenceCaller([expected, latest_other])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    await adapter.read_telemetry()
    with pytest.raises(ValueError, match="does not match latest state"):
        await adapter.read_fault_acknowledgement_state("fault-a")

    assert caller.calls == [("get_roast_state", {}), ("get_roast_state", {})]
    assert all(tool != "stop_cooling" for tool, _ in caller.calls)


@pytest.mark.asyncio
async def test_fault_acknowledgement_rejects_malformed_or_disagreeing_controls() -> None:
    """The adapter fails closed before a fault acknowledgement sees bad state."""
    malformed = {**SESSION_STATE_PAYLOAD, "phase": "fault", "active": "false"}
    client = RoasterMCPClient(_SequenceCaller([malformed]))
    # The ordinary mirror remains intentionally tolerant: cold
    # characterisation projects its own raw strict evidence after this parse.
    assert (await client.get_roast_state()).active is False

    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([malformed])))
    with pytest.raises(ValueError, match="fault control MCP evidence is malformed"):
        await adapter.read_fault_acknowledgement_state(
            cast("str", SESSION_STATE_PAYLOAD["session_id"])
        )

    disagreeing = {
        **SESSION_STATE_PAYLOAD,
        "phase": "fault",
        "device_state": {
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
            "heat_level_percent": 0,
        },
    }
    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([disagreeing])))
    with pytest.raises(ValueError, match="controls disagree"):
        await adapter.read_fault_acknowledgement_state(
            cast("str", SESSION_STATE_PAYLOAD["session_id"])
        )

    no_device = {**_fault_control_state_payload("fault-session"), "device_state": None}
    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([no_device])))
    with pytest.raises(ValueError, match="has no device state"):
        await adapter.read_fault_acknowledgement_state("fault-session")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected_session_id", "case", "error"),
    [
        (
            "expected-session",
            "different_session",
            "does not match a fault state",
        ),
        (
            "fault-session",
            "disconnected",
            "no connected device",
        ),
        (
            "fault-session",
            "fan_disagrees",
            "controls disagree",
        ),
    ],
)
async def test_fault_control_state_rejects_unusable_terminal_readback(
    expected_session_id: str,
    case: str,
    error: str,
) -> None:
    """Terminal fault control rejects mismatched, disconnected, and inconsistent reads."""
    state = _fault_control_state_payload("fault-session")
    device = cast("dict[str, object]", state["device_state"])
    if case == "different_session":
        state["session_id"] = "different-session"
    elif case == "disconnected":
        device["connected"] = False
    else:
        assert case == "fan_disagrees"
        device["fan_level_percent"] = 0
    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([state])))

    with pytest.raises(ValueError, match=error):
        await adapter.read_fault_control_state(expected_session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "error"),
    [
        (
            "no_device",
            "latest terminal fault control state is unavailable",
        ),
        (
            "disconnected",
            "latest terminal fault control state is unavailable",
        ),
        (
            "heat_disagrees",
            "latest terminal fault control controls disagree",
        ),
    ],
)
async def test_latest_fault_control_state_rejects_unusable_readback(case: str, error: str) -> None:
    """The unscoped terminal proof also refuses absent, disconnected, or divergent state."""
    state = _fault_control_state_payload("fault-session")
    if case == "no_device":
        state["device_state"] = None
    else:
        device = cast("dict[str, object]", state["device_state"])
        if case == "disconnected":
            device["connected"] = False
        else:
            assert case == "heat_disagrees"
            device["heat_level_percent"] = 100
    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([state])))

    with pytest.raises(ValueError, match=error):
        await adapter.read_latest_fault_control_state()


@pytest.mark.asyncio
async def test_latest_fault_control_state_projects_a_valid_unscoped_proof() -> None:
    """A valid latest-state proof keeps the exact state values for the lease owner."""
    state = _fault_control_state_payload("fault-session")
    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([state])))

    proof = await adapter.read_latest_fault_control_state()

    assert proof.session_id == "fault-session"
    assert proof.mcp_phase == "fault"
    assert proof.device_connected is True
    assert proof.heat_level_percent == 0
    assert proof.fan_level_percent == 100
    assert proof.cooling_on is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("active",), "false"),
        (("heat_level_percent",), "0"),
        (("fan_level_percent",), 0.0),
        (("cooling_on",), 0),
        (("device_state", "connected"), "true"),
        (("device_state", "heat_level_percent"), "0"),
        (("device_state", "fan_level_percent"), 0.0),
        (("device_state", "cooling_on"), 0),
    ],
)
async def test_fault_control_readback_rejects_coercible_shared_mirror_values(
    path: tuple[str, ...], value: object
) -> None:
    """The fault boundary proves raw types instead of shared-mirror coercions."""
    state = _fault_control_state_payload("fault-session")
    destination: dict[str, object] = state
    for key in path[:-1]:
        destination = cast("dict[str, object]", destination[key])
    destination[path[-1]] = value

    # The regular MCP reader intentionally remains compatible with these raw
    # MCP values.  Fault-control proof must still decline every one.
    regular = await RoasterMCPClient(_SequenceCaller([state])).get_roast_state("fault-session")
    assert regular.session_id == "fault-session"

    adapter = RoasterControlAdapter(RoasterMCPClient(_SequenceCaller([state])))
    with pytest.raises(ValueError, match="fault control MCP evidence is malformed"):
        await adapter.read_fault_control_state("fault-session")


@pytest.mark.asyncio
async def test_fault_acknowledgement_rejects_malformed_stop_result() -> None:
    """The adapter rejects incomplete cooling-stop proof fields before the runner."""
    malformed_stop = {
        **EVENT_RESULT_PAYLOAD,
        "phase": "fault",
        "event": {
            "kind": "cooling_stopped",
            "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
            "monotonic_seconds": 1228.9,
            "payload": {"recovery_after_fault": True},
        },
    }
    adapter = RoasterControlAdapter(
        RoasterMCPClient(
            _SequenceCaller([{**SESSION_STATE_PAYLOAD, "phase": "fault"}, malformed_stop])
        )
    )
    await adapter.read_telemetry()

    with pytest.raises(ValueError, match="cooling stop result is malformed"):
        await adapter.stop_cooling_for_fault_acknowledgement("fault-session")


def _fault_control_state_payload(session_id: str) -> dict[str, object]:
    """Build one connected, exact-session fault readback payload for adapter tests."""
    return {
        **SESSION_STATE_PAYLOAD,
        "session_id": session_id,
        "phase": "fault",
        "active": False,
        "heat_level_percent": 0,
        "fan_level_percent": 100,
        "cooling_on": True,
        "device_state": {
            **cast("dict[str, object]", SESSION_STATE_PAYLOAD["device_state"]),
            "connected": True,
            "heat_level_percent": 0,
            "fan_level_percent": 100,
            "cooling_on": True,
        },
    }


def _fault_control_result_payload(
    session_id: str, event_kind: str, *, emergency_stop: bool = False
) -> dict[str, object]:
    """Build one typed terminal-control result payload with an arbitrary event kind."""
    payload: dict[str, object] = {}
    if emergency_stop:
        payload["driver_safety_method_called"] = True
    return {
        **EVENT_RESULT_PAYLOAD,
        "session_id": session_id,
        "phase": "fault",
        "event": {
            "kind": event_kind,
            "recorded_at_utc": "2026-06-07T12:19:00.000000+00:00",
            "monotonic_seconds": 1228.9,
            "payload": payload,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "tool", "event_kind"),
    [
        (OperatorAction.EMERGENCY_STOP, "emergency_stop", "fault"),
        (OperatorAction.START_COOLING, "start_cooling", "cooling_started"),
        (OperatorAction.STOP_COOLING, "stop_cooling", "cooling_stopped"),
        (OperatorAction.DROP_BEANS, "drop_beans", "beans_dropped"),
    ],
)
async def test_write_fault_control_accepts_the_exact_command_event_kind(
    action: OperatorAction, tool: str, event_kind: str
) -> None:
    """Terminal commands require their matching MCP event before accepting fresh state."""
    session_id = "fault-session"
    result = _fault_control_result_payload(
        session_id, event_kind, emergency_stop=action is OperatorAction.EMERGENCY_STOP
    )
    readback = _fault_control_state_payload(session_id)
    caller = _SequenceCaller([result, readback])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    await adapter.write_fault_control(action, expected_session_id=session_id)
    state = await adapter.read_fault_control_state(session_id)

    assert state.session_id == session_id
    assert caller.calls == [
        (tool, {"reason": "terminal fault control", "expected_session_id": session_id})
        if action is OperatorAction.EMERGENCY_STOP
        else (tool, {"expected_session_id": session_id}),
        ("get_roast_state", {"session_id": session_id}),
    ]


@pytest.mark.asyncio
async def test_write_fault_control_rejects_non_terminal_action_without_a_mcp_write() -> None:
    """Only the explicitly mapped terminal actions can reach the MCP boundary."""
    caller = _SequenceCaller([])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    with pytest.raises(ValueError, match="unsupported terminal fault action"):
        await adapter.write_fault_control(
            OperatorAction.ACKNOWLEDGE_FAULT, expected_session_id="fault-session"
        )

    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "tool", "expected_event_kind", "wrong_event_kind"),
    [
        (OperatorAction.EMERGENCY_STOP, "emergency_stop", "fault", "cooling_started"),
        (OperatorAction.START_COOLING, "start_cooling", "cooling_started", "fault"),
        (OperatorAction.STOP_COOLING, "stop_cooling", "cooling_stopped", "beans_dropped"),
        (OperatorAction.DROP_BEANS, "drop_beans", "beans_dropped", "cooling_stopped"),
    ],
)
async def test_write_fault_control_rejects_wrong_command_event_kind(
    action: OperatorAction, tool: str, expected_event_kind: str, wrong_event_kind: str
) -> None:
    """A valid-shaped result for another terminal command fails closed."""
    session_id = "fault-session"
    result = _fault_control_result_payload(
        session_id, wrong_event_kind, emergency_stop=action is OperatorAction.EMERGENCY_STOP
    )
    caller = _SequenceCaller([result])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    with pytest.raises(ValueError, match="is unconfirmed"):
        await adapter.write_fault_control(action, expected_session_id=session_id)

    assert expected_event_kind != wrong_event_kind
    assert [call[0] for call in caller.calls] == [tool]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "safety_called,driver_error", [(None, None), (False, None), (True, "driver rejected")]
)
async def test_write_fault_control_rejects_unconfirmed_emergency_stop_driver_evidence(
    safety_called: bool | None, driver_error: str | None
) -> None:
    """Safe-looking fallback controls cannot substitute for driver e-stop evidence."""
    session_id = "fault-session"
    result = _fault_control_result_payload(session_id, "fault", emergency_stop=True)
    payload = cast("dict[str, object]", cast("dict[str, object]", result["event"])["payload"])
    if safety_called is None:
        del payload["driver_safety_method_called"]
    else:
        payload["driver_safety_method_called"] = safety_called
    if driver_error is not None:
        payload["driver_error"] = driver_error
    payload.update(
        {
            "heat_level_percent": 0,
            "fan_level_percent": 100,
            "cooling_on": True,
        }
    )
    caller = _SequenceCaller([result])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    with pytest.raises(ValueError, match="terminal emergency stop is unconfirmed"):
        await adapter.write_fault_control(
            OperatorAction.EMERGENCY_STOP, expected_session_id=session_id
        )

    assert [call[0] for call in caller.calls] == ["emergency_stop"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("session_id",), 7),
        (("event_count",), "3"),
        (("event", "kind"), 7),
        (("event", "recorded_at_utc"), 7),
        (("event", "monotonic_seconds"), "1228.9"),
    ],
)
async def test_write_fault_control_rejects_coercible_command_result_values(
    path: tuple[str, ...], value: object
) -> None:
    """Exact fault commands never accept a shared-event mirror coercion."""
    session_id = "fault-session"
    result = _fault_control_result_payload(session_id, "cooling_started")
    destination: dict[str, object] = result
    for key in path[:-1]:
        destination = cast("dict[str, object]", destination[key])
    destination[path[-1]] = value
    caller = _SequenceCaller([result])
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))

    with pytest.raises(ValueError, match="fault control MCP evidence is malformed"):
        await adapter.write_fault_control(
            OperatorAction.START_COOLING, expected_session_id=session_id
        )

    assert caller.calls == [("start_cooling", {"expected_session_id": session_id})]


@pytest.mark.asyncio
async def test_adapter_read_telemetry_propagates_transport_error() -> None:
    """Transport failures must propagate so the controller's consecutive-failure
    rules see a read fault — never a silent reconnect-and-continue."""

    async def boom(tool: str, arguments: dict[str, object]) -> object:
        raise MCPConnectionError("dead child")

    adapter = RoasterControlAdapter(RoasterMCPClient(boom))
    with pytest.raises(MCPConnectionError):
        await adapter.read_telemetry()


@pytest.mark.asyncio
async def test_adapter_passes_through_all_commands() -> None:
    caller = FakeToolCaller()
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))
    await adapter.start_session()
    await adapter.mark_beans_added()
    await adapter.mark_first_crack()
    drop_applied = await adapter.drop_beans()
    await adapter.start_cooling()
    await adapter.stop_cooling()
    estop_applied = await adapter.emergency_stop(reason="manual")
    result = await adapter.export_roast_log()
    assert [name for name, _ in caller.calls] == [
        "start_roast_session",
        "mark_beans_added",
        "mark_first_crack",
        "drop_beans",
        "start_cooling",
        "stop_cooling",
        "emergency_stop",
        "export_roast_log",
    ]
    assert result.ready is True
    # #507: drop_beans/emergency_stop return the driver's applied state,
    # parsed from the command result's own event payload — not a constant.
    assert drop_applied == AppliedRoasterState(
        heat_level_percent=0, fan_level_percent=100, cooling_on=True
    )
    assert estop_applied == AppliedRoasterState(
        heat_level_percent=0, fan_level_percent=100, cooling_on=True
    )


@pytest.mark.asyncio
async def test_adapter_start_session_clears_cached_state() -> None:
    """A new session must not inherit the previous roast's cached read. A reused
    adapter (back-to-back roasts) would otherwise expose the prior session's
    last_state — e.g. a stale mic icon, or stale raw_state_json/dev%/phase
    persisted for the new run's first tick — until the next read (#200/Codex)."""
    adapter = RoasterControlAdapter(RoasterMCPClient(FakeToolCaller()))
    await adapter.read_telemetry()  # a prior roast leaves cached state
    assert adapter.last_state is not None
    await adapter.start_session()  # the next session must start from a clean cache
    assert adapter.last_state is None


@pytest.mark.asyncio
async def test_adapter_start_session_retains_result_identity_before_first_telemetry() -> None:
    """The successful start result closes the post-start telemetry identity gap."""

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            return _start_result_payload("started-session")
        raise AssertionError(f"unexpected tool: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool))

    await adapter.start_session()

    assert adapter.last_state is None
    assert adapter.latest_fault_session_id == "started-session"


@pytest.mark.asyncio
async def test_adapter_reset_discards_start_result_identity_before_first_telemetry() -> None:
    """The synchronous new-run reset clears a Start result even without telemetry."""

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            return _start_result_payload("prior-start-session")
        raise AssertionError(f"unexpected tool: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool))
    await adapter.start_session()
    assert adapter.latest_fault_session_id == "prior-start-session"

    assert adapter.run_started_session_id == "prior-start-session"

    adapter.reset_session_identity_for_new_run()

    assert adapter.latest_fault_session_id is None
    # #1150: the run's own started session is cleared with it.
    assert adapter.run_started_session_id is None


@pytest.mark.asyncio
async def test_adapter_start_session_clears_prior_identity_while_start_is_in_flight() -> None:
    """A new in-flight start never exposes a prior Start-result identity."""
    start_entered = asyncio.Event()
    allow_start = asyncio.Event()
    start_attempts = 0

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            nonlocal start_attempts
            start_attempts += 1
            if start_attempts == 1:
                return _start_result_payload("prior-start-session")
            start_entered.set()
            await allow_start.wait()
            return _start_result_payload("new-session")
        raise AssertionError(f"unexpected tool: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool))
    await adapter.start_session()
    assert adapter.latest_fault_session_id == "prior-start-session"

    starting = asyncio.create_task(adapter.start_session())
    await start_entered.wait()
    assert adapter.latest_fault_session_id is None

    allow_start.set()
    await starting
    assert adapter.latest_fault_session_id == "new-session"


@pytest.mark.asyncio
async def test_adapter_start_session_identity_updates_for_back_to_back_sessions() -> None:
    """Each successful start replaces the prior start-result identity."""
    results = iter(
        (_start_result_payload("first-session"), _start_result_payload("second-session"))
    )

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            return next(results)
        raise AssertionError(f"unexpected tool: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool))
    await adapter.start_session()
    assert adapter.latest_fault_session_id == "first-session"

    await adapter.start_session()
    assert adapter.latest_fault_session_id == "second-session"


@pytest.mark.asyncio
async def test_adapter_start_session_discards_identity_after_failed_or_cancelled_start() -> None:
    """Failed or cancelled starts cannot retain an earlier Start-result identity."""
    started = asyncio.Event()
    failed_attempts = 0

    async def failed_call(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            nonlocal failed_attempts
            failed_attempts += 1
            if failed_attempts == 1:
                return _start_result_payload("prior-start-session")
            raise MCPToolError("start rejected")
        raise AssertionError(f"unexpected tool: {tool}")

    failed = RoasterControlAdapter(RoasterMCPClient(failed_call))
    await failed.start_session()
    assert failed.latest_fault_session_id == "prior-start-session"
    with pytest.raises(MCPToolError, match="start rejected"):
        await failed.start_session()
    assert failed.latest_fault_session_id is None

    cancelled_attempts = 0

    async def cancelled_call(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            nonlocal cancelled_attempts
            cancelled_attempts += 1
            if cancelled_attempts == 1:
                return _start_result_payload("prior-start-session")
            started.set()
            await asyncio.Event().wait()
        raise AssertionError(f"unexpected tool: {tool}")

    cancelled = RoasterControlAdapter(RoasterMCPClient(cancelled_call))
    await cancelled.start_session()
    assert cancelled.latest_fault_session_id == "prior-start-session"
    starting = asyncio.create_task(cancelled.start_session())
    await started.wait()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert cancelled.latest_fault_session_id is None


@pytest.mark.asyncio
async def test_adapter_telemetry_identity_supersedes_start_result_identity() -> None:
    """Fresh telemetry is authoritative once it arrives after a successful start."""

    async def call_tool(tool: str, arguments: dict[str, object]) -> object:
        if tool == "start_roast_session":
            return _start_result_payload("start-result-session")
        if tool == "get_roast_state":
            return _state_payload(1.0, session_id="telemetry-session")
        raise AssertionError(f"unexpected tool: {tool}")

    adapter = RoasterControlAdapter(RoasterMCPClient(call_tool))
    await adapter.start_session()
    assert adapter.latest_fault_session_id == "start-result-session"
    await adapter.read_telemetry()
    assert adapter.latest_fault_session_id == "telemetry-session"


@pytest.mark.asyncio
async def test_adapter_sets_recording_metadata_before_session() -> None:
    """v0.1.9 (#176): set_recording_metadata must fire BEFORE start_roast_session
    — the MCP only applies the filename if metadata precedes the session."""
    caller = FakeToolCaller()
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))
    await adapter.start_session(recording_origin="colombia-huila", recording_roast_num=5)
    assert caller.calls == [
        ("set_recording_metadata", {"origin": "colombia-huila", "roast_num": 5}),
        ("start_roast_session", {}),
    ]


@pytest.mark.asyncio
async def test_adapter_skips_recording_metadata_when_origin_missing() -> None:
    """No origin (or no roast_num) → skip the metadata call; the MCP falls back
    to its default recording naming."""
    caller = FakeToolCaller()
    adapter = RoasterControlAdapter(RoasterMCPClient(caller))
    await adapter.start_session()
    assert [name for name, _ in caller.calls] == ["start_roast_session"]


@pytest.mark.asyncio
async def test_adapter_recording_metadata_failure_never_blocks_roast() -> None:
    """Recording naming is best-effort: a set_recording_metadata failure is
    swallowed and the session still starts."""
    calls: list[str] = []

    async def caller(tool: str, arguments: dict[str, object]) -> object:
        calls.append(tool)
        if tool == "set_recording_metadata":
            raise MCPToolError("metadata rejected")
        return CANNED[tool]

    adapter = RoasterControlAdapter(RoasterMCPClient(caller))
    await adapter.start_session(recording_origin="colombia-huila", recording_roast_num=5)
    # The metadata attempt failed but the session still opened.
    assert calls == ["set_recording_metadata", "start_roast_session"]


def test_first_crack_status_overflow_fields_default_for_pre_0113_payloads() -> None:
    """A pre-0.1.13 fc_status payload (no overflow keys) still validates.

    MCP 0.1.13 added the #190 overflow diagnostics; older captures and any
    not-yet-upgraded server omit them, so the mirror must default rather
    than reject (the same additive-fields contract the ambient triad used).
    """
    from roastpilot_agent.mcp_client import FirstCrackStatus

    legacy = {
        "mode": "audio",
        "status": "pending",
        "detected_at_utc": None,
        "detected_monotonic_seconds": None,
        "allow_manual_override": True,
    }
    status = FirstCrackStatus.model_validate(legacy)
    assert status.overflow_count_last_minute == 0
    assert status.estimated_lost_audio_ms_last_minute == 0.0
    assert status.total_overflow_count == 0


def test_first_crack_status_overflow_fields_round_trip() -> None:
    """0.1.13 overflow values survive mirror validation verbatim."""
    from roastpilot_agent.mcp_client import FirstCrackStatus

    payload = {
        "mode": "audio",
        "status": "pending",
        "detected_at_utc": None,
        "detected_monotonic_seconds": None,
        "allow_manual_override": True,
        "overflow_count_last_minute": 4,
        "estimated_lost_audio_ms_last_minute": 812.5,
        "total_overflow_count": 19,
    }
    status = FirstCrackStatus.model_validate(payload)
    assert status.overflow_count_last_minute == 4
    assert status.estimated_lost_audio_ms_last_minute == 812.5
    assert status.total_overflow_count == 19


# --- #1078 C2a: strict HUMAN manual/mock bootstrap readback ---
#
# Synthetic, complete payloads following the observed envelope and field
# grammar. Test values only (timestamps, paths, selectors); no private data.

_BS_SENTINEL = "PRIVATE-SENTINEL-c2a"
_BS_SERVER_INFO: dict[str, object] = {
    "product_name": "RoastPilot",
    "package_name": "coffee-roaster-mcp",
    "version": "0.2.4",
    "transport": "stdio",
    "current_phase": "bootstrap",
    "roaster_driver": "mock",
    "first_crack_mode": "audio",
    "bootstrap_safe": False,
    "session_presence": "none",
    "available_bootstrap_tools": list(hb.BOOTSTRAP_TOOL_INVENTORY),
    "started_at_utc": "2026-01-01T00:00:00+00:00",
}
_BS_RUNTIME_CONFIG: dict[str, object] = {
    "config_source": None,
    "roaster_driver": "mock",
    "roaster_port": None,
    "roaster_baudrate": 115200,
    "temperature_unit": "celsius",
    "command_interval_seconds": 0.3,
    "first_crack_mode": "audio",
    "first_crack_event_authority": "manual",
    "first_crack_observer_protocol": "manual/v1",
    "model_repo_id": "test-org/test-model",
    "model_precision": "int8",
    "allow_manual_override": True,
    "log_dir": "test-logs",
    "sample_interval_seconds": 1.0,
    "auto_t0_detection_enabled": True,
    "auto_t0_drop_threshold_c": 25.0,
}
_BS_CAPTURE_REQUEST: dict[str, object] = {
    "capture_protocol": "capture_evidence/v1",
    "intent": "bootstrap",
}
_BS_CAPTURE_EVIDENCE: dict[str, object] = {
    **_BS_CAPTURE_REQUEST,
    "capability": "manual_mock_capture",
}
_BS_PAYLOADS: dict[BootstrapRead, dict[str, object]] = {
    BootstrapRead.SERVER_INFO: _BS_SERVER_INFO,
    BootstrapRead.RUNTIME_CONFIG: _BS_RUNTIME_CONFIG,
    BootstrapRead.CAPTURE_EVIDENCE: _BS_CAPTURE_EVIDENCE,
}
_BS_READS = list(hb.BOOTSTRAP_READ_ORDER)
_BS_ORDER: list[tuple[str, dict[str, object] | None]] = [
    ("get_server_info", {}),
    ("get_runtime_config", {}),
    ("get_capture_evidence", _BS_CAPTURE_REQUEST),
]


def _bs_copy(value: object) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(json.dumps(value)))


def _bs_wrap(read: BootstrapRead, result: object) -> object:
    return {"result": result} if read is BootstrapRead.CAPTURE_EVIDENCE else result


def _bs_raw(
    read: BootstrapRead,
    structured: object | None = None,
    text_value: object | None = None,
) -> dict[str, object]:
    """One raw MCP tools/call result: one text block plus the structured member."""
    payload = _bs_copy(_BS_PAYLOADS[read])
    structured_value = payload if structured is None else structured
    text_object = structured_value if text_value is None else text_value
    return {
        "content": [{"type": "text", "text": json.dumps(text_object)}],
        "structuredContent": _bs_wrap(read, structured_value),
        "isError": False,
    }


def _bs_decode(
    read: BootstrapRead, raw: dict[str, object], *, config_present: bool = False
) -> dict[str, object] | None:
    return hb.decode_bootstrap_reply(
        read,
        is_error=raw.get("isError", False),
        content=raw.get("content", EnvelopeMember.ABSENT),
        structured=raw.get("structuredContent", EnvelopeMember.ABSENT),
        config_present=config_present,
    )


def _bs_capture(window: float = 10.0) -> RequestedCapture:
    return RequestedCapture(
        source=AudioSourceKind.MICROPHONE,
        detector_selector="test-selector",
        wav_path=None,
        detector_sample_rate_hz=16000,
        window_seconds=window,
        overlap=0.7,
        hop_seconds=None,
    )


def _bs_evidence(capture: RequestedCapture, *, config_present: bool = False) -> LaunchEvidence:
    prepared = prepare_child_launch(explicit_env={}, inherited_env={}, capture=capture)
    evidence = finalize_child_launch(prepared, ChildConfigRead(ConfigReadStatus.MISSING)).evidence
    return dataclasses.replace(evidence, config_present=config_present)


class _Hang:
    """Reply marker: the call never completes."""


class _BootstrapDouble:
    """Initializable session double on the existing session protocol."""

    def __init__(self) -> None:
        self.replies: dict[str, object] = {
            read.value: CallToolResult.model_validate(_bs_raw(read)) for read in _BS_READS
        }
        self.calls: list[tuple[str, dict[str, object] | None]] = []
        self.during: dict[str, Callable[[], None]] = {}

    async def initialize(self) -> object:
        return None

    async def call_tool(self, name: str, arguments: dict[str, object] | None = None) -> object:
        self.calls.append((name, None if arguments is None else dict(arguments)))
        await asyncio.sleep(0)
        action = self.during.get(name)
        if action is not None:
            action()
        reply = self.replies[name]
        if isinstance(reply, _Hang):
            await asyncio.Event().wait()
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _bs_bind(process: MCPServerProcess, evidence: LaunchEvidence) -> LaunchRecord:
    record = bind_launch_record(evidence, process.child_epoch)
    process._launch_record = record  # pyright: ignore[reportPrivateUsage]
    return record


def _bs_process(
    session: object,
    *,
    capture: RequestedCapture | None = None,
    config_present: bool = False,
    config: MCPConfig | None = None,
) -> MCPServerProcess:
    requested = capture if capture is not None else _bs_capture()
    process = MCPServerProcess(
        config, session=cast("InitializableSession", session), human_capture=requested
    )
    _bs_bind(process, _bs_evidence(requested, config_present=config_present))
    return process


async def _bs_read(process: MCPServerProcess) -> hb.HumanBootstrapReadback:
    return await process._read_human_bootstrap()  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", [None, "legacy", "t3a_manual_mock", 1, True])
async def test_bootstrap_invalid_inventory_invalidates_proof_without_reads(
    selector: object,
) -> None:
    double = _BootstrapDouble()
    process = _bs_process(double)
    assert isinstance(await _bs_read(process), HumanBootstrapEvidence)
    double.calls.clear()
    result = await process._read_human_bootstrap(inventory=cast("hb.BootstrapInventory", selector))  # pyright: ignore[reportPrivateUsage]
    assert result == HumanBootstrapRefused(
        BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.SERVER_INFO
    )
    assert process._start_proof is None  # pyright: ignore[reportPrivateUsage]
    assert double.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("discovery", [None, ToolDiscovery.ABSENT])
async def test_t3a_bootstrap_requires_current_child_discovery_without_reads(
    discovery: ToolDiscovery | None,
) -> None:
    double = _BootstrapDouble()
    process = _bs_process(double)
    assert isinstance(await _bs_read(process), HumanBootstrapEvidence)
    double.calls.clear()
    process._timing_evidence_discovery = discovery  # pyright: ignore[reportPrivateUsage]
    result = await process._read_human_bootstrap(  # pyright: ignore[reportPrivateUsage]
        inventory=hb.BootstrapInventory.T3A_MANUAL_MOCK
    )
    assert result == HumanBootstrapRefused(BootstrapRefusal.READ_FAILED, BootstrapRead.SERVER_INFO)
    assert process._start_proof is None  # pyright: ignore[reportPrivateUsage]
    assert double.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text_only", [False, True])
async def test_t3a_bootstrap_discovered_inventory_and_all_reads(text_only: bool) -> None:
    double = _BootstrapDouble()
    server = {
        **_BS_SERVER_INFO,
        "available_bootstrap_tools": [
            *hb.BOOTSTRAP_TOOL_INVENTORY[:9],
            "drop_beans_exact_session",
            *hb.BOOTSTRAP_TOOL_INVENTORY[9:],
        ],
    }
    raw = _bs_raw(BootstrapRead.SERVER_INFO, server)
    if text_only:
        del raw["structuredContent"]
    double.replies["get_server_info"] = CallToolResult.model_validate(raw)
    process = _bs_process(double)
    process._timing_evidence_discovery = ToolDiscovery.DISCOVERED  # pyright: ignore[reportPrivateUsage]
    result = await process._read_human_bootstrap(  # pyright: ignore[reportPrivateUsage]
        inventory=hb.BootstrapInventory.T3A_MANUAL_MOCK
    )
    if text_only:
        assert result == HumanBootstrapRefused(
            BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.SERVER_INFO
        )
        assert double.calls == _BS_ORDER[:1]
    else:
        assert isinstance(result, HumanBootstrapEvidence)
        assert double.calls == _BS_ORDER


@pytest.mark.asyncio
async def test_t3a_bootstrap_discovery_does_not_transfer_to_replacement_child() -> None:
    previous = _BootstrapDouble()
    process = _bs_process(previous)
    process._timing_evidence_discovery = ToolDiscovery.DISCOVERED  # pyright: ignore[reportPrivateUsage]
    replacement = _BootstrapDouble()
    process._replace_session(replacement)  # pyright: ignore[reportPrivateUsage]
    _bs_bind(process, _bs_evidence(_bs_capture()))
    result = await process._read_human_bootstrap(  # pyright: ignore[reportPrivateUsage]
        inventory=hb.BootstrapInventory.T3A_MANUAL_MOCK
    )
    assert result == HumanBootstrapRefused(BootstrapRefusal.READ_FAILED, BootstrapRead.SERVER_INFO)
    assert process._start_proof is None  # pyright: ignore[reportPrivateUsage]
    assert previous.calls == replacement.calls == []


def _bs_refused(reason: BootstrapRefusal, read: BootstrapRead | None) -> HumanBootstrapRefused:
    return HumanBootstrapRefused(reason, read)


# ------------------------------------------------------------- positive readback


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config_present", "config_source", "roaster_port"),
    [(False, None, None), (True, "test-config.yaml", "test-port")],
)
async def test_c2a_reads_three_tools_once_in_order_and_returns_evidence(
    config_present: bool, config_source: str | None, roaster_port: str | None
) -> None:
    double = _BootstrapDouble()
    runtime = {**_bs_copy(_BS_RUNTIME_CONFIG), "config_source": config_source}
    runtime["roaster_port"] = roaster_port
    double.replies["get_runtime_config"] = CallToolResult.model_validate(
        _bs_raw(BootstrapRead.RUNTIME_CONFIG, runtime)
    )
    process = _bs_process(double, config_present=config_present)
    epoch = process.child_epoch
    record = process.launch_record_for_epoch(epoch)
    assert record is not None
    evidence_before = record.evidence

    result = await _bs_read(process)

    assert result == HumanBootstrapEvidence(
        child_epoch=epoch,
        server_version="0.2.4",
        started_at_utc="2026-01-01T00:00:00+00:00",
        config_present=config_present,
        roaster_port_present=roaster_port is not None,
        roaster_baudrate=115200,
        command_interval_seconds=0.3,
        sample_interval_seconds=1.0,
        auto_t0_detection_enabled=True,
        auto_t0_drop_threshold_c=25.0,
        capture_capability="manual_mock_capture",
    )
    assert double.calls == _BS_ORDER
    # Launch evidence is neither replaced nor mutated; no private values retained.
    assert process.launch_record_for_epoch(epoch) is record
    assert record.evidence is evidence_before
    assert process.child_epoch == epoch
    for private in ("test-config.yaml", "test-port", "test-logs", "test-org/test-model", "int8"):
        assert private not in repr(result)


def test_c2a_evidence_field_set_is_closed() -> None:
    assert {f.name for f in dataclasses.fields(HumanBootstrapEvidence)} == {
        "child_epoch",
        "server_version",
        "started_at_utc",
        "config_present",
        "roaster_port_present",
        "roaster_baudrate",
        "command_interval_seconds",
        "sample_interval_seconds",
        "auto_t0_detection_enabled",
        "auto_t0_drop_threshold_c",
        "capture_capability",
    }
    assert {f.name for f in dataclasses.fields(HumanBootstrapRefused)} == {"reason", "read"}
    assert [r.value for r in hb.BOOTSTRAP_READ_ORDER] == [name for name, _ in _BS_ORDER]
    assert {r.name for r in BootstrapRefusal} == {
        "MISSING_LAUNCH_FRAMING",
        "DISPLACED_FRAMING",
        "READ_FAILED",
        "INVALID_PAYLOAD",
    }


def test_c2a_capture_arguments_are_exact_and_fresh() -> None:
    first = hb.bootstrap_arguments(BootstrapRead.CAPTURE_EVIDENCE)
    assert first == _BS_CAPTURE_REQUEST
    first["intent"] = "mutated"
    assert hb.bootstrap_arguments(BootstrapRead.CAPTURE_EVIDENCE) == _BS_CAPTURE_REQUEST
    assert hb.bootstrap_arguments(BootstrapRead.SERVER_INFO) == {}
    assert hb.bootstrap_arguments(BootstrapRead.RUNTIME_CONFIG) == {}


@pytest.mark.asyncio
async def test_c2a_real_start_record_frames_the_readback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The C1 record bound by start() frames the read; the legacy health read is unchanged."""
    monkeypatch.delenv("COFFEE_FIRST_CRACK_EVENT_AUTHORITY", raising=False)
    monkeypatch.delenv("COFFEE_ROASTER_MCP_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    double = _BootstrapDouble()

    @asynccontextmanager
    async def factory(_params: object) -> AsyncGenerator[_BootstrapDouble]:
        yield double

    process = MCPServerProcess(
        session_factory=cast("mcp_client_module.SessionFactory", factory),
        human_capture=_bs_capture(),
    )
    await process.start()
    try:
        # start() made only the legacy health read through the legacy parser.
        assert double.calls == [("get_server_info", {})]
        result = await _bs_read(process)
        assert isinstance(result, HumanBootstrapEvidence)
        assert result.child_epoch == process.child_epoch
        assert result.config_present is False
        assert double.calls[1:] == _BS_ORDER
    finally:
        await process.stop()
    # A stopped (detached) child never grants evidence and sends nothing.
    sent = len(double.calls)
    assert await _bs_read(process) == _bs_refused(BootstrapRefusal.MISSING_LAUNCH_FRAMING, None)
    assert len(double.calls) == sent


# ------------------------------------------------------------- framing refusals


def _framing_case(case: str) -> MCPServerProcess:
    double = _BootstrapDouble()
    capture = _bs_capture()
    if case == "automatic":
        return MCPServerProcess(session=double)
    process = MCPServerProcess(session=double, human_capture=capture)
    evidence = _bs_evidence(capture)
    if case == "human_without_record":
        return process
    if case == "automatic_with_human_record":
        process = MCPServerProcess(session=double)
    elif case == "different_capture":
        evidence = _bs_evidence(_bs_capture(window=5.0))
    elif case == "different_capture_same_pins":
        evidence = dataclasses.replace(evidence, capture=_bs_capture(window=5.0))
    elif case == "automatic_authority":
        evidence = dataclasses.replace(evidence, authority=ControlAuthority.AUTOMATIC)
    elif case == "no_pins":
        evidence = dataclasses.replace(evidence, pinned_env=())
    elif case == "reordered_pins":
        evidence = dataclasses.replace(evidence, pinned_env=evidence.pinned_env[::-1])
    elif case == "list_pins":
        evidence = dataclasses.replace(
            evidence, pinned_env=cast("tuple[tuple[str, str], ...]", list(evidence.pinned_env))
        )
    elif case == "missing_capture":
        evidence = dataclasses.replace(evidence, capture=None)
    elif case == "config_present_type":
        evidence = dataclasses.replace(evidence, config_present=cast("bool", 0))
    _bs_bind(process, evidence)
    if case == "detached":
        process._replace_session(None)  # pyright: ignore[reportPrivateUsage]
    return process


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "automatic",
        "automatic_with_human_record",
        "human_without_record",
        "different_capture",
        "different_capture_same_pins",
        "automatic_authority",
        "no_pins",
        "reordered_pins",
        "list_pins",
        "missing_capture",
        "config_present_type",
        "detached",
    ],
)
async def test_c2a_missing_framing_refuses_before_the_first_call(case: str) -> None:
    process = _framing_case(case)
    session = process._session  # pyright: ignore[reportPrivateUsage]
    assert await _bs_read(process) == _bs_refused(BootstrapRefusal.MISSING_LAUNCH_FRAMING, None)
    if session is not None:
        assert cast("_BootstrapDouble", session).calls == []


@pytest.mark.parametrize("epoch", [0, -1, True, 1.0, "1"])
def test_c2a_framing_requires_positive_exact_int_epoch(epoch: object) -> None:
    capture = _bs_capture()
    record = LaunchRecord(child_epoch=cast("int", epoch), evidence=_bs_evidence(capture))
    assert hb.check_launch_framing(capture, epoch, record) == _bs_refused(
        BootstrapRefusal.MISSING_LAUNCH_FRAMING, None
    )


def test_c2a_framing_unit_rows() -> None:
    capture = _bs_capture()
    evidence = _bs_evidence(capture)
    assert hb.check_launch_framing(capture, 1, bind_launch_record(evidence, 1)) is None
    refused = _bs_refused(BootstrapRefusal.MISSING_LAUNCH_FRAMING, None)
    assert hb.check_launch_framing(capture, 1, bind_launch_record(evidence, 2)) == refused
    assert hb.check_launch_framing(None, 1, bind_launch_record(evidence, 1)) == refused
    assert hb.check_launch_framing(capture, 1, None) == refused
    stale = LaunchRecord(child_epoch=cast("int", True), evidence=evidence)
    assert hb.check_launch_framing(capture, 1, stale) == refused


# ------------------------------------------------------------- per-await identity fences

_DISPLACEMENTS = ["replace", "detach", "session_swap", "record_rebind", "epoch_bump"]


def _displace(process: MCPServerProcess, kind: str, replacement: _BootstrapDouble) -> None:
    if kind == "replace":
        process._replace_session(replacement)  # pyright: ignore[reportPrivateUsage]
        # Even a fresh record for the replacement must not be rebound to.
        _bs_bind(process, _bs_evidence(_bs_capture()))
    elif kind == "detach":
        process._replace_session(None)  # pyright: ignore[reportPrivateUsage]
    elif kind == "session_swap":
        process._session = replacement  # pyright: ignore[reportPrivateUsage]
    elif kind == "record_rebind":
        record = process.launch_record_for_epoch(process.child_epoch)
        assert record is not None
        _bs_bind(process, record.evidence)
    else:
        process._child_epoch += 1  # pyright: ignore[reportPrivateUsage]
        _bs_bind(process, _bs_evidence(_bs_capture()))


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("kind", _DISPLACEMENTS)
async def test_c2a_displacement_during_each_read_stops_without_rebinding(
    index: int, kind: str
) -> None:
    double = _BootstrapDouble()
    replacement = _BootstrapDouble()
    process = _bs_process(double)
    read = _BS_READS[index]
    double.during[read.value] = lambda: _displace(process, kind, replacement)

    result = await _bs_read(process)

    assert result == _bs_refused(BootstrapRefusal.DISPLACED_FRAMING, read)
    assert double.calls == _BS_ORDER[: index + 1]
    assert replacement.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("kind", ["replace", "session_swap", "record_rebind"])
async def test_c2a_displacement_at_each_dispatch_boundary_sends_nothing_more(
    monkeypatch: pytest.MonkeyPatch, index: int, kind: str
) -> None:
    """A displacement after the previous step (framing or decode) is caught before dispatch."""
    double = _BootstrapDouble()
    replacement = _BootstrapDouble()
    process = _bs_process(double)
    if index == 0:
        original_framing = hb.check_launch_framing

        def framing(*args: object) -> HumanBootstrapRefused | None:
            verdict = original_framing(*cast("tuple[RequestedCapture, int, LaunchRecord]", args))
            _displace(process, kind, replacement)
            return verdict

        monkeypatch.setattr(mcp_client_module, "check_launch_framing", framing)
    else:
        original_decode = hb.decode_bootstrap_reply
        target = _BS_READS[index - 1]

        def decode(
            read: BootstrapRead,
            *,
            is_error: object,
            content: object,
            structured: object,
            config_present: bool,
            inventory: hb.BootstrapInventory = hb.BootstrapInventory.LEGACY,
        ) -> dict[str, object] | None:
            result = original_decode(
                read,
                is_error=is_error,
                content=content,
                structured=structured,
                config_present=config_present,
                inventory=inventory,
            )
            if read is target:
                _displace(process, kind, replacement)
            return result

        monkeypatch.setattr(mcp_client_module, "decode_bootstrap_reply", decode)

    result = await _bs_read(process)

    assert result == _bs_refused(BootstrapRefusal.DISPLACED_FRAMING, _BS_READS[index])
    assert double.calls == _BS_ORDER[:index]
    assert replacement.calls == []


# ------------------------------------------------------------- failure, timeout, cancellation


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
async def test_c2a_timeout_at_each_read_is_a_bounded_failure(index: int) -> None:
    double = _BootstrapDouble()
    double.replies[_BS_READS[index].value] = _Hang()
    process = _bs_process(double, config=MCPConfig(call_timeout_seconds=0.05))
    result = await _bs_read(process)
    assert result == _bs_refused(BootstrapRefusal.READ_FAILED, _BS_READS[index])
    assert double.calls == _BS_ORDER[: index + 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
async def test_c2a_failed_read_retains_no_exception_text(
    index: int, caplog: pytest.LogCaptureFixture
) -> None:
    double = _BootstrapDouble()
    double.replies[_BS_READS[index].value] = MCPConnectionError(_BS_SENTINEL)
    process = _bs_process(double)
    with caplog.at_level(logging.DEBUG):
        result = await _bs_read(process)
    assert result == _bs_refused(BootstrapRefusal.READ_FAILED, _BS_READS[index])
    assert double.calls == _BS_ORDER[: index + 1]
    assert _BS_SENTINEL not in repr(result)
    assert _BS_SENTINEL not in caplog.text


@pytest.mark.asyncio
async def test_c2a_displacement_wins_over_a_failed_read() -> None:
    double = _BootstrapDouble()
    replacement = _BootstrapDouble()
    process = _bs_process(double)
    double.replies["get_runtime_config"] = MCPConnectionError("boom")
    double.during["get_runtime_config"] = lambda: _displace(process, "replace", replacement)
    result = await _bs_read(process)
    assert result == _bs_refused(BootstrapRefusal.DISPLACED_FRAMING, BootstrapRead.RUNTIME_CONFIG)


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
async def test_c2a_cancellation_at_each_read_propagates(index: int) -> None:
    double = _BootstrapDouble()
    double.replies[_BS_READS[index].value] = _Hang()
    process = _bs_process(double)
    task = asyncio.create_task(_bs_read(process))
    for _ in range(50):
        if len(double.calls) == index + 1:
            break
        await asyncio.sleep(0)
    assert double.calls == _BS_ORDER[: index + 1]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert double.calls == _BS_ORDER[: index + 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("bad", ["error_flag", "not_sdk_result"])
async def test_c2a_invalid_payload_at_each_read_sends_no_later_read(index: int, bad: str) -> None:
    double = _BootstrapDouble()
    read = _BS_READS[index]
    raw = _bs_raw(read)
    if bad == "error_flag":
        raw["isError"] = True
        reply: object = CallToolResult.model_validate(raw)
    else:
        reply = FakeResult(structuredContent=_bs_copy(_BS_PAYLOADS[read]))
    double.replies[read.value] = reply
    process = _bs_process(double)
    assert await _bs_read(process) == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, read)
    assert double.calls == _BS_ORDER[: index + 1]


@pytest.mark.asyncio
async def test_c2a_refused_payload_leaks_no_private_text(caplog: pytest.LogCaptureFixture) -> None:
    double = _BootstrapDouble()
    runtime = {**_bs_copy(_BS_RUNTIME_CONFIG), "temperature_unit": _BS_SENTINEL}
    double.replies["get_runtime_config"] = CallToolResult.model_validate(
        _bs_raw(BootstrapRead.RUNTIME_CONFIG, runtime)
    )
    process = _bs_process(double)
    with caplog.at_level(logging.DEBUG):
        result = await _bs_read(process)
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.RUNTIME_CONFIG)
    assert _BS_SENTINEL not in repr(result) and _BS_SENTINEL not in caplog.text
    assert double.calls == _BS_ORDER[:2]


# ------------------------------------------------------------- real SDK path (send_request)


class _BootstrapPeer:
    """Fake MCP peer answering each observed JSON-RPC request id."""

    def __init__(self) -> None:
        self.results: dict[str, dict[str, object] | None] = {
            read.value: _bs_raw(read) for read in _BS_READS
        }
        self.requests: list[tuple[str, dict[str, object] | None]] = []


@asynccontextmanager
async def _sdk_session(peer: _BootstrapPeer) -> AsyncGenerator[ClientSession]:
    to_client_send, to_client_recv = anyio.create_memory_object_stream[SessionMessage | Exception](
        8
    )
    to_peer_send, to_peer_recv = anyio.create_memory_object_stream[SessionMessage](8)

    async def serve() -> None:
        async for message in to_peer_recv:
            request = message.message.root
            assert isinstance(request, JSONRPCRequest)
            params = request.params
            peer.requests.append((request.method, params))
            name = cast("str", (params or {}).get("name"))
            result = peer.results[name]
            if result is None:
                reply = JSONRPCMessage.model_validate(
                    {
                        "jsonrpc": "2.0",
                        "id": request.id,
                        "error": {"code": -32603, "message": _BS_SENTINEL},
                    }
                )
            else:
                reply = JSONRPCMessage(JSONRPCResponse(jsonrpc="2.0", id=request.id, result=result))
            await to_client_send.send(SessionMessage(reply))

    async with anyio.create_task_group() as group:
        group.start_soon(serve)
        async with ClientSession(to_client_recv, to_peer_send) as session:
            yield session
        group.cancel_scope.cancel()


def _forbid_legacy_client_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    async def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("legacy ClientSession path used")

    monkeypatch.setattr(ClientSession, "call_tool", forbidden)
    monkeypatch.setattr(ClientSession, "list_tools", forbidden)
    monkeypatch.setattr(mcp_client_module, "parse_tool_result", forbidden)


def _sdk_requests(count: int) -> list[tuple[str, dict[str, object] | None]]:
    return [
        ("tools/call", {"name": name, "arguments": arguments})
        for name, arguments in _BS_ORDER[:count]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("omit_is_error", [False, True])
async def test_c2a_sdk_positive_uses_send_request_with_protocol_default(
    monkeypatch: pytest.MonkeyPatch, omit_is_error: bool
) -> None:
    _forbid_legacy_client_paths(monkeypatch)
    peer = _BootstrapPeer()
    if omit_is_error:
        for result in peer.results.values():
            assert result is not None
            del result["isError"]
    async with _sdk_session(peer) as session:
        process = _bs_process(session)
        result = await _bs_read(process)
    assert isinstance(result, HumanBootstrapEvidence)
    assert peer.requests == _sdk_requests(3)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["false", 0, None, 1, "true"])
async def test_c2a_sdk_wrong_error_flag_type_is_refused(
    monkeypatch: pytest.MonkeyPatch, flag: object
) -> None:
    _forbid_legacy_client_paths(monkeypatch)
    peer = _BootstrapPeer()
    raw = peer.results["get_server_info"]
    assert raw is not None
    raw["isError"] = flag
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.SERVER_INFO)
    assert peer.requests == _sdk_requests(1)


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("member", ["content", "structuredContent"])
async def test_c2a_sdk_absent_member_is_refused(
    monkeypatch: pytest.MonkeyPatch, index: int, member: str
) -> None:
    """Missing content, and a legacy text-only reply, fail the grammar over send_request."""
    _forbid_legacy_client_paths(monkeypatch)
    peer = _BootstrapPeer()
    raw = peer.results[_BS_READS[index].value]
    assert raw is not None
    del raw[member]
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, _BS_READS[index])
    assert peer.requests == _sdk_requests(index + 1)


@pytest.mark.asyncio
async def test_c2a_sdk_legacy_024_server_info_fails_the_manual_grammar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public 0.2.4 reply (same package version) fails the manual/audio grammar."""
    _forbid_legacy_client_paths(monkeypatch)
    legacy = {
        **_bs_copy(_BS_SERVER_INFO),
        "first_crack_mode": "disabled",
        "bootstrap_safe": True,
    }
    peer = _BootstrapPeer()
    peer.results["get_server_info"] = _bs_raw(BootstrapRead.SERVER_INFO, legacy)
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.SERVER_INFO)
    assert peer.requests == _sdk_requests(1)


@pytest.mark.asyncio
async def test_c2a_sdk_legacy_runtime_config_without_authority_fields_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_legacy_client_paths(monkeypatch)
    legacy = _bs_copy(_BS_RUNTIME_CONFIG)
    del legacy["first_crack_event_authority"]
    del legacy["first_crack_observer_protocol"]
    peer = _BootstrapPeer()
    peer.results["get_runtime_config"] = _bs_raw(BootstrapRead.RUNTIME_CONFIG, legacy)
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.RUNTIME_CONFIG)
    assert peer.requests == _sdk_requests(2)


@pytest.mark.asyncio
async def test_c2a_sdk_nonfinite_structured_value_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_legacy_client_paths(monkeypatch)
    peer = _BootstrapPeer()
    raw = peer.results["get_runtime_config"]
    assert raw is not None
    cast("dict[str, object]", raw["structuredContent"])["sample_interval_seconds"] = math.inf
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.RUNTIME_CONFIG)


@pytest.mark.asyncio
async def test_c2a_sdk_error_response_is_a_value_free_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _forbid_legacy_client_paths(monkeypatch)
    peer = _BootstrapPeer()
    peer.results["get_capture_evidence"] = None
    async with _sdk_session(peer) as session:
        result = await _bs_read(_bs_process(session))
    assert result == _bs_refused(BootstrapRefusal.READ_FAILED, BootstrapRead.CAPTURE_EVIDENCE)
    assert _BS_SENTINEL not in repr(result)
    assert peer.requests == _sdk_requests(3)


# ------------------------------------------------------------- domain grammar


@pytest.mark.parametrize("read", _BS_READS)
def test_c2a_grammar_accepts_each_complete_reply(read: BootstrapRead) -> None:
    assert _bs_decode(read, _bs_raw(read)) == _BS_PAYLOADS[read]


@pytest.mark.parametrize("read", _BS_READS)
def test_c2a_text_bound_is_exact_in_code_points(read: BootstrapRead) -> None:
    raw = _bs_raw(read)
    block = cast("list[dict[str, object]]", raw["content"])[0]
    text = json.dumps(_BS_PAYLOADS[read])
    limit = hb.MAX_BOOTSTRAP_TEXT_CODE_POINTS
    assert limit == 16_384
    at_limit = text + " " * (limit - len(text))
    assert len(at_limit) == limit
    block["text"] = at_limit
    assert _bs_decode(read, raw) is not None
    block["text"] = at_limit + " "
    assert _bs_decode(read, raw) is None


def test_c2a_text_bound_counts_code_points_not_bytes() -> None:
    read = BootstrapRead.SERVER_INFO
    payload = {**_bs_copy(_BS_SERVER_INFO), "version": "é" * 100}
    raw = _bs_raw(read, payload)
    block = cast("list[dict[str, object]]", raw["content"])[0]
    text = json.dumps(payload, ensure_ascii=False)
    limit = hb.MAX_BOOTSTRAP_TEXT_CODE_POINTS
    at_limit = text + " " * (limit - len(text))
    assert len(at_limit) == limit and len(at_limit.encode("utf-8")) > limit
    block["text"] = at_limit
    assert _bs_decode(read, raw) is not None
    block["text"] = at_limit + " "
    assert _bs_decode(read, raw) is None


def _with_text(read: BootstrapRead, text: str) -> dict[str, object]:
    raw = _bs_raw(read)
    raw["content"] = [{"type": "text", "text": text}]
    return raw


_SERVER_TEXT = json.dumps(_BS_SERVER_INFO)
_RUNTIME_TEXT = json.dumps(_BS_RUNTIME_CONFIG)


@pytest.mark.parametrize(
    ("read", "text"),
    [
        (BootstrapRead.SERVER_INFO, '{"version": "0.2.4", ' + _SERVER_TEXT[1:]),
        (BootstrapRead.SERVER_INFO, _SERVER_TEXT[:-1]),
        (BootstrapRead.SERVER_INFO, _SERVER_TEXT + " x"),
        (BootstrapRead.SERVER_INFO, ""),
        (BootstrapRead.SERVER_INFO, "[" * 6000 + "]" * 6000),
        (
            BootstrapRead.RUNTIME_CONFIG,
            _RUNTIME_TEXT.replace(
                '"sample_interval_seconds": 1.0', '"sample_interval_seconds": NaN'
            ),
        ),
        (
            BootstrapRead.RUNTIME_CONFIG,
            _RUNTIME_TEXT.replace(
                '"sample_interval_seconds": 1.0', '"sample_interval_seconds": Infinity'
            ),
        ),
        (
            BootstrapRead.RUNTIME_CONFIG,
            _RUNTIME_TEXT.replace(
                '"sample_interval_seconds": 1.0', '"sample_interval_seconds": -Infinity'
            ),
        ),
        (
            BootstrapRead.RUNTIME_CONFIG,
            _RUNTIME_TEXT.replace(
                '"sample_interval_seconds": 1.0', '"sample_interval_seconds": 1e999'
            ),
        ),
        (
            BootstrapRead.RUNTIME_CONFIG,
            _RUNTIME_TEXT.replace(
                '"roaster_baudrate": 115200', '"roaster_baudrate": ' + "9" * 5000
            ),
        ),
    ],
    ids=[
        "duplicate_key",
        "truncated",
        "trailing_garbage",
        "empty",
        "excessive_recursion",
        "nan",
        "infinity",
        "negative_infinity",
        "overflowed_float",
        "overlong_int_literal",
    ],
)
def test_c2a_independent_text_decoder_refuses(read: BootstrapRead, text: str) -> None:
    assert text != json.dumps(_BS_PAYLOADS[read])
    assert _bs_decode(read, _with_text(read, text)) is None


@pytest.mark.parametrize(
    "text",
    [
        '{"a": NaN}',
        '{"a": Infinity}',
        '{"a": -Infinity}',
        '{"a": 1e999}',
        '{"a": -1e999}',
        '{"a": 1, "a": 1}',
        '{"a": {"b": 1, "b": 2}}',
    ],
)
def test_c2a_text_decoder_itself_refuses_nonfinite_and_duplicates(text: str) -> None:
    """The independent decoder refuses on its own, before any shape check."""
    assert hb._decode_text(text) is hb._Undecodable.TOKEN  # pyright: ignore[reportPrivateUsage]
    assert hb._decode_text('{"a": 1.5, "b": [1]}') == {"a": 1.5, "b": [1]}  # pyright: ignore[reportPrivateUsage]


def test_c2a_deep_nesting_is_a_recursion_refusal_not_a_crash() -> None:
    text = "[" * 6000 + "]" * 6000
    assert len(text) <= hb.MAX_BOOTSTRAP_TEXT_CODE_POINTS
    with pytest.raises(RecursionError):
        json.loads(text)
    assert hb._decode_text(text) is hb._Undecodable.TOKEN  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    "content",
    [
        EnvelopeMember.ABSENT,
        None,
        [],
        [{"type": "text", "text": _SERVER_TEXT}, {"type": "text", "text": _SERVER_TEXT}],
        ({"type": "text", "text": _SERVER_TEXT},),
        ["not-a-block"],
        [{"type": "image", "text": _SERVER_TEXT}],
        [{"type": "text"}],
        [{"text": _SERVER_TEXT}],
        [{"type": "text", "text": json.loads(_SERVER_TEXT)}],
        [{"type": "text", "text": _SERVER_TEXT, "annotations": None}],
    ],
    ids=[
        "absent",
        "null",
        "empty",
        "two_blocks",
        "tuple",
        "non_object_block",
        "wrong_type",
        "missing_text",
        "missing_type",
        "non_string_text",
        "extra_member",
    ],
)
def test_c2a_exactly_one_text_block_is_required(content: object) -> None:
    raw = _bs_raw(BootstrapRead.SERVER_INFO)
    raw["content"] = content
    assert _bs_decode(BootstrapRead.SERVER_INFO, raw) is None


@pytest.mark.parametrize("flag", [True, 0, None, "false", EnvelopeMember.ABSENT])
def test_c2a_error_flag_must_be_exactly_false(flag: object) -> None:
    raw = _bs_raw(BootstrapRead.SERVER_INFO)
    raw["isError"] = flag
    assert _bs_decode(BootstrapRead.SERVER_INFO, raw) is None


@pytest.mark.parametrize("read", _BS_READS)
@pytest.mark.parametrize("structured", [EnvelopeMember.ABSENT, None, [], "text"])
def test_c2a_structured_object_is_required(read: BootstrapRead, structured: object) -> None:
    raw = _bs_raw(read)
    raw["structuredContent"] = structured
    assert _bs_decode(read, raw) is None


def _field_cases() -> list[tuple[BootstrapRead, str]]:
    return [(read, key) for read in _BS_READS for key in _BS_PAYLOADS[read]]


@pytest.mark.parametrize(("read", "key"), _field_cases())
def test_c2a_each_missing_field_is_refused(read: BootstrapRead, key: str) -> None:
    payload = _bs_copy(_BS_PAYLOADS[read])
    del payload[key]
    assert _bs_decode(read, _bs_raw(read, payload)) is None


@pytest.mark.parametrize("read", _BS_READS)
def test_c2a_an_extra_field_is_refused(read: BootstrapRead) -> None:
    payload = {**_bs_copy(_BS_PAYLOADS[read]), "extra": None}
    assert _bs_decode(read, _bs_raw(read, payload)) is None


_TOOLS = list(hb.BOOTSTRAP_TOOL_INVENTORY)

_INVALID_VALUES: list[tuple[BootstrapRead, str, object]] = [
    (BootstrapRead.SERVER_INFO, "product_name", "roastpilot"),
    (BootstrapRead.SERVER_INFO, "package_name", "coffee_roaster_mcp"),
    (BootstrapRead.SERVER_INFO, "transport", "http"),
    (BootstrapRead.SERVER_INFO, "current_phase", "roasting"),
    (BootstrapRead.SERVER_INFO, "roaster_driver", "hottop_kn8828b_2k_plus"),
    (BootstrapRead.SERVER_INFO, "first_crack_mode", "manual"),
    (BootstrapRead.SERVER_INFO, "first_crack_mode", "Audio"),
    (BootstrapRead.SERVER_INFO, "bootstrap_safe", True),
    (BootstrapRead.SERVER_INFO, "bootstrap_safe", 0),
    (BootstrapRead.SERVER_INFO, "session_presence", "active"),
    (BootstrapRead.SERVER_INFO, "version", ""),
    (BootstrapRead.SERVER_INFO, "version", 24),
    (BootstrapRead.SERVER_INFO, "started_at_utc", ""),
    (BootstrapRead.SERVER_INFO, "started_at_utc", None),
    (BootstrapRead.SERVER_INFO, "available_bootstrap_tools", _TOOLS[:-1]),
    (BootstrapRead.SERVER_INFO, "available_bootstrap_tools", [*_TOOLS, "get_capture_evidence"]),
    (BootstrapRead.SERVER_INFO, "available_bootstrap_tools", [_TOOLS[1], _TOOLS[0], *_TOOLS[2:]]),
    (BootstrapRead.SERVER_INFO, "available_bootstrap_tools", [*_TOOLS[:-1], 15]),
    (BootstrapRead.SERVER_INFO, "available_bootstrap_tools", ",".join(_TOOLS)),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_driver", "hottop_kn8828b_2k_plus"),
    (BootstrapRead.RUNTIME_CONFIG, "temperature_unit", "fahrenheit"),
    (BootstrapRead.RUNTIME_CONFIG, "temperature_unit", "Celsius"),
    (BootstrapRead.RUNTIME_CONFIG, "first_crack_mode", "disabled"),
    (BootstrapRead.RUNTIME_CONFIG, "first_crack_event_authority", "automatic"),
    (BootstrapRead.RUNTIME_CONFIG, "first_crack_event_authority", "Manual"),
    (BootstrapRead.RUNTIME_CONFIG, "first_crack_observer_protocol", "manual/v2"),
    (BootstrapRead.RUNTIME_CONFIG, "allow_manual_override", False),
    (BootstrapRead.RUNTIME_CONFIG, "allow_manual_override", 1),
    (BootstrapRead.RUNTIME_CONFIG, "config_source", ""),
    (BootstrapRead.RUNTIME_CONFIG, "config_source", 5),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_port", ""),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_port", 5),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_baudrate", 0),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_baudrate", -1),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_baudrate", 115200.0),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_baudrate", True),
    (BootstrapRead.RUNTIME_CONFIG, "roaster_baudrate", "115200"),
    (BootstrapRead.RUNTIME_CONFIG, "command_interval_seconds", "0.3"),
    (BootstrapRead.RUNTIME_CONFIG, "command_interval_seconds", True),
    (BootstrapRead.RUNTIME_CONFIG, "command_interval_seconds", None),
    (BootstrapRead.RUNTIME_CONFIG, "sample_interval_seconds", False),
    (BootstrapRead.RUNTIME_CONFIG, "sample_interval_seconds", 10**400),
    (BootstrapRead.RUNTIME_CONFIG, "auto_t0_drop_threshold_c", [25.0]),
    (BootstrapRead.RUNTIME_CONFIG, "model_repo_id", ""),
    (BootstrapRead.RUNTIME_CONFIG, "model_precision", None),
    (BootstrapRead.RUNTIME_CONFIG, "log_dir", 7),
    (BootstrapRead.RUNTIME_CONFIG, "auto_t0_detection_enabled", 1),
    (BootstrapRead.RUNTIME_CONFIG, "auto_t0_detection_enabled", "true"),
    (BootstrapRead.CAPTURE_EVIDENCE, "capability", "automatic_capture"),
    (BootstrapRead.CAPTURE_EVIDENCE, "capability", None),
    (BootstrapRead.CAPTURE_EVIDENCE, "capture_protocol", "capture_evidence/v2"),
    (BootstrapRead.CAPTURE_EVIDENCE, "intent", "start"),
]


@pytest.mark.parametrize(("read", "key", "value"), _INVALID_VALUES)
def test_c2a_field_grammar_refuses(read: BootstrapRead, key: str, value: object) -> None:
    payload = {**_bs_copy(_BS_PAYLOADS[read]), key: value}
    assert _bs_decode(read, _bs_raw(read, payload)) is None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("command_interval_seconds", 1),
        ("sample_interval_seconds", 2),
        ("auto_t0_drop_threshold_c", 25),
        ("config_source", "test-config.yaml"),
        ("roaster_port", "test-port"),
        ("auto_t0_detection_enabled", False),
    ],
)
def test_c2a_field_grammar_admits_exact_alternatives(key: str, value: object) -> None:
    payload = {**_bs_copy(_BS_RUNTIME_CONFIG), key: value}
    config_present = payload["config_source"] is not None
    raw = _bs_raw(BootstrapRead.RUNTIME_CONFIG, payload)
    assert _bs_decode(BootstrapRead.RUNTIME_CONFIG, raw, config_present=config_present) == payload


def test_c2a_shapes_refuse_nonfinite_structured_numbers_directly() -> None:
    for value in (math.inf, -math.inf, math.nan, 10**400):
        payload = {**_bs_copy(_BS_RUNTIME_CONFIG), "auto_t0_drop_threshold_c": value}
        assert hb._runtime_config_shape(payload) is False  # pyright: ignore[reportPrivateUsage]
    assert hb._runtime_config_shape(_bs_copy(_BS_RUNTIME_CONFIG)) is True  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("read", "key", "structured_value", "text_value"),
    [
        (BootstrapRead.RUNTIME_CONFIG, "sample_interval_seconds", 1, 1.0),
        (BootstrapRead.RUNTIME_CONFIG, "sample_interval_seconds", 1.0, 1),
        (BootstrapRead.RUNTIME_CONFIG, "command_interval_seconds", 0.3, 0.4),
        (BootstrapRead.RUNTIME_CONFIG, "auto_t0_detection_enabled", True, False),
        (BootstrapRead.RUNTIME_CONFIG, "config_source", None, "test-config.yaml"),
        (BootstrapRead.RUNTIME_CONFIG, "log_dir", "test-logs", "other-logs"),
        (BootstrapRead.SERVER_INFO, "version", "0.2.4", "0.2.5"),
        (BootstrapRead.SERVER_INFO, "started_at_utc", "2026-01-01T00:00:00+00:00", "x"),
    ],
)
def test_c2a_structured_and_text_must_agree_type_sensitively(
    read: BootstrapRead, key: str, structured_value: object, text_value: object
) -> None:
    structured = {**_bs_copy(_BS_PAYLOADS[read]), key: structured_value}
    text = {**_bs_copy(_BS_PAYLOADS[read]), key: text_value}
    assert _bs_decode(read, _bs_raw(read, structured, text)) is None
    assert _bs_decode(read, _bs_raw(read, structured, structured)) is not None


def test_c2a_comparison_is_type_sensitive_over_shapes() -> None:
    same = hb._same  # pyright: ignore[reportPrivateUsage]
    assert same({"a": [1, "x", None]}, {"a": [1, "x", None]})
    assert not same(1, 1.0)
    assert not same(True, 1)
    assert not same({"a": 1}, {"b": 1})
    assert not same([1], [1, 2])
    assert not same([1], [2])
    assert not same({"a": [1]}, {"a": [1.0]})


@pytest.mark.parametrize(
    "case", ["unwrapped", "extra_wrapper_key", "text_is_wrapper", "non_object_wrapper"]
)
def test_c2a_capture_evidence_wrapper_is_exact(case: str) -> None:
    read = BootstrapRead.CAPTURE_EVIDENCE
    raw = _bs_raw(read)
    evidence = _bs_copy(_BS_CAPTURE_EVIDENCE)
    if case == "unwrapped":
        raw["structuredContent"] = evidence
    elif case == "extra_wrapper_key":
        raw["structuredContent"] = {"result": evidence, "extra": 1}
    elif case == "text_is_wrapper":
        raw["content"] = [{"type": "text", "text": json.dumps({"result": evidence})}]
    else:
        raw["structuredContent"] = {"result": "manual_mock_capture"}
    assert _bs_decode(read, raw) is None


@pytest.mark.parametrize(
    ("config_present", "config_source", "admitted"),
    [
        (False, None, True),
        (True, "test-config.yaml", True),
        (True, None, False),
        (False, "test-config.yaml", False),
    ],
)
def test_c2a_config_presence_must_match_the_launch_record(
    config_present: bool, config_source: str | None, admitted: bool
) -> None:
    read = BootstrapRead.RUNTIME_CONFIG
    payload = {**_bs_copy(_BS_RUNTIME_CONFIG), "config_source": config_source}
    result = _bs_decode(read, _bs_raw(read, payload), config_present=config_present)
    assert (result is not None) is admitted


@pytest.mark.asyncio
@pytest.mark.parametrize("config_present", [True, False])
async def test_c2a_reader_passes_the_record_config_presence(config_present: bool) -> None:
    double = _BootstrapDouble()
    process = _bs_process(double, config_present=config_present)
    result = await _bs_read(process)
    # The default reply reports no config source.
    if config_present:
        assert result == _bs_refused(BootstrapRefusal.INVALID_PAYLOAD, BootstrapRead.RUNTIME_CONFIG)
        assert double.calls == _BS_ORDER[:2]
    else:
        assert isinstance(result, HumanBootstrapEvidence)


# ------------------------------------------------------------- source sweeps

_BOOTSTRAP_FUNCTIONS = {
    "_read_human_bootstrap",
    "_bootstrap_framed",
    "_call_bootstrap_sdk",
    "_call_strict_sdk",
    "_attempt_human_start",
    "_run_human_start",
    "_start_proof_current",
}
_LEGACY_PATH_NAMES = {
    "parse_tool_result",
    "_result_text",
    "list_tools",
    "discover_fixed_zero",
    "_call_fixed_zero_sdk",
    "_decode_fixed_zero",
    "wait_for",
}


def _module_tree(module: object) -> ast.Module:
    return ast.parse(Path(cast("str", getattr(module, "__file__", ""))).read_text(encoding="utf-8"))


def _referenced(node: ast.AST) -> set[str]:
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    return names | {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}


def test_c2a_bootstrap_path_never_uses_the_legacy_parser_or_discovery() -> None:
    tree = _module_tree(mcp_client_module)
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name in _BOOTSTRAP_FUNCTIONS
    }
    assert set(functions) == _BOOTSTRAP_FUNCTIONS
    for node in functions.values():
        assert not _referenced(node) & _LEGACY_PATH_NAMES
    reader = functions["_read_human_bootstrap"]
    # The reader never routes through the transport's legacy call_tool.
    assert not any(
        isinstance(n, ast.Attribute)
        and n.attr == "call_tool"
        and isinstance(n.value, ast.Name)
        and n.value.id == "self"
        for n in ast.walk(reader)
    )
    # The legacy parser keeps exactly its pre-existing production caller.
    callers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and "parse_tool_result" in {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    }
    assert callers == {"call_tool"}


def test_c2a_reader_has_no_production_caller() -> None:
    package = Path(mcp_client_module.__file__).parent
    references: list[tuple[str, str]] = []
    importers: set[str] = set()
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert node.value != "_read_human_bootstrap", (path, node.lineno)
            if isinstance(node, ast.Attribute | ast.Name):
                name = node.attr if isinstance(node, ast.Attribute) else node.id
                if name == "_read_human_bootstrap":
                    function = parents.get(node)
                    while function is not None and not isinstance(
                        function, ast.FunctionDef | ast.AsyncFunctionDef
                    ):
                        function = parents.get(function)
                    assert isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
                    assert isinstance(node.ctx, ast.Load)
                    references.append((path.name, function.name))
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "roastpilot_agent.human_bootstrap"
            ):
                importers.add(path.name)
            if isinstance(node, ast.Import) and any(
                alias.name == "roastpilot_agent.human_bootstrap" for alias in node.names
            ):
                importers.add(path.name)
    assert references == [("api.py", "_start_mock_human_roast")] * 2
    assert importers == {"mcp_client.py", "api.py", "human_pre_fc_permission.py"}


_ALLOWED_BOOTSTRAP_IMPORTS = {
    "__future__",
    "json",
    "math",
    "dataclasses",
    "enum",
    "typing",
    "roastpilot_agent.human_protection",
    "roastpilot_agent.launch_composition",
}


def test_c2a_domain_imports_are_closed() -> None:
    imported: set[str] = set()
    for node in ast.walk(_module_tree(hb)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            imported.add(node.module)
    assert imported == _ALLOWED_BOOTSTRAP_IMPORTS


@pytest.mark.slow
def test_c2a_domain_import_loads_no_sdk_or_transport() -> None:
    script = (
        "import sys, roastpilot_agent.human_bootstrap\n"
        "bad = sorted(m for m in ('roastpilot_agent.mcp_client', 'mcp', 'anyio', 'yaml',"
        " 'httpx', 'roastpilot_agent.config') if m in sys.modules)\n"
        "print(bad)\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "[]"


# ---------------------------------------------------------- C2b-2A private Start


def _hs_payload() -> dict[str, object]:
    return {
        "session": {
            "session_id": "a" * 32,
            "active": True,
            "phase": "pre_roast",
            "session_purpose": "roast",
            "stopped_at_utc": None,
            "faulted_at_utc": None,
            "first_crack_at_utc": None,
            "log_dir": "discarded-private-path",
        }
    }


def _hs_raw(payload: object) -> CallToolResult:
    return CallToolResult.model_validate(
        {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "structuredContent": payload,
        }
    )


def _hs_decode(payload: object, *, text: str | None = None) -> str | None:
    return hb.decode_start_reply(
        is_error=False,
        content=[{"type": "text", "text": json.dumps(payload) if text is None else text}],
        structured=payload,
    )


async def _hs_ready() -> tuple[MCPServerProcess, _BootstrapDouble, HumanBootstrapEvidence]:
    double = _BootstrapDouble()
    double.replies["start_roast_session"] = _hs_raw(_hs_payload())
    double.replies["set_recording_metadata"] = _hs_raw({"origin": "brazil-santos", "roast_num": 0})
    process = _bs_process(double)
    evidence = await _bs_read(process)
    assert isinstance(evidence, HumanBootstrapEvidence)
    double.calls.clear()
    return process, double, evidence


async def _hs_attempt(
    process: MCPServerProcess,
    evidence: HumanBootstrapEvidence,
    gate: Callable[[], bool] = lambda: True,
    *,
    origin: str | None = None,
    roast_num: int | None = None,
) -> hb.HumanStartResult:
    return await process._attempt_human_start(  # pyright: ignore[reportPrivateUsage]
        evidence, gate=gate, origin=origin, roast_num=roast_num
    )


def _hs_state(process: MCPServerProcess) -> hb.StartAttemptState:
    return process._human_start_state  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [False, True])
async def test_c2b_start_accepts_only_projected_identity_and_one_claim(metadata: bool) -> None:
    process, double, evidence = await _hs_ready()
    count = 0

    def gate() -> bool:
        nonlocal count
        count += 1
        return True

    result = await _hs_attempt(
        process,
        evidence,
        gate,
        origin="brazil-santos" if metadata else None,
        roast_num=0 if metadata else None,
    )
    assert result == hb.HumanStartAccepted("a" * 32, process.child_epoch)
    assert count == 2 and _hs_state(process) is hb.StartAttemptState.ACCEPTED
    assert "discarded-private-path" not in repr(result)
    assert double.calls == (
        [("set_recording_metadata", {"origin": "brazil-santos", "roast_num": 0})]
        if metadata
        else []
    ) + [("start_roast_session", hb.start_arguments())]
    previous = _hs_state(process)
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert _hs_state(process) is previous


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["copy", "absent", "session", "record", "epoch"])
async def test_c2b_start_requires_current_issued_proof(cause: str) -> None:
    process, double, evidence = await _hs_ready()
    if cause == "copy":
        evidence = dataclasses.replace(evidence)
    elif cause == "absent":
        process._start_proof = None  # pyright: ignore[reportPrivateUsage]
    elif cause == "session":
        process._session = _BootstrapDouble()  # pyright: ignore[reportPrivateUsage]
    elif cause == "record":
        _bs_bind(process, _bs_evidence(_bs_capture()))
    else:
        process._child_epoch += 1  # pyright: ignore[reportPrivateUsage]
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(hb.StartRefusal.NO_PROOF)
    assert _hs_state(process) is hb.StartAttemptState.REFUSED_BEFORE_CLAIM
    assert double.calls == []


@pytest.mark.asyncio
async def test_c2b_failed_reread_invalidates_old_proof_and_never_resets_slot() -> None:
    process, double, evidence = await _hs_ready()
    double.replies["get_server_info"] = RuntimeError("synthetic")
    assert isinstance(await _bs_read(process), HumanBootstrapRefused)
    double.calls.clear()
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(hb.StartRefusal.NO_PROOF)
    process._replace_session(_BootstrapDouble())  # pyright: ignore[reportPrivateUsage]
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert double.calls == []


@pytest.mark.asyncio
async def test_c2b_overlapping_read_cannot_republish_old_proof() -> None:
    process, double, original = await _hs_ready()
    entered, release = asyncio.Event(), asyncio.Event()
    real_call = double.call_tool
    first = True

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        nonlocal first
        if first:
            first = False
            entered.set()
            await release.wait()
        return await real_call(name, arguments)

    double.call_tool = call
    old = asyncio.create_task(_bs_read(process))
    await entered.wait()
    latest = await _bs_read(process)
    assert isinstance(latest, HumanBootstrapEvidence)
    release.set()
    prior = await old
    assert isinstance(prior, HumanBootstrapEvidence) and prior is not latest
    double.calls.clear()
    assert await _hs_attempt(process, prior) == hb.HumanStartRefused(hb.StartRefusal.NO_PROOF)
    assert double.calls == [] and original is not latest


@pytest.mark.parametrize(
    ("origin", "number"),
    [
        (None, 0),
        ("brazil", None),
        ("", 0),
        ("B", 0),
        ("-b", 0),
        ("b-", 0),
        ("b--c", 0),
        ("é", 0),
        ("a" * 201, 0),
        ("a", True),
        ("a", -1),
        ("a", 2**63),
    ],
)
@pytest.mark.asyncio
async def test_c2b_metadata_invalid_pair_refuses_before_io(origin: object, number: object) -> None:
    process, double, evidence = await _hs_ready()
    result = await _hs_attempt(
        process, evidence, origin=cast("str | None", origin), roast_num=cast("int | None", number)
    )
    assert result == hb.HumanStartRefused(hb.StartRefusal.INVALID_METADATA_REQUEST)
    assert double.calls == []


@pytest.mark.parametrize("number", [0, 2**63 - 1])
def test_c2b_metadata_boundary(number: int) -> None:
    assert hb.valid_start_metadata("a" * 200, number)
    assert hb.valid_start_metadata(None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["error", "echo", "exception", "timeout"])
async def test_c2b_metadata_failure_never_claims_start(fault: str) -> None:
    process, double, evidence = await _hs_ready()
    if fault == "error":
        double.replies["set_recording_metadata"] = CallToolResult(content=[], isError=True)
    elif fault == "echo":
        double.replies["set_recording_metadata"] = _hs_raw({"origin": "foreign", "roast_num": 0})
    elif fault == "exception":
        double.replies["set_recording_metadata"] = RuntimeError("discard me")
    else:
        process._config = MCPConfig(call_timeout_seconds=0.01)  # pyright: ignore[reportPrivateUsage]
        double.replies["set_recording_metadata"] = _Hang()
    gates: list[bool] = []
    result = await _hs_attempt(
        process, evidence, lambda: gates.append(True) is None, origin="brazil-santos", roast_num=0
    )
    assert result == hb.HumanStartRefused(hb.StartRefusal.METADATA_FAILED)
    assert gates == [] and _hs_state(process) is hb.StartAttemptState.REFUSED_BEFORE_CLAIM
    assert [n for n, _ in double.calls] == ["set_recording_metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["metadata", "pre_gate", "reply", "post_gate"])
@pytest.mark.parametrize("change", ["session", "epoch", "record", "proof"])
async def test_c2b_displacement_boundaries(site: str, change: str) -> None:
    process, double, evidence = await _hs_ready()

    def displace() -> None:
        if change == "session":
            process._session = _BootstrapDouble()  # pyright: ignore[reportPrivateUsage]
        elif change == "epoch":
            process._child_epoch += 1  # pyright: ignore[reportPrivateUsage]
        elif change == "record":
            _bs_bind(process, _bs_evidence(_bs_capture()))
        else:
            process._start_proof = None  # pyright: ignore[reportPrivateUsage]

    gates = 0

    def gate() -> bool:
        nonlocal gates
        gates += 1
        if (site == "pre_gate" and gates == 1) or (site == "post_gate" and gates == 2):
            displace()
        return True

    if site in ("metadata", "reply"):
        double.during["set_recording_metadata" if site == "metadata" else "start_roast_session"] = (
            displace
        )
    result = await _hs_attempt(process, evidence, gate, origin="brazil-santos", roast_num=0)
    claimed = site in ("reply", "post_gate")
    assert result == (
        hb.HumanStartUncertain(hb.StartUncertainty.DISPLACED_AFTER_CLAIM)
        if claimed
        else hb.HumanStartRefused(hb.StartRefusal.DISPLACED_BEFORE_CLAIM)
    )
    assert gates == {"metadata": 0, "pre_gate": 1, "reply": 1, "post_gate": 2}[site]
    assert sum(name == "start_roast_session" for name, _ in double.calls) == int(claimed)


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_kind", ["false", "integer", "text", "raise", "coroutine"])
@pytest.mark.parametrize("post", [False, True])
async def test_c2b_gate_requires_exact_true(gate_kind: str, post: bool) -> None:
    process, double, evidence = await _hs_ready()
    gates = 0
    coroutine = None

    async def wrong_async() -> bool:
        raise AssertionError("gate coroutine was awaited")

    def gate() -> bool:
        nonlocal gates, coroutine
        gates += 1
        if post and gates == 1:
            return True
        if gate_kind == "raise":
            raise RuntimeError("synthetic")
        if gate_kind == "coroutine":
            coroutine = wrong_async()
            return cast("bool", coroutine)
        return cast("bool", {"false": False, "integer": 1, "text": "true"}[gate_kind])

    assert await _hs_attempt(process, evidence, gate) == (
        hb.HumanStartUncertain(hb.StartUncertainty.AUTHORITY_LOST)
        if post
        else hb.HumanStartRefused(hb.StartRefusal.GATE_REFUSED)
    )
    assert gates == 1 + int(post)
    assert len(double.calls) == int(post)
    if coroutine is not None:
        assert coroutine.cr_frame is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["error", "invalid", "exception", "timeout"])
async def test_c2b_after_claim_faults_retain_uncertainty(fault: str) -> None:
    process, double, evidence = await _hs_ready()
    expected = hb.StartUncertainty.TRANSPORT_FAILED
    if fault == "error":
        double.replies["start_roast_session"] = CallToolResult(content=[], isError=True)
        expected = hb.StartUncertainty.PRODUCER_ERROR
    elif fault == "invalid":
        double.replies["start_roast_session"] = _hs_raw({"session": {}})
        expected = hb.StartUncertainty.INVALID_REPLY
    elif fault == "exception":
        double.replies["start_roast_session"] = RuntimeError("private")
    else:
        process._config = MCPConfig(call_timeout_seconds=0.01)  # pyright: ignore[reportPrivateUsage]
        double.replies["start_roast_session"] = _Hang()
    gates: list[bool] = []
    assert await _hs_attempt(
        process, evidence, lambda: gates.append(True) is None
    ) == hb.HumanStartUncertain(expected)
    assert len(gates) == 2 and len(double.calls) == 1
    assert _hs_state(process) is hb.StartAttemptState.CLAIMED
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert len(double.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [False, True])
async def test_c2b_cancelled_attempt_preserves_claim_and_slot(metadata: bool) -> None:
    process, double, evidence = await _hs_ready()
    name = "set_recording_metadata" if metadata else "start_roast_session"
    entered = asyncio.Event()
    double.during[name] = entered.set
    double.replies[name] = _Hang()
    task = asyncio.create_task(
        _hs_attempt(
            process,
            evidence,
            origin="brazil-santos" if metadata else None,
            roast_num=0 if metadata else None,
        )
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _hs_state(process) is (
        hb.StartAttemptState.REFUSED_BEFORE_CLAIM if metadata else hb.StartAttemptState.CLAIMED
    )
    assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert [n for n, _ in double.calls] == [name]


@pytest.mark.asyncio
async def test_c2b_concurrent_attempt_and_emergency_during_metadata() -> None:
    process, double, evidence = await _hs_ready()
    entered, release = asyncio.Event(), asyncio.Event()
    original = double.call_tool

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        if name == "set_recording_metadata":
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return await original(name, arguments)

    double.call_tool = call
    double.replies["emergency_stop"] = _hs_raw({"session_id": "existing-owner"})
    first = asyncio.create_task(_hs_attempt(process, evidence, origin="brazil-santos", roast_num=0))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert _hs_state(process) is hb.StartAttemptState.RESERVED
        assert await _hs_attempt(process, evidence) == hb.HumanStartRefused(
            hb.StartRefusal.ALREADY_ATTEMPTED
        )
        assert _hs_state(process) is hb.StartAttemptState.RESERVED
        assert await asyncio.wait_for(
            process.call_tool("emergency_stop", {"expected_session_id": "existing-owner"}), 1
        ) == {"session_id": "existing-owner"}
        assert not first.done()
    finally:
        release.set()
    assert isinstance(await asyncio.wait_for(first, 5), hb.HumanStartAccepted)
    assert [n for n, _ in double.calls] == [
        "emergency_stop",
        "set_recording_metadata",
        "start_roast_session",
    ]


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("session_id", "a" * 31),
        ("session_id", "A" * 32),
        ("session_id", "a" * 33),
        ("active", 1),
        ("active", "true"),
        ("phase", "preheating"),
        ("phase", "PRE_ROAST"),
        ("phase", "pre_roast "),
        ("session_purpose", "cold_characterisation"),
        ("stopped_at_utc", "now"),
        ("faulted_at_utc", "now"),
        ("first_crack_at_utc", "now"),
    ],
)
def test_c2b_selected_start_fields_refuse(key: str, bad: object) -> None:
    payload = _hs_payload()
    session = cast("dict[str, object]", payload["session"])
    session[key] = bad
    assert _hs_decode(payload) is None
    assert _hs_decode(_hs_payload()) == "a" * 32


@pytest.mark.parametrize(
    "key",
    [
        "session_id",
        "active",
        "phase",
        "session_purpose",
        "stopped_at_utc",
        "faulted_at_utc",
        "first_crack_at_utc",
    ],
)
def test_c2b_missing_start_fields_refuse(key: str) -> None:
    payload = _hs_payload()
    del cast("dict[str, object]", payload["session"])[key]
    assert _hs_decode(payload) is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 10**400, object(), (1,), b"bad"])
def test_c2b_noncanonical_diagnostic_json_is_refused(bad: object) -> None:
    payload = _hs_payload()
    cast("dict[str, object]", payload["session"])["diagnostic"] = bad
    assert hb.decode_start_reply(is_error=False, content=[], structured=payload) is None


@pytest.mark.parametrize(
    "fault",
    [
        "boolean_alias",
        "number_alias",
        "extra_root",
        "missing_structure",
        "two_blocks",
        "duplicate",
        "nonfinite",
        "overflow",
        "long_text",
        "deep",
        "nodes",
        "long_string",
        "key_type",
    ],
)
def test_c2b_wire_shape_bounds_and_agreement(fault: str) -> None:
    payload = _hs_payload()
    content: object = [{"type": "text", "text": json.dumps(payload)}]
    structured: object = payload
    if fault in ("boolean_alias", "number_alias"):
        cast("dict[str, object]", payload["session"])["diagnostic"] = (
            True if fault == "boolean_alias" else 1
        )
        copy = _bs_copy(payload)
        cast("dict[str, object]", copy["session"])["diagnostic"] = (
            1 if fault == "boolean_alias" else 1.0
        )
        content = [{"type": "text", "text": json.dumps(copy)}]
    elif fault == "extra_root":
        payload["extra"] = None
        content = [{"type": "text", "text": json.dumps(payload)}]
    elif fault == "missing_structure":
        structured = EnvelopeMember.ABSENT
    elif fault == "two_blocks":
        content = cast("list[object]", content) * 2
    elif fault == "duplicate":
        content = [{"type": "text", "text": '{"session":{},"session":{}}'}]
    elif fault in ("nonfinite", "overflow"):
        content = [
            {
                "type": "text",
                "text": '{"session":{"diagnostic":'
                + ("NaN" if fault == "nonfinite" else "1e999")
                + "}}",
            }
        ]
    elif fault == "long_text":
        content = [{"type": "text", "text": json.dumps(payload) + " " * 16385}]
    elif fault == "deep":
        nested: object = None
        for _ in range(17):
            nested = [nested]
        payload["diagnostic"] = nested
    elif fault == "nodes":
        payload["diagnostic"] = [None] * 2048
    elif fault == "long_string":
        payload["diagnostic"] = "a" * 16385
    else:
        structured = {1: "invalid"}
    assert hb.decode_start_reply(is_error=False, content=content, structured=structured) is None


@pytest.mark.parametrize("error", [True, 0, 1, "false", None])
def test_c2b_start_envelope_requires_exact_success(error: object) -> None:
    p = _hs_payload()
    assert (
        hb.decode_start_reply(
            is_error=error, content=[{"type": "text", "text": json.dumps(p)}], structured=p
        )
        is None
    )


def test_c2b_private_start_has_no_production_caller() -> None:
    """Pin direct and static reflective references, not arbitrary dynamic indirection."""
    attempt_references: list[tuple[str, str]] = []
    run_references: list[tuple[str, str]] = []
    strict_references: list[tuple[str, str]] = []
    for path in sorted(Path(mcp_client_module.__file__).parent.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            assert not (
                isinstance(node, ast.Attribute)
                and node.attr == "_attempt_human_start"
                and path.name != "api.py"
                or isinstance(node, ast.Name)
                and node.id == "_attempt_human_start"
                or isinstance(node, ast.Constant)
                and node.value == "_attempt_human_start"
            ), path
            if isinstance(node, ast.Constant):
                assert node.value not in ("_run_human_start", "_call_strict_sdk"), path
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in {
                "_attempt_human_start",
                "_run_human_start",
                "_call_strict_sdk",
            }:
                assert path.name == "mcp_client.py"
            if not isinstance(node, ast.Attribute | ast.Name):
                continue
            name = node.attr if isinstance(node, ast.Attribute) else node.id
            if name not in {"_attempt_human_start", "_run_human_start", "_call_strict_sdk"}:
                continue
            function = parents.get(node)
            while function is not None and not isinstance(
                function, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                function = parents.get(function)
            assert isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef), (path, name)
            assert isinstance(node.ctx, ast.Load), (path, name)
            if name == "_attempt_human_start":
                attempt_references.append((path.name, function.name))
            if name == "_run_human_start":
                run_references.append((path.name, function.name))
            if name == "_call_strict_sdk":
                strict_references.append((path.name, function.name))
    assert attempt_references == [("api.py", "_start_mock_human_roast")]
    assert run_references == [("mcp_client.py", "_attempt_human_start")]
    assert strict_references == [
        ("mcp_client.py", "_call_bootstrap_sdk"),
        ("mcp_client.py", "_private_pre_fc_call"),
        ("mcp_client.py", "_drop_beans_exact_session"),
        ("mcp_client.py", "_read_timing_evidence"),
        ("mcp_client.py", "_run_human_start"),
        ("mcp_client.py", "_run_human_start"),
    ]
    functions = {
        node.name: node
        for node in ast.walk(_module_tree(mcp_client_module))
        if isinstance(node, ast.AsyncFunctionDef)
    }
    reservation = functions["_attempt_human_start"]
    invocations = [
        node
        for node in ast.walk(reservation)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == "_run_human_start"
    ]
    assert len(invocations) == 1
    call = cast("ast.Call", invocations[0].value)
    assert ast.unparse(call) == "self._run_human_start(evidence, gate, origin, roast_num)"
    strict_calls = [
        node
        for node in ast.walk(functions["_run_human_start"])
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_call_strict_sdk"
    ]
    assert sorted(ast.unparse(node) for node in strict_calls) == sorted(
        [
            "_call_strict_sdk(proof.session, 'set_recording_metadata', "
            "{'origin': origin, 'roast_num': roast_num})",
            "_call_strict_sdk(proof.session, 'start_roast_session', start_arguments())",
        ]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("displaced", "denied", "fault", "expected"),
    [
        (True, True, "exception", hb.StartUncertainty.DISPLACED_AFTER_CLAIM),
        (False, True, "exception", hb.StartUncertainty.AUTHORITY_LOST),
        (False, False, "exception", hb.StartUncertainty.TRANSPORT_FAILED),
        (False, False, "error", hb.StartUncertainty.PRODUCER_ERROR),
        (False, False, "invalid", hb.StartUncertainty.INVALID_REPLY),
        (True, False, "error", hb.StartUncertainty.DISPLACED_AFTER_CLAIM),
        (False, True, "error", hb.StartUncertainty.AUTHORITY_LOST),
        (True, True, "invalid", hb.StartUncertainty.DISPLACED_AFTER_CLAIM),
        (False, True, "invalid", hb.StartUncertainty.AUTHORITY_LOST),
    ],
)
async def test_c2b_reply_failure_precedence(
    displaced: bool, denied: bool, fault: str, expected: hb.StartUncertainty
) -> None:
    process, double, evidence = await _hs_ready()
    if fault == "exception":
        double.replies["start_roast_session"] = RuntimeError("synthetic")
    elif fault == "error":
        double.replies["start_roast_session"] = CallToolResult(content=[], isError=True)
    else:
        double.replies["start_roast_session"] = _hs_raw({"session": {}})
    if displaced:
        double.during["start_roast_session"] = lambda: process._replace_session(None)  # pyright: ignore[reportPrivateUsage]
    calls = 0

    def gate() -> bool:
        nonlocal calls
        calls += 1
        return calls == 1 or not denied

    assert await _hs_attempt(process, evidence, gate) == hb.HumanStartUncertain(expected)
    assert calls == (1 if displaced else 2)
    assert _hs_state(process) is hb.StartAttemptState.CLAIMED
    assert len(double.calls) == 1


@pytest.mark.asyncio
async def test_c2b_metadata_displacement_precedes_its_failed_reply() -> None:
    process, double, evidence = await _hs_ready()
    double.replies["set_recording_metadata"] = RuntimeError("synthetic")
    double.during["set_recording_metadata"] = lambda: process._replace_session(None)  # pyright: ignore[reportPrivateUsage]
    assert await _hs_attempt(process, evidence, origin="brazil-santos", roast_num=0) == (
        hb.HumanStartRefused(hb.StartRefusal.DISPLACED_BEFORE_CLAIM)
    )
    assert [n for n, _ in double.calls] == ["set_recording_metadata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("post", [False, True])
async def test_c2b_gate_exception_does_not_hide_synchronous_displacement(post: bool) -> None:
    process, double, evidence = await _hs_ready()
    calls = 0

    def gate() -> bool:
        nonlocal calls
        calls += 1
        if post and calls == 1:
            return True
        process._replace_session(None)  # pyright: ignore[reportPrivateUsage]
        raise RuntimeError("synthetic")

    assert await _hs_attempt(process, evidence, gate) == (
        hb.HumanStartUncertain(hb.StartUncertainty.DISPLACED_AFTER_CLAIM)
        if post
        else hb.HumanStartRefused(hb.StartRefusal.DISPLACED_BEFORE_CLAIM)
    )
    assert len(double.calls) == int(post)


def test_c2b_json_depth_and_node_limits_have_positive_boundary_controls() -> None:
    payload = _hs_payload()
    session = cast("dict[str, object]", payload["session"])
    session["diagnostic"] = [None] * (2048 - 11)
    assert _hs_decode(payload) == "a" * 32
    cast("list[object]", session["diagnostic"]).append(None)
    assert _hs_decode(payload) is None
    session.pop("diagnostic")
    nested: object = None
    for _ in range(13):
        nested = [nested]
    session["diagnostic"] = nested
    assert _hs_decode(payload) == "a" * 32
    session["diagnostic"] = [[[nested]]]
    assert _hs_decode(payload) is None


@pytest.mark.parametrize(
    "fault", ["bad_key", "huge_dict", "nonfinite", "huge_int", "unsupported", "bad_text"]
)
def test_c2b_json_untrusted_shape_is_bounded_before_agreement(fault: str) -> None:
    p = _hs_payload()
    if fault == "bad_key":
        p["a" * 16385] = None
    elif fault == "huge_dict":
        p["diag"] = dict.fromkeys(map(str, range(2048)))
    elif fault == "nonfinite":
        p["diag"] = [[float("nan")]]
    elif fault == "huge_int":
        p["diag"] = 10**400
    elif fault == "unsupported":
        p["diag"] = object()
    text = json.dumps(_hs_payload()) if fault == "unsupported" else json.dumps(p)
    if fault == "bad_text":
        text = "[]"
    assert _hs_decode(p, text=text) is None


@pytest.mark.parametrize(
    "content",
    [
        None,
        (),
        [],
        [{"type": "text", "text": "{}", "extra": 1}],
        [{"type": "image", "text": "{}"}],
        [{"type": "text", "text": 1}],
    ],
)
def test_c2b_single_text_is_required(content: object) -> None:
    assert hb.decode_start_reply(is_error=False, content=content, structured=_hs_payload()) is None


@pytest.mark.asyncio
async def test_c2b_slot_cannot_reset_on_successful_reread_or_stop() -> None:
    process, double, evidence = await _hs_ready()
    assert _hs_state(process) is hb.StartAttemptState.UNATTEMPTED
    assert await _hs_attempt(process, evidence, lambda: False) == hb.HumanStartRefused(
        hb.StartRefusal.GATE_REFUSED
    )
    new = await _bs_read(process)
    assert isinstance(new, HumanBootstrapEvidence)
    await process.stop()
    assert await _hs_attempt(process, new) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert all(name != "start_roast_session" for name, _ in double.calls)


@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("a" * 16384, True),
        ("a" * 16385, False),
        ({"a" * 16384: None}, True),
        ({"a" * 16385: None}, False),
        ({1: None}, False),
        ([None] * 2047, True),
        ([None] * 2048, False),
        (None, True),
        (True, True),
        (1, True),
        (1.0, True),
        (float("nan"), False),
        (float("inf"), False),
        (10**400, False),
        ((None,), False),
    ],
)
def test_c2b_bounded_json_checks_before_representation_comparison(
    value: object, accepted: bool
) -> None:
    """Independent shape bounds apply before cross-representation recursion."""
    assert hb._bounded_start_json(value) is accepted  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize(("number", "echo"), [(0, False), (1, True), (0, 0.0), (0, "extra")])
async def test_c2b_metadata_echo_is_exactly_typed(number: int, echo: object) -> None:
    process, double, evidence = await _hs_ready()
    payload: dict[str, object] = {"origin": "brazil-santos", "roast_num": echo}
    if echo == "extra":
        payload = {"origin": "brazil-santos", "roast_num": number, "extra": None}
    double.replies["set_recording_metadata"] = _hs_raw(payload)
    gates = 0

    def gate() -> bool:
        nonlocal gates
        gates += 1
        return True

    assert await _hs_attempt(process, evidence, gate, origin="brazil-santos", roast_num=number) == (
        hb.HumanStartRefused(hb.StartRefusal.METADATA_FAILED)
    )
    assert gates == 0
    assert double.calls == [
        ("set_recording_metadata", {"origin": "brazil-santos", "roast_num": number})
    ]
    assert _hs_state(process) is hb.StartAttemptState.REFUSED_BEFORE_CLAIM

    control, control_double, control_evidence = await _hs_ready()
    control_double.replies["set_recording_metadata"] = _hs_raw(
        {"origin": "brazil-santos", "roast_num": number}
    )
    assert await _hs_attempt(
        control, control_evidence, gate, origin="brazil-santos", roast_num=number
    ) == hb.HumanStartAccepted("a" * 32, control.child_epoch)
    assert gates == 2
    assert [name for name, _ in control_double.calls] == [
        "set_recording_metadata",
        "start_roast_session",
    ]


@pytest.mark.asyncio
async def test_c2b_old_read_after_latest_failure_cannot_resurrect_proof() -> None:
    process, double, original = await _hs_ready()
    entered, release = asyncio.Event(), asyncio.Event()
    real_call = double.call_tool
    first = True

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        nonlocal first
        if first:
            first = False
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return await real_call(name, arguments)

    double.call_tool = call
    old = asyncio.create_task(_bs_read(process))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        double.replies["get_server_info"] = RuntimeError("synthetic latest read failure")
        latest = await _bs_read(process)
        assert latest == _bs_refused(BootstrapRefusal.READ_FAILED, BootstrapRead.SERVER_INFO)
        double.replies["get_server_info"] = CallToolResult.model_validate(
            _bs_raw(BootstrapRead.SERVER_INFO)
        )
        release.set()
        prior = await asyncio.wait_for(old, 5)
    finally:
        release.set()
        if not old.done():
            old.cancel()
            with suppress(asyncio.CancelledError):
                await old
    assert isinstance(prior, HumanBootstrapEvidence) and prior is not original
    assert [name for name, _ in double.calls] == [
        "get_server_info",
        "get_server_info",
        "get_runtime_config",
        "get_capture_evidence",
    ]
    double.calls.clear()
    gates = 0

    def gate() -> bool:
        nonlocal gates
        gates += 1
        return True

    assert await _hs_attempt(process, prior, gate) == hb.HumanStartRefused(hb.StartRefusal.NO_PROOF)
    assert gates == 0 and double.calls == []


def _hs_depth_payload(containers: int, tail: str) -> dict[str, object]:
    payload = _hs_payload()
    nested: object = {} if tail == "dict" else []
    for _ in range(containers - 3):
        nested = [nested]
    cast("dict[str, object]", payload["session"])["diagnostic"] = nested
    return payload


@pytest.mark.parametrize("tail", ["dict", "list"])
@pytest.mark.parametrize("representation", ["text", "structured", "both"])
def test_c2b_exact_container_depth_bound(
    tail: str, representation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid = _hs_depth_payload(16, tail)
    invalid = _hs_depth_payload(17, tail)
    assert _hs_decode(valid) == "a" * 32
    assert _hs_decode(invalid) is None

    def comparison_must_not_run(*_: object) -> bool:
        pytest.fail("unbounded representation reached agreement comparison")

    monkeypatch.setattr(hb, "_same", comparison_must_not_run)
    structured = invalid if representation in ("structured", "both") else valid
    text = invalid if representation in ("text", "both") else valid
    assert _hs_decode(structured, text=json.dumps(text)) is None


@pytest.mark.parametrize("leaf", [None, True, 1, 1.0, "leaf"])
def test_c2b_scalar_leaf_at_depth_sixteen_is_permitted(leaf: object) -> None:
    payload = _hs_payload()
    nested = leaf
    for _ in range(14):
        nested = [nested]
    cast("dict[str, object]", payload["session"])["diagnostic"] = nested
    assert _hs_decode(payload) == "a" * 32


@pytest.mark.asyncio
async def test_c2b_final_gate_reaches_original_sdk_before_scheduled_replacement() -> None:
    """Claim and original-session SDK entry precede callbacks queued by the gate."""
    process, double, evidence = await _hs_ready()
    original = double.call_tool
    order: list[str] = []
    entries: list[tuple[object, hb.StartAttemptState]] = []
    gates = 0

    def replace() -> None:
        order.append("replacement")
        process._replace_session(None)  # pyright: ignore[reportPrivateUsage]

    def gate() -> bool:
        nonlocal gates
        gates += 1
        order.append("gate")
        asyncio.get_running_loop().call_soon(replace)
        return True

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        # Record synchronously, before the fake's first suspension.
        order.append("sdk-entry")
        entries.append((process._session, _hs_state(process)))  # pyright: ignore[reportPrivateUsage]
        return await original(name, arguments)

    double.call_tool = call
    assert await _hs_attempt(process, evidence, gate) == hb.HumanStartUncertain(
        hb.StartUncertainty.DISPLACED_AFTER_CLAIM
    )
    assert len(entries) == 1
    assert entries[0][0] is double, "stale session entered SDK after gate"
    assert entries[0][1] is hb.StartAttemptState.CLAIMED
    assert order == ["gate", "sdk-entry", "replacement"]
    assert double.calls == [
        ("start_roast_session", {"purpose": "roast", "first_crack_observer_ack": "manual/v1"})
    ]
    assert gates == 1


@pytest.mark.asyncio
async def test_c2b_reread_clears_proof_before_first_suspension() -> None:
    process, double, evidence = await _hs_ready()
    entered, release = asyncio.Event(), asyncio.Event()
    original = double.call_tool
    gates = 0

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        if name == "get_server_info":
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return await original(name, arguments)

    def gate() -> bool:
        nonlocal gates
        gates += 1
        return True

    double.call_tool = call
    read = asyncio.create_task(_bs_read(process))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert await _hs_attempt(process, evidence, gate) == hb.HumanStartRefused(
            hb.StartRefusal.NO_PROOF
        )
        assert gates == 0 and double.calls == []
    finally:
        release.set()
        result = await asyncio.wait_for(read, 5)
    assert isinstance(result, HumanBootstrapEvidence)
    assert double.calls == _BS_ORDER


@pytest.mark.asyncio
async def test_c2b_equal_value_reread_displaces_claimed_start() -> None:
    process, double, evidence = await _hs_ready()
    entered, release = asyncio.Event(), asyncio.Event()
    original = double.call_tool
    gates = 0

    async def call(name: str, arguments: dict[str, object] | None = None) -> object:
        if name == "start_roast_session":
            entered.set()
            await asyncio.wait_for(release.wait(), 5)
        return await original(name, arguments)

    def gate() -> bool:
        nonlocal gates
        gates += 1
        return True

    double.call_tool = call
    attempt = asyncio.create_task(_hs_attempt(process, evidence, gate))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert _hs_state(process) is hb.StartAttemptState.CLAIMED
        fresh = await _bs_read(process)
        assert isinstance(fresh, HumanBootstrapEvidence)
        assert fresh == evidence and fresh is not evidence
        assert gates == 1
    finally:
        release.set()
        result = await asyncio.wait_for(attempt, 5)
    assert result == hb.HumanStartUncertain(hb.StartUncertainty.DISPLACED_AFTER_CLAIM)
    assert gates == 1
    assert double.calls == [
        *_BS_ORDER,
        ("start_roast_session", {"purpose": "roast", "first_crack_observer_ack": "manual/v1"}),
    ]
    assert await _hs_attempt(process, fresh, gate) == hb.HumanStartRefused(
        hb.StartRefusal.ALREADY_ATTEMPTED
    )
    assert gates == 1
    assert sum(name == "start_roast_session" for name, _ in double.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_c2b_invalid_proof_precedes_malformed_metadata(stale: bool) -> None:
    process, double, evidence = await _hs_ready()
    if stale:
        fresh = await _bs_read(process)
        assert isinstance(fresh, HumanBootstrapEvidence) and fresh is not evidence
        double.calls.clear()
    else:
        evidence = dataclasses.replace(evidence)
    gates = 0

    def gate() -> bool:
        nonlocal gates
        gates += 1
        return True

    assert await _hs_attempt(process, evidence, gate, origin="", roast_num=0) == (
        hb.HumanStartRefused(hb.StartRefusal.NO_PROOF)
    )
    assert gates == 0 and double.calls == []
    control, control_double, issued = await _hs_ready()
    assert await _hs_attempt(control, issued, gate, origin="", roast_num=0) == (
        hb.HumanStartRefused(hb.StartRefusal.INVALID_METADATA_REQUEST)
    )
    assert gates == 0 and control_double.calls == []
