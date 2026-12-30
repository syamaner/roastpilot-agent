"""Closed public metadata and an offline, deliberately incomplete create draft."""

import re
from dataclasses import dataclass

from roastpilot_agent.cloud_sync.curated_summary import CuratedSummary
from roastpilot_agent.cloud_sync.eligibility import ExportEvidenceError, validate_number
from roastpilot_agent.cloud_sync.intent import CreateBaseline
from roastpilot_agent.models import RoastProfile, RoastStyle

UNRESOLVED_CREATE_KEYS = ("public_slug", "artifact_kinds")
_METADATA_PATTERNS = (
    r"([0-9]{1,3}[.]){3}[0-9]{1,3}",
    r"(([0-9A-Fa-f]{1,4}:){2,}[0-9A-Fa-f]{0,4})|(::([0-9A-Fa-f]{1,4}:?){1,})|(([0-9A-Fa-f]{1,4}:){1,}:)",
    r"(°[ ]?[Ff])|℉",
)


@dataclass(frozen=True, slots=True)
class MetadataBlocked:
    """Field-only diagnostics; never retain rejected profile values."""

    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PublicRoastMetadata:
    """Only the five approved public fields from the immutable profile."""

    bean_origin: str
    bean_varietal: str | None
    bean_weight_g: int | float
    profile_name: str
    roast_level: str | None

    def __post_init__(self) -> None:
        for name in ("bean_origin", "bean_varietal", "profile_name", "roast_level"):
            value = getattr(self, name)
            if name in ("roast_level", "bean_varietal") and value is None:
                continue
            if type(value) is not str or any(re.search(p, value) for p in _METADATA_PATTERNS):
                raise ExportEvidenceError(name)
        validate_number(self.bean_weight_g, "bean_weight_g", nonnegative=True)
        if self.bean_weight_g <= 0:
            raise ExportEvidenceError("bean_weight_g")
        if self.roast_level is not None and self.roast_level not in {s.value for s in RoastStyle}:
            raise ExportEvidenceError("roast_level")


def curate_metadata(profile: RoastProfile) -> PublicRoastMetadata | MetadataBlocked:
    """Reject disallowed text instead of silently changing a saved snapshot."""
    if type(profile) is not RoastProfile:
        return MetadataBlocked(("profile",))
    if profile.roast_style is not None and type(profile.roast_style) is not RoastStyle:
        return MetadataBlocked(("roast_level",))
    fields = {
        "bean_origin": profile.bean_origin,
        "bean_varietal": profile.bean_varietal,
        "bean_weight_g": profile.bean_weight_grams,
        "profile_name": profile.name,
        "roast_level": None if profile.roast_style is None else profile.roast_style.value,
    }
    blocked: list[str] = []
    for name, value in fields.items():
        try:
            if name == "bean_weight_g":
                validate_number(value, name, nonnegative=True)
                if profile.bean_weight_grams <= 0:
                    blocked.append(name)
            elif name in ("roast_level", "bean_varietal") and value is None:
                continue
            elif type(value) is not str or any(re.search(p, value) for p in _METADATA_PATTERNS):
                blocked.append(name)
        except ExportEvidenceError:
            blocked.append(name)
    if blocked:
        return MetadataBlocked(tuple(dict.fromkeys(blocked)))
    return PublicRoastMetadata(
        profile.bean_origin,
        profile.bean_varietal,
        profile.bean_weight_grams,
        profile.name,
        None if profile.roast_style is None else profile.roast_style.value,
    )


@dataclass(frozen=True, slots=True)
class CreateDraft:
    """Eleven-key offline draft; slug and artifact policy remain unresolved."""

    metadata: PublicRoastMetadata
    summary: CuratedSummary

    def __post_init__(self) -> None:
        if (
            type(self.metadata) is not PublicRoastMetadata
            or type(self.summary) is not CuratedSummary
        ):
            raise ExportEvidenceError("draft")
        self.metadata.__post_init__()
        self.summary.__post_init__()

    @property
    def run_key(self) -> str:
        """Return the verified summary's Cloud run key."""
        return self.summary.source.run_key

    def to_fields(self) -> dict[str, object]:
        """Return a fresh draft with conservative create values and UTC origin."""
        baseline = CreateBaseline(self.run_key)
        return {
            "bean_origin": self.metadata.bean_origin,
            "bean_varietal": self.metadata.bean_varietal,
            "bean_weight_g": self.metadata.bean_weight_g,
            "profile_name": self.metadata.profile_name,
            "roast_level": self.metadata.roast_level,
            "visibility": "unlisted",
            "operator_rating": baseline.operator_rating,
            "operator_notes": baseline.operator_notes,
            "contributed_to_learning": baseline.contributed_to_learning,
            "roasted_at_utc": self.summary.origin.started_at_utc,
            "summary": self.summary.to_payload(),
        }
