"""Image-first AAG evidence. Private provenance never doubles as writer input."""

from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SHA = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
SourceKind = Literal["screenshot", "finished_art", "concept_art", "loading_art", "unknown"]
SetStatus = Literal["sufficient", "local_only", "insufficient"]


class ImageModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ImageSourceEvidence(ImageModel):
    id: Text
    url: Text
    support: Text
    limitations: str = ""

    @field_validator("url")
    @classmethod
    def source_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Image source evidence needs a public web URL")
        return value


class TargetRetailState(ImageModel):
    subject_id: Text
    depiction_id: Text
    status: Literal["confirmed", "unresolved", "conflicting"]
    client: Literal["Retail"] = "Retail"
    incarnation: Text
    physical_state: Text
    later_changes: str = ""
    local_variants: str = ""
    sources: list[ImageSourceEvidence] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported(self):
        if self.status == "confirmed" and not self.sources:
            raise ValueError("Confirmed target state needs source evidence")
        return self


class SourcePage(ImageModel):
    id: Text
    requested_url: Text
    final_url: Text
    provider_family: Text
    status: Literal["received", "blocked", "unavailable", "invalid"]
    http_status: int | None = None
    content_type: str = ""
    body_path: str | None = None
    body_sha256: SHA | None = None
    byte_length: int = Field(default=0, ge=0)
    received_at: float
    redirect_chain: list[str] = Field(default_factory=list)
    error: str | None = None


class ImageCandidate(ImageModel):
    id: Text
    source_page_id: Text
    source_page_sha256: SHA
    source_page_url: Text
    asset_url: Text
    occurrence: Text
    association: Literal["href", "src", "srcset", "data-preview", "data-src", "meta", "cached"]
    caption: str = ""
    heading: str = ""
    asset_guid: str | None = None
    source_kind_hint: SourceKind = "unknown"


class OriginalImage(ImageModel):
    id: Text
    candidate_id: Text
    source_page_id: Text
    path: Text
    bytes_sha256: SHA
    byte_length: int = Field(gt=0, le=16 * 1024 * 1024)
    mime_type: Literal["image/jpeg", "image/png"]
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fetched_url: Text
    received_at: float
    acquisition_path: Text
    acquisition_sha256: SHA
    redirect_chain: list[str] = Field(default_factory=list)
    served_content_type: str = ""

    @model_validator(mode="after")
    def bounded(self):
        if self.width * self.height > 40_000_000:
            raise ValueError("Original decoded pixel bound exceeded")
        return self


class PreparedImage(ImageModel):
    id: Text
    original_id: Text
    original_sha256: SHA
    path: Text
    bytes_sha256: SHA
    byte_length: int = Field(gt=0, le=8 * 1024 * 1024)
    mime_type: Literal["image/jpeg", "image/png"]
    width: int = Field(gt=0, le=2048)
    height: int = Field(gt=0, le=2048)
    purpose: Literal["inspection", "writer"]
    recipe: Literal["unchanged.v1", "fit.v1", "crop_fit.v1"]
    crop_box: tuple[int, int, int, int] | None = None
    source_kind: SourceKind = "unknown"
    use_scope: Literal["static_scene", "interpretive_art", "local_view"] = "static_scene"

    @model_validator(mode="after")
    def bounded(self):
        if self.width * self.height > 2048 * 2048:
            raise ValueError("Prepared decoded pixel bound exceeded")
        if (self.recipe == "crop_fit.v1") != (self.crop_box is not None):
            raise ValueError("Crop recipe and box disagree")
        return self


class ImageInspectionDecision(ImageModel):
    image_id: Text
    status: Literal["accepted", "rejected", "uncertain"]
    source_kind: SourceKind
    visible_scope: Text
    identity_support: Text
    version_support: Text
    safe_for_writer: bool
    crop_box: Annotated[list[int], Field(min_length=4, max_length=4)] | None = None
    use_scope: Literal["static_scene", "interpretive_art", "local_view"] = "static_scene"
    limitations: list[str] = Field(default_factory=list)
    reason: Text


class ImageInspection(ImageModel):
    original_id: Text
    inspected_image_id: Text
    inspected_sha256: SHA
    operation_id: Text
    decision: ImageInspectionDecision


