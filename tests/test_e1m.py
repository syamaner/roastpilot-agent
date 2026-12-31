# pyright: reportPrivateUsage=false
"""Hardware-free behavioural contract for immutable start-only run provenance."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import aiosqlite
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import roastpilot_agent.store as store_module
from roastpilot_agent.api import RoastService, create_app
from roastpilot_agent.config import AppConfig
from roastpilot_agent.models import RoastDetail, RoastPhase, RoastProfile, StartRoastRequest
from roastpilot_agent.store import MIGRATIONS, PersistedRun, RoastStore
from tests.test_api import _profile
from tests.test_store import fetch_one, historical_seeded_store


@pytest_asyncio.fixture
async def store(tmp_path: Path) -> AsyncIterator[RoastStore]:
    """Yield an initialized store and close it after the test."""
    instance = RoastStore(tmp_path / "api.sqlite3")
    await instance.initialize()
    try:
        yield instance
    finally:
        await instance.close()


@pytest.fixture
def service(store: RoastStore) -> RoastService:
    """Build the service using the module-local store."""
    return RoastService(store)


@pytest_asyncio.fixture
async def client(service: RoastService) -> AsyncIterator[AsyncClient]:
    """Yield an ASGI client and shut down its service afterwards."""
    app = create_app(service)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as instance:
        yield instance
    await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [True, False, None])
async def test_marker_capture(client: AsyncClient, store: RoastStore, marker: bool | None) -> None:
    body = _profile().model_dump()
    if marker is not None:
        body["test_run"] = marker
    response = await client.post("/api/roasts", json=body)
    assert response.status_code == 201
    assert "test_run" not in response.json()
    row = await fetch_one(store, "SELECT test_run, profile_json FROM roast_runs")
    assert row == (None if marker is None else int(marker), _profile().model_dump_json())
    assert "test_run" not in json.loads(str(row[1]))
    # An explicit opposite retry, including a lost-response retry, cannot exchange intent.
    retry = await client.post("/api/roasts", json={**body, "test_run": not marker})
    assert retry.status_code == 409
    assert await fetch_one(store, "SELECT test_run, profile_json FROM roast_runs") == row


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [None, 1, 0, "true"])
async def test_invalid_marker(
    client: AsyncClient,
    service: RoastService,
    store: RoastStore,
    marker: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    touched = Mock(side_effect=AssertionError("start service reached"))
    monkeypatch.setattr(service, "start_roast", touched)
    response = await client.post(
        "/api/roasts", json={**_profile().model_dump(), "test_run": marker}
    )
    assert response.status_code == 422
    touched.assert_not_called()
    assert await fetch_one(store, "SELECT COUNT(*) FROM roast_runs") == (0,)


def test_marker_schema(service: RoastService) -> None:
    schema: Any = create_app(service).openapi()
    field = schema["components"]["schemas"]["StartRoastRequest"]["properties"]["test_run"]
    assert field == {"type": "boolean", "title": "Test Run"}
    assert StartRoastRequest.model_json_schema()["properties"]["test_run"] == field
    assert "test_run" not in schema["components"]["schemas"]["StartRoastRequest"].get(
        "required", []
    )


@pytest.mark.parametrize(
    "body",
    [
        {
            name: value
            for name, value in _profile().model_dump().items()
            if RoastProfile.model_fields[name].is_required()
        },
        _profile().model_dump(),
        {
            "name": "  Complete profile  ",
            "bean_origin": "  Guji  ",
            "bean_varietal": "  Heirloom  ",
            "country": "  Ethiopia  ",
            "farm": "  Test co-op  ",
            "description": "  Natural; cocoa; secondary bean: Brazil  ",
            "bean_species": "arabica",
            "is_blend": True,
            "processing": "natural",
            "altitude_m": 2100,
            "source_url": "  https://beans.example.test/products/guji?lot=42  ",
            "charge_guidance_min_c": 179.99,
            "charge_guidance_max_c": 180.0,
            "initial_heat_percent": 70,
            "initial_fan_percent": 40,
            "pre_fc_heat": 85,
            "pre_fc_fan": 30,
            "target_drop_temp_c": 195.01,
            "target_development_percent": 18.5,
            "first_crack_bean_temp_c": 195.0,
            "roast_style": "light",
            "bean_weight_grams": 250.0,
        },
    ],
)
def test_profile_projection(body: dict[str, Any]) -> None:
    expected = RoastProfile.model_validate(body)
    projected, marker = StartRoastRequest.model_validate({**body, "test_run": True}).split()
    assert type(projected) is RoastProfile
    assert marker is True
    assert "test_run" not in projected.model_fields_set
    assert "test_run" not in json.loads(projected.model_dump_json())
    if "source_url" in body and body["source_url"] is not None:
        assert projected.source_url == body["source_url"].strip()
    assert projected.model_fields_set == expected.model_fields_set
    assert projected.model_dump_json() == expected.model_dump_json()


@pytest.mark.asyncio
async def test_route_projects_profile(
    client: AsyncClient, service: RoastService, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = service.start_roast

    async def capture(profile: RoastProfile, *, test_run: bool | None = None) -> RoastDetail:
        assert type(profile) is RoastProfile
        assert profile.model_fields_set == _profile().model_fields_set
        return await original(profile, test_run=test_run)

    monkeypatch.setattr(service, "start_roast", capture)
    assert (
        await client.post(
            "/api/roasts", json={**_profile().model_dump(exclude_unset=True), "test_run": True}
        )
    ).status_code == 201


@pytest.mark.asyncio
async def test_service_marker_guard() -> None:
    # Any dependency or admission access fails immediately; only the marker guard may run.
    class Untouchable:
        def __getattribute__(self, name: str) -> Any:
            raise AssertionError(f"dependency touched: {name}")

    with pytest.raises(TypeError, match="test_run"):
        await RoastService.start_roast(Untouchable(), _profile(), test_run=1)  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", [1, "1"])
async def test_store_marker_guard(store: RoastStore, marker: Any) -> None:
    with pytest.raises(TypeError, match="test_run"):
        await store.create_run(
            run_id="invalid",
            profile=_profile(),
            config=AppConfig(),
            agent_phase=RoastPhase.STARTING,
            test_run=marker,
        )
    assert await fetch_one(store, "SELECT COUNT(*) FROM roast_runs") == (0,)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker,completed,target", [(None, False, 1), (False, False, 1), (True, True, 0)]
)
async def test_marker_immutable(
    store: RoastStore, marker: bool | None, completed: bool, target: int
) -> None:
    await store.create_run(
        run_id="run",
        profile=_profile(),
        config=AppConfig(),
        agent_phase=RoastPhase.STARTING,
        test_run=marker,
    )
    if completed:
        await store.complete_run(run_id="run", outcome="completed", agent_phase=RoastPhase.COMPLETE)
    with pytest.raises(aiosqlite.IntegrityError, match="immutable"):
        await store.connection.execute(
            "UPDATE roast_runs SET test_run = ? WHERE id = 'run'", (target,)
        )
    await store.connection.rollback()
    assert await fetch_one(store, "SELECT test_run FROM roast_runs") == (marker,)


@pytest.mark.asyncio
async def test_marker_allows_existing_updates(store: RoastStore, service: RoastService) -> None:
    for run_id in ("complete", "retired"):
        await store.create_run(
            run_id=run_id,
            profile=_profile(),
            config=AppConfig(),
            agent_phase=RoastPhase.STARTING,
            test_run=True,
        )
    await store.complete_run(
        run_id="complete", outcome="completed", agent_phase=RoastPhase.COMPLETE
    )
    assert await fetch_one(store, "SELECT test_run FROM roast_runs WHERE id='complete'") == (1,)
    await store.set_operator_rating("complete", rating=4, notes="local")
    assert await fetch_one(store, "SELECT test_run FROM roast_runs WHERE id='complete'") == (1,)
    await store.set_run_excluded("complete", excluded=True)
    assert await fetch_one(
        store, "SELECT test_run, operator_rating, excluded FROM roast_runs WHERE id='complete'"
    ) == (1, 4, 1)
    await service._retire_never_dispatched_start("retired")
    assert await fetch_one(
        store, "SELECT test_run, outcome FROM roast_runs WHERE id='retired'"
    ) == (1, "aborted")


@pytest.mark.asyncio
async def test_marker_check(store: RoastStore) -> None:
    with pytest.raises(aiosqlite.IntegrityError, match="CHECK"):
        await store.connection.execute(
            "INSERT INTO roast_runs (id,agent_phase,profile_json,config_json,"
            "started_at_utc,created_at_utc,updated_at_utc,test_run) "
            "VALUES ('bad','starting','{}','{}','now','now','now',2)"
        )
    await store.connection.rollback()


@pytest.mark.asyncio
async def test_v25_preserves_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "old.sqlite3"
    monkeypatch.setattr(store_module, "MIGRATIONS", MIGRATIONS[:24])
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
        assert await old.schema_version() == 24
    finally:
        await old.close()
    monkeypatch.setattr(store_module, "MIGRATIONS", MIGRATIONS)
    new = RoastStore(path)
    try:
        await new.initialize()
        assert await new.schema_version() == 27
        after = await new.connection.execute_fetchall("SELECT * FROM roast_runs ORDER BY id")
        assert [tuple(row) for row in after] == [
            tuple(row) + (None, None, None, None) for row in before
        ]
        for run_id in ("active", "completed", "faulted"):
            with pytest.raises(aiosqlite.IntegrityError, match="immutable"):
                await new.connection.execute(
                    "UPDATE roast_runs SET test_run=1 WHERE id=?", (run_id,)
                )
            await new.connection.rollback()
    finally:
        await new.close()


@pytest.mark.asyncio
async def test_opposite_concurrent_markers(client: AsyncClient, store: RoastStore) -> None:
    responses = await asyncio.gather(
        *(
            client.post("/api/roasts", json={**_profile().model_dump(), "test_run": marker})
            for marker in (True, False)
        )
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    winner = next(
        marker
        for marker, response in zip((True, False), responses, strict=True)
        if response.status_code == 201
    )
    assert await fetch_one(store, "SELECT test_run FROM roast_runs") == (winner,)


def test_no_marker_read_surface() -> None:
    for model in (RoastProfile, RoastDetail, PersistedRun):
        assert "test_run" not in model.model_fields
