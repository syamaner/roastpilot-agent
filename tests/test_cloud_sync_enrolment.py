# pyright: reportPrivateUsage=false
"""Offline enrolment and own-Start identity behavioural contracts."""

import asyncio
import copy
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import roastpilot_agent.mcp_client as mcp_module
import roastpilot_agent.store as store_module
from roastpilot_agent.api import RoastService, create_app
from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
from roastpilot_agent.config import AppConfig
from roastpilot_agent.mcp_client import RoasterControlAdapter, RoasterMCPClient, RunStartIdentity
from roastpilot_agent.models import RoastEventKind, RoastPhase
from roastpilot_agent.store import MIGRATIONS, RoastStore
from tests.test_api import _profile
from tests.test_mcp_client import CANNED
from tests.test_store import fetch_one, historical_seeded_store


@pytest_asyncio.fixture
async def store(tmp_path: Path) -> AsyncIterator[RoastStore]:
    instance = RoastStore(tmp_path / "run.sqlite3")
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


class Wire:
    """Fake wire behind the real typed client and control adapter."""

    def __init__(self) -> None:
        self.session = "private-own-start"
        self.pause: str | None = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls: list[str] = []
        self.requests: list[tuple[str, dict[str, object]]] = []

    async def __call__(self, tool: str, args: dict[str, object]) -> Any:
        self.calls.append(tool)
        self.requests.append((tool, dict(args)))
        session = self.session
        if tool == self.pause:
            self.entered.set()
            await self.release.wait()
        value: Any = copy.deepcopy(CANNED[tool])
        if tool == "start_roast_session":
            value["session"]["session_id"] = session
        elif tool == "get_roast_state":
            value["session_id"] = session
        return value


def adapter(wire: Wire, *, tracked: bool = True) -> RoasterControlAdapter:
    """Build the real adapter with offline proof explicitly opted in."""
    return RoasterControlAdapter(RoasterMCPClient(wire), _track_run_identity=tracked)


def export_result(session: str, ready: bool) -> Any:
    from roastpilot_agent.mcp_client import ExportRoastLogResult

    return ExportRoastLogResult(
        session_id=session,
        ready=ready,
        log_dir="local",
        jsonl_path="local/a",
        csv_path="local/b",
        summary_path="local/c",
        note="",
    )


async def start(
    store: RoastStore,
    *,
    enrolled: bool = True,
    tracked: bool = True,
    consent: bool = True,
    marker: bool = False,
) -> tuple[RoastService, RoasterControlAdapter, Wire, str]:
    """Start through the real API and real adapter over a fake wire."""
    await set_default(store, consent)
    wire = Wire()
    roaster = adapter(wire, tracked=tracked)
    service = RoastService(
        store,
        roaster=roaster,
        run_loop=False,
        _enrol_new_runs=enrolled,
    )
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service)), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/roasts", json={**_profile().model_dump(mode="json"), "test_run": marker}
        )
    assert response.status_code == 201, response.text
    assert service.active_run_id is not None
    return service, roaster, wire, service.active_run_id


async def finish(service: RoastService) -> None:
    """Exercise the real completion transaction after a terminal controller phase."""
    assert service.runner is not None
    service.runner._controller._phase = RoastPhase.COMPLETE
    assert await service.runner._handle_completion()


async def set_default(store: RoastStore, consent: bool) -> None:
    """Change only the appliance default using test-owned SQL."""
    await store.connection.execute(
        "UPDATE cloud_learning_default SET contributes_to_learning=? WHERE id=1", (int(consent),)
    )
    await store.connection.commit()


async def insert(
    store: RoastStore, run_id: str = "run", enrol: Any = False, consent: bool = True
) -> None:
    """Insert synthetic data, setting consent before an enrolled Start."""
    if enrol is True:
        await set_default(store, consent)
    await store.create_run(
        run_id=run_id,
        profile=_profile(),
        config=AppConfig(),
        agent_phase=RoastPhase.STARTING,
        enrol=enrol,
    )


@pytest.mark.asyncio
async def test_v26_upgrade_keeps_history_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "v25.sqlite3"
    monkeypatch.setattr(store_module, "MIGRATIONS", MIGRATIONS[:25])
    old = RoastStore(path)
    try:
        for run_id in ("active", "completed", "faulted"):
            await historical_seeded_store(old, run_id)
            if run_id != "active":
                await old.complete_run(
                    run_id=run_id,
                    outcome=run_id,
                    agent_phase=RoastPhase.COMPLETE
                    if run_id == "completed"
                    else RoastPhase.FAULTED,
                )
        before = await old.connection.execute_fetchall("SELECT * FROM roast_runs ORDER BY id")
        assert await old.schema_version() == 25
    finally:
        await old.close()
    monkeypatch.setattr(store_module, "MIGRATIONS", MIGRATIONS)
    new = RoastStore(path)
    try:
        await new.initialize()
        assert await new.schema_version() == 27
        after = await new.connection.execute_fetchall("SELECT * FROM roast_runs ORDER BY id")
        assert [tuple(r) for r in after] == [tuple(r) + (None, None, None) for r in before]
    finally:
        await new.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("pair", [(1, None), (None, 0), (0, 0), (1, 2)])
