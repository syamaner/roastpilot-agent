"""Behavioural contract for pure, independently revisioned Cloud intent."""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError, asdict, replace
from itertools import permutations
from pathlib import Path
from typing import Any, cast

import pytest

from roastpilot_agent.cloud_sync.intent import (
    ABSENT,
    MAX_REVISION,
    Blocker,
    CloudIntentError,
    ConsentSnapshot,
    CreateBaseline,
    FieldName,
    FieldState,
    FieldStatus,
    InvalidReceiptError,
    InvalidStateError,
    InvalidTransitionError,
    InvalidValueError,
    PatchCandidate,
    PatchOutcome,
    PatchReceipt,
    PrivateNote,
    ReceiptEffect,
    ReceiptMismatchError,
    RevisionExhaustedError,
    RoastSyncState,
)

RATING, NOTES, LEARNING = tuple(FieldName)
APPLIED = PatchOutcome.APPLIED
REJECTED = PatchOutcome.REJECTED_VALUE
STALE = PatchOutcome.STALE
CONFLICT = PatchOutcome.REVISION_CONFLICT


def fresh() -> RoastSyncState:
    """Build one synthetic future roast with default-on consent."""
    return RoastSyncState.for_future_roast("synthetic-roast", ConsentSnapshot.default_on())


def receipt(
    candidate: PatchCandidate,
    outcome: PatchOutcome = APPLIED,
    accepted: int | None = None,
) -> PatchReceipt:
    """Build a correlated typed receipt."""
    return PatchReceipt(
        candidate,
        candidate.field,
        outcome,
        candidate.revision if accepted is None else accepted,
    )


def learning_two() -> RoastSyncState:
    """Build a synthetic opt-out at revision two."""
    return fresh().edit(contributed_to_learning=False)


def field(state: RoastSyncState, name: FieldName = LEARNING) -> FieldState:
    """Read one field in the closed ordering."""
    return state.fields[tuple(FieldName).index(name)]


def candidate(state: RoastSyncState, name: FieldName = LEARNING) -> PatchCandidate:
    """Read the candidate for one pending field."""
    return next(c for c in state.pending_candidates() if c.field is name)


def test_default_on_snapshot_seeds_learning_true_rev1_pending() -> None:
    s = fresh()
    assert s.fields[0].status is s.fields[1].status is FieldStatus.NO_INTENT
    assert s.pending_candidates() == (PatchCandidate(s.roast_key, LEARNING, 1, True),)
    assert field(s).status is FieldStatus.PENDING


def test_explicit_false_snapshot_still_emits_rev1() -> None:
    s = RoastSyncState.for_future_roast("synthetic", ConsentSnapshot(False))
    assert candidate(s).value is False
    assert candidate(s).revision == 1


@pytest.mark.parametrize("value", [1, None, "true"])
def test_snapshot_rejects_non_bool(value: Any) -> None:
    with pytest.raises(InvalidValueError):
        ConsentSnapshot(value)


def test_later_snapshot_never_changes_existing_state() -> None:
    s = fresh()
    previous = fresh()
    ConsentSnapshot(False)
    assert s == previous
    assert field(s).value is True


def test_create_baseline_is_null_null_false_and_acks_nothing() -> None:
    s = fresh()
    baseline = CreateBaseline(s.roast_key)
    assert baseline.operator_rating is baseline.operator_notes is None
    assert baseline.contributed_to_learning is False
    assert all(f.acked_revision == 0 for f in s.fields)
    assert s == fresh()
    assert not hasattr(s, "acknowledge_create")
    assert not hasattr(baseline, "acknowledge")


def test_skip_vs_clear() -> None:
    s = fresh().edit(operator_rating=4, operator_notes=PrivateNote("note"))
    assert s.edit() == s
    cleared = s.edit(operator_rating=None, operator_notes=None)
    assert cleared.fields[0].value is cleared.fields[1].value is None
    assert all(f.desired_revision == 2 for f in cleared.fields[:2])


