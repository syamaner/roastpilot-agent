# pyright: reportPrivateUsage=false
"""Omission, clear and independent operator intent contracts."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from roastpilot_agent.api import create_app
from roastpilot_agent.cloud_sync.application import apply_operator_edit
from roastpilot_agent.cloud_sync.intent import (
    ABSENT,
    ConsentSnapshot,
    FieldName,
    PrivateNote,
    RoastSyncState,
)
from roastpilot_agent.models import OperatorRatingRequest
from roastpilot_agent.store import RoastStore
from tests.test_cloud_sync_enrolment import finish, start
from tests.test_store import fetch_one

pytest_plugins = ["tests.test_cloud_sync_enrolment"]


@pytest.mark.asyncio
async def test_rating_notes_omit_clear_replace(store: RoastStore) -> None:
    service, _, _, run_id = await start(store)
    await finish(service)
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service)), base_url="http://test"
    ) as client:
        for body, expected in [
            ({"stars": 2, "notes": "private-note"}, "private-note"),
            ({"stars": 3}, "private-note"),
            ({"stars": 4, "notes": None}, None),
            ({"stars": 5, "notes": "replacement"}, "replacement"),
            ({"stars": 1, "notes": ""}, ""),
        ]:
            response = await client.post(f"/api/roasts/{run_id}/rating", json=body)
            assert response.status_code == 200
            assert await fetch_one(
                store, "SELECT operator_rating, operator_notes FROM roast_runs"
            ) == (body["stars"], expected)
    await service.shutdown()


@pytest.mark.asyncio
async def test_rating_omission_is_one_update(
    store: RoastStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, _, run_id = await start(store)
    await finish(service)
    await store.set_operator_rating(run_id, rating=1, notes="saved")
    statements: list[str] = []
    original = store.connection.execute

    def record(sql: str, *args: Any, **kwargs: Any) -> Any:
        statements.append(sql)
        return original(sql, *args, **kwargs)

    monkeypatch.setattr(store.connection, "execute", record)
    await store.set_operator_rating(run_id, rating=4)
    monkeypatch.setattr(store.connection, "execute", original)
    assert len([s for s in statements if s.startswith("UPDATE roast_runs")]) == 1
    assert not any(s.startswith("SELECT") for s in statements)
    assert await fetch_one(store, "SELECT operator_rating, operator_notes FROM roast_runs") == (
        4,
        "saved",
    )
    await service.shutdown()


def test_operator_edit_maps_to_intent() -> None:
    state = RoastSyncState.for_future_roast(
        "00000000-0000-0000-0000-000000000001", ConsentSnapshot(True)
    )
    edited = apply_operator_edit(state, rating=4, notes="private-note")
    candidates = edited.pending_candidates()
    assert [c.field for c in candidates] == list(FieldName)
    assert candidates[0].value == 4
    assert candidates[1].value == PrivateNote("private-note")
    assert all(f.acked_revision == 0 for f in edited.fields)
    omitted = apply_operator_edit(edited, rating=2)
    assert omitted.fields[1] == edited.fields[1]
    assert omitted.fields[0].desired_revision == 2
    cleared = apply_operator_edit(omitted, notes=None)
    assert cleared.fields[1].value is None
    assert cleared.fields[1].desired_revision == 2
    assert "private-note" not in repr(edited)
    assert all(f.acked_revision == 0 for f in cleared.fields)


@pytest.mark.parametrize(
    "body, expected",
    [({"stars": 1}, ABSENT), ({"stars": 1, "notes": None}, None), ({"stars": 1, "notes": ""}, "")],
)
def test_request_schema_unchanged(body: dict[str, Any], expected: object) -> None:
    assert OperatorRatingRequest.model_validate(body).notes_edit() == expected
    assert set(OperatorRatingRequest.model_json_schema()["properties"]) == {"stars", "notes"}