async def test_v26_pair_and_domain_checks(
    store: RoastStore, pair: tuple[int | None, int | None]
) -> None:
    # Use INSERT so the immutability trigger cannot mask a missing CHECK.
    await insert(store)
    with pytest.raises(aiosqlite.IntegrityError):
        await store.connection.execute(
            "INSERT INTO roast_runs (id, agent_phase, profile_json, config_json,"
            " started_at_utc, created_at_utc, updated_at_utc, cloud_enrolled, learning_consent) "
            "SELECT 'bad', agent_phase, profile_json, config_json, started_at_utc,"
            " created_at_utc, updated_at_utc, ?, ? FROM roast_runs",
            pair,
        )
    await store.connection.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("enrol,consent", [(False, True), (True, False), (True, True)])
@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("column", ["cloud_enrolled", "learning_consent"])
async def test_v26_enrolment_immutable(
    store: RoastStore, enrol: bool, consent: bool, completed: bool, column: str
) -> None:
    await insert(store, enrol=enrol, consent=consent)
    if completed:
        await store.complete_run(run_id="run", outcome="completed", agent_phase=RoastPhase.COMPLETE)
    target = None if enrol else 1
    with pytest.raises(aiosqlite.IntegrityError, match="immutable"):
        await store.connection.execute(
            f"UPDATE roast_runs SET {column}=? WHERE id='run'", (target,)
        )
    await store.connection.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, 0, 1, ConsentSnapshot(True), object()])
async def test_create_run_enrolment_exact_type(store: RoastStore, value: Any) -> None:
    with pytest.raises(TypeError, match="invalid enrolment"):
        await insert(store, enrol=value)
    assert await fetch_one(store, "SELECT COUNT(*) FROM roast_runs") == (0,)


@pytest.mark.asyncio
@pytest.mark.parametrize("consent", [True, False])
async def test_start_copies_consent(store: RoastStore, consent: bool) -> None:
    service, _, _, run_id = await start(store, consent=consent)
    await finish(service)
    await set_default(store, not consent)
    other = RoastService(store, _enrol_new_runs=True)
    assert await fetch_one(
        store, "SELECT cloud_enrolled, learning_consent FROM roast_runs WHERE id=?", (run_id,)
    ) == (1, int(consent))
    await service.shutdown()
    await other.shutdown()


@pytest.mark.parametrize("mode", ["live_serve_mode", "recording_replay_mode", "_mock_human_start"])
def test_enrolment_rejects_forbidden_modes(mode: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="enrolment unavailable"):
        options: Any = {mode: True}
        RoastService(RoastStore(tmp_path / "unused"), _enrol_new_runs=True, **options)


def test_service_enrolment_exact_type(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="invalid enrolment"):
        RoastService(RoastStore(tmp_path / "unused"), _enrol_new_runs=ConsentSnapshot(True))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_own_start_session_bound_at_completion(store: RoastStore) -> None:
    service, _, wire, _ = await start(store)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (None,)
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        wire.session,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("enrolled,tracked", [(False, True), (True, False), (False, False)])
async def test_unenrolled_completion_stores_no_session(
    store: RoastStore, enrolled: bool, tracked: bool
) -> None:
    service, roaster, _, _ = await start(store, enrolled=enrolled, tracked=tracked)
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (None,)
    if not tracked:
        assert roaster._run_identity_history == {}
        assert roaster.run_start_identity.session_id is None
    await service.shutdown()


@pytest.mark.asyncio
async def test_production_paths_store_null(store: RoastStore) -> None:
    service, _, _, _ = await start(store, enrolled=False)
    await finish(service)
    assert await fetch_one(store, "SELECT cloud_enrolled, learning_consent FROM roast_runs") == (
        None,
        None,
    )
    await service.shutdown()
    # Replay and strict mock cannot opt in; their unmodified create/build calls default to null.
    service = RoastService(store)
    detail = await service.start_roast(_profile())
    assert await fetch_one(
        store, "SELECT cloud_enrolled, learning_consent FROM roast_runs WHERE id=?", (detail.id,)
    ) == (None, None)
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["set_recording_metadata", "start_roast_session"])
async def test_late_start_cannot_bind_new_run(pause: str) -> None:
    wire = Wire()
    wire.pause = pause
    roaster = adapter(wire)
    roaster.reset_session_identity_for_new_run()
    task = asyncio.create_task(
        roaster.start_session(recording_origin="bean", recording_roast_num=1)
    )
    await wire.entered.wait()
    roaster.reset_session_identity_for_new_run()
    wire.release.set()
    await task
    assert roaster.run_start_identity.session_id is None
    assert roaster.run_started_session_id == wire.session  # existing control receipt unchanged