def test_empty_note_is_value_not_clear() -> None:
    note = PrivateNote("")
    assert note != None  # noqa: E711
    s = fresh().edit(operator_notes=note)
    assert candidate(s, NOTES).value == PrivateNote("")
    assert cast(PrivateNote, candidate(s, NOTES).value).reveal() == ""


def test_learning_null_and_raw_str_note_rejected() -> None:
    s = fresh()
    with pytest.raises(InvalidValueError):
        s.edit(contributed_to_learning=cast(Any, None))
    with pytest.raises(InvalidValueError):
        s.edit(operator_notes=cast(Any, "private"))
    with pytest.raises(InvalidValueError):
        s.edit(operator_rating=5, operator_notes=cast(Any, "private"))
    assert s == fresh()


@pytest.mark.parametrize("value", [True, 0, 6, 3.0])
def test_rating_exact_int_bounds(value: Any) -> None:
    with pytest.raises(InvalidValueError):
        fresh().edit(operator_rating=value)
    for valid in (1, 5):
        assert candidate(fresh().edit(operator_rating=valid), RATING).value == valid


def test_multi_field_edit_gives_independent_single_field_candidates() -> None:
    s = fresh().edit(operator_rating=3, operator_notes=PrivateNote("n"))
    candidates = s.pending_candidates()
    assert len(candidates) == 3
    assert tuple(c.field for c in candidates) == tuple(FieldName)
    assert tuple(c.value for c in candidates) == (3, PrivateNote("n"), True)
    assert tuple(asdict(candidates[1])) == ("roast_key", "field", "revision", "value")


def test_rejected_note_never_blocks_other_fields() -> None:
    s = fresh().edit(operator_rating=4, operator_notes=PrivateNote("n"))
    s, effect = s.apply_receipt(receipt(candidate(s, NOTES), REJECTED, 0))
    assert effect is ReceiptEffect.REJECTED
    assert field(s, NOTES).status is FieldStatus.REJECTED
    assert tuple(c.field for c in s.pending_candidates()) == (RATING, LEARNING)
    for c in s.pending_candidates():
        s, _ = s.apply_receipt(receipt(c))
    assert field(s, RATING).status is field(s).status is FieldStatus.SYNCED
    assert field(s, NOTES).value == PrivateNote("n")


def test_revisions_monotone_across_clear_and_reedit() -> None:
    s = fresh().edit(operator_notes=PrivateNote("n"))
    cleared = s.edit(operator_notes=None)
    edited = cleared.edit(operator_notes=PrivateNote("n"))
    assert [field(x, NOTES).desired_revision for x in (s, cleared, edited)] == [1, 2, 3]


def test_same_value_edit_after_rejection_advances() -> None:
    s = fresh()
    s, _ = s.apply_receipt(receipt(candidate(s), REJECTED, 0))
    s = s.edit(contributed_to_learning=True)
    assert candidate(s).revision == 2
    assert field(s).status is FieldStatus.PENDING


def test_revision_ceiling_fails_closed() -> None:
    s = fresh()
    s = replace(
        s, fields=(s.fields[0], s.fields[1], FieldState(LEARNING, True, MAX_REVISION, 0, 0))
    )
    with pytest.raises(RevisionExhaustedError):
        s.edit(operator_rating=3, contributed_to_learning=False)
    assert field(s).desired_revision == MAX_REVISION
    assert field(s, RATING).status is FieldStatus.NO_INTENT


def test_revision_maximum_is_exact_and_issuable() -> None:
    assert MAX_REVISION == 9_007_199_254_740_991
    s = fresh()
    s = replace(
        s, fields=(s.fields[0], s.fields[1], FieldState(LEARNING, True, MAX_REVISION - 1, 0, 0))
    )
    issued = s.edit(contributed_to_learning=False)
    assert candidate(issued) == PatchCandidate(s.roast_key, LEARNING, MAX_REVISION, False)
    assert field(issued).status is FieldStatus.PENDING


def test_edit_after_server_ahead_exceeds_observed() -> None:
    s = learning_two()
    s, _ = s.apply_receipt(receipt(candidate(s), STALE, 9))
    edited = s.edit(contributed_to_learning=False)
    assert candidate(edited).revision == 10
    assert field(edited).observed_revision == 9


