"""Immutable, per-field intent and correlated Cloud acknowledgement rules."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Final, cast

MAX_REVISION: Final[int] = 9_007_199_254_740_991


class FieldName(Enum):
    """Independently revisioned fields, in candidate emission order."""

    OPERATOR_RATING = "operator_rating"
    OPERATOR_NOTES = "operator_notes"
    CONTRIBUTED_TO_LEARNING = "contributed_to_learning"


class Absent(Enum):
    """Omitted edit or absence of local intent, distinct from clear."""

    ABSENT = "absent"


ABSENT: Final = Absent.ABSENT


class PatchOutcome(Enum):
    """Closed outcomes of the Cloud per-field patch contract."""

    APPLIED = "applied"
    ALREADY_APPLIED = "already_applied"
    REVISION_CONFLICT = "revision_conflict"
    STALE = "stale"
    REJECTED_VALUE = "rejected_value"


class Blocker(Enum):
    """Evidence preventing automatic delivery of an intent."""

    REJECTED_VALUE = "rejected_value"
    REVISION_CONFLICT = "revision_conflict"
    SERVER_AHEAD = "server_ahead"


class FieldStatus(Enum):
    """Presentation-independent status of a field intent."""

    NO_INTENT = "no_intent"
    PENDING = "pending"
    SYNCED = "synced"
    REJECTED = "rejected"
    CONFLICT = "conflict"


class ReceiptEffect(Enum):
    """Effect of a single receipt, distinct from resulting field status."""

    ACKNOWLEDGED = "acknowledged"
    REJECTED = "rejected"
    CONFLICT = "conflict"
    OLDER_ACKNOWLEDGED = "older_acknowledged"
    IGNORED = "ignored"


class CloudIntentError(ValueError):
    """Base error with value-free diagnostics."""


class InvalidValueError(CloudIntentError):
    """An input has an invalid exact type or value."""


class InvalidReceiptError(CloudIntentError):
    """A receipt violates the SQL outcome/revision contract."""


class ReceiptMismatchError(CloudIntentError):
    """A receipt does not correlate with its local intent."""


class InvalidStateError(CloudIntentError):
    """A state violates the closed domain invariants."""


class RevisionExhaustedError(CloudIntentError):
    """No new revision can be issued within the Cloud integer ceiling."""


class InvalidTransitionError(CloudIntentError):
    """The requested transition is unavailable in this status."""


class PrivateNote:
    """Immutable private text with explicit reveal and redacted diagnostics."""

    __slots__ = ("_text",)

    _text: str

    def __init__(self, text: str) -> None:
        """Store exact string text, including the empty string."""
        if hasattr(self, "_text"):
            raise AttributeError("immutable private note")
        if type(text) is not str:
            raise InvalidValueError("invalid private note")
        object.__setattr__(self, "_text", text)

    def __setattr__(self, name: str, value: object) -> None:
        """Reject mutation, including attempts to replace private text."""
        raise AttributeError("immutable private note")

    def __delattr__(self, name: str) -> None:
        """Reject removal of private text."""
        raise AttributeError("immutable private note")

    def reveal(self) -> str:
        """Return text only at an explicit consumer boundary."""
        return self._text

    def __eq__(self, other: object) -> bool:
        """Compare private text without revealing it."""
        return type(other) is PrivateNote and self._text == other._text

    def __hash__(self) -> int:
        """Hash private text for value semantics."""
        return hash(self._text)

    def __repr__(self) -> str:
        """Return a redacted representation."""
        return "PrivateNote(<redacted>)"

    def __str__(self) -> str:
        """Return a redacted display value."""
        return repr(self)

    def __deepcopy__(self, memo: dict[int, object]) -> PrivateNote:
        """Keep this immutable opaque value intact during dataclass conversion."""
        return self


_Value = int | bool | PrivateNote | None


def _valid_revision(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= MAX_REVISION


def _validate_key(roast_key: str) -> None:
    if type(roast_key) is not str or not roast_key or roast_key.strip() != roast_key:
        raise InvalidValueError("invalid roast key")


def _validate_value(field: FieldName, value: object) -> None:
    if type(field) is not FieldName:
        raise InvalidValueError("invalid field")
    if field is FieldName.OPERATOR_RATING:
        valid = value is None or (type(value) is int and 1 <= value <= 5)
    elif field is FieldName.OPERATOR_NOTES:
        valid = value is None or type(value) is PrivateNote
    else:
        valid = type(value) is bool
    if not valid:
        raise InvalidValueError(field.name)


@dataclass(frozen=True, slots=True)
class ConsentSnapshot:
    """Appliance default copied at the creation of one future roast."""

    contributes_to_learning: bool

    def __post_init__(self) -> None:
        if type(self.contributes_to_learning) is not bool:
            raise InvalidValueError("invalid consent snapshot")

    @classmethod
    def default_on(cls) -> ConsentSnapshot:
        """Return the default-on appliance consent value."""
        return cls(True)


@dataclass(frozen=True, slots=True)
class CreateBaseline:
    """Conservative initial Cloud values; creating never acknowledges intent."""

    roast_key: str

    def __post_init__(self) -> None:
        _validate_key(self.roast_key)

    @property
    def operator_rating(self) -> None:
        """Return the initial null rating."""
        return None

    @property
    def operator_notes(self) -> None:
        """Return the initial null private note."""
        return None

    @property
    def contributed_to_learning(self) -> bool:
        """Return the initial excluded learning value."""
        return False


@dataclass(frozen=True, slots=True)
class PatchCandidate:
    """One immutable field intent for one Cloud call."""

    roast_key: str
    field: FieldName
    revision: int
    value: _Value

    def __post_init__(self) -> None:
        _validate_key(self.roast_key)
        if not _valid_revision(self.revision, 1):
            raise InvalidValueError("invalid candidate revision")
        _validate_value(self.field, self.value)


@dataclass(frozen=True, slots=True)
class PatchReceipt:
    """SQL-validated result bound to the adapter's immutable sent candidate."""

    candidate: PatchCandidate
    field: FieldName
    outcome: PatchOutcome
    accepted_revision: int

    def __post_init__(self) -> None:
        if type(self.candidate) is not PatchCandidate:
            raise InvalidReceiptError("invalid candidate")
        if type(self.field) is not FieldName or self.field is not self.candidate.field:
            raise ReceiptMismatchError("receipt field mismatch")
        if type(self.outcome) is not PatchOutcome or not _valid_revision(self.accepted_revision):
            raise InvalidReceiptError("invalid receipt")
        if self.outcome is PatchOutcome.REJECTED_VALUE:
            return
        if self.outcome is PatchOutcome.STALE:
            valid = self.accepted_revision > self.candidate.revision
        else:
            valid = self.accepted_revision == self.candidate.revision
        if not valid:
            raise InvalidReceiptError("invalid outcome revision")