@pytest.mark.asyncio
async def test_second_different_start_unbinds() -> None:
    wire = Wire()
    roaster = adapter(wire)
    await roaster.start_session()
    wire.session = "other"
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None
    wire.session = "private-own-start"
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None


@pytest.mark.asyncio
async def test_old_runner_cannot_bind_new_session(store: RoastStore) -> None:
    service, roaster, wire, _ = await start(store)
    roaster.reset_session_identity_for_new_run()
    wire.session = "next"
    await roaster.start_session()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (None,)
    await service.shutdown()


@pytest.mark.asyncio
async def test_later_telemetry_session_ignored(store: RoastStore) -> None:
    service, roaster, wire, _ = await start(store)
    expected = wire.session
    wire.session = "telemetry-only"
    await roaster.read_telemetry()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (expected,)
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("export", ["absent", "failed", "matching-not-ready"])
async def test_export_failure_keeps_binding(store: RoastStore, export: str) -> None:
    service, _, wire, _ = await start(store)
    if export != "absent":

        class Exporter:
            async def export_roast_log(self) -> Any:
                if export == "failed":
                    raise RuntimeError("private-error")

                return export_result(wire.session, False)

        assert service.runner is not None
        service.runner._exporter = Exporter()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (wire.session,)
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [True, False])
async def test_export_mismatch_unbinds_only(store: RoastStore, ready: bool) -> None:
    import json

    expected = {
        "log_dir": "local",
        "jsonl_path": "local/a",
        "csv_path": "local/b",
        "summary_path": "local/c",
        "ready": ready,
        "note": "",
    }
    observations: list[tuple[object, ...]] = []
    for mismatched in (False, True):
        service, _, wire, run_id = await start(store)
        result = export_result("foreign-private" if mismatched else wire.session, ready)

        class Exporter:
            def __init__(self, value: Any) -> None:
                self.value = value

            async def export_roast_log(self) -> Any:
                return self.value

        assert service.runner is not None
        service.runner._exporter = Exporter(result)
        await finish(service)
        assert await fetch_one(
            store, "SELECT mcp_session_id, outcome FROM roast_runs WHERE id=?", (run_id,)
        ) == (None if mismatched else wire.session, "completed")
        row = await fetch_one(
            store, "SELECT export_manifest_json FROM roast_runs WHERE id=?", (run_id,)
        )
        assert row is not None and isinstance(row[0], str)
        assert json.loads(row[0]) == expected
        assert "foreign-private" not in str(row)
        assert "session_id" not in str(row)
        emitted = [
            event
            for event in service.runner._emitter.peek()
            if event.kind is RoastEventKind.LOGS_EXPORTED
        ]
        assert len(emitted) == 1
        event = emitted[0]
        assert event.kind is RoastEventKind.LOGS_EXPORTED
        assert event.payload == expected
        assert "foreign-private" not in repr(event.payload)
        assert "session_id" not in repr(event.payload)
        observations.append((row, event.kind, event.payload))
        await service.shutdown()
    assert observations[0] == observations[1]