@pytest.mark.parametrize("outcome", list(PatchOutcome))
@pytest.mark.parametrize("accepted", [1, 2, 3])
def test_receipt_table_matches_sql(outcome: PatchOutcome, accepted: int) -> None:
    c = candidate(learning_two())
    valid = outcome is REJECTED or (accepted > 2 if outcome is STALE else accepted == 2)
    if valid:
        assert receipt(c, outcome, accepted).accepted_revision == accepted
    else:
        with pytest.raises(InvalidReceiptError):
            receipt(c, outcome, accepted)


@pytest.mark.parametrize("accepted", [True, -1, MAX_REVISION + 1, 1.0, None])
def test_receipt_exact_types(accepted: Any) -> None:
    c = candidate(fresh())
    with pytest.raises(InvalidReceiptError):
        PatchReceipt(c, LEARNING, REJECTED, accepted)
    with pytest.raises(InvalidReceiptError):
        PatchReceipt(c, LEARNING, cast(Any, "applied"), 1)


def test_other_roast_receipt_rejected() -> None:
    s = fresh()
    c = replace(candidate(s), roast_key="other")
    with pytest.raises(ReceiptMismatchError):
        s.apply_receipt(receipt(c))
    assert s == fresh()
    newer = learning_two()
    with pytest.raises(ReceiptMismatchError):
        newer.apply_receipt(receipt(c))
    assert newer == learning_two()
    with pytest.raises(ReceiptMismatchError):
        newer.apply_receipt(receipt(c, STALE, 9))
    assert newer == learning_two()


def test_wrong_field_receipt_rejected() -> None:
    with pytest.raises(ReceiptMismatchError):
        PatchReceipt(candidate(fresh()), RATING, APPLIED, 1)


def test_never_issued_revision_rejected() -> None:
    s = fresh()
    with pytest.raises(ReceiptMismatchError):
        s.apply_receipt(receipt(replace(candidate(s), revision=2)))
    assert s == fresh()


@pytest.mark.parametrize("outcome", [None, REJECTED, APPLIED, CONFLICT, STALE])
def test_forged_same_revision_different_value_rejected(
    outcome: PatchOutcome | None,
) -> None:
    s = fresh()
    c = candidate(s)
    if outcome is not None:
        s, _ = s.apply_receipt(receipt(c, outcome, 9 if outcome is STALE else 1))
        assert not s.pending_candidates()
    before = asdict(s)
    with pytest.raises(ReceiptMismatchError):
        s.apply_receipt(receipt(replace(c, value=False)))
    assert asdict(s) == before
    if outcome is None:
        assert s == fresh()


def test_applied_acks_exact_revision_only() -> None:
    s = learning_two()
    old = candidate(fresh())
    s, effect = s.apply_receipt(receipt(old))
    assert field(s).acked_revision == 1
    assert effect is ReceiptEffect.OLDER_ACKNOWLEDGED
    s, effect = s.apply_receipt(receipt(candidate(s)))
    assert field(s).acked_revision == 2
    assert field(s).status is FieldStatus.SYNCED
    assert effect is ReceiptEffect.ACKNOWLEDGED
    # Even newer observations from rejected requests never acknowledge anything.
    s, _ = s.apply_receipt(receipt(old, REJECTED, 7))
    assert field(s).acked_revision == 2
    assert field(s).observed_revision == 7


