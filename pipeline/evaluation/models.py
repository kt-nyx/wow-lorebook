"""Versioned private records for saved-guide development evaluation.

These envelopes bind identity and exact bytes. Role-specific semantic payloads
are validated separately; the envelopes do not confer publication approval.
"""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pipeline.contracts.guide_v2 import ViewContext
from pipeline.contracts.models import SourcePointer
from pipeline.research.captures import canonical_bytes

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Visibility = Literal["public", "restricted"]
ReviewAxis = Literal["pass", "revise", "blocked", "missing", "unverified", "error", "not_assessed", "unknown"]
FunctionalAxis = Literal["verified", "incomplete", "blocked", "unverified", "not_assessed", "not_applicable", "unknown"]


def record_digest(value: Any) -> str:
    return sha256(canonical_bytes(value)).hexdigest()


class ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ArtifactRef(ReviewModel):
    schema_version: Literal["review_artifact_ref.v1"] = "review_artifact_ref.v1"
    root_id: Text
    path: Text
    sha256: Digest
    visibility: Visibility = "restricted"

    @field_validator("path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if ("\\" in value or ":" in value or path.is_absolute()
                or PureWindowsPath(value).is_absolute()
                or any(part in {"", ".", ".."} for part in value.split("/"))):
            raise ValueError("Artifact path must be a normalized relative POSIX path")
        return value


class ArchiveRoot(ReviewModel):
    schema_version: Literal["review_archive_root.v1"] = "review_archive_root.v1"
    root_id: Text
    path: Text


class ViewSnapshot(ReviewModel):
    schema_version: Literal["review_view.v1"] = "review_view.v1"
    key: Text
    context: ViewContext
    display_sha256: Digest
    display: dict[str, Any]
    markdown: str
    markdown_sha256: Digest
    origin: Literal["historical", "current"] = "historical"
    variant_id: Text
    representation_status: Literal["matched", "mismatch", "unchecked"] = "unchecked"
    authored_fields: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def exact_view(self) -> Self:
        if record_digest(self.display) != self.display_sha256:
            raise ValueError("Projected display hash mismatch")
        if sha256(self.markdown.encode("utf-8")).hexdigest() != self.markdown_sha256:
            raise ValueError("Projected Markdown hash mismatch")
        expected = f"view-{self.context.faction.lower()}-{self.context.disclosure}"
        if self.key != expected:
            raise ValueError("View key does not match its exact context")
        return self

    @property
    def public_export_allowed(self) -> bool:
        return self.context.disclosure == "concealed" and self.representation_status == "matched"


class OriginalEvidence(ReviewModel):
    schema_version: Literal["review_original_evidence.v1"] = "review_original_evidence.v1"
    id: Text
    kind: Literal["original", "context", "unavailable", "synthetic"]
    text: str
    text_sha256: Digest | None = None
    pointer: SourcePointer | None = None
    verification: Literal["verified", "unverified", "unavailable", "synthetic_fixture"]
    delivery_status: Literal[
        "starting_packet_verified", "full_delivery_verified", "later_delivery_unverified",
        "not_delivered", "unknown",
    ] = "unknown"
    qualifiers: dict[str, Any] = Field(default_factory=dict)
    artifact_ref: ArtifactRef | None = None

    @model_validator(mode="after")
    def original_requires_proof(self) -> Self:
        if self.text_sha256 is not None and sha256(self.text.encode("utf-8")).hexdigest() != self.text_sha256:
            raise ValueError("Original evidence text hash mismatch")
        if self.verification == "verified" and (self.kind != "original" or self.pointer is None):
            raise ValueError("Only a capture-resolved original can be verified")
        if self.verification == "verified" and (
            self.text_sha256 is None or self.pointer is None
            or self.pointer.excerpt_hash != "sha256:" + self.text_sha256
        ):
            raise ValueError("Verified original must retain its exact excerpt fingerprint")
        if self.kind == "unavailable" and self.verification != "unavailable":
            raise ValueError("Unavailable evidence requires unavailable verification")
        if self.kind == "synthetic" or self.verification == "synthetic_fixture":
            if (self.kind != "synthetic" or self.verification != "synthetic_fixture"
                    or self.pointer is not None or self.text_sha256 is None):
                raise ValueError("Synthetic evidence requires a text hash and no real-source pointer")
        return self

    @property
    def eligible_for_factual_pass(self) -> bool:
        return self.verification == "verified" and self.delivery_status in {
            "starting_packet_verified", "full_delivery_verified",
        }