class ImageSelection(ImageModel):
    status: SetStatus
    selected_ids: Annotated[list[Text], Field(max_length=3)]
    contributions: list[str] = Field(default_factory=list)
    coverage_basis: list[ImageSourceEvidence] = Field(default_factory=list)
    material_gaps: list[str] = Field(default_factory=list)
    duplicate_groups: list[list[str]] = Field(default_factory=list)
    reason: Text

    @model_validator(mode="after")
    def coherent(self):
        if len(set(self.selected_ids)) != len(self.selected_ids):
            raise ValueError("Selection repeats an image")
        if self.status == "sufficient" and (not self.selected_ids or self.material_gaps):
            raise ValueError("Sufficient set needs images and no unresolved material gaps")
        return self


class ImageSetReview(ImageModel):
    status: SetStatus
    image_ids: Annotated[list[Text], Field(max_length=3)]
    prepared_sha256s: Annotated[list[SHA], Field(max_length=3)]
    operation_id: Text
    objections: list[str] = Field(default_factory=list)
    reason: Text

    @model_validator(mode="after")
    def coherent(self):
        if len(self.image_ids) != len(self.prepared_sha256s):
            raise ValueError("Set review image identities disagree")
        if self.status == "sufficient" and (not self.image_ids or self.objections):
            raise ValueError("Sufficient review needs images and no material objections")
        return self


class ImageStageOperation(ImageModel):
    operation_id: Text
    role: Literal["discovery", "candidate_selection", "inspection", "set_review"]
    receipt_path: Text
    receipt_sha256: SHA
    request_fingerprint: SHA
    usage: dict[str, int] = Field(default_factory=dict)


class FrozenImagePack(ImageModel):
    schema_version: Literal["aag_frozen_image_pack.v1"] = "aag_frozen_image_pack.v1"
    subject_id: Text
    depiction_id: Text
    root_dir: Text
    target_state: TargetRetailState
    pages: list[SourcePage] = Field(default_factory=list)
    candidates: list[ImageCandidate] = Field(default_factory=list)
    originals: list[OriginalImage]
    inspection_views: list[PreparedImage]
    images: Annotated[list[PreparedImage], Field(min_length=1, max_length=3)]
    inspections: list[ImageInspection]
    selection: ImageSelection
    review: ImageSetReview
    stage_operations: list[ImageStageOperation]
    pack_sha256: SHA


class ImageDiscoveryDecision(ImageModel):
    target_state: TargetRetailState
    source_pages: Annotated[list[Text], Field(max_length=12)]
    orientation_sources: list[ImageSourceEvidence] = Field(default_factory=list)
    coverage_questions: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)


class ImageInspectionBatch(ImageModel):
    inspections: Annotated[list[ImageInspectionDecision], Field(min_length=1, max_length=3)]
    selection: ImageSelection | None = None


class ImageCandidateShortlist(ImageModel):
    candidate_ids: Annotated[list[Text], Field(max_length=9)]
    reason: Text
    uncertainties: list[str] = Field(default_factory=list)

    @field_validator("candidate_ids")
    @classmethod
    def unique_candidates(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("Candidate shortlist must contain unique IDs")
        return value


class ImageSetReviewDecision(ImageModel):
    status: SetStatus
    image_ids: Annotated[list[Text], Field(max_length=3)]
    objections: list[str] = Field(default_factory=list)
    reason: Text


class ImageCollectionLimits(ImageModel):
    schema_version: Literal["aag_image_collection_limits.v1"] = "aag_image_collection_limits.v1"
    deadline_seconds: int = Field(default=1800, gt=0)
    max_pages: int = Field(default=12, gt=0, le=12)
    max_candidates: int = Field(default=12, gt=0, le=12)
    max_http_attempts: int = Field(default=96, gt=0, le=96)
    max_redirects: int = Field(default=3, ge=0, le=3)
    max_page_bytes: int = Field(default=2 * 1024 * 1024, gt=0, le=2 * 1024 * 1024)
    max_original_bytes: int = Field(default=16 * 1024 * 1024, gt=0, le=16 * 1024 * 1024)
    max_original_pixels: int = Field(default=40_000_000, gt=0, le=40_000_000)
    fetch_deadline_seconds: int = Field(default=45, gt=0, le=45)
    max_native_operations: int = Field(default=8, gt=0, le=8)