@pytest.mark.parametrize("older_outcome", [APPLIED, PatchOutcome.ALREADY_APPLIED])
@pytest.mark.parametrize("current_outcome", [APPLIED, PatchOutcome.ALREADY_APPLIED])
@pytest.mark.parametrize("reverse", [False, True])
def test_success_receipts_in_each_revision_order(
    older_outcome: PatchOutcome, current_outcome: PatchOutcome, reverse: bool
) -> None:
    s = learning_two()
    old, current = candidate(fresh()), candidate(s)
    receipts = (receipt(old, older_outcome), receipt(current, current_outcome))
    for r in reversed(receipts) if reverse else receipts:
        previous_ack = field(s).acked_revision
        s, effect = s.apply_receipt(r)
        assert field(s).acked_revision >= previous_ack
        if r.candidate == current:
            assert effect is ReceiptEffect.ACKNOWLEDGED
            duplicate_effect = ReceiptEffect.ACKNOWLEDGED
        else:
            assert effect is (
                ReceiptEffect.IGNORED if reverse else ReceiptEffect.OLDER_ACKNOWLEDGED
            )
            duplicate_effect = ReceiptEffect.IGNORED
            if not reverse:
                assert field(s) == FieldState(LEARNING, False, 2, 1, 1)
                assert field(s).status is FieldStatus.PENDING
                assert s.pending_candidates() == (current,)
        duplicate, effect = s.apply_receipt(r)
        assert duplicate == s
        assert effect is duplicate_effect
    assert field(s) == FieldState(LEARNING, False, 2, 2, 2)
    assert field(s).status is FieldStatus.SYNCED
    assert not s.pending_candidates()


def test_older_ack_does_not_ack_newer_edit() -> None:
    s, effect = learning_two().apply_receipt(receipt(candidate(fresh())))
    assert effect is ReceiptEffect.OLDER_ACKNOWLEDGED
    assert field(s).acked_revision == 1
    assert candidate(s).revision == 2


@pytest.mark.parametrize("outcome,accepted", [(STALE, 2), (APPLIED, 1)])
def test_opt_out_wins_over_delayed_opt_in(outcome: PatchOutcome, accepted: int) -> None:
    s, _ = learning_two().apply_receipt(receipt(candidate(fresh()), outcome, accepted))
    assert candidate(s).value is False
    assert candidate(s).revision == 2
    assert field(s).status is FieldStatus.PENDING


def rejected() -> RoastSyncState:
    """Build explicit unacknowledged rejection."""
    s, _ = fresh().apply_receipt(receipt(candidate(fresh()), REJECTED, 0))
    return s


def test_rejection_never_synced_and_not_auto_retried() -> None:
    s = rejected()
    assert field(s).status is FieldStatus.REJECTED
    assert s.pending_candidates() == ()
    assert field(s).acked_revision == 0


def test_explicit_retry_reuses_same_revision() -> None:
    assert candidate(rejected().retry(LEARNING)) == candidate(fresh())


def test_retry_rejected_same_revision() -> None:
    test_explicit_retry_reuses_same_revision()


def test_retry_invalid_unless_rejected() -> None:
    synced, _ = fresh().apply_receipt(receipt(candidate(fresh())))
    conflicted, _ = fresh().apply_receipt(receipt(candidate(fresh()), CONFLICT))
    for s, f in (
        (fresh(), LEARNING),
        (fresh(), RATING),
        (synced, LEARNING),
        (conflicted, LEARNING),
    ):
        with pytest.raises(InvalidTransitionError):
            s.retry(f)
    with pytest.raises(InvalidValueError):
        fresh().retry(cast(Any, "learning"))


def test_ack_after_retry_of_rejected_syncs() -> None:
    s = rejected().retry(LEARNING)
    s, _ = s.apply_receipt(receipt(candidate(s)))
    assert field(s).status is FieldStatus.SYNCED


INVALID_STATES: list[dict[str, Any]] = [
    {"field": "operator_rating"},
    {"blocker": "rejected_value"},
    {"desired_revision": True},
    {"desired_revision": -1},
    {"desired_revision": MAX_REVISION + 1},
    {"acked_revision": True},
    {"observed_revision": True},
    {"acked_revision": 2},
    {"value": ABSENT},
    {"desired_revision": 0},
    {"desired_revision": 0, "value": ABSENT, "observed_revision": 1},
    {"desired_revision": 0, "value": ABSENT, "blocker": Blocker.REJECTED_VALUE},
    {"value": "SECRET-NOTE-7f3a"},
    {"acked_revision": 1, "observed_revision": 0},
    {"observed_revision": 2},
    {"blocker": Blocker.SERVER_AHEAD},
    {"blocker": Blocker.REVISION_CONFLICT},
    {"acked_revision": 1, "observed_revision": 1, "blocker": Blocker.REJECTED_VALUE},
    {
        "desired_revision": 0,
        "value": ABSENT,
        "observed_revision": 1,
        "blocker": Blocker.SERVER_AHEAD,
    },
    {"acked_revision": 2, "observed_revision": 2, "blocker": Blocker.SERVER_AHEAD},
    {"field": NOTES, "value": "SECRET-NOTE-7f3a"},
    {"desired_revision": 0, "value": ABSENT, "blocker": Blocker.REVISION_CONFLICT},
    {"field": "operator_notes", "desired_revision": 0, "value": ABSENT},
]