class LegacyResult(ReviewModel):
    schema_version: Literal["review_legacy_result.v1"] = "review_legacy_result.v1"
    result_id: Text
    kind: Text
    raw_payload: dict[str, Any]
    artifact_ref: ArtifactRef | None = None
    page_sha256: Digest | None = None
    view_bindings: dict[str, Digest] = Field(default_factory=dict)
    binding_status: Literal["verified", "unverified", "mismatch"] = "unverified"
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def verified_binding(self) -> Self:
        if self.binding_status == "verified" and self.page_sha256 is None and not self.view_bindings:
            raise ValueError("Verified legacy result requires an explicit page or view binding")
        return self


class CompletionAxes(ReviewModel):
    schema_version: Literal["review_completion.v1"] = "review_completion.v1"
    manuscript: Literal["present", "missing", "invalid"] = "missing"
    generation: Literal["complete", "incomplete", "failed", "unknown"] = "unknown"
    legacy_review: Literal["pass", "revise", "blocked", "missing", "unverified", "error", "unknown"] = "missing"
    source_review: ReviewAxis = "unknown"
    newcomer_review: ReviewAxis = "unknown"
    section_coverage: Literal["complete", "incomplete", "not_assessed", "not_applicable", "unknown"] = "unknown"
    linking: FunctionalAxis = "unknown"
    maps: FunctionalAxis = "not_assessed"
    navigation: FunctionalAxis = "not_assessed"
    execution: Literal["completed", "incomplete", "stopped", "failed", "uncertain", "not_evaluated", "unknown"] = "unknown"
    representation: Literal["matched", "mismatch", "unavailable", "unchecked"] = "unavailable"
    evidence: Literal["verified", "partial", "unverified", "unavailable"] = "unavailable"
    publication: Literal["not_assessed", "pending", "qualified", "blocked", "unknown"] = "not_assessed"


class CaseRecord(ReviewModel):
    schema_version: Literal["review_case.v1"] = "review_case.v1"
    case_id: Text
    family_id: Text
    page_id: Text | None = None
    classification: Literal["known_saved_output", "saved_research_continuation", "fictional_calibration"]
    archive_id: Text
    route: Text
    scope: Literal["complete_guide", "core_prose_diagnostic", "focused_excerpt"] = "complete_guide"
    report_ref: ArtifactRef | None = None
    manifest_ref: ArtifactRef | None = None
    artifact_refs: tuple[ArtifactRef, ...] = ()
    selected_revision: str | None = None
    selected_variant: str | None = None
    page_sha256: Digest | None = None
    prepared_sha256: Digest | None = None
    review_sha256: Digest | None = None
    views: tuple[ViewSnapshot, ...] = ()
    legacy_results: tuple[LegacyResult, ...] = ()
    evidence: tuple[OriginalEvidence, ...] = ()
    completion: CompletionAxes = Field(default_factory=CompletionAxes)
    provenance: dict[str, Any] = Field(default_factory=dict)
    private_metadata: dict[str, Any] = Field(default_factory=dict)
    error_codes: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def consistent_bindings(self) -> Self:
        if self.classification != "fictional_calibration" and any(item.kind == "synthetic" for item in self.evidence):
            raise ValueError("Synthetic evidence is confined to fictional calibration cases")
        identities = [(view.origin, view.variant_id, view.key) for view in self.views]
        if len(set(identities)) != len(identities):
            raise ValueError("Duplicate case view identity")
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("Duplicate original evidence identity")
        if len({item.result_id for item in self.legacy_results}) != len(self.legacy_results):
            raise ValueError("Duplicate legacy result identity")
        historical = {view.key: view.display_sha256 for view in self.views if view.origin == "historical"}
        if len(historical) != sum(view.origin == "historical" for view in self.views):
            raise ValueError("Historical view keys must select one exact saved variant")
        for result in self.legacy_results:
            if result.binding_status == "verified":
                if result.page_sha256 is not None and result.page_sha256 != self.page_sha256:
                    raise ValueError("Legacy result page binding mismatch")
                if any(historical.get(key) != digest for key, digest in result.view_bindings.items()):
                    raise ValueError("Legacy result must bind its exact historical projection")
        return self

    @property
    def digest(self) -> str:
        return record_digest(self)


