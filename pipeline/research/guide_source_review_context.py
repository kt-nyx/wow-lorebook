"""Export the full independent editorial task without duplicate proof envelopes.

The reviewer can challenge every candidate, grouping and exclusion. These
descriptions are not original evidence; the consumer delivers its own required
originals and keeps the complete source/pointer archive outside the prompt.
"""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

from pipeline.contracts.guide_v2 import StoryInvitation
from pipeline.research.guide_authoring import (
    BoundAuthorProse,
    GuideSelection,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
    _validate_bound,
    authored_fields,
)
from pipeline.research.guide_cast import (
    CastActorProposal,
    FinalizedCast,
    RankOnlyCoverageProposal,
    RankQuestionBinding,
    RosterRowProposal,
)
from pipeline.research.guide_entries import GuideEntries, SelectionProposal
from pipeline.research.guide_maps import MapResolution
from pipeline.research.guide_models import GuideCandidate, GuideCandidateInventory, ResearchCoverage
from pipeline.research.guide_research import GuideBasis
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest


class ReviewCandidate(EditorialModel):
    id: Text
    identity_key: Text
    provisional: bool
    proposal: GuideCandidate
    observed_wiki_url: str | None
    source_evidence_ids: list[Text]


class ReviewCoverage(EditorialModel):
    proposal: ResearchCoverage
    candidate_ids: list[Text]
    source_evidence_ids: list[Text]


class ReviewInventory(EditorialModel):
    schema_version: Literal["guide_review_inventory.v1"] = "guide_review_inventory.v1"
    subject_page_id: Text
    depiction_key: Text
    candidates: list[ReviewCandidate]
    coverage: list[ReviewCoverage]


class ReviewCastActorState(EditorialModel):
    id: Text
    canonical_name: Text
    inclusion: Literal["required", "significant"]
    encounter_classification: Literal["boss", "mini_boss", "participant", "other"]
    audience: Literal["alliance", "horde", "shared", "unknown"]
    presence_scope: Text
    variant_keys: list[Text]
    conditional_presence: bool
    later_created: bool
    aliases: list[Text]
    npc_ids: list[int]
    roster_row_keys: list[Text]


class ReviewCastInventory(EditorialModel):
    page_id: Text
    depiction_key: Text
    actors: list[ReviewCastActorState]
    unresolved_questions: list[Text]


class ReviewCastActor(EditorialModel):
    id: Text
    proposal: CastActorProposal
    source_evidence_ids: list[Text]


class ReviewRosterRow(EditorialModel):
    proposal: RosterRowProposal
    actor_ids: list[Text]
    source_evidence_ids: list[Text]


class ReviewRankCoverage(EditorialModel):
    row_key: Text
    actor_ids: list[Text]
    proposal: RankOnlyCoverageProposal
    question_bindings: list[RankQuestionBinding]
    original_questions: list[Question]
    source_evidence_ids: list[Text]


class ReviewCast(EditorialModel):
    inventory: ReviewCastInventory
    actors: list[ReviewCastActor]
    rows: list[ReviewRosterRow]
    observed_roster_keys: list[Text]
    required_roster_keys: list[Text]
    source_coverage_evidence_ids: list[Text]
    gaps: list[Text]
    pending_rank_coverage: list[ReviewRankCoverage]


class GuideSourceReviewContext(EditorialModel):
    schema_version: Literal["guide_source_review_context.v1"] = "guide_source_review_context.v1"
    candidate_inventory: ReviewInventory | None
    story_decisions: StoryDecisionPayload | None
    map_resolutions: dict[str, MapResolution]
    qualified_story_cards: list[StoryInvitation]
    selection_proposal: SelectionProposal | None
    independent_cast: ReviewCast | None


@dataclass(frozen=True)
class SourceReviewAssignment:
    context: GuideSourceReviewContext
    required_original_ids: frozenset[str]
    field_original_ids: dict[str, tuple[str, ...]]
    chapter_plan: dict[str, Any]
    host_audit: dict[str, Any]