@pytest.mark.parametrize(
    "changes", INVALID_STATES, ids=[f"invariant-{i}" for i in range(len(INVALID_STATES))]
)
def test_invalid_state_combinations_raise(changes: dict[str, Any]) -> None:
    values: dict[str, Any] = dict(
        field=RATING, value=3, desired_revision=1, acked_revision=0, observed_revision=0
    )
    values.update(changes)
    with pytest.raises(InvalidStateError) as caught:
        FieldState(**values)
    assert "SECRET-NOTE-7f3a" not in str(caught.value)
    assert "SECRET-NOTE-7f3a" not in repr(caught.value)


def test_public_types_frozen() -> None:
    s = fresh()
    objects = [
        (s, "roast_key"),
        (field(s), "value"),
        (candidate(s), "value"),
        (receipt(candidate(s)), "accepted_revision"),
        (ConsentSnapshot(True), "contributes_to_learning"),
        (CreateBaseline("synthetic"), "roast_key"),
        (PrivateNote("n"), "_text"),
    ]
    for obj, name in objects:
        with pytest.raises((FrozenInstanceError, AttributeError)):
            setattr(obj, name, None)
    note = PrivateNote("n")
    with pytest.raises(AttributeError):
        del note._text  # pyright: ignore[reportPrivateUsage]


def test_private_note_reinitialisation_preserves_every_alias() -> None:
    original, replacement = "SECRET-NOTE-original", "SECRET-NOTE-replacement"
    note = PrivateNote(original)
    original_hash = hash(note)
    s = fresh().edit(operator_notes=note)
    c = candidate(s, NOTES)
    r = receipt(c)
    alias = asdict(s)["fields"][1]["value"]
    assert alias is note
    with pytest.raises(AttributeError, match="^immutable private note$") as caught:
        note.__init__(replacement)
    assert note.reveal() == alias.reveal() == original
    assert hash(note) == original_hash == hash(PrivateNote(original))
    expected = fresh().edit(operator_notes=PrivateNote(original))
    assert s == expected
    assert c == candidate(expected, NOTES)
    assert r == receipt(candidate(expected, NOTES))
    for obj in (note, alias, s, c, r, caught.value):
        assert original not in repr(obj) and replacement not in repr(obj)
        assert original not in str(obj) and replacement not in str(obj)


def test_note_never_leaks() -> None:
    secret = "SECRET-NOTE-7f3a"
    note = PrivateNote(secret)
    s = fresh().edit(operator_notes=note)
    c = candidate(s, NOTES)
    r = receipt(c)
    for obj in (note, s, c, r):
        for rendered in (repr(obj), str(obj), f"{obj}", "%r" % obj, format(obj)):  # noqa: UP031 - explicit privacy contract
            assert secret not in rendered
    assert secret not in repr(asdict(s))
    assert asdict(s)["fields"][1]["value"] == note
    assert note.reveal() == secret
    assert hash(note) == hash(PrivateNote(secret))
    assert note == PrivateNote(secret)
    assert note != PrivateNote("other")
    exhausted = replace(
        s,
        fields=(s.fields[0], replace(field(s, NOTES), desired_revision=MAX_REVISION), s.fields[2]),
    )
    actions = [
        lambda: s.apply_receipt(receipt(replace(c, roast_key="other"))),
        lambda: s.apply_receipt(receipt(replace(c, revision=2))),
        lambda: s.apply_receipt(receipt(replace(c, value=PrivateNote("other")))),
        lambda: s.edit(operator_notes=cast(Any, secret)),
        lambda: s.edit(operator_rating=cast(Any, note)),
        lambda: exhausted.edit(operator_notes=note),
        lambda: PatchReceipt(c, RATING, APPLIED, 1),
        lambda: PatchReceipt(c, NOTES, STALE, 1),
        lambda: s.retry(NOTES),
    ]
    for action in actions:
        with pytest.raises(CloudIntentError) as caught:
            action()
        assert secret not in str(caught.value)
        assert secret not in repr(caught.value)


