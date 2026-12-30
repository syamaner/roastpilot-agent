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
from roastpilot_agent.models import RoastPhase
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

    async def __call__(self, tool: str, args: dict[str, object]) -> Any:
        self.calls.append(tool)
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
    wire = Wire()
    roaster = adapter(wire, tracked=tracked)
    service = RoastService(
        store,
        roaster=roaster,
        run_loop=False,
        _start_enrolment=ConsentSnapshot(consent) if enrolled else None,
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


async def insert(store: RoastStore, run_id: str = "run", enrolment: Any = None) -> None:
    await store.create_run(
        run_id=run_id,
        profile=_profile(),
        config=AppConfig(),
        agent_phase=RoastPhase.STARTING,
        enrolment=enrolment,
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
        assert await new.schema_version() == 26
        after = await new.connection.execute_fetchall("SELECT * FROM roast_runs ORDER BY id")
        assert [tuple(r) for r in after] == [tuple(r) + (None, None) for r in before]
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
@pytest.mark.parametrize("enrolment", [None, ConsentSnapshot(False), ConsentSnapshot(True)])
@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("column", ["cloud_enrolled", "learning_consent"])
async def test_v26_enrolment_immutable(
    store: RoastStore, enrolment: ConsentSnapshot | None, completed: bool, column: str
) -> None:
    await insert(store, enrolment=enrolment)
    if completed:
        await store.complete_run(run_id="run", outcome="completed", agent_phase=RoastPhase.COMPLETE)
    target = 1 if enrolment is None else None
    with pytest.raises(aiosqlite.IntegrityError, match="immutable"):
        await store.connection.execute(
            f"UPDATE roast_runs SET {column}=? WHERE id='run'", (target,)
        )
    await store.connection.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, 1, object()])
async def test_create_run_enrolment_exact_type(store: RoastStore, value: Any) -> None:
    with pytest.raises(TypeError, match="invalid enrolment"):
        await insert(store, enrolment=value)
    assert await fetch_one(store, "SELECT COUNT(*) FROM roast_runs") == (0,)


@pytest.mark.asyncio
@pytest.mark.parametrize("consent", [True, False])
async def test_start_copies_consent(store: RoastStore, consent: bool) -> None:
    service, _, _, run_id = await start(store, consent=consent)
    await finish(service)
    other = RoastService(store, _start_enrolment=ConsentSnapshot(not consent))
    assert await fetch_one(
        store, "SELECT cloud_enrolled, learning_consent FROM roast_runs WHERE id=?", (run_id,)
    ) == (1, int(consent))
    await service.shutdown()
    await other.shutdown()


@pytest.mark.parametrize("mode", ["live_serve_mode", "recording_replay_mode", "_mock_human_start"])
def test_enrolment_rejects_forbidden_modes(mode: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="enrolment unavailable"):
        options: Any = {mode: True}
        RoastService(
            RoastStore(tmp_path / "unused"), _start_enrolment=ConsentSnapshot(True), **options
        )


def test_service_enrolment_exact_type(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="invalid enrolment"):
        RoastService(RoastStore(tmp_path / "unused"), _start_enrolment=True)  # type: ignore[arg-type]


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
    service, _, _, _ = await start(store)

    result = export_result("foreign-private", ready)

    class Exporter:
        async def export_roast_log(self) -> Any:
            return result

    assert service.runner is not None
    service.runner._exporter = Exporter()
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    row = await fetch_one(store, "SELECT export_manifest_json FROM roast_runs")
    assert "foreign-private" not in str(row)
    assert "session_id" not in str(row)
    await service.shutdown()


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
async def test_session_reuse_never_proves_identity(prior: str) -> None:
    wire = Wire()
    roaster = adapter(wire)
    # All successes are tracked regardless of the caller's enrolment/outcome.
    roaster.reset_session_identity_for_new_run()
    await roaster.start_session()
    roaster.reset_session_identity_for_new_run()
    await roaster.start_session()
    assert roaster.run_start_identity.session_id is None
    assert roaster._run_identity_history == {wire.session: 1}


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
    assert roaster.run_start_identity.session_id == wire.session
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
    service = RoastService(
        store, roaster=roaster, run_loop=False, _start_enrolment=ConsentSnapshot(True)
    )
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
    service = RoastService(
        store, roaster=roaster, run_loop=False, _start_enrolment=ConsentSnapshot(True)
    )
    await service.start_roast(_profile())
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id, outcome FROM roast_runs") == (
        None,
        "completed",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_recovery_builder_has_no_binding_context(store: RoastStore) -> None:
    service, _, _, run_id = await start(store)
    runner = await service._build_runner(run_id, _profile())
    assert runner is not None
    assert runner._start_identity_epoch is None
    await finish(service)
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (None,)
    await service.shutdown()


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
    await insert(store, enrolment=ConsentSnapshot(True))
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