@pytest.mark.asyncio
async def test_reset_during_export_unbinds(store: RoastStore) -> None:
    service, roaster, wire, _ = await start(store)

    class Exporter:
        async def export_roast_log(self) -> Any:

            roaster.reset_session_identity_for_new_run()
            return export_result(wire.session, False)

    assert service.runner is not None
    service.runner._exporter = Exporter()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_identity_error_never_blocks_completion(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, _, _ = await start(store)

    def fail() -> RunStartIdentity:
        raise RuntimeError("private-evidence")

    assert service.runner is not None
    monkeypatch.setattr(service.runner, "_start_identity_source", fail)
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("prior", ["unenrolled", "faulted"])
async def test_session_reuse_never_proves_identity(
    store: RoastStore, prior: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from roastpilot_agent.models import OperatorAction, OperatorActionRequest
    from tests.test_api import _await_durable_open_fault_lease, _d212_request, _fault_ack_state

    wire = Wire()
    roaster = adapter(wire)
    previous = RoastService(store, roaster=roaster, run_loop=False)
    detail = await previous.start_roast(_profile())
    assert previous.runner is not None
    if prior == "faulted":
        await previous.submit_operator_action(
            detail.id,
            OperatorActionRequest(
                action=OperatorAction.EMERGENCY_STOP, payload={"reason": "synthetic"}
            ),
        )
        assert not await previous.runner.tick_once()
        assert previous.runner._controller.phase is RoastPhase.FAULTED
        await _await_durable_open_fault_lease(previous, store, detail.id)
        monkeypatch.setattr(
            roaster,
            "read_fault_acknowledgement_state",
            AsyncMock(return_value=_fault_ack_state(session_id=wire.session)),
        )
        assert (
            await previous.submit_operator_action(detail.id, _d212_request(previous))
        ).result == "accepted"
        assert await previous.runner.tick_once()
    else:
        await finish(previous)
    saved = await store.read_run(detail.id)
    assert saved is not None and saved.outcome == ("faulted" if prior == "faulted" else "completed")
    assert await fetch_one(
        store, "SELECT cloud_enrolled, mcp_session_id FROM roast_runs WHERE id=?", (detail.id,)
    ) == (None, None)
    await previous.shutdown()
    successor = RoastService(store, roaster=roaster, run_loop=False, _enrol_new_runs=True)
    new = await successor.start_roast(_profile())
    await finish(successor)
    assert await fetch_one(
        store, "SELECT outcome, mcp_session_id FROM roast_runs WHERE id=?", (new.id,)
    ) == ("completed", None)
    assert roaster._run_identity_history == {wire.session: 1}
    await successor.shutdown()


@pytest.mark.asyncio
async def test_late_duplicate_invalidates_current_identity() -> None:
    wire = Wire()
    wire.pause = "start_roast_session"
    roaster = adapter(wire)
    roaster.reset_session_identity_for_new_run()
    old = asyncio.create_task(roaster.start_session())
    await wire.entered.wait()
    roaster.reset_session_identity_for_new_run()
    wire.pause = None
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None
    wire.release.set()
    await old
    assert roaster.run_start_identity.session_id is None
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None


@pytest.mark.asyncio
async def test_history_saturation_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_module, "_RUN_IDENTITY_CAPACITY", 1)
    wire = Wire()
    roaster = adapter(wire)
    await roaster.start_session()
    roaster.reset_session_identity_for_new_run()
    wire.session = "second"
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None
    assert len(roaster._run_identity_history) == 1
    assert roaster._run_identity_reason == "invalid identity history"
    roaster.reset_session_identity_for_new_run()
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["_advance_run_identity", "_record_run_start"])
async def test_new_bookkeeping_failure_preserves_local_start(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    wire = Wire()
    roaster = adapter(wire)

    def fail(*args: Any) -> None:
        raise RuntimeError("private-error")

    monkeypatch.setattr(roaster, site, fail)
    service = RoastService(store, roaster=roaster, run_loop=False, _enrol_new_runs=True)
    await service.start_roast(_profile())
    assert service.runner is not None
    assert service.runner._controller.phase is RoastPhase.PREHEATING
    assert roaster.run_started_session_id == wire.session
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_runner_epoch_lookup_failure_is_local_only(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Wire()
    roaster = adapter(wire)

    def fail(self: RoasterControlAdapter) -> RunStartIdentity:
        raise RuntimeError("private-error")

    monkeypatch.setattr(RoasterControlAdapter, "run_start_identity", property(fail))
    service = RoastService(store, roaster=roaster, run_loop=False, _enrol_new_runs=True)
    await service.start_roast(_profile())
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_recovery_builder_has_no_binding_context(store: RoastStore) -> None:
    previous, roaster, _, run_id = await start(store)
    await previous.shutdown()
    # New service with enrolment configured, but recovery cannot establish fresh Start proof.
    recovered = RoastService(store, roaster=roaster, run_loop=False, _enrol_new_runs=True)
    before = roaster.run_started_session_id
    await recovered.recover_on_start()
    assert recovered.active_run_id == run_id and recovered.runner is not None
    assert recovered.runner._controller.phase is RoastPhase.OPERATOR_RECOVERY_REQUIRED
    assert recovered.runner._start_identity_epoch is None
    assert recovered.runner._start_identity_source is None
    assert roaster.run_started_session_id is None
    assert before is not None
    await finish(recovered)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await recovered.shutdown()


@pytest.mark.asyncio
async def test_enrolled_prebound_insert_rejected(store: RoastStore) -> None:
    await insert(store)
    with pytest.raises(aiosqlite.IntegrityError, match="inserted unbound"):
        await store.connection.execute(
            "INSERT INTO roast_runs (id, agent_phase, profile_json, config_json,"
            " started_at_utc, created_at_utc, updated_at_utc, cloud_enrolled,"
            " learning_consent, mcp_session_id) "
            "SELECT 'bad', agent_phase, profile_json, config_json, started_at_utc,"
            " created_at_utc, updated_at_utc, 1, 1, 'prebound' FROM roast_runs"
        )
    await store.connection.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("assignment", ["premature", "faulted"])
async def test_enrolled_assignment_requires_normal_completion(
    store: RoastStore, assignment: str
) -> None:
    await insert(store, enrol=True)
    with pytest.raises(aiosqlite.IntegrityError, match="normal completion"):
        if assignment == "premature":
            await store.connection.execute(
                "UPDATE roast_runs SET mcp_session_id='bad' WHERE id='run'"
            )
        else:
            await store.complete_run(
                run_id="run",
                outcome="faulted",
                agent_phase=RoastPhase.FAULTED,
                mcp_session_id="bad",
            )
    await store.connection.rollback()
    await store.complete_run(run_id="run", outcome="faulted", agent_phase=RoastPhase.FAULTED)
    assert await fetch_one(store, "SELECT outcome, mcp_session_id FROM roast_runs") == (
        "faulted",
        None,
    )


@pytest.mark.asyncio
async def test_existing_session_preserved(store: RoastStore) -> None:
    await insert(store)
    await store.connection.execute("UPDATE roast_runs SET mcp_session_id='existing' WHERE id='run'")
    await store.complete_run(
        run_id="run",
        outcome="completed",
        agent_phase=RoastPhase.COMPLETE,
        mcp_session_id="replacement",
    )
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == ("existing",)


@pytest.mark.parametrize("value", [1, None, "true"])
def test_tracking_requires_exact_boolean(value: Any) -> None:
    with pytest.raises(TypeError, match="invalid identity tracking choice"):
        RoasterControlAdapter(RoasterMCPClient(Wire()), _track_run_identity=value)


def test_identity_exact_types_and_repr() -> None:
    with pytest.raises(TypeError):
        RunStartIdentity(True, "secret")
    with pytest.raises(TypeError):
        RunStartIdentity(0, 1)  # type: ignore[arg-type]
    assert "secret" not in repr(RunStartIdentity(0, "secret"))


@pytest.mark.asyncio
@pytest.mark.parametrize("enrolled", [True, False])
async def test_malformed_export_identity_never_compares(store: RoastStore, enrolled: bool) -> None:
    service, _, _, _ = await start(store, enrolled=enrolled)

    class Hostile(str):
        def __eq__(self, other: object) -> bool:
            raise RuntimeError("private-equality")

        def __ne__(self, other: object) -> bool:
            raise RuntimeError("private-equality")

    class Exporter:
        async def export_roast_log(self) -> Any:
            result = export_result("ignored", False)
            return result.model_copy(update={"session_id": Hostile("private")})

    assert service.runner is not None
    service.runner._exporter = Exporter()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_start_epoch_lookup_failure_preserves_local_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenEpoch(RoasterControlAdapter):
        def __getattribute__(self, name: str) -> Any:
            if name == "_run_identity_epoch":
                raise RuntimeError("private-epoch")
            return super().__getattribute__(name)

    wire = Wire()
    roaster = BrokenEpoch(RoasterMCPClient(wire), _track_run_identity=True)
    await roaster.start_session()
    assert roaster.run_started_session_id == wire.session
    assert roaster._run_identity_reason == "invalid identity history"


@pytest.mark.asyncio
async def test_human_cache_preparation_preserves_run_epoch() -> None:
    from types import SimpleNamespace

    from roastpilot_agent.human_bootstrap import StartAttemptState

    wire = Wire()
    roaster = adapter(wire)
    roaster.reset_session_identity_for_new_run()
    epoch = roaster._run_identity_epoch
    generation = roaster._identity_generation
    roaster._fixed_zero_transport = SimpleNamespace(
        _human_start_state=StartAttemptState.UNATTEMPTED, child_epoch=1
    )  # type: ignore[assignment]
    assert roaster._prepare_human_session_identity()
    assert roaster._run_identity_epoch == epoch
    assert roaster._identity_generation == generation + 1
    await roaster.start_session()
    assert roaster._run_identity_epoch == epoch
    assert roaster._identity_generation == generation + 2


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["reset", "record", "runner_epoch", "start_epoch"])
async def test_bookkeeping_failure_matches_unenrolled_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    from roastpilot_agent.advisor import FakeAdvisor
    from tests.conftest import FakeClock
    from tests.test_api import _live_decision

    async def run(enrolled: bool) -> tuple[Any, ...]:
        database = RoastStore(tmp_path / ("enrolled" if enrolled else "baseline"))
        await database.initialize()
        wire = Wire()

        class FailingAdapter(RoasterControlAdapter):
            break_start_epoch = False

            def __getattribute__(self, name: str) -> Any:
                if name == "_run_identity_epoch" and self.break_start_epoch:
                    raise RuntimeError("private-start-epoch")
                return super().__getattribute__(name)

            async def start_session(self, **kwargs: Any) -> None:
                self.break_start_epoch = enrolled and site == "start_epoch"
                try:
                    await super().start_session(**kwargs)
                finally:
                    self.break_start_epoch = False

            @property
            def run_start_identity(self) -> RunStartIdentity:
                if enrolled and site == "runner_epoch":
                    raise RuntimeError("private-runner-epoch")
                return super().run_start_identity

        control = FailingAdapter(RoasterMCPClient(wire), _track_run_identity=True)

        def fail(*args: Any) -> None:
            raise RuntimeError("private-bookkeeping")

        if enrolled and site in ("reset", "record"):
            monkeypatch.setattr(
                control, "_advance_run_identity" if site == "reset" else "_record_run_start", fail
            )
        clock = FakeClock()
        advisor = FakeAdvisor(default_decision=_live_decision())
        service = RoastService(
            database,
            roaster=control,
            advisor=advisor,
            clock=clock,
            run_loop=False,
            _enrol_new_runs=enrolled,
        )
        try:
            detail = await service.start_roast(_profile())
            assert service.runner is not None
            phases = [service.runner._controller.phase]
            clock.advance(1)
            await service.runner.tick_once()
            phases.append(service.runner._controller.phase)
            await finish(service)
            phases.append(service.runner._controller.phase)
            await service.runner._flush_events()
            events = [
                tuple(r)
                for r in await database.connection.execute_fetchall(
                    "SELECT kind, source, payload_json FROM roast_events ORDER BY id"
                )
            ]
            evaluations = [
                tuple(r)
                for r in await database.connection.execute_fetchall(
                    "SELECT rule, verdict, input_heat, input_fan, adjusted_heat,"
                    " adjusted_fan, reason FROM safety_evaluations ORDER BY id"
                )
            ]
            assert events and evaluations
            assert await fetch_one(
                database, "SELECT outcome, mcp_session_id FROM roast_runs WHERE id=?", (detail.id,)
            ) == ("completed", None)
            return phases, events, evaluations, wire.requests
        finally:
            await service.shutdown()
            await database.close()

    assert await run(True) == await run(False)


@pytest.mark.asyncio
async def test_actual_strict_mock_and_replay_paths_store_null(tmp_path: Path) -> None:
    from roastpilot_agent.human_protection import ControlAuthority
    from roastpilot_agent.models import RestartClearanceRequest
    from roastpilot_agent.replay import create_replay_app
    from tests.test_controller import PROFILE
    from tests.test_mcp_client import _BootstrapDouble, _bs_process, _hs_payload, _hs_raw

    db = RoastStore(tmp_path / "strict.sqlite3")
    await db.initialize()
    double = _BootstrapDouble()
    double.replies["start_roast_session"] = _hs_raw(_hs_payload())
    double.replies["set_recording_metadata"] = _hs_raw(
        {"origin": "ethiopia-harness", "roast_num": 1}
    )
    service = RoastService(
        db,
        mcp=_bs_process(double),
        authority=ControlAuthority.HUMAN,
        run_loop=False,
        _mock_human_start=True,
    )
    try:
        request = RestartClearanceRequest(physical_confirmation=True)
        assert (await service.acknowledge_restart_clearance(request)).cleared
        await service._start_mock_human_roast(PROFILE)
        assert await fetch_one(
            db, "SELECT cloud_enrolled, learning_consent, mcp_session_id FROM roast_runs"
        ) == (None, None, None)
        assert service.runner is not None and service.runner._start_identity_epoch is None
    finally:
        await service.shutdown()
        await db.close()
    fixture = Path(__file__).parent / "fixtures/replay/cooling-complete"
    _, replay, source = await create_replay_app(
        fixture, tmp_path / "replay.sqlite3", step_mode=True
    )
    try:
        assert await fetch_one(
            replay._store, "SELECT cloud_enrolled, learning_consent, mcp_session_id FROM roast_runs"
        ) == (None, None, None)
        assert await fetch_one(replay._store, "SELECT count(*) FROM roast_runs") == (1,)
        # A repeated source start is refused and creates no second persisted run.
        with pytest.raises(RuntimeError, match="already started"):
            await source.start()
        assert await fetch_one(replay._store, "SELECT count(*) FROM roast_runs") == (1,)
    finally:
        await source.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", " padded ", "bad\x00id", "\ud800", "x" * 129])
async def test_malformed_start_identity_fails_closed(value: str) -> None:
    wire = Wire()
    wire.session = value
    control = adapter(wire)
    await control.start_session()
    assert control.run_start_identity.session_id is None
    assert control.run_started_session_id == value
    assert control._run_identity_reason == "invalid identity history"


@pytest.mark.asyncio
async def test_old_fresh_reply_records_history_without_changing_current() -> None:
    wire = Wire()
    wire.pause = "start_roast_session"
    control = adapter(wire)
    control.reset_session_identity_for_new_run()
    old = asyncio.create_task(control.start_session())
    await wire.entered.wait()
    control.reset_session_identity_for_new_run()
    wire.session = "new-current"
    wire.pause = None
    await control.start_session()
    wire.release.set()
    await old
    assert control.run_start_identity.session_id == "new-current"
    assert len(control._run_identity_history) == 2


@pytest.mark.asyncio
async def test_export_identity_attribute_failure_is_neutral_to_local_completion(
    store: RoastStore,
) -> None:
    from types import SimpleNamespace

    service, _, _, _ = await start(store)

    class Result(SimpleNamespace):
        @property
        def session_id(self) -> str:
            raise RuntimeError("private-export-identity")

    class Exporter:
        async def export_roast_log(self) -> Any:
            return Result(
                log_dir="local", jsonl_path="a", csv_path="b", summary_path="c", ready=True, note=""
            )

    assert service.runner is not None
    service.runner._exporter = Exporter()
    await finish(service)
    assert await fetch_one(store, "SELECT outcome, mcp_session_id FROM roast_runs") == (
        "completed",
        None,
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_absent_exporter_is_explicitly_supported(store: RoastStore) -> None:
    service, _, wire, _ = await start(store)
    assert service.runner is not None and service.runner._exporter is None
    await finish(service)
    assert await fetch_one(
        store, "SELECT outcome, mcp_session_id, export_manifest_json FROM roast_runs"
    ) == ("completed", wire.session, None)
    await service.shutdown()


@pytest.mark.asyncio
async def test_late_duplicate_of_older_session_keeps_unrelated_current_claim() -> None:
    wire = Wire()
    control = adapter(wire)
    control.reset_session_identity_for_new_run()
    await control.start_session()
    control.reset_session_identity_for_new_run()
    wire.pause = "start_roast_session"
    old = asyncio.create_task(control.start_session())
    await wire.entered.wait()
    control.reset_session_identity_for_new_run()
    wire.session = "unrelated-current"
    wire.pause = None
    await control.start_session()
    wire.release.set()
    await old
    assert control.run_start_identity.session_id == "unrelated-current"


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", ["set_recording_metadata", "start_roast_session"])
@pytest.mark.parametrize("reset", [False, True])
async def test_pending_start_withholds_until_distinct_resolution(pause: str, reset: bool) -> None:
    wire = Wire()
    control = adapter(wire)
    wire.pause = pause
    old = asyncio.create_task(control.start_session(recording_origin="bean", recording_roast_num=1))
    await wire.entered.wait()
    if reset:
        control.reset_session_identity_for_new_run()
    wire.pause = None
    wire.session = "current"
    await control.start_session()
    assert control.run_start_identity.session_id is None
    wire.release.set()
    await old
    assert control._run_identity_pending == 0
    # Metadata resumes before Start captures its result; same epoch agrees,
    # whereas a prior epoch returning the same ID contradicts the new run.
    expected = "current" if reset and pause == "start_roast_session" else None
    if not reset and pause == "set_recording_metadata":
        expected = "current"
    assert control.run_start_identity.session_id == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "cancelled"])