def test_counterexample_applied_then_stale() -> None:
    s = learning_two()
    c = candidate(s)
    s, _ = s.apply_receipt(receipt(c))
    s, effect = s.apply_receipt(receipt(c, STALE, 3))
    assert (field(s).acked_revision, field(s).observed_revision) == (2, 3)
    assert field(s).blocker is Blocker.SERVER_AHEAD
    assert field(s).status is FieldStatus.CONFLICT
    assert effect is ReceiptEffect.CONFLICT
    assert not s.pending_candidates()


def test_counterexample_stale_then_applied() -> None:
    initial = learning_two()
    c = candidate(initial)
    s, first = initial.apply_receipt(receipt(c, STALE, 3))
    s, second = s.apply_receipt(receipt(c))
    reverse, _ = initial.apply_receipt(receipt(c))
    reverse, _ = reverse.apply_receipt(receipt(c, STALE, 3))
    assert s == reverse
    assert field(s).acked_revision == 2
    assert (first, second) == (ReceiptEffect.CONFLICT, ReceiptEffect.ACKNOWLEDGED)


@pytest.mark.parametrize("order", sorted(set(permutations((0, 0, 1, 1, 2)))))
def test_receipt_permutations_converge(order: tuple[int, ...]) -> None:
    s = learning_two()
    c = candidate(s)
    receipts = (receipt(c), receipt(c, STALE, 3), receipt(c, REJECTED, 2))
    for index in order:
        s, _ = s.apply_receipt(receipts[index])
    assert field(s) == FieldState(LEARNING, False, 2, 2, 3, Blocker.SERVER_AHEAD)


@pytest.mark.parametrize(
    "outcome,accepted",
    [(APPLIED, 1), (PatchOutcome.ALREADY_APPLIED, 1), (REJECTED, 0), (CONFLICT, 1), (STALE, 3)],
)
def test_duplicate_receipts_idempotent(outcome: PatchOutcome, accepted: int) -> None:
    s = fresh()
    r = receipt(candidate(s), outcome, accepted)
    once, _ = s.apply_receipt(r)
    twice, effect = once.apply_receipt(r)
    assert once == twice
    if outcome is CONFLICT:
        assert effect is ReceiptEffect.CONFLICT
    elif outcome in (APPLIED, PatchOutcome.ALREADY_APPLIED):
        assert effect is ReceiptEffect.ACKNOWLEDGED
    else:
        assert effect is ReceiptEffect.IGNORED


def test_older_rejection_above_desired_is_server_ahead() -> None:
    s, effect = learning_two().apply_receipt(receipt(candidate(fresh()), REJECTED, 7))
    assert field(s).status is FieldStatus.CONFLICT
    assert field(s).observed_revision == 7
    assert effect is ReceiptEffect.CONFLICT


@pytest.mark.parametrize(
    "outcome,accepted", [(REJECTED, 0), (REJECTED, 1), (REJECTED, 2), (STALE, 2), (CONFLICT, 1)]
)
@pytest.mark.parametrize("status", ["pending", "rejected", "synced", "conflict"])
def test_older_failure_without_newer_evidence_inert(
    outcome: PatchOutcome, accepted: int, status: str
) -> None:
    s = learning_two()
    c = candidate(s)
    if status != "pending":
        o = {"rejected": REJECTED, "synced": APPLIED, "conflict": CONFLICT}[status]
        s, _ = s.apply_receipt(receipt(c, o, 2))
    previous = field(s)
    s, effect = s.apply_receipt(receipt(candidate(fresh()), outcome, accepted))
    assert field(s).status is previous.status
    assert field(s).blocker is previous.blocker
    assert field(s).acked_revision == previous.acked_revision
    assert field(s).observed_revision == max(previous.observed_revision, accepted)
    assert effect is ReceiptEffect.IGNORED


