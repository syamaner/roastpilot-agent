"""Offline export orchestration and pure mapping of independent operator intent."""

from roastpilot_agent.cloud_sync.intent import (
    ABSENT,
    Absent,
    PrivateNote,
    RoastSyncState,
)


def apply_operator_edit(
    state: RoastSyncState,
    *,
    rating: int | None | Absent = ABSENT,
    notes: str | None | Absent = ABSENT,
) -> RoastSyncState:
    """Map one edit without acknowledging or persisting any candidate."""
    note = PrivateNote(notes) if type(notes) is str else notes
    return state.edit(operator_rating=rating, operator_notes=note)