def _cast(entries: GuideEntries) -> ReviewCast | None:
    return cast_decision_view(entries.cast)


def cast_decision_view(cast: FinalizedCast | None) -> ReviewCast | None:
    """Keep the full editorial decision while leaving repeated citation pointers with the host."""
    if cast is None:
        return None
    return ReviewCast(inventory=ReviewCastInventory(page_id=cast.inventory.page_id,
        depiction_key=cast.inventory.depiction_key,
        actors=[ReviewCastActorState.model_validate(actor.model_dump(mode="json", exclude={"source_refs"}))
                for actor in cast.inventory.actors], unresolved_questions=list(cast.inventory.unresolved_questions)),
        actors=[ReviewCastActor(id=actor.id, proposal=actor.proposal.model_copy(deep=True),
                    source_evidence_ids=[proof.evidence_id for proof in actor.source_evidence]) for actor in cast.actors],
        rows=[ReviewRosterRow(proposal=row.proposal.model_copy(deep=True), actor_ids=list(row.actor_ids),
                    source_evidence_ids=[proof.evidence_id for proof in row.source_evidence]) for row in cast.rows],
        observed_roster_keys=list(cast.observed_roster_keys), required_roster_keys=list(cast.required_roster_keys),
        source_coverage_evidence_ids=[proof.evidence_id for proof in cast.source_coverage], gaps=list(cast.gaps),
        pending_rank_coverage=[ReviewRankCoverage(row_key=row.row_key, actor_ids=list(row.actor_ids),
            proposal=row.proposal.model_copy(deep=True), original_questions=list(row.original_questions),
            question_bindings=[binding.model_copy(deep=True) for binding in row.question_bindings],
            source_evidence_ids=[proof.evidence_id for proof in row.source_evidence]) for row in cast.pending_rank_coverage])


def inventory_decision_view(inventory: GuideCandidateInventory) -> ReviewInventory:
    """The shared complete candidate/coverage view; originals remain separate."""
    return ReviewInventory(subject_page_id=inventory.subject_page_id, depiction_key=inventory.depiction_key,
        candidates=[ReviewCandidate(id=row.id, identity_key=row.identity_key, provisional=row.provisional,
            proposal=row.proposal.model_copy(deep=True), observed_wiki_url=row.observed_wiki_url,
            source_evidence_ids=[proof.evidence_id for proof in row.source_evidence]) for row in inventory.candidates],
        coverage=[ReviewCoverage(proposal=row.proposal.model_copy(deep=True), candidate_ids=list(row.candidate_ids),
            source_evidence_ids=[proof.evidence_id for proof in row.source_evidence]) for row in inventory.coverage])