def test_late_rejection_after_ack_no_downgrade() -> None:
    s = fresh()
    c = candidate(s)
    s, _ = s.apply_receipt(receipt(c))
    s, effect = s.apply_receipt(receipt(c, REJECTED))
    assert field(s).status is FieldStatus.SYNCED
    assert effect is ReceiptEffect.IGNORED


@pytest.mark.parametrize("success", [APPLIED, PatchOutcome.ALREADY_APPLIED])
def test_older_success_preserves_current_rejection(success: PatchOutcome) -> None:
    s = learning_two()
    s, _ = s.apply_receipt(receipt(candidate(s), REJECTED, 2))
    old = receipt(candidate(fresh()), success)
    updated, effect = s.apply_receipt(old)
    assert field(updated) == FieldState(LEARNING, False, 2, 1, 2, Blocker.REJECTED_VALUE)
    assert field(updated).status is FieldStatus.REJECTED
    assert effect is ReceiptEffect.OLDER_ACKNOWLEDGED
    assert not updated.pending_candidates()
    duplicate, effect = updated.apply_receipt(old)
    assert duplicate == updated
    assert effect is ReceiptEffect.IGNORED


def test_rejection_then_ack_syncs() -> None:
    s, effect = rejected().apply_receipt(receipt(candidate(fresh())))
    assert field(s).status is FieldStatus.SYNCED
    assert effect is ReceiptEffect.ACKNOWLEDGED


@pytest.mark.parametrize("accepted", [0, 1])
@pytest.mark.parametrize("reverse", [False, True])
def test_current_conflict_precedes_rejection(accepted: int, reverse: bool) -> None:
    s = fresh()
    c = candidate(s)
    receipts = (receipt(c, REJECTED, accepted), receipt(c, CONFLICT))
    for r in reversed(receipts) if reverse else receipts:
        s, _ = s.apply_receipt(r)
    expected = FieldState(LEARNING, True, 1, 0, 1, Blocker.REVISION_CONFLICT)
    assert field(s) == expected
    assert field(s).status is FieldStatus.CONFLICT
    assert not s.pending_candidates()
    for r in receipts:
        s, effect = s.apply_receipt(r)
        assert field(s) == expected
        assert effect is (
            ReceiptEffect.CONFLICT if r.outcome is CONFLICT else ReceiptEffect.IGNORED
        )
    with pytest.raises(InvalidTransitionError):
        s.retry(LEARNING)
    assert field(s) == expected


@pytest.mark.parametrize("success", [APPLIED, PatchOutcome.ALREADY_APPLIED])
@pytest.mark.parametrize("reverse", [False, True])
def test_revision_conflict_beats_same_revision_success_both_orders(
    reverse: bool, success: PatchOutcome
) -> None:
    s = fresh()
    c = candidate(s)
    receipts = [receipt(c, success), receipt(c, CONFLICT)]
    for r in reversed(receipts) if reverse else receipts:
        s, effect = s.apply_receipt(r)
        assert effect is (
            ReceiptEffect.CONFLICT if r.outcome is CONFLICT else ReceiptEffect.ACKNOWLEDGED
        )
    assert field(s).status is FieldStatus.CONFLICT
    assert field(s).blocker is Blocker.REVISION_CONFLICT
    assert field(s).acked_revision == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_revision_conflict_then_server_ahead_both_orders(reverse: bool) -> None:
    s = fresh()
    c = candidate(s)
    receipts = [receipt(c, CONFLICT), receipt(c, STALE, 3)]
    for r in reversed(receipts) if reverse else receipts:
        s, _ = s.apply_receipt(r)
    assert field(s).blocker is Blocker.SERVER_AHEAD


