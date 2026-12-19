"""Source-backed v2 research proposals, distinct from publication-ready cards.

A candidate is a subject worth considering, not approval to print its metadata.
Research can retain unknown audience, missing explanation and unresolved scope.
The existing brief carries the story/timeline work into independent review.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Annotated, Any, Literal, Self

from pydantic import Field, TypeAdapter, field_validator, model_validator

from pipeline.contracts.guide_v2 import ID, PageID, WikiURL
from pipeline.contracts.models import SourcePointer
from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialModel,
    Omission,
    PageBriefPayload,
    Question,
    Text,
)

EvidenceIDs = Annotated[list[Text], Field(min_length=1)]
CandidateKind = Literal["landmark", "instance", "character", "story"]
CoverageSection = Literal["history", "landmarks", "story_invitations", "characters"]
WITHHELD_PUBLIC_WIKI_URL = "withheld-public-wiki-url-v1"


class GuideQuestionScopeDecision(EditorialModel):
    """Independent permission to exclude precision, never an answer to it."""

    question_key: Text = Field(description="Exact question.key from a supplied scope_review_inputs record; never edit the inherited question.")
    question_revision_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$", description="Copy the supplied question_revision_sha256 exactly; it binds the unchanged question, ownership, omissions and independent opening.")]
    omission_subjects: list[Text] = Field(description="Every exact linked omission subject from the supplied input. These descriptive labels are not valid exclusion-constraint subject keys.")
    excluded_precision: Text = Field(description="Exact precision excluded from publication; copy this text into the exclusion constraint.")
    retained_safe_material_keys: Annotated[list[Text], Field(min_length=1, description="Keys of this boundary's source-backed essential safe_material_to_retain records that preserve the necessary explanation.")]
    exclusion_constraint_key: Text = Field(description="Key of this boundary's source-backed negative Constraint: subject must exactly match a value in the inherited question.affected_keys; material=true; disposition=context_only; scope.factions=[]; scope.representation_refs=[]; text contains excluded_precision exactly; evidence_ids includes every decision.evidence_ids. The boundary may add this constraint, but cannot edit inherited research records to make it valid.")
    evidence_ids: EvidenceIDs = Field(description="Delivered original proof for this decision; every ID must also occur in the referenced exclusion constraint's evidence_ids.")
    reason: Text = Field(description="Why the independently supported account remains sufficient without answering this precision. Never omit a necessary cause or required entry.")

    @model_validator(mode="after")
    def distinct_references(self) -> Self:
        for items in (self.omission_subjects, self.retained_safe_material_keys, self.evidence_ids):
            if len(set(items)) != len(items):
                raise ValueError("Guide question scope references must be distinct")
        return self


class GuideBoundaryCheckPayload(BoundaryCheckPayload):
    """Guide-only scope decisions; the legacy boundary contract is unchanged."""

    question_scope_decisions: list[GuideQuestionScopeDecision] = Field(default_factory=list, description="Independent recheck decisions only. Use [] when no valid supported exclusion can be provided. The inherited unanswered question remains in research; do not copy it into boundary.open_questions merely to track it, because a pass cannot contain unresolved material boundary issues.")

    @model_validator(mode="after")
    def scope_requires_pass(self) -> Self:
        keys = [item.question_key for item in self.question_scope_decisions]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate guide question scope decision")
        if keys and self.disposition != "pass":
            raise ValueError("Guide question scope decisions require an independent boundary pass")
        return self


class CandidateScope(EditorialModel):
    depiction_key: ID
    representation_refs: list[Text]
    applicability: Literal["current", "historical", "unresolved"]
    evidence_ids: EvidenceIDs
    qualification: Text | None = Field(description="Explain applicability to the selected time, faction or incarnation. This may be an interpretation supported by the scope evidence, not a literal identity alias.")


class ObservedIdentifier(EditorialModel):
    kind: Literal["npc", "quest"]
    value: Annotated[int, Field(gt=0)]
    evidence_ids: EvidenceIDs


class CandidateMetadata(EditorialModel):
    """An observation/interpretation with proof, not an approved public value."""

    field: ID = Field(description="Metadata key. Reserved instance-type/instance-kind (also underscore aliases) classify an instance; their value must be exactly dungeon or raid, without annotations.")
    value: Text = Field(description="Observed value with original proof. For reserved instance-type/instance-kind, use only dungeon or raid; put explanations in other descriptive fields, not this value.")
    evidence_ids: EvidenceIDs

    @field_validator("field", mode="before")
    @classmethod
    def normalize_reserved_field(cls, value: Any) -> Any:
        if isinstance(value, str):
            normalized = value.strip().casefold().replace("_", "-")
            if normalized in {"instance-type", "instance-kind"}:
                return normalized
        return value

    @model_validator(mode="after")
    def reserved_classification_value(self) -> Self:
        if self.field == WITHHELD_PUBLIC_WIKI_URL:
            TypeAdapter(WikiURL).validate_python(self.value)
        if self.field in {"instance-type", "instance-kind"}:
            value = self.value.strip().casefold()
            if value not in {"dungeon", "raid"}:
                raise ValueError("Reserved instance classification metadata must be exactly dungeon or raid")
            self.value = value
        return self


class GuideCandidate(EditorialModel):
    key: ID
    kind: CandidateKind
    observed_name: Text
    identity_evidence_ids: EvidenceIDs = Field(description="Read original passages containing the observed name. If wiki_url is supplied, support its observed matching article header or labelled link, or, for a story, the literal Questbox name in that same article. For a character, a complete original lead metadata block may prove the same article through its own Npcbox name or first Redirect argument; alternative redirect targets and nested/example templates do not qualify. This establishes identity only, not inclusion or spoiler permission. Discovery metadata and a plausible URL are not enough.")
    type_description: Text
    type_evidence_ids: EvidenceIDs
    local_relation: Text = Field(description=(
        "Why this subject matters to the place. For a significant person whose choices drive the story, "
        "retain concise, opening-safe prior context needed to understand that purpose, with original proof; "
        "a job, hunt or immediate request may describe activity without explaining it. Functional staff and "
        "creatures may need only identity and local role. Do not invent motives or require full biographies."
    ))
    local_relation_evidence_ids: EvidenceIDs = Field(description="At least one cited original must come from the guide's own subject article or explicitly name the guide's subject region/instance. Mentioning only this candidate or a related organization is not sufficient proof of the local relationship.")
    scope: CandidateScope
    wiki_url: WikiURL | None = Field(default=None, description="Only an exact observed approved wiki article destination supported by identity_evidence_ids. Do not construct a URL from a name or substitute a different related article. Use null when not observed.")
    identifiers: list[ObservedIdentifier] = Field(default_factory=list)
    identity_qualifier: Text | None = Field(default=None, description="Optional literal disambiguating text actually present in the cited identity evidence, such as a faction label. Use null when not needed. Do not put research notes, timeline interpretations, disclosure instructions or descriptive sentences here; use scope.qualification, metadata or uncertainties for those.")
    qualifier_evidence_ids: list[Text] = Field(default_factory=list, description="Original excerpts containing the exact literal identity_qualifier. Empty when identity_qualifier is null.")
    audience: Literal["alliance", "horde", "shared", "unknown"] = "unknown"
    audience_evidence_ids: list[Text] = Field(default_factory=list)
    required: bool = Field(default=False, description=(
        "Whether this candidate needs public representation in the guide, not merely research or consideration. "
        "A wiki listing, hub, map label or important activity at a site does not automatically require a landmark card. "
        "Preserve verified encounter and child-guide obligations. For a nested place and instance sharing one lore context, "
        "normally retain required child navigation through the instance candidate and make the surrounding candidate optional "
        "when its context can be represented in the combined card; require separate cards only for substantial independent meaning."
    ))
    required_evidence_ids: list[Text] = Field(default_factory=list, description=(
        "Original support for mandatory public coverage. Identity, local existence or membership in a source list alone "
        "does not establish the need for a separate public card. Empty for an optional candidate."
    ))
    metadata: list[CandidateMetadata] = Field(default_factory=list)
    uncertainties: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def positive_values_need_proof(self) -> Self:
        if self.audience != "unknown" and not self.audience_evidence_ids:
            raise ValueError("Known audience needs positive original evidence; unknown does not mean shared")
        if self.required and not self.required_evidence_ids:
            raise ValueError("A required-entry proposal needs explicit roster/coverage evidence")
        if self.identity_qualifier is not None and not self.qualifier_evidence_ids:
            raise ValueError("An identity qualifier needs original evidence")
        if len({(item.kind, item.value) for item in self.identifiers}) != len(self.identifiers):
            raise ValueError("Duplicate observed identifier")
        if len({item.field for item in self.metadata}) != len(self.metadata):
            raise ValueError("Duplicate candidate metadata field")
        return self


class ResearchCoverage(EditorialModel):
    key: ID
    section: CoverageSection = Field(description="Only history/landmarks/story_invitations for a zone; only history/characters for an instance. Do not include sections of the other page type, including as not_applicable.")
    status: Literal["source_backed", "gap", "not_applicable"]
    candidate_keys: list[ID] = Field(description=(
        "Candidates relevant to this coverage judgment. Listing a candidate for investigation does not itself make its "
        "separate public representation mandatory; candidate.required records that distinct decision."
    ))
    evidence_ids: list[Text]
    reason: Text
    required: bool = Field(description=(
        "Whether this section or stated coverage obligation must be resolved for the public guide. Distinguish essential "
        "representation from exploratory research and optional precision; do not make every possible local site or unknown "
        "a mandatory card merely because it was investigated."
    ))

    @model_validator(mode="after")
    def no_unsupported_exemption(self) -> Self:
        if self.status != "gap" and not self.evidence_ids:
            raise ValueError("Coverage judgments need original source evidence")
        if self.required and self.status == "not_applicable":
            raise ValueError("Required coverage cannot be excused as not applicable")
        return self


class GuideQuestionRoute(EditorialModel):
    question_key: Text
    phase: Literal["basis", "entries"] = Field(description="basis for opening, essential explanation or material constraints; entries only for later inventory, story grouping, cast or map work. Split mixed questions so core proof stays in basis.")


class GuideOmissionLink(EditorialModel):
    omission_subject: Text = Field(description="Exact brief.omissions[].subject; the original omission remains retained.")
    question_keys: Annotated[list[Text], Field(min_length=1)] = Field(description="Existing question keys that fully describe this omission. Normally these are material. A nonmaterial question may be linked only to an existing essential omission when every linked question belongs to basis; its materiality stays unchanged and only independent scope review can dispose of the omission. Its phase is entries only when every linked material question belongs to entries; missing or mixed ownership stays basis.")


def validate_question_continuity(questions: Collection[Question], prior_questions: Collection[Question]) -> None:
    """Retain the original issue while allowing an evidence-backed disposition."""
    current = {question.key: question for question in questions}
    if len(current) != len(questions):
        raise ValueError("Duplicate source question key")
    missing = []
    changed = {}
    for prior in prior_questions:
        retained = current.get(prior.key)
        if retained is None:
            missing.append(prior.key)
            continue
        fields = []
        if retained.question != prior.question:
            fields.append("question")
        if set(retained.affected_keys) != set(prior.affected_keys):
            fields.append("affected_keys")
        if retained.material != prior.material:
            fields.append("material")
        if set(prior.evidence_ids) - set(retained.evidence_ids):
            fields.append("evidence_ids")
        if fields:
            changed[prior.key] = fields
    errors = []
    if missing:
        errors.append("Reconciliation dropped an existing source question; retain its actual disposition, including resolved questions: "
                      + ", ".join(sorted(missing)))
    if changed:
        errors.append("Source question must retain its exact text, scope, materiality and original evidence: "
                      + "; ".join(key + " fields=" + ",".join(changed[key]) for key in sorted(changed)))
    if errors:
        raise ValueError("; ".join(errors))


class GuideResearchPayload(EditorialModel):
    """Terminal research result; submission itself performs no source action."""

    brief: PageBriefPayload
    candidates: list[GuideCandidate]
    coverage: list[ResearchCoverage]
    question_routes: list[GuideQuestionRoute] = Field(default_factory=list)
    omission_links: list[GuideOmissionLink] = Field(default_factory=list)

    def question_phase(self, key: str) -> Literal["basis", "entries"]:
        return next((route.phase for route in self.question_routes if route.question_key == key), "basis")

    def questions_for_phase(self, phase: Literal["basis", "entries"]) -> list[Question]:
        return [question for question in self.brief.open_questions if self.question_phase(question.key) == phase]

    def omission_phase(self, subject: str) -> Literal["basis", "entries"]:
        link = next((item for item in self.omission_links if item.omission_subject == subject), None)
        return "entries" if link is not None and all(self.question_phase(key) == "entries" for key in link.question_keys) else "basis"

    def omissions_for_phase(self, phase: Literal["basis", "entries"]) -> list[Omission]:
        return [item for item in self.brief.omissions if self.omission_phase(item.subject) == phase]

    @model_validator(mode="after")
    def unique_keys(self) -> Self:
        keys = [candidate.key for candidate in self.candidates]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate guide candidate key")
        coverage_keys = [item.key for item in self.coverage]
        if len(set(coverage_keys)) != len(coverage_keys):
            raise ValueError("Duplicate research coverage key")
        for item in self.coverage:
            if set(item.candidate_keys) - set(keys):
                raise ValueError("Coverage names an undeclared candidate key")
        routed = [route.question_key for route in self.question_routes]
        if len(set(routed)) != len(routed):
            raise ValueError("Duplicate guide question route")
        if set(routed) - {question.key for question in self.brief.open_questions}:
            raise ValueError("Guide question route names an unknown source question")
        subjects = [item.subject for item in self.brief.omissions]
        if len(set(subjects)) != len(subjects):
            raise ValueError("Duplicate guide omission subject")
        linked = [link.omission_subject for link in self.omission_links]
        if len(set(linked)) != len(linked) or set(linked) - set(subjects):
            raise ValueError("Guide omission links need unique existing omission subjects")
        material_keys = {question.key for question in self.brief.open_questions if question.material}
        question_keys = {question.key for question in self.brief.open_questions}
        omissions = {item.subject: item for item in self.brief.omissions}
        for link in self.omission_links:
            if len(set(link.question_keys)) != len(link.question_keys) or set(link.question_keys) - question_keys:
                raise ValueError("Guide omission links require distinct known material questions")
            if set(link.question_keys) - material_keys and (
                    not omissions[link.omission_subject].essential
                    or any(self.question_phase(key) != "basis" for key in link.question_keys)):
                raise ValueError("Nonmaterial omission links require an essential omission and exclusively basis-owned questions")
        return self


class CandidateRepairPayload(EditorialModel):
    """Replace rejected candidate records without rewriting accepted research."""

    base_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    replacement_candidates: list[GuideCandidate]

    @model_validator(mode="after")
    def unique_keys(self) -> Self:
        if len({item.key for item in self.replacement_candidates}) != len(self.replacement_candidates):
            raise ValueError("Duplicate replacement candidate key")
        return self


class CandidateEvidence(EditorialModel):
    evidence_id: Text
    source_ref: SourcePointer
    document_id: Text


class FinalizedCandidate(EditorialModel):
    id: ID
    identity_key: Text
    provisional: Literal[True] = True
    proposal: GuideCandidate
    observed_wiki_url: WikiURL | None
    source_evidence: list[CandidateEvidence]


class FinalizedCoverage(EditorialModel):
    proposal: ResearchCoverage
    candidate_ids: list[ID]
    source_evidence: list[CandidateEvidence]


class GuideCandidateInventory(EditorialModel):
    schema_version: Literal["guide_candidate_inventory.v2"] = "guide_candidate_inventory.v2"
    subject_page_id: PageID
    depiction_key: ID
    candidates: list[FinalizedCandidate]
    coverage: list[FinalizedCoverage]