@dataclass(frozen=True, slots=True)
class FieldState:
    """Validated intent, acknowledgement history and server high-water mark."""

    field: FieldName
    value: _Value | Absent
    desired_revision: int
    acked_revision: int
    observed_revision: int
    blocker: Blocker | None = None

    def __post_init__(self) -> None:
        if type(self.field) is not FieldName or (
            self.blocker is not None and type(self.blocker) is not Blocker
        ):
            raise InvalidStateError("invalid state enum")
        d, a, o = self.desired_revision, self.acked_revision, self.observed_revision
        if not all(_valid_revision(r) for r in (d, a, o)) or not a <= d:
            raise InvalidStateError("invalid state revisions")
        if (d == 0) != (self.value is ABSENT):
            raise InvalidStateError("invalid absent intent")
        if d == 0:
            if a != 0 or o != 0 or self.blocker is not None:
                raise InvalidStateError("invalid empty state")
        else:
            try:
                _validate_value(self.field, self.value)
            except InvalidValueError:
                raise InvalidStateError("invalid state value") from None
            if a > o:
                raise InvalidStateError("acknowledgement exceeds observation")
        if (o > d) != (self.blocker is Blocker.SERVER_AHEAD):
            raise InvalidStateError("invalid server-ahead state")
        if self.blocker is Blocker.REVISION_CONFLICT and o != d:
            raise InvalidStateError("invalid revision conflict")
        if self.blocker is Blocker.REJECTED_VALUE and not (a < d and o <= d):
            raise InvalidStateError("invalid rejection")

    @property
    def status(self) -> FieldStatus:
        """Return status with conflict precedence over acknowledgement."""
        if self.desired_revision == 0:
            return FieldStatus.NO_INTENT
        if self.blocker in (Blocker.SERVER_AHEAD, Blocker.REVISION_CONFLICT):
            return FieldStatus.CONFLICT
        if self.blocker is Blocker.REJECTED_VALUE:
            return FieldStatus.REJECTED
        if self.acked_revision == self.desired_revision:
            return FieldStatus.SYNCED
        return FieldStatus.PENDING