class CollectionRecord(ReviewModel):
    schema_version: Literal["review_collection.v1"] = "review_collection.v1"
    collection_id: Text
    archives: tuple[ArchiveRoot, ...]
    case_ids: tuple[Text, ...]
    frozen_inputs_sha256: Digest
    created_at: Text

    @model_validator(mode="after")
    def frozen_membership(self) -> Self:
        if len(set(self.case_ids)) != len(self.case_ids):
            raise ValueError("Collection case membership must be unique")
        if len({root.root_id for root in self.archives}) != len(self.archives):
            raise ValueError("Collection archive identities must be unique")
        _timestamp(self.created_at)
        return self


class ReviewResult(ReviewModel):
    schema_version: Literal["review_result.v1"] = "review_result.v1"
    result_id: Text
    case_id: Text
    case_sha256: Digest
    related_case_sha256: dict[str, Digest] = Field(default_factory=dict)
    view_key: Text | None = None
    view_sha256: Digest | None = None
    view_variant_id: Text | None = None
    view_origin: Literal["historical", "current"] | None = None
    role: Literal["source_intent", "newcomer", "source_assessor", "pairwise"]
    rubric_sha256: Digest
    build_sha256: Digest
    input_sha256: Digest
    evaluator: Text
    created_at: Text
    execution_status: Literal["completed", "not_evaluated", "stopped", "failed", "uncertain"]
    operation_id: Text | None = None
    receipt_ref: ArtifactRef | None = None
    payload: dict[str, Any] | None = None
    finding_ids: tuple[Text, ...] = ()
    error_code: Text | None = None

    @model_validator(mode="after")
    def execution_binding(self) -> Self:
        _timestamp(self.created_at)
        view_fields = (self.view_key, self.view_sha256, self.view_variant_id, self.view_origin)
        if any(value is not None for value in view_fields) and not all(value is not None for value in view_fields):
            raise ValueError("View result requires exact key, hash, variant and origin together")
        if self.role in {"newcomer", "source_assessor"} and self.view_key is None:
            raise ValueError("Text assessment requires an exact view binding")
        if self.execution_status == "completed" and self.payload is None:
            raise ValueError("Completed result requires a separately validated semantic payload")
        if len(set(self.finding_ids)) != len(self.finding_ids):
            raise ValueError("Result finding identities must be unique")
        if self.role == "pairwise":
            if not self.related_case_sha256 or self.case_id in self.related_case_sha256:
                raise ValueError("Pairwise result requires at least one other case binding")
        elif self.related_case_sha256:
            raise ValueError("Only pairwise results may bind related cases")
        return self


class AnnotationRecord(ReviewModel):
    schema_version: Literal["review_annotation.v1"] = "review_annotation.v1"
    annotation_id: Text
    case_id: Text
    case_sha256: Digest
    result_id: Text
    result_sha256: Digest
    finding_id: Text | None = None
    author: Text
    author_kind: Literal["owner", "editor", "agent", "other"]
    created_at: Text
    decision: Literal["upheld", "narrowed", "rejected", "unresolved"]
    reason: Text

    @field_validator("created_at")
    @classmethod
    def timestamp(cls, value: str) -> str:
        _timestamp(value)
        return value


def _timestamp(value: str) -> None:
    if datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is None:
        raise ValueError("Timestamp must contain an explicit timezone")
