"""Give writing the selected page's meaning, not its qualification archive.

These records constrain prose. They do not replace original passages or grant
permission to cite evidence that was not literally delivered to the writer.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import SerializeAsAny

from pipeline.contracts.guide_v2 import MapTarget
from pipeline.research.guide_authoring import GuideSelection, PlanProposal, PreparedGuidePlan
from pipeline.research.guide_cast import CastActorProposal, CastRoleProposal, PendingRankCoverage
from pipeline.research.guide_entries import GuideEntries, SelectionProposal
from pipeline.research.guide_models import CandidateMetadata, CandidateScope, GuideCandidate
from pipeline.research.guide_research import GuideBasis
from pipeline.research.guide_stories import StoryEntry, story_family_id
from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialModel,
    PageBriefPayload,
    Question,
    Text,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest

if TYPE_CHECKING:
    from pipeline.research.guide_public_selection import EffectivePublicObligations


class WriterCandidateMeaning(EditorialModel):
    observed_name: Text
    identity_evidence_ids: list[Text]
    type_description: Text
    type_evidence_ids: list[Text]
    local_relation: Text
    local_relation_evidence_ids: list[Text]
    scope: CandidateScope
    wiki_url: str | None
    identity_qualifier: Text | None
    qualifier_evidence_ids: list[Text]
    audience: Literal["alliance", "horde", "shared", "unknown"]
    audience_evidence_ids: list[Text]
    metadata: list[CandidateMetadata]
    uncertainties: list[Text]


class WriterLandmarkMeaning(EditorialModel):
    landmark_id: Text
    significance_reason: Text
    significance_evidence_ids: list[Text]
    selected_type_evidence_ids: list[Text]
    candidate: WriterCandidateMeaning


class WriterMapMeaning(EditorialModel):
    status: Literal["resolved", "gap"]
    target: MapTarget | None
    faction: Literal["alliance", "horde", "shared", "unknown"]
    giver_name: Text | None
    contact_name: Text | None
    entry_wiki_url: str | None
    gaps: list[Text]


class WriterStoryMeaning(EditorialModel):
    invitation_id: Text
    group_key: Text
    significance_reason: Text
    group_evidence_ids: list[Text]
    group_gaps: list[Text]
    opening: StoryEntry
    map: WriterMapMeaning


class WriterCharacterMeaning(EditorialModel):
    character_id: Text
    candidate: WriterCandidateMeaning
    presence_kind: Text
    presence_description: Text
    presence_evidence_ids: list[Text]
    conditional_presence: bool
    conditional_presence_evidence_ids: list[Text]
    roles: list[CastRoleProposal]
    no_badge_reason: Text | None
    no_badge_evidence_ids: list[Text]
    disclosure_basis: Text
    disclosure_reason: Text
    identity_disclosure_evidence_ids: list[Text]
    presence_disclosure_evidence_ids: list[Text]
    aliases: list[Text]
    safe_default_name: Text | None
    default_name_evidence_ids: list[Text]


class WriterRankWarning(EditorialModel):
    actor_ids: list[Text]
    reason: Text
    evidence_ids: list[Text]
    original_questions: list[Question]


class WriterCharacterMeaningV2(EditorialModel):
    """Public identity/conduct, with game availability kept in the cast audit.

    Existing cast presence_description combines physical presence and activation
    metadata. It cannot be split by guessing from words. V2 therefore uses the
    separately sourced identity/type/local-purpose fields and actual form only.
    A real magical condition may occur in those original-backed public facts;
    conditional availability alone supplies no public condition or perception.
    """

    character_id: Text
    candidate: WriterCandidateMeaning
    actual_form: Literal["ordinary", "spirit", "voice"] | None
    actual_form_evidence_ids: list[Text]
    roles: list[CastRoleProposal]
    no_badge_reason: Text | None
    no_badge_evidence_ids: list[Text]
    disclosure_basis: Text
    disclosure_reason: Text
    identity_disclosure_evidence_ids: list[Text]
    presence_disclosure_evidence_ids: list[Text]
    aliases: list[Text]
    safe_default_name: Text | None
    default_name_evidence_ids: list[Text]


class WriterSectionState(EditorialModel):
    section: Text
    complete: bool
    reason: Text


class GuideWriterContext(EditorialModel):
    schema_version: Literal["guide_writer_context.v1"] = "guide_writer_context.v1"
    brief: PageBriefPayload
    independent_boundary: SerializeAsAny[BoundaryCheckPayload]
    publication_scope: dict[str, Any]
    landmarks: list[WriterLandmarkMeaning]
    invitations: list[WriterStoryMeaning]
    characters: list[WriterCharacterMeaning]
    current_questions: list[Question]
    section_states: list[WriterSectionState]
    inventory_gaps: list[Text]
    pending_rank_coverage: list[WriterRankWarning]


class GuideWriterContextV2(EditorialModel):
    schema_version: Literal["guide_writer_context.v2"] = "guide_writer_context.v2"
    brief: PageBriefPayload
    independent_boundary: SerializeAsAny[BoundaryCheckPayload]
    publication_scope: dict[str, Any]
    effective_public_obligations: dict[str, Any]
    landmarks: list[WriterLandmarkMeaning]
    invitations: list[WriterStoryMeaning]
    characters: list[WriterCharacterMeaningV2]
    current_questions: list[Question]
    section_states: list[WriterSectionState]
    inventory_gaps: list[Text]
    pending_rank_coverage: list[WriterRankWarning]


@dataclass(frozen=True)
class WriterAssignment:
    context: GuideWriterContext | GuideWriterContextV2
    required_original_ids: frozenset[str]
    subject: dict[str, Any]

    def packet(self) -> dict[str, Any]:
        value = self.context.model_dump(mode="json")
        # Keep established frame names visible without duplicating their values.
        return {"subject": dict(self.subject), "brief": value.pop("brief"),
            "independent_boundary": value.pop("independent_boundary"),
            "publication_scope": value.pop("publication_scope"), "writer_context": value}


def _candidate(candidate: GuideCandidate) -> WriterCandidateMeaning:
    return WriterCandidateMeaning.model_validate(candidate.model_dump(mode="json", exclude={
        "key", "kind", "identifiers", "required", "required_evidence_ids"}))


def _character(actor_id: str, actor: CastActorProposal, choice: Any) -> WriterCharacterMeaning:
    return WriterCharacterMeaning(character_id=actor_id, candidate=_candidate(actor.candidate),
        presence_kind=actor.presence_kind, presence_description=actor.presence_description,
        presence_evidence_ids=list(actor.presence_evidence_ids),
        conditional_presence=actor.resolved_conditional_presence,
        conditional_presence_evidence_ids=list(actor.conditional_presence_evidence_ids),
        roles=[role.model_copy(deep=True) for role in actor.roles], no_badge_reason=actor.no_badge_reason,
        no_badge_evidence_ids=list(actor.no_badge_evidence_ids), disclosure_basis=actor.disclosure_basis,
        disclosure_reason=actor.disclosure_reason,
        identity_disclosure_evidence_ids=list(actor.identity_disclosure_evidence_ids),
        presence_disclosure_evidence_ids=list(actor.presence_disclosure_evidence_ids), aliases=list(actor.aliases),
        safe_default_name=choice.safe_default_name, default_name_evidence_ids=list(choice.default_name_evidence_ids))


def _character_v2(actor_id: str, actor: CastActorProposal, choice: Any) -> WriterCharacterMeaningV2:
    legacy = _character(actor_id, actor, choice).model_dump(mode="json")
    for key in ("presence_kind", "presence_description", "presence_evidence_ids", "conditional_presence",
            "conditional_presence_evidence_ids"):
        legacy.pop(key)
    # Free-form candidate metadata and research uncertainties are qualification
    # archives, not independently approved public character facts. In particular
    # their availability interpretations cannot bypass this projection.
    legacy["candidate"]["metadata"] = []
    legacy["candidate"]["uncertainties"] = []
    actual_form = actor.presence_kind if actor.presence_kind in {"ordinary", "spirit", "voice"} else None
    return WriterCharacterMeaningV2.model_validate({**legacy, "actual_form": actual_form,
        "actual_form_evidence_ids": list(actor.presence_evidence_ids) if actual_form else []})


def _rank_warning(row: PendingRankCoverage) -> WriterRankWarning:
    return WriterRankWarning(actor_ids=list(row.actor_ids), reason=row.proposal.reason,
        evidence_ids=list(row.proposal.evidence_ids), original_questions=list(row.original_questions))


def build_writer_assignment(basis: GuideBasis, selection: GuideSelection, entries: GuideEntries,
        selection_proposal: SelectionProposal, *, plan_proposal: PlanProposal,
        prepared_plan: PreparedGuidePlan, publication_scope: dict[str, Any],
        projection_version: Literal["v1", "v2"] = "v1",
        effective_public_obligations: EffectivePublicObligations | None = None) -> WriterAssignment:
    """Export exact selected meanings after caller-owned source/domain verification."""
    if (selection.page_id != basis.metadata.id or prepared_plan.selection_sha256 != digest(selection.model_dump(mode="json"))
            or prepared_plan.plan_sha256 != digest(prepared_plan.plan.model_dump(mode="json"))):
        raise ValueError("Writer assignment differs from its frozen selected page/plan")
    if projection_version not in {"v1", "v2"}:
        raise ValueError("Unknown writer projection version")
    if projection_version == "v1" and effective_public_obligations is not None:
        raise ValueError("Historical writer projection cannot consume a new public selection")
    if projection_version == "v2" and effective_public_obligations is None:
        raise ValueError("Writer projection v2 requires accepted effective public obligations")
    if effective_public_obligations is not None and (
            effective_public_obligations.page_id != selection.page_id
            or effective_public_obligations.public_brief.depiction != basis.brief.depiction
            or effective_public_obligations.public_brief.constraints != basis.brief.constraints
            or effective_public_obligations.public_boundary.constraints != basis.boundary.constraints):
        raise ValueError("Writer public obligations differ from their checked page/basis")
    inventory = entries.candidate_inventory or basis.inventory
    candidates = {candidate.id: candidate for candidate in inventory.candidates}
    landmark_choices = {choice.candidate_id: choice for choice in selection_proposal.landmarks}
    landmarks = []
    for selected in selection.landmarks:
        if selected.id not in candidates or selected.id not in landmark_choices:
            raise ValueError("Writer selected landmark lost its qualified meaning")
        candidate, choice = candidates[selected.id].proposal, landmark_choices[selected.id]
        landmarks.append(WriterLandmarkMeaning(landmark_id=selected.id,
            significance_reason=choice.significance_reason, significance_evidence_ids=list(choice.significance_evidence_ids),
            selected_type_evidence_ids=list(choice.type_evidence_ids), candidate=_candidate(candidate)))

    cards = {card.id: card for card in entries.story_cards}
    quests = {quest.key: quest for quest in entries.quests}
    stories = []
    for selected_story in selection.story_invitations:
        card = cards.get(selected_story.id)
        if card is None or any(getattr(card, key) != getattr(selected_story, key) for key in
                ("story_family_id", "entry_variant_id", "faction", "entry_ref", "map_target", "giver_name")):
            raise ValueError("Writer selected invitation differs from its qualified card")
        matches = [(group, entry) for group in entries.story_decisions.groups if
            group.identity_anchor_quest_key in quests
            and story_family_id(selection.page_id, quests[group.identity_anchor_quest_key]) == selected_story.story_family_id
            for entry in group.entries if entry.kind == "principal" and entry.quest_key == selected_story.entry_ref
            and entry.faction == selected_story.faction
            and (selected_story.story_family_id + "-" + entry.route_key) in entries.map_resolutions
            and entries.map_resolutions[selected_story.story_family_id + "-" + entry.route_key].target == selected_story.map_target] if entries.story_decisions else []
        if len(matches) != 1:
            raise ValueError("Writer invitation needs one exact qualified opening")
        group, entry = matches[0]
        resolution = entries.map_resolutions[selected_story.story_family_id + "-" + entry.route_key]
        stories.append(WriterStoryMeaning(invitation_id=selected_story.id, group_key=group.key,
            significance_reason=group.significance_reason, group_evidence_ids=list(group.evidence_ids),
            group_gaps=list(group.gaps), opening=entry.model_copy(deep=True),
            map=WriterMapMeaning(status=resolution.status, target=resolution.target, faction=resolution.faction,
                giver_name=resolution.giver_name, contact_name=resolution.contact_name,
                entry_wiki_url=resolution.entry_wiki_url, gaps=list(resolution.gaps))))

    actors = {actor.id: actor for actor in entries.cast.actors} if entries.cast else {}
    choices = {choice.actor_id: choice for choice in selection_proposal.characters}
    characters = []
    for selected_character in selection.characters:
        if selected_character.id not in actors or selected_character.id not in choices:
            raise ValueError("Writer selected character lost its qualified introduction")
        project_character = _character if projection_version == "v1" else _character_v2
        characters.append(project_character(selected_character.id, actors[selected_character.id].proposal, choices[selected_character.id]))
    context_type = GuideWriterContext if projection_version == "v1" else GuideWriterContextV2
    public_fields = {} if effective_public_obligations is None else {
        "effective_public_obligations": effective_public_obligations.packet()}
    brief = basis.brief if effective_public_obligations is None else effective_public_obligations.public_brief
    boundary = basis.boundary if effective_public_obligations is None else effective_public_obligations.public_boundary
    context = context_type(brief=brief.model_copy(deep=True),
        independent_boundary=boundary.model_copy(deep=True), publication_scope=publication_scope,
        landmarks=landmarks, invitations=stories, characters=characters,
        current_questions=[question.model_copy(deep=True) for question in selection_proposal.questions],
        section_states=[WriterSectionState(section=row.section, complete=row.complete, reason=row.reason)
                        for row in selection_proposal.coverage], inventory_gaps=list(selection.inventory_gaps),
        pending_rank_coverage=[_rank_warning(row) for row in entries.cast.pending_rank_coverage] if entries.cast else [],
        **public_fields)
    return WriterAssignment(context=context, required_original_ids=frozenset(referenced_evidence(context, plan_proposal)),
        subject=asdict(basis.metadata))