@pytest.mark.parametrize("pause", ["set_recording_metadata", "start_roast_session"])
async def test_uncertain_start_never_releases_identity(failure: str, pause: str) -> None:
    error = RuntimeError("synthetic Start failure")

    class FailingWire(Wire):
        async def __call__(self, tool: str, args: dict[str, object]) -> Any:
            value = await super().__call__(tool, args)
            if tool == "start_roast_session":
                raise error
            return value

    wire = FailingWire()
    wire.pause = pause
    control = adapter(wire)
    task = asyncio.create_task(
        control.start_session(recording_origin="bean", recording_roast_num=1)
    )
    await wire.entered.wait()
    if failure == "cancelled":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        # Fail the pending underlying call with the original exception object.
        wire.release.set()
        with pytest.raises(RuntimeError) as raised:
            await task
        assert raised.value is error
    control.reset_session_identity_for_new_run()
    wire = Wire()
    control._client = RoasterMCPClient(wire)
    wire.pause = None
    wire.session = "later"
    await control.start_session()
    assert control.run_started_session_id == "later"
    assert control.run_start_identity.session_id is None
    assert control._run_identity_pending == 1


@pytest.mark.asyncio
async def test_reset_does_not_forget_same_epoch_contradiction_history() -> None:
    wire = Wire()
    control = adapter(wire)
    await control.start_session()
    control.reset_session_identity_for_new_run()
    wire.session = "B"
    await control.start_session()
    wire.session = "private-own-start"
    await control.start_session()
    assert control.run_start_identity.session_id is None
    wire.session = "B"
    await control.start_session()
    assert control.run_start_identity.session_id is None