def build_source_review_assignment(*, basis: GuideBasis, selection: GuideSelection,
        prepared_plan: PreparedGuidePlan, bound_prose: BoundAuthorProse, prepared_draft: PreparedDraft,
        plan_proposal: PlanProposal, entries: GuideEntries | None, selection_proposal: SelectionProposal | None,
        publication_scope: dict[str, Any], effective_public_obligations: Any = None,
        aag_visual_ids: Collection[str] = ()) -> SourceReviewAssignment:
    """Pure export of checked values; the consumer still authenticates source bytes."""
    _validate_bound(bound_prose)
    if (selection.page_id != basis.metadata.id or prepared_draft.draft_sha256 != bound_prose.original_draft_sha256
            or prepared_draft.bound_prose_sha256 != bound_prose.bound_prose_sha256
            or prepared_draft.field_sources != bound_prose.field_sources
            or prepared_draft.selection_sha256 != digest(selection.model_dump(mode="json"))
            or prepared_draft.plan_sha256 != prepared_plan.plan_sha256
            or bound_prose.plan_sha256 != prepared_plan.plan_sha256
            or authored_fields(prepared_draft.page) != authored_fields(bound_prose.draft.page)):
        raise ValueError("Source review assignment differs from its actual bound manuscript")
    core = prepared_draft.mode == "core_prose_diagnostic"
    if not core and (entries is None or selection_proposal is None):
        raise ValueError("Independent complete-guide review needs all qualified candidate/group inputs")
    inventory = (entries.candidate_inventory or basis.inventory) if entries is not None else basis.inventory
    context = GuideSourceReviewContext(candidate_inventory=None if core else inventory_decision_view(inventory),
        story_decisions=entries.story_decisions.model_copy(deep=True) if entries and entries.story_decisions and not core else None,
        map_resolutions={key: value.model_copy(deep=True) for key, value in entries.map_resolutions.items()} if entries and not core else {},
        qualified_story_cards=[card.model_copy(deep=True) for card in entries.story_cards] if entries and not core else [],
        selection_proposal=selection_proposal.model_copy(deep=True) if selection_proposal and not core else None,
        independent_cast=_cast(entries) if entries and not core else None)
    fields = authored_fields(prepared_draft.page)
    bindings = {binding.field_path: binding for binding in bound_prose.draft.field_evidence}
    if len(bindings) != len(bound_prose.draft.field_evidence):
        raise ValueError("Source review received duplicate authored-field evidence")
    visual = set(aag_visual_ids)
    if any(visual & set(binding.evidence_ids) and binding.field_path != "/at_a_glance/text"
            for binding in bound_prose.draft.field_evidence):
        raise ValueError("Visual source review evidence is confined to At-a-Glance")
    if any(visual & set(gap.evidence_ids) and gap.field_path != "/at_a_glance/text"
            for gap in bound_prose.draft.writer_gaps):
        raise ValueError("Visual source review gaps are confined to At-a-Glance")
    field_ids = {path: tuple(eid for eid in bindings[path].evidence_ids if eid not in visual)
        if path in bindings else () for path in fields}
    chapter_plan = prepared_plan.model_dump(mode="json")
    proposed = {chapter.id: chapter for chapter in plan_proposal.chapters}
    if set(proposed) != {chapter.id for chapter in prepared_plan.plan.chapters}:
        raise ValueError("Source review plan lost its actual native chapter evidence")
    for chapter in chapter_plan["plan"]["chapters"]:
        chapter.pop("source_refs")
        chapter["source_evidence_ids"] = list(proposed[chapter["id"]].evidence_ids)
    chapter_plan.pop("single_chapter_sources")
    chapter_plan["single_chapter_evidence_ids"] = list(getattr(plan_proposal, "single_chapter_evidence_ids", []))
    if core:
        chapter_plan.pop("gaps", None)
    # The current full-duty context contains substantive conditions/exclusions,
    # not every acquired/source-delivery receipt or pointer occurrence.
    public_brief = basis.brief if effective_public_obligations is None else effective_public_obligations.public_brief
    public_boundary = basis.boundary if effective_public_obligations is None else effective_public_obligations.public_boundary
    required = referenced_evidence(context, public_brief, public_boundary, publication_scope, plan_proposal,
        bound_prose.draft.field_evidence, bound_prose.draft.writer_gaps,
        prepared_draft.link_assembly.assembled_proposals if prepared_draft.link_assembly else (),
        effective_public_obligations.packet() if effective_public_obligations is not None else {})
    required -= visual
    return SourceReviewAssignment(context=context, required_original_ids=frozenset(required), field_original_ids=field_ids,
        chapter_plan=chapter_plan, host_audit={"schema_version": "guide_source_review_assignment.v1",
            "full_candidate_inventory": inventory.model_dump(mode="json") if not core else None,
            "full_cast": entries.cast.model_dump(mode="json") if entries and entries.cast and not core else None,
            "original_chapter_plan": prepared_plan.model_dump(mode="json"),
            "original_field_sources": {path: [pointer.model_dump(mode="json") for pointer in pointers]
                                       for path, pointers in prepared_draft.field_sources.items()},
            "native_field_evidence": [binding.model_dump(mode="json") for binding in bound_prose.draft.field_evidence],
            "bound_prose_sha256": bound_prose.bound_prose_sha256,
            "required_original_ids": sorted(required)})