@dataclass(frozen=True, slots=True)
class RoastSyncState:
    """Three independent field intents for a future roast."""

    roast_key: str
    fields: tuple[FieldState, FieldState, FieldState]

    def __post_init__(self) -> None:
        _validate_key(self.roast_key)
        if (
            type(self.fields) is not tuple
            or len(self.fields) != 3
            or any(type(s) is not FieldState for s in self.fields)
            or tuple(s.field for s in self.fields) != tuple(FieldName)
            or self.fields[2].desired_revision < 1
        ):
            raise InvalidStateError("invalid roast fields")

    @classmethod
    def for_future_roast(cls, roast_key: str, consent: ConsentSnapshot) -> RoastSyncState:
        """Copy consent into explicit revision-one learning intent."""
        if type(consent) is not ConsentSnapshot:
            raise InvalidValueError("invalid consent snapshot")
        return cls(
            roast_key,
            (
                FieldState(FieldName.OPERATOR_RATING, ABSENT, 0, 0, 0),
                FieldState(FieldName.OPERATOR_NOTES, ABSENT, 0, 0, 0),
                FieldState(
                    FieldName.CONTRIBUTED_TO_LEARNING,
                    consent.contributes_to_learning,
                    1,
                    0,
                    0,
                ),
            ),
        )

    def _with_field(self, updated: FieldState) -> RoastSyncState:
        return replace(
            self,
            fields=cast(
                tuple[FieldState, FieldState, FieldState],
                tuple(updated if s.field is updated.field else s for s in self.fields),
            ),
        )

    def edit(
        self,
        *,
        operator_rating: int | None | Absent = ABSENT,
        operator_notes: PrivateNote | None | Absent = ABSENT,
        contributed_to_learning: bool | Absent = ABSENT,
    ) -> RoastSyncState:
        """Atomically issue fresh revisions for supplied values, including clears."""
        result = self
        for s, value in zip(
            self.fields,
            (operator_rating, operator_notes, contributed_to_learning),
            strict=True,
        ):
            if value is ABSENT:
                continue
            _validate_value(s.field, value)
            revision = max(s.desired_revision, s.observed_revision) + 1
            if revision > MAX_REVISION:
                raise RevisionExhaustedError(s.field.name)
            result = result._with_field(
                replace(s, value=value, desired_revision=revision, blocker=None)
            )
        return result

    def retry(self, field: FieldName) -> RoastSyncState:
        """Explicitly retry rejected intent without issuing a new revision."""
        if type(field) is not FieldName:
            raise InvalidValueError("invalid field")
        s = self.fields[tuple(FieldName).index(field)]
        if s.status is not FieldStatus.REJECTED:
            raise InvalidTransitionError(field.name)
        return self._with_field(replace(s, blocker=None))

    def pending_candidates(self) -> tuple[PatchCandidate, ...]:
        """Emit one single-field candidate for each pending intent in field order."""
        return tuple(
            PatchCandidate(self.roast_key, s.field, s.desired_revision, cast(_Value, s.value))
            for s in self.fields
            if s.status is FieldStatus.PENDING
        )

    def apply_receipt(self, receipt: PatchReceipt) -> tuple[RoastSyncState, ReceiptEffect]:
        """Fold correlated evidence without replacing or over-acknowledging intent."""
        if type(receipt) is not PatchReceipt:
            raise InvalidReceiptError("invalid receipt")
        candidate = receipt.candidate
        s = self.fields[tuple(FieldName).index(candidate.field)]
        r, d = candidate.revision, s.desired_revision
        if candidate.roast_key != self.roast_key:
            raise ReceiptMismatchError("receipt roast mismatch")
        if r > d:
            raise ReceiptMismatchError("future receipt revision")
        if r == d and candidate != PatchCandidate(
            self.roast_key, s.field, d, cast(_Value, s.value)
        ):
            raise ReceiptMismatchError("current candidate mismatch")
        observed = max(s.observed_revision, receipt.accepted_revision)
        acknowledged = receipt.outcome in (
            PatchOutcome.APPLIED,
            PatchOutcome.ALREADY_APPLIED,
        )
        acked = max(s.acked_revision, r) if acknowledged else s.acked_revision
        current_conflict = r == d and receipt.outcome is PatchOutcome.REVISION_CONFLICT
        if observed > d:
            blocker = Blocker.SERVER_AHEAD
        elif s.blocker in (Blocker.SERVER_AHEAD, Blocker.REVISION_CONFLICT) or current_conflict:
            blocker = Blocker.REVISION_CONFLICT
        elif (r == d and receipt.outcome is PatchOutcome.REJECTED_VALUE and acked < d) or (
            s.blocker is Blocker.REJECTED_VALUE and acked < d
        ):
            blocker = Blocker.REJECTED_VALUE
        else:
            blocker = None
        updated = replace(s, acked_revision=acked, observed_revision=observed, blocker=blocker)
        if (observed > d and observed > s.observed_revision) or current_conflict:
            effect = ReceiptEffect.CONFLICT
        elif acknowledged and r == d:
            effect = ReceiptEffect.ACKNOWLEDGED
        elif acked > s.acked_revision and r < d:
            effect = ReceiptEffect.OLDER_ACKNOWLEDGED
        elif blocker is Blocker.REJECTED_VALUE and s.blocker is not blocker:
            effect = ReceiptEffect.REJECTED
        else:
            effect = ReceiptEffect.IGNORED
        return self._with_field(updated), effect