def test_conflict_sticky_until_edit() -> None:
    s = learning_two()
    c = candidate(s)
    s, _ = s.apply_receipt(receipt(c, STALE, 7))
    for r in (receipt(c), receipt(c, REJECTED, 2), receipt(c, CONFLICT)):
        s, _ = s.apply_receipt(r)
        assert field(s).status is FieldStatus.CONFLICT
        assert not s.pending_candidates()
    with pytest.raises(InvalidTransitionError):
        s.retry(LEARNING)
    edited = s.edit(contributed_to_learning=False)
    assert candidate(edited).revision == 8
    assert field(edited).blocker is None
    assert (field(edited).acked_revision, field(edited).observed_revision) == (2, 7)
    assert field(edited).status is FieldStatus.PENDING


@pytest.mark.parametrize("outcome,accepted", [(REJECTED, 2), (CONFLICT, 2), (STALE, 7)])
def test_explicit_note_clear_after_rejection_or_conflict(
    outcome: PatchOutcome, accepted: int
) -> None:
    s = fresh().edit(operator_notes=PrivateNote("first"))
    s, _ = s.apply_receipt(receipt(candidate(s, NOTES)))
    s = s.edit(operator_notes=PrivateNote("second"))
    s, _ = s.apply_receipt(receipt(candidate(s, NOTES), outcome, accepted))
    assert field(s, NOTES).status is (
        FieldStatus.REJECTED if outcome is REJECTED else FieldStatus.CONFLICT
    )
    assert all(c.field is not NOTES for c in s.pending_candidates())
    cleared = s.edit(operator_notes=None)
    assert field(cleared, NOTES) == FieldState(NOTES, None, accepted + 1, 1, accepted)
    assert field(cleared, NOTES).status is FieldStatus.PENDING
    assert candidate(cleared, NOTES).value is None
    assert field(cleared) == field(s)


def test_invalid_receipt_inputs() -> None:
    test_other_roast_receipt_rejected()
    test_wrong_field_receipt_rejected()
    test_never_issued_revision_rejected()
    test_forged_same_revision_different_value_rejected(None)
    test_receipt_exact_types(True)
    with pytest.raises(InvalidReceiptError):
        fresh().apply_receipt(cast(Any, None))
    with pytest.raises(InvalidReceiptError):
        PatchReceipt(cast(Any, None), LEARNING, APPLIED, 1)
    with pytest.raises(InvalidReceiptError):
        receipt(candidate(fresh()), STALE, 1)


@pytest.mark.parametrize("key", ["", " synthetic", "synthetic ", 1, PrivateNote("secret")])
def test_all_public_roast_keys_validate(key: Any) -> None:
    for constructor in (
        lambda: CreateBaseline(key),
        lambda: PatchCandidate(key, LEARNING, 1, True),
        lambda: RoastSyncState.for_future_roast(key, ConsentSnapshot(True)),
    ):
        with pytest.raises(InvalidValueError):
            constructor()


def test_constructor_exact_types_and_shape() -> None:
    s = fresh()
    for value in (0, True, MAX_REVISION + 1):
        with pytest.raises(InvalidValueError):
            PatchCandidate("synthetic", LEARNING, value, True)
    with pytest.raises(InvalidValueError):
        PatchCandidate("synthetic", cast(Any, "learning"), 1, True)
    with pytest.raises(InvalidValueError):
        PrivateNote(cast(Any, None))
    with pytest.raises(InvalidValueError):
        RoastSyncState.for_future_roast("synthetic", cast(Any, True))
    for fields in (
        list(s.fields),
        s.fields[:2],
        (None, None, None),
        tuple(reversed(s.fields)),
        (s.fields[0], s.fields[1], FieldState(LEARNING, ABSENT, 0, 0, 0)),
    ):
        with pytest.raises(InvalidStateError):
            RoastSyncState("synthetic", cast(Any, fields))


def test_allowed_domain_imports() -> None:
    package = Path(__file__).parents[1] / "src/roastpilot_agent/cloud_sync"
    for path in (package / "__init__.py", package / "intent.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(alias.name in {"dataclasses", "enum", "typing"} for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0
                assert node.module in {"__future__", "dataclasses", "enum", "typing"}
    assert len(ast.parse((package / "__init__.py").read_text()).body) == 1