@pytest.mark.asyncio
async def test_completed_unbound_enrolled_run_rejects_late_assignment(store: RoastStore) -> None:
    await insert(store, enrol=True)
    await store.complete_run(run_id="run", outcome="completed", agent_phase=RoastPhase.COMPLETE)
    with pytest.raises(aiosqlite.IntegrityError, match="normal completion"):
        await store.complete_run(
            run_id="run",
            outcome="completed",
            agent_phase=RoastPhase.COMPLETE,
            mcp_session_id="late",
        )
    await store.connection.rollback()
    assert await fetch_one(store, "SELECT outcome, mcp_session_id FROM roast_runs") == (
        "completed",
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [" padded ", "nul\x00value", "\ud800"])
async def test_runner_rejects_malformed_source_identity(store: RoastStore, value: str) -> None:
    service, control, _, _ = await start(store)
    assert service.runner is not None
    service.runner._start_identity_source = lambda: RunStartIdentity(
        control._run_identity_epoch, value
    )
    await finish(service)
    assert await fetch_one(store, "SELECT outcome, mcp_session_id FROM roast_runs") == (
        "completed",
        None,
    )
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize("ready", [True, False])
async def test_export_without_session_preserves_manifest(
    store: RoastStore, missing: bool, ready: bool
) -> None:
    import json
    from types import SimpleNamespace

    service, _, wire, _ = await start(store)
    result = SimpleNamespace(
        log_dir="local", jsonl_path="a", csv_path="b", summary_path="c", ready=ready, note=""
    )
    if not missing:
        result.session_id = None

    class Exporter:
        async def export_roast_log(self) -> Any:
            return result

    assert service.runner is not None
    service.runner._exporter = Exporter()
    await finish(service)
    row = await fetch_one(
        store, "SELECT outcome, mcp_session_id, export_manifest_json FROM roast_runs"
    )
    assert row is not None and row[:2] == ("completed", None if ready else wire.session)
    assert isinstance(row[2], str)
    manifest = json.loads(row[2])
    assert manifest == {
        "log_dir": "local",
        "jsonl_path": "a",
        "csv_path": "b",
        "summary_path": "c",
        "ready": ready,
        "note": "",
    }
    await service.shutdown()


