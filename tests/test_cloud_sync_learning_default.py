# pyright: reportPrivateUsage=false
"""Synthetic v27 migration, atomic snapshot and fail-closed completion contracts."""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import aiosqlite
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import roastpilot_agent.store as store_module
from roastpilot_agent.api import RoastService, create_app
from roastpilot_agent.cloud_sync.application import CreateWithheld, CurveWithheld, ExportPreparation
from roastpilot_agent.cloud_sync.intent import ConsentSnapshot
from roastpilot_agent.config import AppConfig
from roastpilot_agent.human_protection import ControlAuthority
from roastpilot_agent.models import RestartClearanceRequest, RoastPhase
from roastpilot_agent.replay import create_replay_app
from roastpilot_agent.store import MIGRATIONS, RoastStore
from tests.test_api import _profile
from tests.test_cloud_sync_enrolment import Wire, adapter, export_result, finish, set_default
from tests.test_controller import PROFILE
from tests.test_mcp_client import _BootstrapDouble, _bs_process, _hs_payload, _hs_raw
from tests.test_store import fetch_one


@pytest_asyncio.fixture
async def store(tmp_path: Path) -> AsyncIterator[RoastStore]:
    """Provide an independently migrated, hardware-free store."""
    instance = RoastStore(tmp_path / "default.sqlite3")
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


async def insert(store: RoastStore, run_id: str = "run", **kwargs: Any) -> None:
    """Exercise the real application insert without overriding its input validation."""
    await store.create_run(
        run_id=run_id,
        profile=_profile(),
        config=AppConfig(),
        agent_phase=RoastPhase.STARTING,
        **kwargs,
    )


async def saved_snapshot(store: RoastStore, run_id: str = "run") -> tuple[Any, ...] | None:
    """Read the exact persisted enrolment and snapshot tuple."""
    rows = await store.connection.execute_fetchall(
        "SELECT cloud_enrolled, learning_consent, learning_default_at_start, test_run"
        " FROM roast_runs WHERE id=?",
        (run_id,),
    )
    rows = list(rows)
    return tuple(rows[0]) if rows else None


@pytest.mark.asyncio
async def test_t1_fresh_default_and_constraints(store: RoastStore) -> None:
    assert await store.schema_version() == 27
    assert await fetch_one(store, "SELECT * FROM cloud_learning_default") == (1, 1)
    assert await fetch_one(store, "SELECT COUNT(*) FROM cloud_learning_default") == (1,)
    for sql, args in (
        ("INSERT INTO cloud_learning_default VALUES (?, ?)", (2, 1)),
        ("INSERT INTO cloud_learning_default VALUES (?, ?)", (1, 1)),
        ("UPDATE cloud_learning_default SET contributes_to_learning=?", (None,)),
        ("UPDATE cloud_learning_default SET contributes_to_learning=?", (2,)),
    ):
        with pytest.raises(aiosqlite.IntegrityError):
            await store.connection.execute(sql, args)
        await store.connection.rollback()
    assert await fetch_one(store, "SELECT * FROM cloud_learning_default") == (1, 1)


