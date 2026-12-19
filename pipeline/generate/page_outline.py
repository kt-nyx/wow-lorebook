"""The authoring contract shared by the outline, writer, and final checks."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from pipeline.contracts.models import SourcePointer

Section = Literal[
    "at_a_glance",
    "setup",
    "history",
    "activity",
    "location",
    "faction",
    "character",
    "quest",
    "instance",
]
WorldTime = Literal["background", "present", "timeless", "later", "unknown"]
Reveal = Literal["known_by_present", "later", "unknown"]


def _limit_reason(value: Any) -> Any:
    return value[:600] if isinstance(value, str) else value


ReviewReason = Annotated[str, BeforeValidator(_limit_reason), Field(max_length=600)]


class OutlineModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OutlineNote(OutlineModel):
    text: str = Field(min_length=1, max_length=600)
    evidence: list[str] = Field(min_length=1, max_length=12)
    world_time: WorldTime
    applies_to: str = Field(min_length=1, max_length=140)
    reveal: Reveal
    required: bool = False


class OutlineItem(OutlineModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$", max_length=85)
    section: Section
    title: str = Field(default="", max_length=95)
    target: str | None = None
    essential: bool = False
    notes: list[OutlineNote] = Field(min_length=1, max_length=7)


class StoryAnchor(OutlineModel):
    text: str = Field(min_length=1, max_length=480)
    evidence: list[str] = Field(min_length=1, max_length=8)


class StoryContext(OutlineModel):
    edition: Literal["retail", "other", "unresolved"] = "unresolved"
    version: str | None = Field(default=None, max_length=100)
    situation: StoryAnchor | None = None
    earlier: list[StoryAnchor] = Field(default_factory=list, max_length=5)
    later: list[StoryAnchor] = Field(default_factory=list, max_length=5)

    @property
    def evidence(self) -> list[str]:
        anchors = [*self.earlier, *self.later]
        if self.situation:
            anchors.insert(0, self.situation)
        return list(dict.fromkeys(alias for anchor in anchors for alias in anchor.evidence))


class OutlineSelection(OutlineModel):
    context: StoryContext
    items: list[OutlineItem] = Field(max_length=30)
    gaps: list[str] = Field(default_factory=list, max_length=15)


class ReviewedClaim(OutlineModel):
    item_id: str
    text: str
    required: bool
    disposition: Literal["approved", "withheld", "unresolved"]
    world_time: WorldTime
    reveal: Reveal
    evidence: dict[str, SourcePointer] = Field(default_factory=dict)
    proposed_evidence: list[str]
    reason: ReviewReason = ""


class PageOutline(OutlineModel):
    schema_version: Literal["page_outline.v3"] = "page_outline.v3"
    page_id: str
    page_type: Literal["zone", "instance"]
    selection: OutlineSelection
    evidence: dict[str, SourcePointer]
    targets: dict[str, dict[str, Any]] = Field(default_factory=dict)
    scope_anchors: list[str] = Field(default_factory=list)
    claims: dict[str, ReviewedClaim] = Field(default_factory=dict)
    approved_labels: dict[str, str] = Field(default_factory=dict)
    approval_digest: str | None = None


class WrittenItem(OutlineModel):
    id: str
    text: str = Field(min_length=1, max_length=1800)
    evidence: list[str] = Field(min_length=1, max_length=24)


class WrittenPage(OutlineModel):
    items: list[WrittenItem] = Field(max_length=30)


class ItemVerdict(OutlineModel):
    id: str
    support: Literal["supported", "unsupported", "contradicted", "unverified"]
    scope: Literal["applicable", "inapplicable", "unverified"]
    disclosure: Literal["safe", "spoiler", "unverified"] = "unverified"
    voice: Literal["in_world", "meta", "unverified"] = "unverified"
    reason: ReviewReason = ""
    realized_claim_ids: list[str] = Field(default_factory=list)


class EvidenceSpan(OutlineModel):
    alias: str
    quote: str = Field(min_length=1, max_length=960)


class PageVerdicts(OutlineModel):
    items: list[ItemVerdict] = Field(max_length=30)
    reason: ReviewReason = ""


class ClaimTimingVerdict(OutlineModel):
    id: str
    disposition: Literal["keep", "withhold", "uncertain"]
    reason: ReviewReason = ""
    world_time: WorldTime = "unknown"
    reveal: Reveal = "unknown"
    applicability: Literal["applies", "conflict", "unknown"] = "unknown"
    spans: list[EvidenceSpan] = Field(default_factory=list, max_length=6)
    later_relations: dict[str, Literal["same_event", "depends_on", "distinct", "unknown"]] = Field(
        default_factory=dict
    )


class ClaimObjection(OutlineModel):
    id: str
    kind: Literal["later_event", "later_reveal", "other_depiction", "contradicted"]
    reason: ReviewReason
    proof: EvidenceSpan


class DisplayIssue(OutlineModel):
    path: str
    kind: Literal["unsafe", "unsupported", "unverified"]
    reason: ReviewReason = ""


class FinalPageVerdict(OutlineModel):
    situation: Literal["supported", "conflict", "unverified"] = "unverified"
    coherence: Literal["coherent", "conflict", "unverified"] = "unverified"
    coverage: Literal["adequate", "missing", "unverified"] = "unverified"
    reason: ReviewReason = ""
    issues: list[DisplayIssue] = Field(default_factory=list)
    missing_claim_ids: list[str] = Field(default_factory=list)


class CatalogVerdict(OutlineModel):
    coherence: Literal["coherent", "conflict", "unverified"] = "unverified"
    reason: ReviewReason = ""