@pytest.mark.asyncio
async def test_second_real_run_copies_changed_consent(store: RoastStore) -> None:
    first, control, wire, first_id = await start(store, consent=True)
    await finish(first)
    await first.shutdown()
    wire.session = "second-session"
    await set_default(store, False)
    second = RoastService(store, roaster=control, run_loop=False, _enrol_new_runs=True)
    detail = await second.start_roast(_profile())
    await finish(second)
    assert await fetch_one(
        store, "SELECT learning_consent FROM roast_runs WHERE id=?", (first_id,)
    ) == (1,)
    assert await fetch_one(
        store, "SELECT learning_consent, mcp_session_id FROM roast_runs WHERE id=?", (detail.id,)
    ) == (0, "second-session")
    await second.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["increment", "release"])
async def test_pending_bookkeeping_failure_preserves_start(site: str) -> None:
    class BrokenCounter(int):
        def __add__(self, other: int) -> int:
            if site == "increment":
                raise RuntimeError("private-counter")
            return self

        def __sub__(self, other: int) -> int:
            raise RuntimeError("private-counter")

    wire = Wire()
    control = adapter(wire)
    control._run_identity_pending = BrokenCounter(0)
    await control.start_session()
    assert control.run_started_session_id == wire.session
    assert control.run_start_identity.session_id is None
    assert control._run_identity_reason == "invalid identity history"
    control.reset_session_identity_for_new_run()
    control._run_identity_pending = 0
    await control.start_session()
    assert control.run_start_identity.session_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("tracked", [False, True])