async def v26_database(path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Seed all old row states with raw SQL, independent of the v27 create API."""
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "MIGRATIONS", MIGRATIONS[:26])
        old = RoastStore(path)
        await old.initialize()
        try:
            for run_id, enrolled, consent, terminal, session in (
                ("active", None, None, None, None),
                ("active-bound", None, None, None, "original-session"),
                ("completed", None, None, "completed", "completed-session"),
                ("faulted", None, None, "faulted", None),
                ("enrolled-off", 1, 0, None, None),
                ("enrolled-on", 1, 1, None, None),
                ("enrolled-completed-off", 1, 0, "completed", "off-session"),
                ("enrolled-completed-on", 1, 1, "completed", "on-session"),
            ):
                await old.connection.execute(
                    "INSERT INTO roast_runs (id,agent_phase,profile_json,config_json,"
                    "started_at_utc,created_at_utc,updated_at_utc,cloud_enrolled,learning_consent)"
                    " VALUES (?,'starting',?,?,'start','created','updated',?,?)",
                    (run_id, _profile().model_dump_json(), "{}", enrolled, consent),
                )
                if terminal is not None:
                    await old.connection.execute(
                        "UPDATE roast_runs SET outcome=?,agent_phase=?,completed_at_utc='done',"
                        "log_dir='old-log',export_manifest_json='{}',mcp_session_id=? WHERE id=?",
                        (
                            terminal,
                            "complete" if terminal == "completed" else "faulted",
                            session,
                            run_id,
                        ),
                    )
                elif session is not None:
                    await old.connection.execute(
                        "UPDATE roast_runs SET mcp_session_id=? WHERE id=?", (session, run_id)
                    )
            await old.connection.commit()
            assert await old.schema_version() == 26
            return [
                tuple(row)
                for row in await old.connection.execute_fetchall(
                    "SELECT * FROM roast_runs ORDER BY id"
                )
            ]
        finally:
            await old.close()


@pytest.mark.asyncio
async def test_t2_upgrade_preserves_every_value_and_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "v26.sqlite3"
    baseline = await v26_database(path, monkeypatch)
    for _ in range(2):
        upgraded = RoastStore(path)
        await upgraded.initialize()
        try:
            assert await upgraded.schema_version() == 27
            assert await fetch_one(upgraded, "SELECT * FROM cloud_learning_default") == (1, 1)
            rows = await upgraded.connection.execute_fetchall(
                "SELECT * FROM roast_runs ORDER BY id"
            )
            assert [tuple(row) for row in rows] == [row + (None,) for row in baseline]
        finally:
            await upgraded.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("default", [False, True])
@pytest.mark.parametrize("enrol", [False, True])
@pytest.mark.parametrize("marker", [None, False, True])
async def test_t3_exact_snapshot_matrix(
    store: RoastStore, default: bool, enrol: bool, marker: bool | None
) -> None:
    await set_default(store, default)
    await insert(store, enrol=enrol, test_run=marker)
    assert await saved_snapshot(store) == (
        1 if enrol else None,
        int(default) if enrol else None,
        int(default),
        None if marker is None else int(marker),
    )


@pytest.mark.asyncio
async def test_t4_all_start_paths_snapshot(tmp_path: Path, store: RoastStore) -> None:
    await set_default(store, False)
    ordinary = RoastService(store)
    try:
        detail = await ordinary.start_roast(_profile())
        assert await saved_snapshot(store, detail.id) == (None, None, 0, None)
    finally:
        await ordinary.shutdown()
    mock_store = RoastStore(tmp_path / "mock.sqlite3")
    await mock_store.initialize()
    await set_default(mock_store, False)
    wire = _BootstrapDouble()
    wire.replies["start_roast_session"] = _hs_raw(_hs_payload())
    wire.replies["set_recording_metadata"] = _hs_raw({"origin": "ethiopia-harness", "roast_num": 1})
    mock = RoastService(
        mock_store,
        mcp=_bs_process(wire),
        authority=ControlAuthority.HUMAN,
        run_loop=False,
        _mock_human_start=True,
    )
    try:
        assert (
            await mock.acknowledge_restart_clearance(
                RestartClearanceRequest(physical_confirmation=True)
            )
        ).cleared
        detail = await mock._start_mock_human_roast(PROFILE)
        assert await saved_snapshot(mock_store, detail.id) == (None, None, 0, None)
    finally:
        await mock.shutdown()
        await mock_store.close()
    replay_path = tmp_path / "replay.sqlite3"
    replay_store = RoastStore(replay_path)
    await replay_store.initialize()
    await set_default(replay_store, False)
    await replay_store.close()
    _, replay, source = await create_replay_app(
        Path(__file__).parent / "fixtures/replay/cooling-complete", replay_path, step_mode=True
    )
    try:
        assert replay.active_run_id is not None
        assert await saved_snapshot(replay._store, replay.active_run_id) == (None, None, 0, None)
    finally:
        await source.aclose()


@pytest.mark.asyncio
async def test_t5_future_runs_only_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "flip.sqlite3"
    store = RoastStore(path)
    for cycle in range(2):
        await store.initialize()
        try:
            for default in (True, False):
                await set_default(store, default)
                await insert(store, f"{cycle}-{default}", enrol=True)
                assert await saved_snapshot(store, f"{cycle}-{default}") == (
                    1,
                    int(default),
                    int(default),
                    None,
                )
            for past in range(cycle + 1):
                for default in (True, False):
                    assert await saved_snapshot(store, f"{past}-{default}") == (
                        1,
                        int(default),
                        int(default),
                        None,
                    )
        finally:
            await store.close()
        store = RoastStore(path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "original,target", [(None, 0), (None, 1), (0, None), (0, 1), (1, None), (1, 0)]
)
@pytest.mark.parametrize("completed", [False, True])
async def test_t6_snapshot_immutable(
    store: RoastStore, original: int | None, target: int | None, completed: bool
) -> None:
    if original is None:
        await store.connection.execute("DELETE FROM cloud_learning_default")
        await store.connection.commit()
    else:
        await set_default(store, bool(original))
    await insert(store)
    if completed:
        await store.complete_run(run_id="run", outcome="completed", agent_phase=RoastPhase.COMPLETE)
    message = "roast_runs.learning_default_at_start is immutable after insert"
    with pytest.raises(aiosqlite.IntegrityError) as error:
        await store.connection.execute(
            "UPDATE roast_runs SET learning_default_at_start=? WHERE id='run'", (target,)
        )
    assert str(error.value) == message
    await store.connection.rollback()
    assert await saved_snapshot(store) == (None, None, original, None)


@pytest.mark.asyncio
async def test_t7_one_execute_one_commit(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    execute = Mock(wraps=store.connection.execute)
    commit = AsyncMock(wraps=store._commit_connection)
    with monkeypatch.context() as patch:
        patch.setattr(store.connection, "execute", execute)
        patch.setattr(store, "_commit_connection", commit)
        await insert(store, enrol=True)
        assert execute.call_count == 1
        assert commit.await_count == 1
    assert await saved_snapshot(store) == (1, 1, 1, None)


@pytest.mark.asyncio
async def test_t8_interleaved_commit_whole_row(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inserted, release = asyncio.Event(), asyncio.Event()
    commit = store._commit_connection

    async def paused(connection: aiosqlite.Connection) -> None:
        inserted.set()
        await release.wait()
        await commit(connection)

    monkeypatch.setattr(store, "_commit_connection", paused)
    task = asyncio.create_task(insert(store, enrol=True))
    try:
        await asyncio.wait_for(inserted.wait(), timeout=10)
        async with aiosqlite.connect(store._db_path) as observer:
            assert await observer.execute_fetchall("SELECT * FROM roast_runs") == []
            await store.connection.execute(
                "UPDATE cloud_learning_default SET contributes_to_learning=0"
            )
            await store.connection.commit()
            rows = await observer.execute_fetchall(
                "SELECT cloud_enrolled,learning_consent,learning_default_at_start FROM roast_runs"
            )
            assert rows == [(1, 1, 1)]
        release.set()
        await asyncio.wait_for(task, timeout=10)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert await saved_snapshot(store) == (1, 1, 1, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("after_insert", [False, True])
async def test_t8_cancellation_whole_or_absent(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch, after_insert: bool
) -> None:
    entered = asyncio.Event()
    execute = store.connection.execute

    async def paused(sql: str, args: Any) -> Any:
        cursor = await execute(sql, args) if after_insert else None
        entered.set()
        await asyncio.Event().wait()
        return cursor

    with monkeypatch.context() as patch:
        patch.setattr(store.connection, "execute", paused)
        task = asyncio.create_task(insert(store, enrol=True))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    # A different caller can commit the shared connection after cancellation.
    await store.connection.execute("UPDATE cloud_learning_default SET contributes_to_learning=0")
    await store.connection.commit()
    assert await saved_snapshot(store) == ((1, 1, 1, None) if after_insert else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
async def test_t9_t11_missing_default_completion(store: RoastStore, restore: bool) -> None:
    await store.connection.execute("DELETE FROM cloud_learning_default")
    await store.connection.commit()
    wire = Wire()
    service = RoastService(store, roaster=adapter(wire), run_loop=False, _enrol_new_runs=True)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=create_app(service)), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/roasts", json={**_profile().model_dump(mode="json"), "test_run": False}
            )
        assert response.status_code == 201
        run_id = service.active_run_id
        assert run_id is not None and service.runner is not None
        assert service.runner._completion_session_id() == wire.session
        assert await saved_snapshot(store, run_id) == (None, None, None, 0)
        if restore:
            await store.connection.execute("INSERT INTO cloud_learning_default VALUES (1, 1)")
            await store.connection.commit()

        class Exporter:
            async def export_roast_log(self) -> Any:
                return export_result(wire.session, True)

        service.runner._exporter = Exporter()
        await finish(service)
        assert await saved_snapshot(store, run_id) == (None, None, None, 0)
        row = await fetch_one(
            store,
            "SELECT outcome,agent_phase,mcp_session_id,log_dir,export_manifest_json,"
            "completed_at_utc FROM roast_runs WHERE id=?",
            (run_id,),
        )
        assert row is not None and row[:4] == ("completed", "complete", None, "local")
        assert isinstance(row[4], str)
        assert json.loads(row[4])["ready"] is True
        assert row[5] is not None
        preparation = ExportPreparation(store)
        assert isinstance(await preparation.prepare_create(run_id), CreateWithheld)
        assert isinstance(await preparation.prepare_curve(run_id), CurveWithheld)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("default", [False, True])
async def test_t10_known_default_binds_session(store: RoastStore, default: bool) -> None:
    await set_default(store, default)
    wire = Wire()
    service = RoastService(store, roaster=adapter(wire), run_loop=False, _enrol_new_runs=True)
    try:
        detail = await service.start_roast(_profile())
        await finish(service)
        assert await saved_snapshot(store, detail.id) == (1, int(default), int(default), None)
        assert await fetch_one(store, "SELECT mcp_session_id,outcome FROM roast_runs") == (
            wire.session,
            "completed",
        )
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("enrol", [False, True])
async def test_t12_invalid_default_is_unknown(store: RoastStore, enrol: bool) -> None:
    await store.connection.execute("PRAGMA ignore_check_constraints=ON")
    await store.connection.execute("UPDATE cloud_learning_default SET contributes_to_learning=2")
    await store.connection.commit()
    await store.connection.execute("PRAGMA ignore_check_constraints=OFF")
    service = RoastService(store, _enrol_new_runs=enrol)
    try:
        detail = await service.start_roast(_profile())
        assert await saved_snapshot(store, detail.id) == (None, None, None, None)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, 0, 1, ConsentSnapshot(True), object()])
async def test_t13_exact_booleans_before_sql(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    execute = AsyncMock(side_effect=AssertionError("must reject before SQL"))
    with monkeypatch.context() as patch:
        patch.setattr(store.connection, "execute", execute)
        with pytest.raises(TypeError, match="invalid enrolment"):
            await insert(store, enrol=value)
    execute.assert_not_called()
    with pytest.raises(TypeError, match="invalid enrolment"):
        RoastService(store, _enrol_new_runs=value)


@pytest.mark.asyncio
async def test_t13_old_keywords_fail_loudly(store: RoastStore) -> None:
    with pytest.raises(TypeError, match="enrolment"):
        await insert(store, enrolment=ConsentSnapshot(True))
    old_service: Any = {"_start_enrolment": ConsentSnapshot(True)}
    with pytest.raises(TypeError, match="_start_enrolment"):
        RoastService(store, **old_service)
    service = RoastService(store)
    try:
        old_runner: Any = {"_fresh_enrolment": False}
        with pytest.raises(TypeError, match="_fresh_enrolment"):
            await service._build_runner("run", _profile(), **old_runner)
    finally:
        await service.shutdown()


@pytest.mark.parametrize("mode", ["live_serve_mode", "recording_replay_mode", "_mock_human_start"])
def test_t14_restricted_modes(store: RoastStore, mode: str) -> None:
    options: Any = {mode: True}
    with pytest.raises(ValueError, match="enrolment unavailable"):
        RoastService(store, _enrol_new_runs=True, **options)


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
async def test_t14_default_service_unenrolled(store: RoastStore, live: bool) -> None:
    service = RoastService(store, live_serve_mode=live, run_loop=False)
    try:
        assert service._enrol_new_runs is False
        if live:
            # The live path retains its existing restart clearance admission.
            assert service._live_serve_mode is True
        else:
            detail = await service.start_roast(_profile())
            assert await saved_snapshot(store, detail.id) == (None, None, 1, None)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_t15_private_parameters_redacted(
    store: RoastStore, caplog: pytest.LogCaptureFixture
) -> None:
    profile = _profile().model_copy(update={"bean_origin": "private-profile-default-sentinel"})
    with caplog.at_level(logging.DEBUG, logger="aiosqlite"):
        await store.create_run(
            run_id="run",
            profile=profile,
            config=AppConfig(),
            agent_phase=RoastPhase.STARTING,
            enrol=True,
        )
        await store.complete_run(
            run_id="run",
            outcome="completed",
            agent_phase=RoastPhase.COMPLETE,
            mcp_session_id="private-session-default-sentinel",
        )
    assert caplog.records
    assert "private-profile-default-sentinel" not in caplog.text
    assert "private-session-default-sentinel" not in caplog.text
    assert await fetch_one(store, "SELECT mcp_session_id FROM roast_runs") == (
        "private-session-default-sentinel",
    )


@pytest.mark.asyncio
async def test_t16_legacy_and_known_unenrolled_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "old.sqlite3"
    await v26_database(path, monkeypatch)
    upgraded = RoastStore(path)
    await upgraded.initialize()
    try:
        await insert(upgraded, "known-unenrolled")
        for run_id, expected in (
            ("active", None),
            ("active-bound", "original-session"),
            ("enrolled-off", "new-session"),
            ("enrolled-on", "new-session"),
            ("known-unenrolled", "new-session"),
        ):
            await upgraded.complete_run(
                run_id=run_id,
                outcome="completed",
                agent_phase=RoastPhase.COMPLETE,
                mcp_session_id="new-session",
                log_dir="new-log",
                export_manifest={"ready": True},
            )
            row = await fetch_one(
                upgraded,
                "SELECT outcome,agent_phase,mcp_session_id,log_dir,export_manifest_json,"
                "completed_at_utc FROM roast_runs WHERE id=?",
                (run_id,),
            )
            assert row is not None
            assert row[:5] == ("completed", "complete", expected, "new-log", '{"ready": true}')
            assert row[5] is not None
    finally:
        await upgraded.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("default", [False, True])
async def test_t17_unenrolled_runner_has_no_tracker(store: RoastStore, default: bool) -> None:
    await set_default(store, default)
    wire = Wire()
    control = adapter(wire)
    service = RoastService(store, roaster=control, run_loop=False)
    try:
        detail = await service.start_roast(_profile())
        assert service.runner is not None
        assert service.runner._start_identity_epoch is None
        assert service.runner._start_identity_source is None
        assert service.runner._completion_session_id() is None
        assert await saved_snapshot(store, detail.id) == (None, None, int(default), None)
        await finish(service)
        assert await fetch_one(store, "SELECT mcp_session_id,outcome FROM roast_runs") == (
            None,
            "completed",
        )
    finally:
        await service.shutdown()