@pytest.mark.parametrize("pause", ["start_roast_session", "set_recording_metadata"])
async def test_pending_counter_only_tracks_enabled_starts(tracked: bool, pause: str) -> None:
    wire = Wire()
    control = adapter(wire, tracked=tracked)
    await control.start_session()
    assert control._run_identity_pending == 0
    wire.pause = pause
    task = asyncio.create_task(
        control.start_session(recording_origin="bean", recording_roast_num=1)
    )
    await wire.entered.wait()
    assert control._run_identity_pending == int(tracked)
    assert control.run_start_identity.session_id is None
    if not tracked:
        assert control._run_identity_history == {}
    control.reset_session_identity_for_new_run()
    assert control._run_identity_pending == int(tracked)
    wire.release.set()
    await task
    assert control._run_identity_pending == 0
    if not tracked:
        assert control._run_identity_history == {}


@pytest.mark.asyncio
async def test_enrolled_faulted_runner_never_binds_session(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from roastpilot_agent.models import OperatorAction, OperatorActionRequest
    from tests.test_api import _await_durable_open_fault_lease, _d212_request, _fault_ack_state

    service, control, wire, run_id = await start(store)
    assert control.run_start_identity.session_id == wire.session
    assert service.runner is not None
    await service.submit_operator_action(
        run_id,
        OperatorActionRequest(
            action=OperatorAction.EMERGENCY_STOP, payload={"reason": "synthetic"}
        ),
    )
    assert not await service.runner.tick_once()
    assert service.runner._controller.phase is RoastPhase.FAULTED
    assert await fetch_one(
        store, "SELECT cloud_enrolled, mcp_session_id FROM roast_runs WHERE id=?", (run_id,)
    ) == (1, None)
    await _await_durable_open_fault_lease(service, store, run_id)
    monkeypatch.setattr(
        control,
        "read_fault_acknowledgement_state",
        AsyncMock(return_value=_fault_ack_state(session_id=wire.session)),
    )
    assert (
        await service.submit_operator_action(run_id, _d212_request(service))
    ).result == "accepted"
    assert await service.runner.tick_once()
    assert await fetch_one(
        store,
        "SELECT outcome, cloud_enrolled, mcp_session_id FROM roast_runs WHERE id=?",
        (run_id,),
    ) == ("faulted", 1, None)
    assert control.run_start_identity.session_id == wire.session
    await service.shutdown()
