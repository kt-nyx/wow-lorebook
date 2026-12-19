"""Research card subjects before choosing or writing their public descriptions.

This layer keeps source acquisition, independent roster coverage, story grouping
and verified destinations separate from the prose writer. A missing subject or
destination remains a reported gap rather than a plausible placeholder card.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import mwparserfromhell
from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import InitialRoles, Landmark, RichText, StoryInvitation
from pipeline.research.guide_authoring import (
    CharacterSpec,
    GuideSelection,
    LandmarkSpec,
    PortraitSpec,
    StorySpec,
    _evidence,
)
from pipeline.research.guide_cast import (
    OPENING_RELATIONSHIP_GUIDANCE,
    CastResearchPayload,
    CharacterFieldProof,
    FinalizedCast,
    RankOnlyCoverageProposal,
    finalize_cast_research,
    provisional_rank_question_keys,
)
from pipeline.research.guide_entry_scope import EntryScopeApplication
from pipeline.research.guide_inventory import (
    _contains,
    _links_in_excerpt,
    _url,
    finalize_inventory,
    withheld_public_link_keys,
)
from pipeline.research.guide_landmarks import LANDMARK_TYPE_LABELS, validate_new_landmark_labels
from pipeline.research.guide_maps import (
    CURRENT_MAP_QUALIFICATION,
    GiverCoordinates,
    MapCatalog,
    MapResolution,
    OpeningContactCoordinates,
    resolve_giver_map,
    resolve_opening_contact_map,
)
from pipeline.research.guide_models import (
    GuideCandidate,
    GuideCandidateInventory,
    GuideResearchPayload,
    ResearchCoverage,
    validate_question_continuity,
)
from pipeline.research.guide_quest_fields import project_quest_fields
from pipeline.research.guide_question_dependencies import AcceptedQuestionAssessment
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.guide_roster_proposals import (
    ROSTER_ROW_REPAIR_POLICY,
    RosterFloorAdapter,
    RosterFloorPayload,
    RosterFloorProblem,
)
from pipeline.research.guide_roster_proposals import RosterFloorProposal as RosterFloorProposal
from pipeline.research.guide_selection_corrections import (
    HostRankDischarge,
    SelectionRankObligation,
    pending_selection_rank_context,
    pending_selection_rank_obligations,
    selection_rank_obligation_gaps,
    validate_host_rank_discharge,
    validate_pending_selection_rank_obligations,
)
from pipeline.research.guide_source_fidelity import SOURCE_FIDELITY_POLICY
from pipeline.research.guide_stories import (
    STATIC_INVITATION_ACCESS_POLICY,
    QuestObservation,
    StoryDecisionPayload,
    StoryEntry,
    adjudicate_stories,
    bind_story_access_map,
    effective_entry_scope_questions,
    entry_access_quest,
    entry_dependency_quests,
    observe_quests,
    selected_offer_variant,
    story_family_id,
    story_invitations,
    validate_opening_contact,
)
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.packets import _with_context, referenced_evidence
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import digest


class EntrySourcePayload(EditorialModel):
    coverage_evidence_ids: list[Text]
    questions: list[Question]
    research_notes: list[Text]
    candidates: list[GuideCandidate] = Field(default_factory=list)
    roster_document_ids: list[Text] = Field(default_factory=list)
    coverage: list[ResearchCoverage] = Field(default_factory=list)


def combine_entry_sources(previous: EntrySourcePayload, supplement: EntrySourcePayload) -> EntrySourcePayload:
    """Retain unchanged research while adding one independently delivered supplement."""
    coverage = {item.key: item for item in previous.coverage}
    if len({item.key for item in supplement.coverage}) != len(supplement.coverage):
        raise ValueError("Duplicate supplemental coverage key")
    for item in supplement.coverage:
        if item.key in coverage and coverage[item.key].required and not item.required:
            raise ValueError("Supplemental coverage cannot discard a required research obligation")
        coverage[item.key] = item
    return EntrySourcePayload(
        coverage_evidence_ids=sorted(set(previous.coverage_evidence_ids) | set(supplement.coverage_evidence_ids)),
        questions=supplement.questions, research_notes=[*previous.research_notes, *supplement.research_notes],
        candidates=[*previous.candidates, *supplement.candidates], coverage=list(coverage.values()),
        roster_document_ids=sorted(set(previous.roster_document_ids) | set(supplement.roster_document_ids)))


class StoryRequirednessDisposition(EditorialModel):
    candidate_id: Text
    candidate_key: Text
    prior_required: Literal[True]
    required: bool
    story_group_key: Text
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class QuestionRelevanceResolution(EditorialModel):
    question_key: Text
    candidate_id: Text
    story_group_key: Text
    disposition: Literal["editorial_requirement_withdrawn"]
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class EntrySourceReconciliationPayloadV2(EntrySourcePayload):
    schema_version: Literal["entry_source_reconciliation.v2"] = "entry_source_reconciliation.v2"
    story_requiredness: list[StoryRequirednessDisposition]
    question_relevance_resolutions: list[QuestionRelevanceResolution]


_RELEVANCE_RESOLUTION_PREFIX = (
    "The earlier required-story premise was withdrawn; the exact starting location remains unknown "
    "and is not required for this selected guide. "
)


class EntryMapProposal(EditorialModel):
    route_key: Text
    coordinates: Annotated[GiverCoordinates | OpeningContactCoordinates, Field(discriminator="coordinate_role")]
    external_coordinate_id: Text | None


class EntryMapPayload(EditorialModel):
    entries: list[EntryMapProposal]
    questions: list[Question]


@dataclass(frozen=True)
class GuideEntries:
    cast: FinalizedCast | None
    story_decisions: StoryDecisionPayload | None
    story_cards: tuple[StoryInvitation, ...]
    map_resolutions: dict[str, MapResolution]
    quests: tuple[QuestObservation, ...]
    offered_evidence_ids: frozenset[str]
    offered_documents: frozenset[str]
    source_packet: dict[str, Any]
    phase_paths: tuple[str, ...]
    gaps: tuple[str, ...]
    candidate_inventory: GuideCandidateInventory | None = None
    source_questions: tuple[Question, ...] = ()
    entry_scope_applications: tuple[EntryScopeApplication, ...] = ()


def _story_requiredness_inputs(entries: GuideEntries) -> list[dict[str, Any]]:
    inventory, decisions = entries.candidate_inventory, entries.story_decisions
    if inventory is None or decisions is None:
        return []
    result = []
    for candidate in inventory.candidates:
        proposal = candidate.proposal
        if proposal.kind != "story" or not proposal.required:
            continue
        ids = {item.value for item in proposal.identifiers if item.kind == "quest"}
        observed = [quest for quest in entries.quests
            if candidate.observed_wiki_url is not None and quest.wiki_url == candidate.observed_wiki_url]
        if not observed:
            observed = [quest for quest in entries.quests if quest.quest_id in ids]
        if len(observed) != 1 or observed[0].entry_gaps:
            continue
        matching = {observed[0].key}
        groups = [group for group in decisions.groups if matching.intersection(group.member_quest_keys)]
        if (len(groups) != 1 or groups[0].disposition != "supporting"
                or any(entry.kind == "principal" for entry in groups[0].entries)):
            continue
        group = groups[0]
        result.append({"candidate_id": candidate.id, "candidate_key": proposal.key,
            "prior_required": True, "candidate_sha256": digest(candidate.model_dump(mode="json")),
            "quest_key": observed[0].key,
            "story_group_key": group.key, "story_group_sha256": digest(group.model_dump(mode="json")),
            "evidence_ids": sorted(set(proposal.required_evidence_ids) | set(group.evidence_ids))})
    return result


def entry_source_reconciliation_scope(entries: GuideEntries, *,
        prior_selection_questions: Collection[Question] = ()) -> dict[str, list[str]]:
    """Only exact provisional story floors and their exclusive old demands."""
    inventory = entries.candidate_inventory
    inputs = _story_requiredness_inputs(entries)
    existing_questions = {question.key for question in entries.source_questions}
    dependencies = {quest.key for group in entries.story_decisions.groups for entry in group.entries
        if entry.kind == "principal" for quest in entry_dependency_quests(entry, entries.quests)} if entries.story_decisions else set()
    relevance = [question.key for question in prior_selection_questions
        if question.key not in existing_questions and question.material and question.status != "resolved"
        and any(set(question.affected_keys) and set(question.affected_keys) <= {row["candidate_id"], row["candidate_key"]}
            and row["quest_key"] not in dependencies for row in inputs)]
    return {"coverage_keys": [row.proposal.key for row in inventory.coverage
        if row.proposal.required and row.proposal.status == "gap"] if inventory else [],
        "story_requiredness_keys": [row["candidate_id"] for row in inputs], "question_relevance_keys": relevance}


def entry_source_coverage_context(basis: GuideBasis, entries: GuideEntries, *,
        depiction_key: str, representation_refs: Collection[str],
        prior_selection_questions: Collection[Question] = (), reconcile_editorial: bool = True,
        coverage_keys: Collection[str] | None = None) -> dict[str, Any]:
    """Bind a source owner's reconsideration to the exact qualified entry work."""
    inventory = entries.candidate_inventory or basis.inventory
    if inventory.subject_page_id != basis.metadata.id or inventory.depiction_key != depiction_key:
        raise ValueError("Source coverage reconciliation has another page or opening")
    gaps = [row.proposal for row in inventory.coverage if row.proposal.required and row.proposal.status == "gap"]
    if coverage_keys is not None:
        selected = set(coverage_keys)
        if not selected or not selected <= {row.key for row in gaps}:
            raise ValueError("Source coverage slice must name existing required gap keys")
        gaps = [row for row in gaps if row.key in selected]
    decisions = entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None
    cards = [card.model_dump(mode="json") for card in entries.story_cards]
    maps = {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}
    questions = [question.model_dump(mode="json") for question in entries.source_questions]
    story_view = ({"groups": [{key: value for key, value in group.items()
        if key in {"key", "identity_anchor_quest_key", "member_quest_keys", "disposition", "significance_reason", "evidence_ids", "gaps"}}
        | {"entries": [entry for entry in group["entries"] if entry["kind"] == "principal"]}
        for group in decisions["groups"]], "omissions": decisions["omissions"], "source_gaps": decisions["source_gaps"]}
        if decisions is not None else None)
    principal_entries = [entry for group in entries.story_decisions.groups for entry in group.entries if entry.kind == "principal"] if entries.story_decisions else []
    relevant_quests = {quest.key for entry in principal_entries for quest in entry_dependency_quests(entry, entries.quests)}
    context = {"subject": asdict(basis.metadata), "depiction_key": depiction_key,
        "representation_refs": list(representation_refs), "independent_boundary": basis.boundary.model_dump(mode="json"),
        "prior_candidate_inventory": inventory.model_dump(mode="json"),
        "required_coverage": [row.model_dump(mode="json") for row in gaps],
        "story_decisions": story_view, "qualified_story_cards": cards,
        "map_resolutions": {key: {field: value for field, value in row.items() if field != "coordinate_provenance"}
            for key, row in maps.items()},
        "frozen_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
        "quest_observations": [quest.model_dump(mode="json") for quest in entries.quests if quest.key in relevant_quests],
        "prior_source_questions": questions,
        "source_context_note": "The full prior inventory is an immutable host replay record, not proof that every referenced original was delivered here. "
            "Use only the supplied original passages as evidence. Story context retains the exact groups and principal openings; map context omits private provider transport structs. "
            "Full story, map and quest records remain bound by the marker hashes; omitted alternatives are not additional public obligations.",
        "entry_source_coverage_reconciliation": {"schema_version": "entry_source_coverage_reconciliation.v1",
            "page_id": basis.metadata.id, "depiction_key": depiction_key,
            "representation_refs": list(representation_refs), "prior_inventory_sha256": digest(inventory.model_dump(mode="json")),
            "required_gap_keys": [row.key for row in gaps], "story_decisions_sha256": digest(decisions),
            "map_resolutions_sha256": digest(maps), "story_cards_sha256": digest(cards),
            "cast_sha256": digest(entries.cast.model_dump(mode="json") if entries.cast else None),
            "quests_sha256": digest([quest.model_dump(mode="json") for quest in entries.quests]),
            "questions_sha256": digest(questions)}}
    requiredness = _story_requiredness_inputs(entries) if reconcile_editorial else []
    if requiredness:
        scope = entry_source_reconciliation_scope(entries, prior_selection_questions=prior_selection_questions)
        context["story_requiredness_inputs"] = requiredness
        context["prior_selection_questions"] = [question.model_dump(mode="json") for question in prior_selection_questions]
        context["question_relevance_inputs"] = [{"question": question.model_dump(mode="json"),
            "question_sha256": digest(question.model_dump(mode="json")), "resolution_prefix": _RELEVANCE_RESOLUTION_PREFIX}
            for question in prior_selection_questions if question.key in scope["question_relevance_keys"]]
        context["entry_source_coverage_reconciliation"].update(schema_version="entry_source_coverage_reconciliation.v2",
            story_requiredness_inputs_sha256=digest(requiredness),
            prior_selection_questions_sha256=digest(context["prior_selection_questions"]),
            question_relevance_inputs_sha256=digest(context["question_relevance_inputs"]))
    return context


def entry_source_coverage_evidence(context: Mapping[str, Any]) -> set[str]:
    """Deliver the actual obligation/decision proof, not every private audit handle."""
    candidate_keys = {key for row in context["required_coverage"] for key in row["candidate_keys"]}
    candidate_keys.update(row["candidate_key"] for row in context.get("story_requiredness_inputs", []))
    candidates = [row["proposal"] for row in context["prior_candidate_inventory"]["candidates"]
        if row["proposal"]["key"] in candidate_keys]
    decision_context = {key: value for key, value in context.items()
        if key not in {"prior_candidate_inventory", "entry_source_coverage_reconciliation"}}
    return referenced_evidence(decision_context, candidates)


def entry_source_coverage_model_view(context: Mapping[str, Any], *,
        accepted_question_assessments: Sequence[AcceptedQuestionAssessment] = ()) -> dict[str, Any]:
    """Reuse complete editorial views; private proof pointers remain host-held."""
    from pipeline.research.guide_question_dependencies import independent_question_assessment_packet
    from pipeline.research.guide_role_views import project_role_decisions

    packet = deepcopy(dict(context))
    project_role_decisions(packet)
    if accepted_question_assessments:
        judgments = []
        for assessment in accepted_question_assessments:
            if not isinstance(assessment, AcceptedQuestionAssessment):
                raise ValueError("Coverage question context requires qualified source assessments")
            assessment.validate()
            judgments.append({**independent_question_assessment_packet(assessment.owner_assessment),
                "independent_assessment": (assessment.independent_assessment.model_dump(mode="json")
                    if assessment.independent_assessment is not None else None),
                "owner_producer_sha256": assessment.owner_producer_sha256,
                "independent_producer_sha256": assessment.independent_producer_sha256})
        packet["qualified_question_assessments"] = judgments
        packet["qualified_question_assessment_note"] = (
            "These authenticated source judgments are decision context, not original passages or whole-owner acceptance. "
            "Preserve prior_source_questions exactly. precision_not_required leaves factual truth unresolved and does not "
            "waive any required actor, rank proof, or other coverage obligation.")
    return packet


def apply_entry_source_coverage(basis: GuideBasis, entries: GuideEntries, payload: EntrySourcePayload, *,
        library: Any, delivered_evidence_ids: Collection[str], depiction_key: str,
        representation_refs: Collection[str], coverage_keys: Collection[str] | None = None) -> GuideCandidateInventory:
    """Requalify same-key coverage updates without changing any candidate fact."""
    inventory = entries.candidate_inventory or basis.inventory
    context = entry_source_coverage_context(basis, entries, depiction_key=depiction_key,
        representation_refs=representation_refs, reconcile_editorial=False, coverage_keys=coverage_keys)
    prior = {row.proposal.key: row.proposal for row in inventory.coverage}
    required = set(context["entry_source_coverage_reconciliation"]["required_gap_keys"])
    if not required or {row.key for row in payload.coverage} != required or len(payload.coverage) != len(required):
        raise ValueError("Source coverage reconciliation must account for every exact required gap key")
    if payload.candidates or payload.roster_document_ids:
        raise ValueError("Source coverage reconciliation cannot change candidate or roster inventories")
    if [question.model_dump(mode="json") for question in payload.questions] != context["prior_source_questions"]:
        raise ValueError("Source coverage reconciliation cannot change the retained questions")
    delivered = set(delivered_evidence_ids)
    if referenced_evidence(payload) - delivered:
        raise ValueError("Source coverage reconciliation cites originals absent from its own delivery")
    _evidence(library, referenced_evidence(payload), delivered)
    for row in payload.coverage:
        original = prior[row.key]
        if (row.required != original.required or row.section != original.section
                or row.candidate_keys != original.candidate_keys):
            raise ValueError("Source coverage reconciliation changed a required obligation or its candidate scope: " + row.key)
        if set(original.evidence_ids) - set(row.evidence_ids):
            raise ValueError("Source coverage reconciliation discarded original proof: " + row.key)
    merged = combine_entry_sources(EntrySourcePayload(coverage_evidence_ids=[], questions=list(entries.source_questions),
        research_notes=[], coverage=list(prior.values())), payload)
    research = GuideResearchPayload(brief=basis.brief,
        candidates=[row.proposal.model_copy(deep=True) for row in inventory.candidates],
        coverage=merged.coverage, question_routes=basis.research.question_routes,
        omission_links=basis.research.omission_links)
    offered = set(entries.offered_evidence_ids) | set(basis.offered_evidence_ids)
    qualified = finalize_inventory(research, library=library, subject_page_id=basis.metadata.id,
        depiction_key=depiction_key, offered_evidence_ids=offered, offered_documents=_documents(library, offered),
        applicable_representation_refs=representation_refs)
    if qualified.candidates != inventory.candidates:
        raise ValueError("Source coverage reconciliation changed qualified candidate facts")
    return qualified


def apply_entry_source_reconciliation(basis: GuideBasis, entries: GuideEntries,
        payload: EntrySourcePayload, *, library: Any, delivered_evidence_ids: Collection[str],
        depiction_key: str, representation_refs: Collection[str],
        prior_selection_questions: Collection[Question] = ()) -> GuideEntries:
    """Keep source facts; explicitly reconsider only the admitted story floor."""
    if not isinstance(payload, EntrySourceReconciliationPayloadV2):
        inventory = apply_entry_source_coverage(basis, entries, payload, library=library,
            delivered_evidence_ids=delivered_evidence_ids, depiction_key=depiction_key,
            representation_refs=representation_refs)
        return replace(entries, candidate_inventory=inventory)
    context = entry_source_coverage_context(basis, entries, depiction_key=depiction_key,
        representation_refs=representation_refs, prior_selection_questions=prior_selection_questions)
    requiredness = {row["candidate_id"]: row for row in context.get("story_requiredness_inputs", [])}
    changes = {row.candidate_id: row for row in payload.story_requiredness}
    if not requiredness or changes.keys() != requiredness.keys() or len(changes) != len(payload.story_requiredness):
        raise ValueError("Source reconciliation must decide every exact provisional story requirement")
    if payload.candidates or payload.roster_document_ids:
        raise ValueError("Source reconciliation cannot replace factual candidate or roster records")
    delivered = set(delivered_evidence_ids)
    if referenced_evidence(payload) - delivered:
        raise ValueError("Source reconciliation cites originals absent from its own delivery")
    _evidence(library, referenced_evidence(payload), delivered)
    for key, change in changes.items():
        original = requiredness[key]
        if (change.candidate_key != original["candidate_key"] or change.story_group_key != original["story_group_key"]
                or set(original["evidence_ids"]) - set(change.evidence_ids)):
            raise ValueError("Source reconciliation changed the exact story identity, group or original proof: " + key)
    old_questions = {question.key: question for question in prior_selection_questions}
    eligible = set(entry_source_reconciliation_scope(entries,
        prior_selection_questions=prior_selection_questions)["question_relevance_keys"])
    resolutions = {row.question_key: row for row in payload.question_relevance_resolutions}
    if len(resolutions) != len(payload.question_relevance_resolutions) or resolutions.keys() - eligible:
        raise ValueError("Source reconciliation cannot retire an unrelated or mixed functional question")
    expected = {question.key: question for question in entries.source_questions}
    for key, prior in old_questions.items():
        if key not in expected:
            expected[key] = prior
    for key, resolution in resolutions.items():
        change = changes.get(resolution.candidate_id)
        prior = old_questions[key]
        if (change is None or change.required or resolution.story_group_key != change.story_group_key
                or not set(prior.affected_keys) <= {change.candidate_id, change.candidate_key}
                or set(change.evidence_ids) - set(resolution.evidence_ids)):
            raise ValueError("Question relevance resolution lacks its exact withdrawn source requirement: " + key)
        expected[key] = prior.model_copy(deep=True, update={"status": "resolved",
            "next_discriminating_source_or_null": None,
            "evidence_ids": list(dict.fromkeys([*prior.evidence_ids, *resolution.evidence_ids])),
            "resolution_or_null": _RELEVANCE_RESOLUTION_PREFIX + resolution.reason})
    if ([question.model_dump(mode="json") for question in payload.questions]
            != [question.model_dump(mode="json") for question in expected.values()]):
        raise ValueError("Source reconciliation must preserve exact questions and honest relevance resolutions")
    inventory = entries.candidate_inventory or basis.inventory
    if context["required_coverage"]:
        coverage_payload = EntrySourcePayload(coverage_evidence_ids=payload.coverage_evidence_ids,
            questions=list(entries.source_questions), research_notes=payload.research_notes, coverage=payload.coverage)
        inventory = apply_entry_source_coverage(basis, entries, coverage_payload, library=library,
            delivered_evidence_ids=delivered, depiction_key=depiction_key, representation_refs=representation_refs)
    elif payload.coverage:
        raise ValueError("Source reconciliation invented a source-coverage update")
    proposals = [row.proposal.model_copy(deep=True, update={"required": changes[row.id].required})
        if row.id in changes else row.proposal.model_copy(deep=True) for row in inventory.candidates]
    research = GuideResearchPayload(brief=basis.brief, candidates=proposals,
        coverage=[row.proposal for row in inventory.coverage], question_routes=basis.research.question_routes,
        omission_links=basis.research.omission_links)
    offered = set(entries.offered_evidence_ids) | set(basis.offered_evidence_ids)
    updated = finalize_inventory(research, library=library, subject_page_id=basis.metadata.id,
        depiction_key=depiction_key, offered_evidence_ids=offered, offered_documents=_documents(library, offered),
        applicable_representation_refs=representation_refs)
    before = inventory.model_dump(mode="json")
    after = updated.model_dump(mode="json")
    for row in before["candidates"]:
        if row["id"] in changes:
            row["proposal"]["required"] = changes[row["id"]].required
    if before != after:
        raise ValueError("Source reconciliation changed facts outside exact story requiredness")
    return replace(entries, candidate_inventory=updated, source_questions=tuple(payload.questions))


ENTRY_SOURCE_COVERAGE_INSTRUCTION = """Reconsider only the supplied required source-coverage gaps after entry work.
The supplied stories, maps and cards are qualified decisions to inspect, not original source evidence. Use the delivered original
passages to decide whether each exact required_coverage obligation is now fulfilled within the selected opening. Return EntrySourcePayload
with coverage for every supplied gap key, preserving its exact key, section, required flag, candidate_keys and all prior evidence_ids.
Add actual delivered original proof and explain the resolution. Use source_backed only when that obligation is supported; otherwise
retain gap and explain the specific unresolved requirement. A resolved question, qualified map or complete selection label alone
does not resolve source coverage. An uncertain unselected alternative remains uncertain: assess the actual qualified opening without
inventing an answer about another route. Optional subjects do not become mandatory cards to clear an old investigation lead.
Return every prior_source_question exactly unchanged, candidates=[], roster_document_ids=[], and relevant coverage_evidence_ids.
Do not change stories, maps, cards, candidate facts, the checked opening, requiredness or other source records. No new acquisition is
available in this bounded pass; preserve a genuine source limitation rather than claiming the delivered originals settle it.
"""


ENTRY_SOURCE_RECONCILIATION_INSTRUCTION = ENTRY_SOURCE_COVERAGE_INSTRUCTION + """
This version also returns EntrySourceReconciliationPayloadV2. Decide every exact story_requiredness_inputs row in story_requiredness.
Those provisional story candidates conflict with a separately accepted supporting-story judgment. Read that judgment and its originals:
retain required=true if a separate public invitation is genuinely indispensable; otherwise explicitly retire only that editorial floor
with required=false and an original-backed reason. Copy candidate_id, candidate_key, prior_required=true and story_group_key exactly;
include every supplied evidence_id plus relevant delivered proof. Do not change candidate identity, lore, old proof, access or disclosure.
No current cast, child navigation, actual access duty or unresolved source fact can be retired through this field.
For a question_relevance_inputs question EXCLUSIVELY caused by a retired story-card requirement, you may return a
question_relevance_resolutions record with disposition=editorial_requirement_withdrawn and the exact question_key/candidate_id/story_group_key.
This is a relevance resolution, not an answer about coordinates or eligibility. Include its original proof and all the requiredness
decision's evidence. In questions preserve all prior_source_questions unchanged, then each prior_selection_question not already present.
For an explicitly resolved relevance question only, keep its exact key/text/affected_keys/materiality and prior evidence, add the resolution
evidence, use status=resolved and next_discriminating_source_or_null=null, and set resolution_or_null to its supplied resolution_prefix
followed by your relevance record's reason. The exact location remains unknown. Other questions remain unchanged; mixed factual or
functional duties stay blocking. Never add a minor card or invent a map just to satisfy the earlier provisional editorial decision.
"""


def reconcile_entry_source_coverage(run: Any, basis: GuideBasis, entries: GuideEntries, *,
        depiction_key: str, representation_refs: Collection[str],
        phase_name: str = "guide-entry-coverage", prior_selection_questions: Collection[Question] = (),
        reconcile_editorial: bool = True,
        accepted_question_assessments: Sequence[AcceptedQuestionAssessment] = ()) -> GuideEntries:
    """Ask the source owner once; unresolved proof remains a selection blocker."""
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_quality_policy import guide_quality_enabled

    if not guide_quality_enabled(run):
        return entries
    context = entry_source_coverage_context(basis, entries, depiction_key=depiction_key,
        representation_refs=representation_refs, prior_selection_questions=prior_selection_questions,
        reconcile_editorial=reconcile_editorial)
    editorial = "story_requiredness_inputs" in context
    if not context["required_coverage"] and not editorial:
        return entries
    offered = set(entries.offered_evidence_ids) | set(basis.offered_evidence_ids)
    view = entry_source_coverage_model_view(context, accepted_question_assessments=accepted_question_assessments)
    required = entry_source_coverage_evidence(context) | referenced_evidence(view.get("qualified_question_assessments", []))
    packet = {**view, **select_guide_sources(run.library, offered_evidence_ids=offered,
        required_evidence_ids=required, max_chars=run.config.editorial_input_target)}
    run.guide_output_stage = "entry_source_coverage"
    model = EntrySourceReconciliationPayloadV2 if editorial else EntrySourcePayload
    instruction = ENTRY_SOURCE_RECONCILIATION_INSTRUCTION if editorial else ENTRY_SOURCE_COVERAGE_INSTRUCTION
    phase = run.phase(basis.metadata.id, phase_name, basis.metadata.id + "-research", model,
        instruction, packet, terminal="submit_entry_sources",
        max_turns=min(2, run.config.targeted_research_turns), source_tools=False,
        semantic_validator=lambda value, ids: apply_entry_source_reconciliation(basis, entries, value,
            library=run.library, delivered_evidence_ids=ids, depiction_key=depiction_key,
            representation_refs=representation_refs, prior_selection_questions=prior_selection_questions))
    updated = apply_entry_source_reconciliation(basis, entries, phase.payload, library=run.library,
        delivered_evidence_ids=set(phase_original_records(phase)), depiction_key=depiction_key,
        representation_refs=representation_refs, prior_selection_questions=prior_selection_questions)
    return replace(updated, phase_paths=(*entries.phase_paths, phase.artifact_path))


@dataclass(frozen=True)
class PreparedGuideSelection:
    selection: GuideSelection
    proposal: SelectionProposal
    source_packet: dict[str, Any]
    offered_evidence_ids: frozenset[str]
    phase_path: str | None
    owner_inputs: Any = None


@dataclass(frozen=True)
class ChildMetadataResolution:
    child_guides: tuple[PageMetadata, ...]
    entries: GuideEntries
    evidence_ids: frozenset[str]
    gaps: tuple[str, ...]


ENTRY_SOURCE_INSTRUCTION = """Complete original-source research for the requested guide's cards before prose is written.
For a zone, discover its major story accounts from the region/storyline articles. Read initial quest originals: bounded Questbox fields
AND coherent offers, Notes, arrival accounts, prerequisite explanations and outcomes needed to understand which subthreads belong together.
Find each story's principal introduction, distinguishing optional referrals and later joins. Follow relevant observed quest/giver links and
template gaps. Do not ingest every minor assignment or choose a story because its coordinates are easy to find. Retain unknown faction.
For an instance, obtain the current incarnation's complete encounter roster (including mini-bosses) and important other present actors.
Read observed roster transclusions explicitly and local accounts establishing presence, initial relationship, identity/presence reveals
and significant non-encounter allies. A roster column does not prove hostility. Historical rosters are research context, not current cast.
Judge new cast leads against the selected incarnation, not every version available in Retail. A removed/re-added or Classic-only profile
without affirmative original evidence of a required or significant role in this incarnation is an optional unresolved lead by itself.
Retain that lead and its scope evidence in research_notes or a new nonmaterial Question; do not assert absence or publish an unsupported
portrait. Escalate it to material if originals establish a required or important current role whose identity, presence or introduction
still needs proof. Missing proof for the current required roster or a source-established significant current actor remains material.
This does not excuse an independently inspected roster row whose current classification is unresolved, or change prior question materiality.
Cast selection alone must not discard relevant history or the original evidence supporting it.
For significant people whose choices matter, read concise opening-safe prior context when an immediate request or activity does not
explain their purpose. A focused earlier biography passage may supply that context; do not undertake full biographical research or invent motives.
Do not publish prose here. Use normal source tools, preserving exact original context and read continuation. Accessible unread sources
remain open, not unavailable. Report coverage proof and concrete scoped questions; only actual failed acquisition is source_unavailable.
The later independent roster/story stages will make the inclusion and grouping decisions from the originals.
Retain newly discovered significant landmark/child-instance candidates in candidates, using the supplied depiction_key and representation
references and delivered original proof. Do not repeat or replace existing candidate keys; these supplements are finalized before selection.
For a child instance with missing catalog classification, read explicit Dungeon/Raid proof separately from its in-world physical type.
Never infer it from an Academy/Fortress label. For an existing candidate, retain the original classification evidence IDs in
coverage_evidence_ids; do not add a duplicate candidate just to attach instance-type metadata. The host resolves the known child's
classification directly from offered original proof. Only a genuinely new child candidate may carry metadata instance-type (dungeon or raid).
required_child_guides lists the exact expected child guides, not factual source evidence. For every child whose instance_type is null,
read the actual current child's Infobox/type or other explicit current classification and retain its positive original proof in
coverage_evidence_ids. Historical/original-incarnation classifications do not qualify the current icon. If still unknown, retain a real
material Question scoped to that child ID, with the next source or actual unavailability; do not leave the missing requirement implicit.
For an instance, identify actually read roster source documents in roster_document_ids, including a relevant raw navigation template even
when its normalized content has no table/headings. This is a source route to independently inspect, not a claim that every template name is current.
When actual supplemental originals close an earlier provisional coverage gap, return its same-key coverage update with positive evidence
and known candidate_keys. Preserve required obligations; do not call unread or unresolved coverage complete. Later entry/publication checks still apply.
Retain every prior_source_question with its exact key, question, affected_keys, materiality and original evidence. Follow its next source
lead using normal tools. Record an actual evidence-backed resolution, or preserve its unresolved disposition and next lead; never drop it.
"""

ENTRY_SOURCE_INSTRUCTION += """
Separate a story's meaningful beginning from the physical place where its introductory offer/item is acquired. Read the item's original
acquisition account, the actual acquisition offer and its contact when these differ. Preserve known mandatory conditions and their
same-story versus unrelated role; do not demand an unconditional alternative to a documented gated route. A neighboring-region start
can belong to this guide's significant account. Do not merge unrelated prerequisite plots or infer universal availability. Object or
mail/drop acquisitions need their original source chain and genuine conditions; no general object coordinate provider is available.
For an item/self-starting introduction that directly instructs an initial meeting, read COMPLETE applicable original Objectives and
Description, its explicit introduction and that NPC's identity/frame/safe presence. Distinguish activity before the meeting from clearly
ordered later work. This may support an opening_contact destination independently of an acquisition pin; retain acquisition conditions
privately. Do not substitute an End field, completion dialogue, arbitrary objective or later appearance for an initial instruction.
A complete Wiki Questbox may merge several original IDs/givers. Keep that field intact. With inspect_quest_offer_variant, inspect
an observed ID member and exact original giver candidate; this authorizes a read, not an assumed mapping. The separate provider
originals may establish that exact offer, giver and faction. Read the full initial Description and matching Wiki account before
judging a meaningful campaign or story opening. Identity-valid provider originals remain readable when later binding/map guards fail.
Do not claim unproved alternative starts are available or demand universal character availability. An inbound referral's Next link
does not establish a mandatory Previous for the referred offer; examine the offer's own requirements and actual introductory account.
"""

ENTRY_SOURCE_INSTRUCTION += "\n" + STATIC_INVITATION_ACCESS_POLICY

STORY_SOURCE_FOLLOWUP_INSTRUCTION = ENTRY_SOURCE_INSTRUCTION + """
This is the single bounded source followup after provisional major-story grouping. Investigate the supplied material source questions
about actual initial offers, prerequisites, meaningful grouping, significance and regional story coverage. Use already supplied originals
before fetching missing accounts. Follow concrete source leads; do not repeat the whole regional survey or collect every minor quest.
Unread optional offers alone are not material gaps: require a concrete source-backed reason they could change important account coverage
or a selected opening. Preserve prior material questions unchanged unless their actual owner resolves or lawfully reclassifies them.
Coordinate acquisition belongs to the following map stage. Preserve coordinate-only questions unchanged here; do not spend this pass
finding map pins. Retain every prior_source_question, including resolved and deferred questions, with its exact text, scope, materiality
and original evidence. Close a source question only with delivered original proof. Supplemental candidates must be genuinely new;
existing_candidate_directory lists frozen identities and keys as non-evidence discovery metadata, not original factual proof. Do not
repeat or replace them. The host retains the complete prior inventory and decisions unchanged. Focused provisional groups and quest
observations explain the supplied questions; reread additional original context before using it. Story grouping and principal-entry decisions will be reconsidered separately
from the newly delivered originals; do not publish or silently substitute a different route here.
"""


def _offered_context_closure(library: Any, required: Collection[str], offered: Collection[str]) -> set[str]:
    """Keep attached qualifications from delivered originals, never cached reads."""
    return _with_context({eid: library.record(eid) for eid in offered}, set(required))


def story_source_followup_context(*, decisions: StoryDecisionPayload,
                                  quests: Sequence[QuestObservation], inventory: GuideCandidateInventory,
                                  ) -> tuple[dict[str, Any], list[QuestObservation]]:
    """Reproduce the exact host-selected story subset, including on cold import."""
    active = [question for question in decisions.source_gaps if question.material and question.status != "resolved"]
    affected = {key for question in active for key in question.affected_keys}
    # Questions can target a frozen story candidate or its entry route rather
    # than the independently assigned group/quest key. Join only explicit
    # candidate identifiers and observed article identities, never fuzzy names.
    candidates = [item for item in inventory.candidates if item.proposal.kind == "story"
                  and {item.id, item.proposal.key}.intersection(affected)]
    quest_ids = {identifier.value for item in candidates for identifier in item.proposal.identifiers
                 if identifier.kind == "quest"}
    quest_urls = {item.observed_wiki_url for item in candidates if item.observed_wiki_url is not None}
    affected.update(quest.key for quest in quests if quest.quest_id in quest_ids or quest.wiki_url in quest_urls)
    groups = [group for group in decisions.groups if affected.intersection(
        {group.key, group.identity_anchor_quest_key, *group.member_quest_keys,
         *(entry.route_key for entry in group.entries), *(entry.quest_key for entry in group.entries)})]
    quest_keys = affected | {key for group in groups for key in group.member_quest_keys}
    relevant_quests = [quest for quest in quests if quest.key in quest_keys]
    context = {
        "groups": [group.model_dump(mode="json") for group in groups],
        "omissions": [item.model_dump(mode="json") for item in decisions.omissions if item.quest_key in quest_keys],
        "pair_decisions": [item.model_dump(mode="json") for item in decisions.pair_decisions
                           if {item.left, item.right}.intersection(quest_keys)],
        "source_gaps": [question.model_dump(mode="json") for question in active],
    }
    return context, relevant_quests


def story_source_followup_packet(*, library: Any, body: dict[str, Any], decisions: StoryDecisionPayload,
                                 quests: Sequence[QuestObservation], inventory: GuideCandidateInventory,
                                 questions: Collection[Question], offered_evidence_ids: Collection[str],
                                 max_chars: int) -> dict[str, Any]:
    """Keep a bounded acquisition pass about its actual questions, not the whole survey."""
    context, relevant_quests = story_source_followup_context(decisions=decisions, quests=quests, inventory=inventory)
    retained = {key: body[key] for key in ("subject", "depiction_key", "representation_candidates",
                 "representation_refs", "independent_boundary") if key in body}
    required = referenced_evidence(questions, relevant_quests, context, retained.get("independent_boundary", {}))
    required.update(_quest_narrative_evidence_ids(library, relevant_quests, offered_evidence_ids))
    required.update(item_start_dependency_evidence(library, relevant_quests, offered_evidence_ids))
    if required - set(offered_evidence_ids):
        raise ValueError("Focused story source followup cannot promote unread original evidence")
    required = _offered_context_closure(library, required, offered_evidence_ids)
    # Scoping the available pool as well as mandatory proofs prevents the source
    # packer from refilling this focused pass with unrelated survey originals.
    return {**retained, **select_guide_sources(library, offered_evidence_ids=required,
                required_evidence_ids=required, max_chars=max_chars),
        "provisional_story_decisions": context,
        "quest_observations": [quest.model_dump(mode="json") for quest in relevant_quests],
        "prior_source_questions": [question.model_dump(mode="json") for question in questions],
        "prior_question_targets": [{"key": key} for key in sorted({key for question in questions for key in question.affected_keys})],
        "existing_candidate_directory": [{"id": item.id, "key": item.proposal.key,
            "kind": item.proposal.kind, "observed_name": item.proposal.observed_name} for item in inventory.candidates],
        "frozen_candidate_inventory_sha256": digest(inventory.model_dump(mode="json")),
        "frozen_story_decisions_sha256": digest(decisions.model_dump(mode="json")),
        "discovery_note": "Candidate directory entries and frozen digests preserve continuity, not factual evidence. Full earlier inventories remain host-held. Use normal source discovery and reads for additional original context; only delivered original passages may support new claims."}


def entry_map_source_packet(*, library: Any, body: dict[str, Any], principals: Mapping[str, StoryEntry],
                            quests: Sequence[QuestObservation], questions: Collection[Question],
                            offered_evidence_ids: Collection[str], projection_lineage: Collection[dict[str, Any]],
                            qualified_map_candidates: Sequence[dict[str, Any]], catalog_build: str,
                            max_chars: int) -> dict[str, Any]:
    """Supply the selected initial destinations' originals, not the regional survey."""
    quest_keys = {quest.key for entry in principals.values() for quest in entry_dependency_quests(entry, quests)}
    selected_quests = [quest for quest in quests if quest.key in quest_keys]
    if quest_keys - {quest.key for quest in selected_quests}:
        raise ValueError("Map packet lacks a selected principal quest observation")
    routes = [{"key": key, "entry": entry.model_dump(mode="json")} for key, entry in principals.items()]
    retained = {key: body[key] for key in ("subject", "depiction_key", "representation_candidates",
        "representation_refs", "independent_boundary", "quest_field_projection",
        "quest_inventory_uncertainty_instruction") if key in body}
    required = referenced_evidence(routes, selected_quests, questions, retained.get("independent_boundary", {}))
    required.update(_quest_narrative_evidence_ids(library, selected_quests, offered_evidence_ids))
    lineage = [item for item in projection_lineage if item["field_evidence_id"] in required]
    required.update(item["original_evidence_id"] for item in lineage)
    if required - set(offered_evidence_ids):
        raise ValueError("Map packet cannot promote unread original evidence")
    required = _offered_context_closure(library, required, offered_evidence_ids)
    return {**retained, **select_guide_sources(library, offered_evidence_ids=required,
                required_evidence_ids=required, max_chars=max_chars),
        "principal_routes": routes, "quest_observations": [quest.model_dump(mode="json") for quest in selected_quests],
        "prior_source_questions": [question.model_dump(mode="json") for question in questions],
        "prior_question_targets": [{"key": key} for key in sorted({key for question in questions for key in question.affected_keys})],
        "quest_field_lineage": lineage, "qualified_map_candidates": list(qualified_map_candidates), "catalog_build": catalog_build}

ROSTER_INSTRUCTION = """Independently inspect the original sources for the requested instance's cast coverage BEFORE writer selection.
Use normal source discovery and reads to resolve material current-roster identity, grouping and version questions before freezing rows.
Continue partial relevant originals. If bounded research cannot resolve a question, retain its material status, original proof and next lead.
Supplied prior_source_questions are read-only here and retained by Python: never return them as new_questions or correction operations.
Reference their existing keys when needed. Put new proof in the roster rows or a new narrow question;
updates to an existing question belong to the source or cast owner, even when this research finds a useful partial answer.
Determine the current persistent incarnation from the checked entry frame. Account for the inspected structural roster units, including
historical/irrelevant rows without importing their old actors. Produce one name/classification proposal for each observed current actor,
including all bosses and mini-bosses, duplicate encounter forms and significant non-encounter participants. Encounter classification is
private research metadata; it says nothing about an actor's initial allegiance. Bosses and mini-bosses form an independent required floor.
duplicate_form means another form of an independently required encounter actor, not every summoned creature, transformed ordinary mob
or repeated combat appearance. Keep ordinary non-encounter summons/add forms as participants or inspection context unless originals
establish a required encounter identity. Do not convert a creature or spell list into mandatory portraits through that label.
Inspect every supplied roster_unit_evidence_id and list these in inspected_evidence_ids, even if its content is historical or not an actor.
Multiple actors in one source unit need separate observed-name records. Use actual names and original classification/context proof;
observed_name must use the literal source label, without invented parenthetical names. Put form and parent-identity context in reason.
Do not infer current presence from a generic old list. Unknown version or actor scope stays unresolved with a material source question.
A portrait in a quest interface does not establish a physical person or speaking voice in this instance. Follow concrete positive
current-story/roster leads when presence matters; do not require negative proof about every cross-linked name or interface label.
This is source-first judgment: no proposed cast or author selection is supplied. Do not omit a required subject for want of a biography.
If original current encounter context makes omission a credible required-coverage risk, but ONLY the private boss/mini-boss rank remains
unknown, you may set rank_only_coverage with uncertainty_kind encounter_rank_only, positive original evidence_ids, a reason, and exact
question_keys. Keep classification unresolved. This requires mandatory inclusion without claiming a rank, subject to independent source
approval later. Elite status, a missing label, repeated type listings or unused NPC IDs alone do not establish this risk. Never use this
for uncertain identity, incarnation, local presence, audience, opening role, disclosure or distinct membership. Those remain hard questions.
Reference retained prior questions by exact key or author a narrowly rank-only Question; affected_keys must use supplied subject.id or a
genuinely supplied/declared target key. An observed name alone is not a registered key; never invent host-assigned row/actor IDs or hashes. Do not
combine rank uncertainty with another factual obligation or rewrite a prior question to obtain this disposition. Preserve unnecessary
identifier precision honestly rather than inventing an additional actor: a repeated type/alias is not a distinct person without evidence.
"""

ROSTER_PROPOSAL_INSTRUCTION = ROSTER_INSTRUCTION + "\n" + (
    "Return an initial_floor with your owned rows, inspection/coverage claims and new_questions only. "
    "Python retains every prior source question exactly; never return it as a new question. "
    "If rejected, use correct_floor operations against proposal_protocol's current revision and row addresses. "
    "When identity_row_repair is returned, the tool accepts repair_rows only; supply the corrected literal identity and read proof. "
    "A provisional draft is not approval. Correct only needed records; complete validation still runs after every proposal."
)

CAST_INSTRUCTION = """Research and freeze the actual current cast using the independent roster floor and original sources.
Account for each floor row with its exact supplied key, name and classification; map duplicate forms to their genuine actor record.
Separate NPC records or independently acting forms, souls, bodies and later states do not by themselves establish separate lore people.
Use original identity evidence: map duplicate_form to the already represented person, retaining every floor row and its source proof.
Keep that person's later coercion, transformations and fate private; do not create a separate opt-in record that exposes a forbidden
future change. Distinct source-established people still need their own justified records; never merge them or silently omit floor coverage.
Cover required encounter actors plus significant other actors, with original identity, local presence, audience and initial relationships.
The actors collection is the actual portrait selection, not a list of every researched inhabitant. Every submitted actor will receive
a public or concealed card; retain incidental nonrequired participants as inspected roster rows without actor_keys rather than freezing
unearned portraits for a later selector to remove. Source-verified bosses and mini-bosses still require their real actor records.
An encounter or canonical article label may contain a later attribute: choose a positively attested opening-appropriate observed_name,
retain the supported same-person canonical label as a private alias for roster coverage, and use only an opening-safe qualified link
or genuinely absent destination. Never strip titles mechanically or invent an alias/URL; if existing identity qualification necessarily
retains an unsafe destination, report that limitation rather than treating a null input URL as permission to suppress observed proof.
Keep all required bosses/mini-bosses and their actual alternate forms. Ordinary summons, guards, spell manifestations and route-service
labels are not automatically separate narrative characters. For a nonrequired portrait, identity, current presence or combat function
alone does not establish narrative relevance; retain its inspection row without an actor mapping when no meaningful portrait is justified.
Interface portraits alone prove neither physical presence nor a speaking role. Research concrete current-story/roster evidence rather
than seeking proof of absence for every associated name. Genuine required coverage and unresolved identity/presence questions remain blocking.
The selected incarnation defines current cast coverage, not the union of all Retail versions. A removed/re-added or Classic-only profile
without affirmative original evidence of a required or significant role here is an optional unresolved cross-variant lead by itself.
Retain its originals and scope rationale as research context; do not assert absence or publish an unsupported portrait. Such a new lead
alone is not a material source_gaps obligation. Escalate it if originals establish a required or important current role whose identity,
presence or introduction still needs proof. Required current roster actors and source-established significant current actors retain
their material proof obligations. Every supplied floor row keeps its exact classification and exact rank_only_coverage marker.
An unresolved classification still blocks unless the independent floor explicitly marked rank-only conservative coverage; then map
fully qualified real actors, retaining unresolved rank and every exact original question. You cannot grant, remove or alter that marker.
Its actors are mandatory, with private classification other rather than an invented rank/participant decision. Independent source
approval remains necessary. Do not repeat a marked rank-only question as a free-text source_gaps issue merely because rank is unknown;
record all actual additional factual gaps normally. Prior material questions cannot be downgraded. Cast selection alone must not discard
relevant history or its original proof. Repeated type rows or unused NPC IDs do not require new actors without positive distinct-member
evidence; use existing aliases/type identities and optional identifiers, retaining unneeded precision honestly as uncertainty.
For a significant person whose choices matter, establish enough safe prior context to explain that purpose rather than merely reporting
a job, hunt or immediate request. Read a focused earlier account when needed, retaining its relevant facts in candidate.local_relation
and local_relation_evidence_ids so the writer actually receives them. For additional participants, first establish a source-backed
reason why their own portrait helps explain this instance's people, culture, working life or story. A name, current presence or useful
route/ability interaction alone does not establish that reason. Meaningful quiet family/cultural presences and functionally important
staff remain eligible; do not demand fame or plot-changing agency. After justified selection, identity and local role can adequately
explain staff or functional creatures. That is guidance on portrait depth, not permission to select every denizen; do not force
biographies, manufacture motives or import later revelations. The independently required encounter/group coverage remains unchanged.
Observed roster rows are not automatically selected Characters. A nonrequired participant row for an ordinary creature type may retain
empty actor_keys when its nonempty reason and original name/classification evidence explain its exclusion from the cast. Retain the row
for independent significance review; do not relabel it as historical, an object or unresolved merely to omit a portrait. Significant story
allies and other meaningful participants must be included. Bosses, mini-bosses, duplicate forms and every host-required row still need
real actor mappings. All selected actors must receive public or concealed records. Private aliases must occur literally in the cited
original evidence, or supply original context containing the actor's full identity; do not invent an alias to satisfy validation.
When identity protection concerns a different real identity behind an already public persona, candidate.observed_name is the positively
sourced protected canonical identity used for the revealed portrait. Retain the public persona as a private alias, with original proof
of its name, same-person relationship and opening-safe public use; selection can then qualify that different safe_default_name.
Do not instead mark the public persona itself as the protected canonical identity and conceal its whole card merely because it hides
a different identity. If the canonical identity is not established, retain the material uncertainty: do not guess it, clear protection
or publish an unqualified alias. Aliases alone grant no default publication permission. The existing safe-persona default has no URL
or image, protected presence still conceals the whole default card, and later allegiance or fate remains outside identity disclosure.
""" + "\n" + OPENING_RELATIONSHIP_GUIDANCE + "\n" + """Keep appearance timing factual: an actor genuinely created or re-created later remains later_created. Timing alone is not a plot
revelation. A later room, spawn condition or ordinary reconstruction does not justify hiding an otherwise known narrative character.
Protect presence only when disclosing the actor would give away a meaningful local story revelation, unexpected involvement or return.
In disclosure_reason, identify that substantive revelation and cite originals showing why even a basic identity/nature/purpose profile
would expose it. A trigger, variant, room placement or timing of a personal intervention alone does not establish that revelation.
Weigh source-established prior involvement and purpose separately from later direct contact; do not demand universal knowledge at the
entrance. A visible basic profile need not assert physical occupancy or guarantee an encounter, and must not claim either without proof.
Genuinely hidden involvement, a surprising return or a meaningful creation remains protected; do not erase its significance by omitting
the revealing details from a profile while its very inclusion would disclose the secret. Reviewer observations are investigation leads,
not factual proof; establish the decision from the applicable originals.
For a positively sourced routine appearance, use known_routine_appearance, or routine_appearance_identity_reveal if a separate true
identity remains secret. Cite the original evidence establishing this non-reveal judgment in presence_disclosure_evidence_ids and
explain it in disclosure_reason. A familiar name alone is insufficient: weigh the source-established story significance of its presence.
These explicit bases allow a basic visible profile and a source-backed understood role even when appearance happens later. Do not
claim that a later-created actor is already active at the opening, describe its creation trigger or sequence, or disclose later fate.
For a genuine presence revelation use explicit_presence_secret or both_protected, no opening roles, and source-backed no_badge proof;
retain the required character for deliberate opt-in presentation of nature and purpose only. Do not recategorize factual timing to
evade protection. Identity mysteries and later coercion, allegiance changes and outcomes remain protected in every disclosure view.
Existing ordinary or conditional figures, allies, spirits and voices retain their supported opening roles and disclosure decisions.
Decide conditional_presence explicitly as true or false for every actor, independently of presence_kind: an existing spirit or voice
can be conditional or unconditional. Null is only for older saved proposals. When true, supply conditional_presence_evidence_ids with
original passages establishing that availability condition; existing creation/presence proof may also support it. Use [] when false.
These availability fields are private qualification, not public lore. Completing an action, quest or phase that makes an NPC visible
does not establish magical invisibility, recognition or perception in the world. Keep engine activation in presence_description and
its private proof; put only separately original-backed identity, physical form, present purpose and relevant prior relationship in the
candidate's public type/local_relation meaning. A genuinely magical perception condition needs its own original support, independent
of a progress-based availability statement. Do not invent mystery or a supernatural mechanism to paraphrase private availability.
Later-created actors and the legacy conditional kind require true. Neither a spirit/voice form nor a spoiler flag establishes a condition.
Encounter classification never establishes Enemy. Unknown relationship needs a source-backed no-badge explanation, not Neutral.
Identity/presence spoilers need positive original evidence. Do not use disclosure to reveal later coercion, allegiance or fate. Known allies
have ordinary unchanged portraits. Explicitly qualify spirits, voices, conditional actors and later-created required actors without
pretending they already exist at the opening. No old removed actors unless they still appear or participate in this current incarnation.
Use the exact supplied depiction_key/representation_refs. Retain all required actors regardless of manuscript length. Submit CastResearchPayload.
""" + "\n" + SOURCE_FIDELITY_POLICY

MAP_INSTRUCTION = """Qualify the principal story-entry destinations, without changing which stories were selected.
For each supplied principal_route, read the ORIGINAL selected quest start/giver and faction proof, follow its observed giver article and
read the giver's original NPC identity/location fields. Use explicit giver coordinates, never objective coordinates or a guessed center.
When configured, inspect_npc_coordinates can obtain the observed NPC's fixed Live coordinate metadata; cite its returned coordinate ID
in external_coordinate_id, not a fabricated wiki evidence ID. A provider AreaID is not UiMapID. Preserve phase/floor/version ambiguity.
If a generic character article does not identify the actual starting appearance, use inspect_quest_start_coordinates with the selected
quest's complete original Questbox ID, name and start fields. It retains the provider's explicitly declared quest-start marker and
cross-checks its NPC/map identity. Include those original ID/name/start evidence IDs in GiverCoordinates.giver_evidence_ids. A declared
start marker is distinct from choosing one of a character's generic spawn points; unresolved conditions or conflicting markers stay open.
Build GiverCoordinates only with actual source-backed giver, route eligibility and coordinate system, matching the qualified map catalog.
A genuinely shared quest may have separately proven faction starts; NPC faction alone proves no quest eligibility. Missing proof remains
a scoped question. Account for every principal_route with a proposal or a material question targeting that exact route key.
Retain every prior_source_question with its exact key, text, affected_keys, materiality and original evidence. Update coordinate questions
with their actual original proof or retained uncertainty; preserve other source questions rather than reopening story selection here.
"""

MAP_INSTRUCTION += """
For a selected opening_contact, use OpeningContactCoordinates with coordinate_role=opening_contact and quest_id=null. Prove the exact
directed NPC's original location or retained NPC mapper, applicable map/frame/faction and safe initial presence. This is not a giver or
quest-Start/End marker. contact_evidence_ids contains ONLY records from the validated contact_document_id, not the narrative quest;
keep introduction/objective/prerequisite proof in the opening and route_scope_evidence_ids, and eligibility in faction_evidence_ids.
Preserve the full opening-to-contact proof and private acquisition conditions; never map an author, courier,
arbitrary objective or later hand-in instead. The public giver label remains absent. Do not switch route mode to obtain an easier pin.
Otherwise, for an item access_anchor, the narrative quest_key stays the story opening; acquisition_quest_key identifies the separate offer whose
actual contact obtains that item. Qualify coordinates against the acquisition offer's own original ID/Start/faction, not the item's
name or the later recipient. Use its actual source faction in GiverCoordinates; the host intersects it with the narrative route.
Keep the original item acquisition chain, known mandatory conditions and current opening/safe contact proofs. A precisely mapped NPC
alone does not prove access to this story. Do not substitute an arbitrary mailbox or hub. An object/drop/mail route without a qualified
physical acquisition point remains a gap; no general object coordinate provider is available. A proven beginning in another region is
valid and uses that region's qualified map identity; the guide's home region does not determine the destination.
When a principal entry explicitly selects offer_variant_id, use that qualified variant's exact quest_id, npc_id, giver_name and faction.
Its provider originals remain separate from the unchanged merged Wiki ID field. Include the variant's full original evidence_ids
dependency closure in giver_evidence_ids and its provider faction evidence in faction_evidence_ids. Reuse its external_coordinate_id
for the retained exact quest Start/NPC cross-check when supplied. Do not pass a merged Wiki ID field to the singleton coordinate tool
or invent singleton Wiki evidence. A missing or contradictory marker/map proof still needs a scoped source question. The selected
variant's parent Wiki document remains the canonical story-entry identity; provider capture and raw receipt lineage remain visible.
"""


def _question_gaps(questions: Collection[Question], *, provisionally_covered: Collection[str] = ()) -> list[str]:
    return [question.question for question in questions if question.material and question.status != "resolved"
            and question.key not in provisionally_covered]


def _quest_narrative_evidence_ids(library: Any, quests: Collection[QuestObservation],
                                  offered_evidence_ids: Collection[str]) -> set[str]:
    """Keep already-offered quest prose with the fields used to group its story.

    Preserve original blocks of every kind, including lists and quoted templates,
    in the offer/action sections and their nested headings. Unheaded lead blocks
    can contain objectives too. Other documents and unread cached passages never
    become evidence merely because quest fields have been observed.
    """
    documents = {quest.document_id for quest in quests}
    sections = {"objective", "objectives", "description", "progress", "completion", "notes"}
    result = set()
    for eid in offered_evidence_ids:
        row = library.record(eid)
        if row["document_id"] not in documents or row.get("field_id") is not None or row.get("block_id") is None:
            continue
        headings = {heading.strip().casefold() for heading in row.get("headings", [])}
        if not headings or headings & sections:
            result.add(eid)
    return result



def item_start_dependency_evidence(library: Any, quests: Collection[QuestObservation],
                                   offered_evidence_ids: Collection[str]) -> set[str]:
    """Forward only delivered identity/start originals for exact Start targets."""
    from pipeline.research.guide_inventory import _url
    from pipeline.research.guide_stories import _offered_item_fields, _original_destinations

    targets: dict[str, set[str]] = {}
    for quest in quests:
        for eid in quest.giver_evidence_ids:
            if eid in offered_evidence_ids:
                for target in _original_destinations(library, library.record(eid)):
                    targets.setdefault(target, set()).add(_url(quest.wiki_url)[0])
    if not targets:
        return set()
    required = set()
    for eid in offered_evidence_ids:
        row = library.record(eid)
        document = library.documents[row["document_id"]]
        try:
            document_key = _url(document["url"])[0]
        except ValueError:
            # Provider originals remain source authority, not wiki Start targets.
            continue
        narratives = targets.get(document_key)
        if not narratives:
            continue
        fields = _offered_item_fields(library, row["document_id"], [row])
        if any(fields.values()) or narratives & _original_destinations(library, row):
            required.add(eid)
    return _offered_context_closure(library, required, offered_evidence_ids)


def _documents(library: Any, ids: Collection[str]) -> frozenset[str]:
    return frozenset(library.record(eid)["document_id"] for eid in ids)


def qualify_entry_map(proposal: EntryMapProposal, *, entry: StoryEntry, group: Any,
                      quests: Sequence[QuestObservation], library: Any, sources: Any, map_catalog: MapCatalog,
                      depiction_key: str, offered_evidence_ids: Collection[str],
                      entry_scopes: Collection[EntryScopeApplication] = (),
                      qualification_policy: str = CURRENT_MAP_QUALIFICATION) -> MapResolution:
    """The same exact source/provider/map finalizer for initial and linked entries."""
    quest = entry_access_quest(entry, quests)
    selected = selected_offer_variant(quest, entry)
    effective_id = selected.quest_id if selected else quest.quest_id
    if ((selected is not None and proposal.coordinates.quest_id != effective_id)
            or (effective_id is not None and proposal.coordinates.quest_id not in {None, effective_id})):
        raise ValueError("Map research changed the selected principal quest identity")
    access_faction = quest.faction if entry.access_anchor and entry.opening_contact is None else entry.faction
    if proposal.coordinates.faction != access_faction:
        raise ValueError("Map research changed the principal route's faction")
    external = sources.coordinate_observation(proposal.external_coordinate_id) if proposal.external_coordinate_id else None
    quest_start = (sources.quest_start_observation(proposal.external_coordinate_id)
                   if proposal.external_coordinate_id and hasattr(sources, "quest_start_observation") else None)
    if entry.opening_contact is not None:
        if not isinstance(proposal.coordinates, OpeningContactCoordinates) or quest_start is not None:
            raise ValueError("An initial-contact route requires NPC location proof, not giver/quest-Start coordinates")
        opening = validate_opening_contact(entry, quests=quests, library=library,
            offered_evidence_ids=offered_evidence_ids, depiction_key=depiction_key)
        resolution = resolve_opening_contact_map(proposal.coordinates, opening=opening,
            catalog=map_catalog, library=library, offered_evidence_ids=offered_evidence_ids,
            depiction_key=depiction_key, external_mapper=external, qualification_policy=qualification_policy)
    else:
        if not isinstance(proposal.coordinates, GiverCoordinates):
            raise ValueError("A giver route cannot be replaced by an unselected initial-contact destination")
        if entry.giver_name is not None and proposal.coordinates.giver_name != entry.giver_name:
            raise ValueError("Map research changed the principal entry's giver")
        resolution = resolve_giver_map(proposal.coordinates, catalog=map_catalog, library=library,
            offered_evidence_ids=offered_evidence_ids, depiction_key=depiction_key, external_mapper=external,
            external_quest_start=quest_start, selected_offer=selected, qualification_policy=qualification_policy)
        if resolution.entry_document_id is not None and (
            resolution.entry_document_id != quest.document_id or resolution.entry_wiki_url != quest.wiki_url
        ):
            raise ValueError("Map research attached a different quest's start to this principal entry")
    return bind_story_access_map(resolution, entry=entry, group=group, quests=quests, library=library,
        offered_evidence_ids=offered_evidence_ids, entry_scopes=entry_scopes)


def entry_map_catalog_candidates(*, name: str, entries: Collection[StoryEntry], quests: Sequence[QuestObservation],
                                 library: Any, map_catalog: MapCatalog) -> list[dict[str, Any]]:
    """Keep the normal bounded catalog hints, separate from location proof."""
    names = {name.casefold()}
    for entry in entries:
        endpoints = {entry.quest_key, entry_access_quest(entry, quests).key}
        for quest in (quest for quest in quests if quest.key in endpoints):
            for eid in quest.field_evidence.get("category", []):
                names.add(library.record(eid)["text"].strip().replace("_", " ").casefold())
            # A story can begin outside its quest category. Offer catalog hints
            # for a complete, literal Start clause's actual giver/faction; this
            # does not select a map incarnation or qualify its destination.
            if not entry.giver_name:
                continue
            from pipeline.research.guide_maps import _location_coordinates

            for eid in quest.giver_evidence_ids:
                row = library.record(eid)
                pointer = library.pointer_for(eid)
                if (pointer is None or row.get("source_provenance") == "legacy_derived_parser_observation"
                        or library.resolve(pointer)["text"] != row["text"]):
                    continue
                try:
                    point, _ = _location_coordinates(library, row, giver_name=entry.giver_name,
                        faction=entry.faction, original_npc_location=None)
                except ValueError:
                    continue
                names.add(point.region.casefold())
    return [row for row in map_catalog.rows if row["name"].casefold() in names]


def roster_unit_ids(library: Any, ids: Collection[str], *, instance_id: str,
                    roster_document_ids: Collection[str] = ()) -> set[str]:
    """A structural inspection floor, not an automatic current/hostile verdict."""
    result = set()
    if set(roster_document_ids) - _documents(library, ids):
        raise ValueError("Roster source routes must name actually read documents")
    for eid in ids:
        row = library.record(eid)
        # Focused acquired templates can carry the actual encounter roster and
        # need not be bound as a primary article for this project page. Include
        # their inspected structural units; the independent reader judges scope.
        headings = " ".join(row.get("headings", [])).casefold()
        group = str(row.get("field_group", "")).casefold()
        if (row["document_id"] in roster_document_ids or row.get("table") or row.get("kind") in {"list_item", "table_cell"}
                or any(word in headings for word in ("encounter", "boss", "inhabitant", "resident"))
                or any(word in group for word in ("encounter", "boss"))):
            result.add(eid)
    return result


def finalize_roster_floor(payload: RosterFloorPayload, *, library: Any, offered_evidence_ids: Collection[str],
                          roster_evidence_ids: Collection[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Host-assign stable row IDs before a separate cast phase can select actors."""
    offered, inspected = set(offered_evidence_ids), set(payload.inspected_evidence_ids)
    if set(roster_evidence_ids) - inspected:
        raise ValueError("Independent roster judgment skipped inspected structural source units")
    if inspected - offered or set(payload.source_coverage_evidence_ids) - offered:
        raise ValueError("Roster inspection cites unread originals")
    rows = []
    keys: dict[str, int] = {}
    gaps = []
    identity_errors = []
    duplicate_errors = []
    if not payload.source_coverage_evidence_ids:
        gaps.append("Independent current-roster coverage has no original source proof")
    if roster_evidence_ids and not payload.rows:
        gaps.append("Inspected roster sources yielded no classified actor records")
    for index, proposal in enumerate(payload.rows):
        proof_ids = (set(proposal.evidence_ids) | set(proposal.classification_evidence_ids)
                     | set(proposal.rank_only_coverage.evidence_ids if proposal.rank_only_coverage else []))
        if proof_ids - offered:
            raise ValueError("Independent roster classification cites unread evidence")
        originals = [library.record(eid) for eid in proposal.evidence_ids]
        if not any(_contains(record["text"], proposal.observed_name) for record in originals):
            identity_errors.append({"code": "identity_name_missing", "row_indices": [index],
                                    "observed_name": proposal.observed_name, "field": "evidence_ids",
                                    "identity_source_leads": [eid for eid in sorted(offered)
                                        if _contains(library.record(eid)["text"], proposal.observed_name)][:8]})
        # Source identity + observed name is independent of the model's ordering.
        documents = sorted({record["document_id"] for record in originals})
        key = "roster-" + sha256(("\n".join(documents) + "\n" + proposal.observed_name.casefold()).encode()).hexdigest()[:20]
        if key in keys:
            duplicate_errors.append({"code": "duplicate_source_actor", "row_indices": [keys[key], index],
                "observed_name": proposal.observed_name, "field": "row_identity", "identity_key": key,
                "identity_document_ids": documents})
        else:
            keys[key] = index
        rows.append({"key": key, **proposal.model_dump(mode="json")})
        if proposal.classification == "unresolved" and proposal.rank_only_coverage is None:
            gaps.append("Current roster scope remains unresolved: " + proposal.observed_name)
    if identity_errors or duplicate_errors:
        raise RosterFloorProblem(identity_errors, duplicate_errors)
    return rows, gaps


def research_guide_entries(run: Any, basis: GuideBasis, *, depiction_key: str, representation_refs: Collection[str],
                           map_catalog: MapCatalog | None = None, phase_prefix: str = "guide",
                           child_guides: Sequence[PageMetadata] = (),
                           retained_prefix: Any = None) -> GuideEntries:
    """Source research → independent floor/grouping → qualified records, no writer."""
    page, config = basis.metadata.id, run.config
    if not basis.ready:
        raise ValueError("Entry research requires the independently reconciled research basis")
    if any(child.kind != "instance" or child.parent_zone_id != page for child in child_guides):
        raise ValueError("Entry source requirements must name this zone's actual child instances")
    offered = set(basis.offered_evidence_ids)
    paths: list[str] = []
    gaps: list[str] = []
    projection_context: dict[str, Any] = {}
    projection_lineage: tuple[dict[str, Any], ...] = ()
    source_questions = [question.model_copy(deep=True) for question in basis.research.questions_for_phase("entries")]

    def packet(required: Collection[str], *, available_evidence_ids: Collection[str] | None = None,
               **extra: Any) -> dict[str, Any]:
        return {"subject": {"id": page, "name": basis.metadata.name, "wiki_url": basis.metadata.wiki_url},
                "depiction_key": depiction_key, "representation_refs": list(representation_refs),
                "representation_candidates": [{"representation_ref": ref} for ref in representation_refs],
                "independent_boundary": basis.boundary.model_dump(mode="json"),
                **select_guide_sources(run.library,
                    offered_evidence_ids=offered if available_evidence_ids is None else available_evidence_ids,
                    required_evidence_ids=required, max_chars=config.editorial_input_target),
                **projection_context, **extra}

    def phase(name: str, model: Any, instruction: str, body: dict[str, Any], *, terminal: str,
              turns: int, source_tools: bool, semantic_validator: Any = None, reserve_turns: int = 0,
              proposal_adapter: Any = None, terminal_invalid_limit: int | None = None) -> Any:
        actual_name = f"{phase_prefix}-{name}"
        remaining = int(run.remaining_before_phase(f"{page}-research", f"{page}-{actual_name}"))
        completed = (run.directory / f"editorial/{page}/{actual_name}.json").exists()
        remaining = max(1, remaining) if completed else remaining - reserve_turns
        if remaining < 1:
            raise ValueError("Shared research allowance exhausted before " + actual_name)
        actual_turns = min(turns, remaining)
        correction_turns = int(source_tools and remaining > actual_turns)
        result = run.phase(page, actual_name, f"{page}-research", model, instruction, body,
            terminal=terminal, max_turns=actual_turns, source_tools=source_tools,
            invalid_terminal_extra_turns=correction_turns, semantic_validator=semantic_validator,
            **({"terminal_invalid_limit": terminal_invalid_limit} if terminal_invalid_limit is not None else {}),
            **({"proposal_adapter": proposal_adapter} if proposal_adapter is not None else {}))
        offered.update(result.offered)
        if result.artifact_path:
            paths.append(result.artifact_path)
        return result

    def enriched_inventory(value: EntrySourcePayload, ids: Collection[str]) -> GuideCandidateInventory:
        coverage = {item.key: item for item in basis.research.coverage}
        if len({item.key for item in value.coverage}) != len(value.coverage):
            raise ValueError("Duplicate supplemental coverage key")
        for item in value.coverage:
            if item.key in coverage and coverage[item.key].required and not item.required:
                raise ValueError("Supplemental coverage cannot discard a required research obligation")
            coverage[item.key] = item
        payload = GuideResearchPayload(brief=basis.brief, candidates=[*basis.research.candidates, *value.candidates],
                                       coverage=list(coverage.values()), question_routes=basis.research.question_routes,
                                       omission_links=basis.research.omission_links)
        return finalize_inventory(payload, library=run.library, subject_page_id=page, depiction_key=depiction_key,
            offered_evidence_ids=ids, offered_documents=_documents(run.library, ids),
            applicable_representation_refs=representation_refs)

    def validate_sources(value: EntrySourcePayload, ids: set[str]) -> None:
        validate_question_continuity(value.questions, source_questions)
        enriched_inventory(value, ids)
        if set(value.roster_document_ids) - _documents(run.library, ids):
            raise ValueError("An entry roster route names an unread document")

    if retained_prefix is not None:
        from pipeline.research.guide_entry_prefix import VerifiedGuideEntryPrefixInputs

        if not isinstance(retained_prefix, VerifiedGuideEntryPrefixInputs):
            raise ValueError("Entry continuation requires its actual qualified prefix")
        retained_prefix.validate()
        if (basis.metadata.kind != ("zone" if retained_prefix.next_owner in {"story_initial", "story_followup"} else "instance") or retained_prefix.page_id != page
                or retained_prefix.depiction_key != depiction_key
                or retained_prefix.basis != basis
                or list(representation_refs) != list(retained_prefix.representation_refs)):
            raise ValueError("Retained entry prefix differs from the requested instance context")
        offered.update(retained_prefix.offered_evidence_ids)
        source_result = retained_prefix.entry_source_result
        validate_sources(source_result, offered)
        paths.append(retained_prefix.entry_source_phase.path)
    else:
        source_phase = phase("entry-sources", EntrySourcePayload, ENTRY_SOURCE_INSTRUCTION,
            {**basis.source_packet, "subject": {"id": page, "name": basis.metadata.name},
             "depiction_key": depiction_key,
             "representation_candidates": [{"representation_ref": ref} for ref in representation_refs],
             "required_child_guides": [asdict(child) for child in child_guides],
             "checked_entry": basis.boundary.model_dump(mode="json"),
             "prior_source_questions": [question.model_dump(mode="json") for question in source_questions],
             "prior_question_targets": [{"key": key} for key in sorted({key for question in source_questions
                                                                        for key in question.affected_keys})],
             "candidate_inventory": basis.inventory.model_dump(mode="json")}, terminal="submit_entry_sources",
            turns=max(2, config.targeted_research_turns), source_tools=True, semantic_validator=validate_sources, reserve_turns=8)
        source_result = cast(EntrySourcePayload, source_phase.payload)
    inventory = enriched_inventory(source_result, offered)
    source_questions = list(source_result.questions)
    frozen_cast: FinalizedCast | None = None
    decisions: StoryDecisionPayload | None = None
    cards: list[StoryInvitation] = []
    maps: dict[str, MapResolution] = {}
    quests: list[QuestObservation] = []
    if basis.metadata.kind == "instance":
        structural = roster_unit_ids(run.library, offered, instance_id=page,
                                    roster_document_ids=source_result.roster_document_ids)
        if getattr(retained_prefix, "next_owner", "roster") == "cast":
            structural = set(retained_prefix.accepted_predecessor_phases[0].packet["roster_unit_evidence_ids"])
        floor_required = set(source_result.coverage_evidence_ids) | structural | referenced_evidence(basis.boundary)

        def validate_floor(value: Any, ids: set[str]) -> None:
            finalize_roster_floor(value, library=run.library, offered_evidence_ids=ids, roster_evidence_ids=structural)
            prior = {question.key: question for question in source_questions}
            for question in value.questions:
                if question.key in prior and question != prior[question.key]:
                    raise ValueError("Roster floor cannot rewrite a prior source question")
            known = set(prior) | {question.key for question in value.questions}
            for row in value.rows:
                if row.rank_only_coverage and set(row.rank_only_coverage.question_keys) - known:
                    raise ValueError("Rank-only floor marker must reference retained original questions")

        floor_packet = packet(floor_required | referenced_evidence(source_questions), roster_unit_evidence_ids=sorted(structural),
                              prior_source_questions=[question.model_dump(mode="json") for question in source_questions])
        floor_packet["roster_row_repair_policy"] = ROSTER_ROW_REPAIR_POLICY
        reread_leads = getattr(retained_prefix, "retry_source_leads", ())
        if reread_leads:
            # Read handles are not originals delivered to this new role.
            floor_packet["retained_source_reread_leads"] = [
                {"operation_id": lead["operation_id"], "name": lead["name"], "arguments": lead["arguments"],
                 "available_original_handles": lead["available_original_handles"]} for lead in reread_leads]
            floor_packet["omitted_evidence_ids"] = sorted(set(floor_packet.get("omitted_evidence_ids", []))
                | {handle for lead in reread_leads for handle in lead["available_original_handles"]})
            floor_packet["retained_source_reread_instruction"] = (
                "These are earlier failed-attempt read handles, not approved facts or an approved roster. "
                "Use reread_evidence on relevant available_original_handles before citing them; begin a fresh independent floor.")
        floor_adapter = RosterFloorAdapter(context=floor_packet, prior_questions=source_questions)
        if getattr(retained_prefix, "next_owner", "roster") == "cast":
            predecessors = retained_prefix.accepted_predecessor_phases
            if len(predecessors) != 1 or not predecessors[0].path.endswith("/guide-roster-floor.json"):
                raise ValueError("Cast continuation lacks one authenticated accepted roster")
            predecessor = predecessors[0]
            floor_payload = RosterFloorPayload.model_validate(predecessor.artifact["payload"])
            validate_floor(floor_payload, set(retained_prefix.offered_evidence_ids))
            paths.append(predecessor.path)
        else:
            floor_phase = phase("roster-floor", RosterFloorPayload, ROSTER_PROPOSAL_INSTRUCTION,
                floor_packet, terminal="submit_roster_floor", turns=max(2, config.targeted_research_turns),
                source_tools=True, semantic_validator=validate_floor, reserve_turns=6, proposal_adapter=floor_adapter,
                terminal_invalid_limit=4)
            floor_payload = cast(RosterFloorPayload, floor_phase.payload)
        source_questions = list({question.key: question for question in [*source_questions, *floor_payload.questions]}.values())
        rows, floor_gaps = finalize_roster_floor(floor_payload, library=run.library,
            offered_evidence_ids=offered, roster_evidence_ids=structural)
        gaps.extend(floor_gaps)
        observed = {row["key"] for row in rows}
        rank_floor = {row["key"]: RankOnlyCoverageProposal.model_validate(row["rank_only_coverage"])
                      for row in rows if row.get("rank_only_coverage") is not None}
        required = {row["key"] for row in rows if row["classification"] in {"boss", "mini_boss", "duplicate_form"}} | set(rank_floor)

        def finalize_cast(value: Any, ids: set[str]) -> FinalizedCast:
            independent_rows = {row["key"]: row for row in rows}
            for row in value.rows:
                expected = independent_rows.get(row.key)
                if (expected is None or row.observed_name != expected["observed_name"] or row.classification != expected["classification"]
                        or row.rank_only_coverage != rank_floor.get(row.key)):
                    raise ValueError("Cast research changed an independently inspected roster row")
            return finalize_cast_research(value, brief=basis.brief, library=run.library, instance_id=page,
                depiction_key=depiction_key, offered_evidence_ids=ids, offered_documents=_documents(run.library, ids),
                applicable_representation_refs=representation_refs, observed_roster_keys=observed, required_roster_keys=required,
                require_explicit_presence=True, rank_only_floor=rank_floor, source_questions=source_questions)

        cast_phase = phase("cast-research", CastResearchPayload, CAST_INSTRUCTION,
            packet(referenced_evidence(floor_payload, inventory, basis.boundary), independent_roster_rows=rows,
                   candidate_inventory=inventory.model_dump(mode="json"),
                   prior_source_questions=[question.model_dump(mode="json") for question in source_questions]),
            terminal="submit_cast_research", turns=max(2, config.targeted_research_turns), source_tools=True,
            semantic_validator=lambda value, ids: finalize_cast(value, ids), reserve_turns=4)
        frozen_cast = finalize_cast(cast_phase.payload, offered)
        gaps.extend(frozen_cast.gaps)
    else:
        def story_packet(suffix: str = "") -> tuple[list[QuestObservation], set[str], dict[str, Any]]:
            nonlocal projection_context, projection_lineage
            # A complete raw Questbox delivered through ordinary reading carries the
            # same original facts as its separately addressable fields. Recover those
            # exact field records locally; this performs no acquisition or model call.
            projection_inputs = sorted(offered)
            projection = project_quest_fields(run.library, offered)
            projection_lineage = tuple({(item["field_evidence_id"], item["original_evidence_id"]): item
                for item in (*projection_lineage, *projection.lineage)}.values())
            projection_path = f"editorial/{page}/{phase_prefix}-quest-field-projection{suffix}.json"
            projection_input = {"offered_evidence_ids": projection_inputs,
                                "source_view_digest": run.library.view_digest}
            projection_record = {"schema_version": "guide_quest_field_projection.v1", "subject_id": page,
                **projection_input, "input_digest": digest(projection_input),
                "additional_evidence_ids": sorted(projection.additional_evidence_ids),
                "original_evidence_ids": sorted(projection.original_evidence_ids),
                "lineage": list(projection.lineage), "diagnostics": list(projection.diagnostics)}
            run.save(projection_path, projection_record)
            paths.append(projection_path)
            # These are inventory uncertainties for the independent reader to judge.
            # An incomplete irrelevant historical quest is not itself a public gap.
            projection_context = {"quest_field_projection": {
                    "artifact_path": projection_path, "artifact_digest": digest(projection_record),
                    "diagnostics": list(projection.diagnostics)},
                "quest_inventory_uncertainty_instruction": (
                    "Projection diagnostics describe uncertain source inventory, not automatic publication gaps. "
                    "Judge their relevance from the original context. Report a scoped source question when missing "
                    "proof affects this guide's major-story coverage or entry; irrelevant historical quests need not block it.")}
            available = offered | set(projection.additional_evidence_ids)
            # Only observations whose exact original fields are supplied to the
            # grouping phase can be used; omitted source IDs are never implicit facts.
            quest_fields = {eid for eid in available if str(run.library.record(eid).get("field_group", "")).strip().casefold()
                            in {"questbox", "quest box", "infobox quest"}}
            variants = (run.sources.quest_offer_variants(available)
                        if hasattr(getattr(run, "sources", None), "quest_offer_variants") else [])
            observations = observe_quests(run.library, available, offer_variants=variants, prior_quests=quests)
            narrative = _quest_narrative_evidence_ids(run.library, observations, offered)
            required = (quest_fields | set(projection.additional_evidence_ids) | set(projection.original_evidence_ids)
                        | narrative | set(source_result.coverage_evidence_ids) | referenced_evidence(basis.research, basis.boundary, source_questions))
            required.update(referenced_evidence(variants))
            required.update(item_start_dependency_evidence(run.library, observations, available))
            body = packet(required, available_evidence_ids=available)
            from pipeline.research.stage import _offered

            story_offered = _offered(body)[0]
            if set(projection.additional_evidence_ids) - story_offered:
                raise ValueError("Projected quest fields must be delivered with their original proof")
            offered.update(story_offered)
            delivered_variants = [variant for variant in variants if set(variant.evidence_ids).issubset(story_offered)]
            return observe_quests(run.library, story_offered, offer_variants=delivered_variants,
                                  prior_quests=observations), required, body

        def group_stories(name: str, quests: list[QuestObservation], body: dict[str, Any],
                          prior_questions: Collection[Question] = ()) -> StoryDecisionPayload:
            remaining = int(run.remaining_before_phase(f"{page}-research", f"{page}-{name}"))
            if (run.directory / f"editorial/{page}/{name}.json").exists():
                remaining = max(1, remaining)
            else:
                remaining -= 6  # Map qualification, selection and chapter plan.
            if remaining < 1:
                raise ValueError("Shared research allowance cannot cover grouping and reserved entry/plan checks")
            # Up to four submissions, clamped above the same downstream reserve.
            value = adjudicate_stories(run, page, quests=quests, source_packet=body,
                phase_name=name, max_turns=min(4, remaining), prior_questions=prior_questions,
                context_questions=source_questions)
            paths.append(f"editorial/{page}/{name}.json")
            return value

        continuing_story = getattr(retained_prefix, "next_owner", "roster") == "story_followup"
        if continuing_story:
            predecessors = retained_prefix.accepted_predecessor_phases
            if len(predecessors) != 2:
                raise ValueError("Story continuation lacks its accepted partition and source supplement")
            decisions = StoryDecisionPayload.model_validate(predecessors[0].artifact["payload"])
            source_result = combine_entry_sources(source_result, EntrySourcePayload.model_validate(predecessors[1].artifact["payload"]))
            source_questions = list(source_result.questions)
            inventory = enriched_inventory(source_result, offered)
            quests = list(retained_prefix.initial_story_quests)
            paths.extend(item.path for item in predecessors)
            quests, required, body = story_packet("-followup")
            if not quests:
                raise ValueError("Accepted story continuation lost its original quest universe")
            body["provisional_story_decisions"] = decisions.model_dump(mode="json")
            prior_keys = {question.key for question in decisions.source_gaps}
            prior_questions = [question for question in source_questions if question.key in prior_keys]
            decisions = group_stories(f"{phase_prefix}-major-stories-followup", quests, body, prior_questions)
            source_questions = list({question.key: question for question in [*source_questions, *decisions.source_gaps]}.values())
        else:
            quests, required, body = story_packet()
        if quests:
            if not continuing_story:
                decisions = group_stories(f"{phase_prefix}-major-stories", quests, body)
                source_questions = list({question.key: question for question in [*source_questions, *decisions.source_gaps]}.values())
                # One return to acquisition can answer questions that only independent
                # grouping exposed. This conditional entry stage shares research/source
                # allowances and the deadline, without revisiting the approved basis;
                # Six later checks plus at least two regrouping submissions remain
                # reserved; group_stories clamps its larger ceiling to the remainder.
                followup_name = f"{phase_prefix}-story-sources"
                followup_saved = (run.directory / f"editorial/{page}/{followup_name}.json").exists()
                remaining = int(run.remaining_before_phase(f"{page}-research", f"{page}-{followup_name}"))
                if (any(question.material and question.status != "resolved" for question in decisions.source_gaps)
                        and (followup_saved or remaining > 8)):
                    previous_sources = source_result
                    frozen_offered = frozenset(offered)
                    prior_story_keys = {question.key for question in decisions.source_gaps}

                    def combined_sources(value: EntrySourcePayload) -> EntrySourcePayload:
                        return combine_entry_sources(previous_sources, value)

                    def validate_followup(value: EntrySourcePayload, ids: set[str]) -> None:
                        if referenced_evidence(value) - ids:
                            raise ValueError("Story source supplement cites originals not delivered to this followup")
                        # Only unchanged host-held records may reuse earlier proofs.
                        # Every new candidate, coverage row and resolution was checked
                        # against this role's actual delivered originals above.
                        validate_sources(combined_sources(value), ids | set(frozen_offered))

                    focused = story_source_followup_packet(library=run.library, body=body, decisions=decisions,
                        quests=quests, inventory=inventory, questions=source_questions,
                        offered_evidence_ids=offered, max_chars=config.editorial_input_target)
                    followup = phase("story-sources", EntrySourcePayload, STORY_SOURCE_FOLLOWUP_INSTRUCTION,
                        focused,
                        terminal="submit_entry_sources", turns=max(2, config.targeted_research_turns), source_tools=True,
                        semantic_validator=validate_followup, reserve_turns=8)
                    source_result = combined_sources(cast(EntrySourcePayload, followup.payload))
                    source_questions = list(source_result.questions)
                    inventory = enriched_inventory(source_result, offered)
                    prior_story_questions = [question for question in source_questions if question.key in prior_story_keys]
                    quests, required, body = story_packet("-followup")
                    body["provisional_story_decisions"] = decisions.model_dump(mode="json")
                    decisions = group_stories(f"{phase_prefix}-major-stories-followup", quests, body, prior_story_questions)
                    source_questions = list({question.key: question for question in [*source_questions, *decisions.source_gaps]}.values())
            principals = {}
            principal_groups = {}
            lookup = {quest.key: quest for quest in quests}
            for group in decisions.groups:
                if group.disposition == "major":
                    family = story_family_id(page, lookup[group.identity_anchor_quest_key])
                    for entry in group.entries:
                        if entry.kind == "principal":
                            key = family + "-" + entry.route_key
                            principals[key] = entry
                            principal_groups[key] = group
            if principals and map_catalog is not None:
                # Catalog rows are discovery metadata, not proof of a giver's location.
                catalog_rows = entry_map_catalog_candidates(name=basis.metadata.name, entries=principals.values(),
                    quests=quests, library=run.library, map_catalog=map_catalog)

                def qualify_maps(value: EntryMapPayload, ids: set[str]) -> dict[str, MapResolution]:
                    validate_question_continuity(value.questions, source_questions)
                    resolved = {}
                    for proposal in value.entries:
                        if proposal.route_key not in principals or proposal.route_key in resolved:
                            raise ValueError("Map research invented or duplicated a principal route")
                        entry = principals[proposal.route_key]
                        resolution = qualify_entry_map(proposal, entry=entry,
                            group=principal_groups[proposal.route_key], quests=quests, library=run.library,
                            sources=getattr(run, "sources", None), map_catalog=map_catalog, depiction_key=depiction_key,
                            offered_evidence_ids=ids)
                        resolved[proposal.route_key] = resolution
                    unaccounted = set(principals) - set(resolved)
                    questioned = {key for question in value.questions if question.material and question.status != "resolved"
                                  for key in question.affected_keys}
                    if unaccounted - questioned:
                        raise ValueError("Map research must account for each principal route or its material source gap")
                    return resolved

                map_phase = phase("entry-maps", EntryMapPayload, MAP_INSTRUCTION,
                    entry_map_source_packet(library=run.library, body=body, principals=principals, quests=quests,
                        questions=source_questions, offered_evidence_ids=offered, projection_lineage=projection_lineage,
                        qualified_map_candidates=catalog_rows, catalog_build=map_catalog.build, max_chars=config.editorial_input_target),
                    terminal="submit_entry_maps", turns=max(2, config.targeted_research_turns), source_tools=True,
                    semantic_validator=qualify_maps, reserve_turns=4)
                proposals = cast(EntryMapPayload, map_phase.payload)
                maps = qualify_maps(proposals, offered)
                source_questions = list(proposals.questions)
            cards, story_gaps = story_invitations(decisions, zone_id=page, quests=quests, maps=maps, include_source_questions=False)
            gaps.extend(story_gaps)
            if any(group.disposition == "major" and not any(entry.kind == "principal" for entry in group.entries)
                   for group in decisions.groups):
                gaps.append("A selected major story has no supported principal initial entry")
        else:
            gaps.append("No source-backed quest observations were acquired for major-story grouping")
    entries = GuideEntries(frozen_cast, decisions, tuple(cards), maps, tuple(quests), frozenset(offered),
        _documents(run.library, offered), packet(referenced_evidence(basis.research, basis.boundary, inventory, decisions, frozen_cast, maps, quests, source_questions)),
        tuple(paths), tuple(dict.fromkeys(gaps)), inventory, tuple(source_questions))
    return reconcile_entry_source_coverage(run, basis, entries, depiction_key=depiction_key,
        representation_refs=representation_refs, phase_name=phase_prefix + "-entry-coverage")


class LandmarkChoice(EditorialModel):
    candidate_id: Text
    place_type: Literal["city", "town", "village", "fortress", "ruins", "temple", "academy", "shrine", "outpost",
                        "natural_feature", "estate", "monastery", "landmark"]
    type_label: Text
    type_evidence_ids: list[Text] = Field(min_length=1)
    significance_evidence_ids: list[Text] = Field(min_length=1)
    significance_reason: Text


class CharacterChoice(EditorialModel):
    actor_id: Text
    safe_default_name: Text | None = Field(description=(
        "Normally null, including every ordinary known identity and every protected presence. Never repeat the canonical name here. "
        "Only an identity-protected actor with an independently source-qualified DIFFERENT safe persona may supply that persona; "
        "otherwise null leaves the protected identity concealed. This does not change the revealed portrait."
    ))
    default_name_evidence_ids: list[Text] = Field(description=(
        "Use [] when safe_default_name is null. Otherwise supply delivered original evidence explicitly establishing the different "
        "safe persona; evidence containing the canonical name does not authorize it as a safe_default_name."
    ))


class SelectionCoverage(EditorialModel):
    section: Literal["landmarks", "story_invitations", "characters"]
    complete: bool
    evidence_ids: list[Text]
    reason: Text
    provisional_obligations: list[SelectionRankObligation] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported_completeness(self) -> SelectionCoverage:
        if self.complete and not self.evidence_ids:
            raise ValueError("Section completeness requires original coverage evidence")
        if any(item.state != "pending" for item in self.provisional_obligations):
            raise ValueError("Native selection coverage can retain pending rank obligations only")
        return self


class SelectionProposal(EditorialModel):
    landmarks: list[LandmarkChoice]
    characters: list[CharacterChoice]
    coverage: list[SelectionCoverage]
    questions: list[Question]


SELECTION_INSTRUCTION = """Choose the concrete card structure before any prose is written, using only the researched identities.
selection_metadata_audit identifies retained host bookkeeping, not supplied source evidence. Qualified story cards, decisions and maps
already retain the researched routes; this source-free selection does not regroup quests or choose replacement starts.
Zones need a selective set of major regional anchors and places with distinctive historical meaning, including child instance sites
in the SAME landmark collection. A source mention, small quest hub, service, quest count or association with a regional theme alone
does not justify a card. In significance_reason, state what understanding would be lost without this site's own entry, rather than
borrowing significance from an adjacent operation or organization. A location used to situate an activity need not earn a separate card.
Keep incidental farms, work camps and minor stops in research when their own historical or regional identity does not earn that space. This is not a fixed count
or a ban on camps, memorials or quiet places: a source-established distinctive role can justify any of them.
Choose source-qualified candidate_id values, a factual physical place_type, and one exact public type_label from landmark_type_catalog.
Use the short conventional category; put specific character and atmosphere in the blurb rather than inventing a category per site.
Current condition needs proof: age or abandonment alone does not establish a Ruin. Type does not establish allegiance or danger.
Treat an instance and its surrounding keep, island or other immediate site as one card when they provide the same physical destination
and narrative context. Prefer the qualified instance candidate so its guide link remains available; explain the containing site in the
same blurb. Separate cards require distinct substantial meanings, not merely two article names or a containment relation. Do not
duplicate a site just to fill a collection. Capitals/major settlements and meaningful memorials are evidence to consider, not automatic
entitlements to separate cards. Do not invent sites or canonical URLs. Keep any actual required public identity and child route covered.
Every required catalog child guide needs its researched instance landmark. The host supplies navigation IDs and dungeon/raid icons.
Do not classify a place as Dungeon/Raid in its public type label; use its in-world physical identity, such as Academy or Stronghold.
Instances require every frozen cast actor. Ordinary known characters use their canonical identity in both views; only an explicitly
protected identity may have a positively source-backed safe persona. Protected presence has no default portrait. Give each cast actor_id
and safe_default_name (null unless such a protected safe persona is actually supported). Later allegiance/fate is never a disclosure option.
Never put the canonical name into safe_default_name, even when its original identity evidence is available. Use null and [] for ordinary
known identities, and null for every protected presence; only a different, positively qualified safe persona can name a protected identity.
Story invitations come only from qualified_story_cards and cannot be replaced by invented starts, map centers or writer-selected routes.
Judge each applicable section's completeness from original coverage proof; empty is not complete by default. Report actual material gaps
as scoped questions and optional details as nonmaterial. A later source review still independently checks these provisional choices.
Choose significant landmarks from researched regional coverage and concrete major leads, without proving every other map label unimportant.
Landmarks have no map-target requirement. Images may remain absent for landmarks and character cards; this alone is not a coverage defect.
Any selected media must still be qualified, and identified missing major subjects or unsupported selected facts remain actual gaps.
Submit selection metadata only, without card blurbs or biographies.
Retain every prior_source_question by its exact key, question and affected_keys, recording its actual final disposition. Later research may
have answered it: preserve its materiality and original evidence, adding proof for an actual resolution and an explanation. Resolve only
with newly offered or already delivered original evidence. Unanswered material questions
remain material and open/unavailable; never silently drop them or downgrade them merely to certify completeness. Gaps in required
invitation map targets, child navigation or current cast cannot be closed by an editorial assertion: their qualified records must exist.
latest_source_question_assessments identifies source-owner assessments that actually advanced since the prior selection's entry basis.
Their status is operative; historical_selection_questions preserves the superseded selection assessment only as history. Do not reopen
or close such a question by copying that history. Contrary evidence needs source-owner reconsideration through the existing scoped route.
Exception to updating ordinary question dispositions: every original question bound in frozen_cast.pending_rank_coverage must be copied
VERBATIM in every field, including evidence order, status, materiality, next source and resolution text. Conservative inclusion is not
resolution of rank. Selection cannot edit or resolve that bound record; an actual new answer requires normal research and a new floor/binding.
pending_rank_bookkeeping supplies exact host-generated pending_sha256 values and bound question revisions. Do not calculate hashes or
substitute a question revision hash for a pending obligation hash. Copy its obligations into character coverage when useful, or leave
provisional_obligations empty: the host fills and verifies that bookkeeping. Missing technical hash metadata is not missing lore.
If an earlier question asks only for this exact technical metadata and its matching host value is now supplied, explain that technical
matter is settled without inventing source evidence, changing the original rank question or claiming that other completeness gaps are fixed.
"""


def selection_coverage_gaps(coverage: Collection[SelectionCoverage]) -> list[str]:
    """One projection of an independent selector's incomplete section records."""
    return ["Incomplete selected section: " + item.section for item in coverage if not item.complete]


def finalize_selection(proposal: SelectionProposal, *, basis: GuideBasis, entries: GuideEntries, library: Any,
                       child_guides: Sequence[PageMetadata] = (),
                       rank_discharge: HostRankDischarge | None = None) -> GuideSelection:
    """Derive immutable public structure from verified identities and destinations."""
    offered = set(entries.offered_evidence_ids)
    if referenced_evidence(proposal) - offered:
        raise ValueError("Selection cites source evidence not delivered to its research basis")
    final_questions = {question.key: question for question in proposal.questions}
    if len(final_questions) != len(proposal.questions):
        raise ValueError("Duplicate final selection question key")
    for prior in entries.source_questions:
        current = final_questions.get(prior.key)
        if current is None or current.question != prior.question or set(current.affected_keys) != set(prior.affected_keys):
            raise ValueError("Selection must retain each prior source question and its exact scope: " + prior.key)
        if prior.material and prior.status != "resolved" and current.status != "resolved" and not current.material:
            raise ValueError("An unresolved material source question cannot silently become nonmaterial: " + prior.key)
        if current.status == "resolved":
            _evidence(library, current.evidence_ids, offered)
    validate_question_continuity(proposal.questions, entries.source_questions)
    candidates = {item.id: item for item in (entries.candidate_inventory or basis.inventory).candidates}
    children = {child.wiki_url.rstrip("/"): child for child in child_guides if child.parent_zone_id == basis.metadata.id}
    entry_scoped = effective_entry_scope_questions(entries.entry_scope_applications, owner="selection",
        payload=entries.story_decisions, quests=entries.quests, library=library, offered_evidence_ids=offered,
        questions=proposal.questions)
    from pipeline.research.guide_question_dependencies import roster_relevance_question_keys

    relevance_scoped = roster_relevance_question_keys(entries)
    gaps = [*basis.blockers, *entries.gaps, *_question_gaps(proposal.questions,
        provisionally_covered=provisional_rank_question_keys(entries.cast, proposal.questions) | entry_scoped | relevance_scoped)]
    landmarks, characters = [], []
    seen: set[str] = set()
    reached_children: set[str] = set()
    for choice in proposal.landmarks:
        if choice.candidate_id in seen or choice.candidate_id not in candidates:
            raise ValueError("Selection invents or duplicates a landmark identity")
        seen.add(choice.candidate_id)
        item = candidates[choice.candidate_id]
        candidate = item.proposal
        if candidate.kind not in {"landmark", "instance"} or candidate.scope.applicability != "current":
            raise ValueError("A public landmark needs a source-qualified applicable physical site")
        if candidate.kind == "instance" and item.observed_wiki_url not in children:
            gaps.append("Instance landmark has no qualified child guide: " + candidate.observed_name)
            continue
        child = children.get(item.observed_wiki_url or "")
        if child is not None and child.instance_type is None:
            gaps.append("Child guide has no source-qualified instance type: " + child.id)
            continue
        if child is not None:
            reached_children.add(child.id)
        # The public contract validates in-world type labels and paired icon/link
        # metadata. No placeholder summary is ever returned to the writer.
        validated = Landmark(id=item.id, name=candidate.observed_name, place_type=choice.place_type,
            type_label=choice.type_label, summary=RichText(text="Structural validation only"),
            wiki_url=item.observed_wiki_url, instance_kind=child.instance_type if child else None,
            target_guide_id=child.id if child else None)
        landmarks.append(LandmarkSpec.model_validate(validated.model_dump(mode="json", exclude={"summary"})))
    gaps.extend("Child guide has no selected instance landmark: " + child.id for child in children.values()
                if child.id not in reached_children)
    if basis.metadata.kind == "instance":
        if entries.cast is None:
            gaps.append("Current instance cast has not been independently qualified")
        else:
            identities = finalize_inventory(GuideResearchPayload(brief=basis.brief,
                candidates=[actor.proposal.candidate for actor in entries.cast.actors], coverage=[],
                question_routes=basis.research.question_routes, omission_links=basis.research.omission_links),
                library=library, subject_page_id=basis.metadata.id, depiction_key=entries.cast.inventory.depiction_key,
                offered_evidence_ids=offered, offered_documents=entries.offered_documents,
                applicable_representation_refs={ref for actor in entries.cast.actors
                    for ref in actor.proposal.candidate.scope.representation_refs})
            observed_urls = {item.id: item.observed_wiki_url for item in identities.candidates}
            choices = {choice.actor_id: choice for choice in proposal.characters}
            if len(choices) != len(proposal.characters) or set(choices) != {actor.id for actor in entries.cast.actors}:
                raise ValueError("Selection must include every frozen cast identity exactly once")
            for actor in entries.cast.actors:
                character_choice, detail = choices[actor.id], actor.proposal
                if detail.candidate.audience == "unknown":
                    gaps.append("Selected actor has unknown audience: " + actor.id)
                    continue
                public_url = (None if withheld_public_link_keys(detail.candidate, library=library,
                    offered_evidence_ids=offered) else observed_urls[actor.id])
                revealed = PortraitSpec(name=detail.candidate.observed_name, wiki_url=public_url, image=None,
                    approved_names=list(dict.fromkeys([detail.candidate.observed_name, *detail.aliases])))
                default: PortraitSpec | None = revealed
                if detail.disclosure.presence_is_spoiler:
                    if character_choice.safe_default_name is not None:
                        raise ValueError("Protected presence cannot expose a default identity")
                    default = None
                elif detail.disclosure.identity_is_spoiler:
                    default = None
                    if character_choice.safe_default_name is not None:
                        if not character_choice.default_name_evidence_ids or not any(_contains(library.record(eid)["text"], character_choice.safe_default_name)
                                                                       for eid in character_choice.default_name_evidence_ids):
                            raise ValueError("Protected safe persona needs an observed original name")
                        if character_choice.safe_default_name.casefold() == detail.candidate.observed_name.casefold():
                            raise ValueError("Protected identity cannot expose its canonical name by default")
                        default = PortraitSpec(name=character_choice.safe_default_name, wiki_url=None, image=None,
                                               approved_names=[character_choice.safe_default_name])
                elif character_choice.safe_default_name is not None:
                    raise ValueError("An ordinary known actor cannot change persona across disclosure views")
                roles = InitialRoles.model_validate({role.audience: role.relationship for role in detail.roles})
                characters.append(CharacterSpec(id=actor.id, audience=detail.candidate.audience,
                    initial_roles=roles, disclosure=detail.disclosure, default_identity=default, revealed_identity=revealed))
    elif proposal.characters:
        raise ValueError("Zone pages have no character section")
    expected_sections = {"landmarks", "story_invitations"} if basis.metadata.kind == "zone" else {"characters"}
    coverage = {item.section: item for item in proposal.coverage}
    if len(coverage) != len(proposal.coverage) or set(coverage) != expected_sections:
        raise ValueError("Selection must judge exactly the applicable card sections")
    gaps.extend(selection_coverage_gaps(proposal.coverage))
    provisional = [item for row in proposal.coverage for item in row.provisional_obligations]
    if rank_discharge is not None:
        effective = validate_host_rank_discharge(rank_discharge,
            proposal_payload=proposal.model_dump(mode="json"), basis=basis, entries=entries, library=library)
    else:
        effective = validate_pending_selection_rank_obligations(provisional,
            cast=entries.cast, questions=proposal.questions)
    gaps.extend(selection_rank_obligation_gaps(effective))
    gaps.extend("Required research coverage unresolved: " + item.proposal.section for item in (entries.candidate_inventory or basis.inventory).coverage
                if item.proposal.required and item.proposal.status == "gap")
    required_landmarks = {item.id for item in candidates.values() if item.proposal.required
                          and item.proposal.kind in {"landmark", "instance"}}
    if required_landmarks - {item.id for item in landmarks}:
        gaps.append("Selection omitted a required researched landmark")
    stories = [StorySpec.model_validate(card.model_dump(mode="json", exclude={"title", "call_to_action"}))
               for card in entries.story_cards]
    return GuideSelection(page_id=basis.metadata.id, name=basis.metadata.name, wiki_url=basis.metadata.wiki_url,
        parent_zone_id=basis.metadata.parent_zone_id, landmarks=landmarks, story_invitations=stories,
        characters=characters, inventory_complete=not gaps, inventory_gaps=list(dict.fromkeys(gaps)))


def selection_packet_projection(packet: Mapping[str, Any], *, audit_path: str,
        decision_views: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Keep originals and decisions; move duplicated selection bookkeeping to its audit."""
    from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt

    projected, receipt = project_owner_handoff_receipt(packet)
    manifest = projected.get("source_selection", {})
    audit = {"schema_version": "guide_selection_packet_audit.v1",
             "source_selection": deepcopy(manifest),
             "quest_observations": projected.pop("quest_observations", [])}
    if receipt is not None:
        audit["owner_input_handoff"] = receipt
    if decision_views:
        from pipeline.research.guide_role_views import project_role_decisions

        role_audit = project_role_decisions(projected)
        if role_audit is not None:
            audit["qualified_decision_views"] = role_audit
    summary = dict(manifest)
    for name in ("mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids"):
        if name in summary:
            summary[name.removesuffix("_ids") + "_count"] = len(summary.pop(name))
    projected["source_selection"] = summary
    projected["selection_metadata_audit"] = {
        "artifact_path": audit_path, "artifact_digest": digest(audit),
        "note": "Full source-selection lists and original quest observations remain in this host audit and saved entries. "
                "This reference is provenance only, not delivered original evidence or permission to change qualified stories/maps.",
    }
    return projected, audit


def selection_question_map_sources(entries: GuideEntries, questions: Collection[Question], *, page_id: str) -> set[str]:
    """An owned map assessment needs its scoped qualified map's originals.

    Earlier questions can have no evidence yet. Follow their declared page,
    route, group or quest subjects, never question wording or the old read pool.
    """
    affected = {key for question in questions for key in question.affected_keys}
    routes = set(entries.map_resolutions) if page_id in affected else affected & entries.map_resolutions.keys()
    quests = {quest.key: quest for quest in entries.quests}
    for group in entries.story_decisions.groups if entries.story_decisions else ():
        family = story_family_id(page_id, quests[group.identity_anchor_quest_key])
        for entry in group.entries:
            route = family + "-" + entry.route_key
            dependencies = {quest.key for quest in entry_dependency_quests(entry, entries.quests)}
            if affected & {group.key, family, entry.route_key, *dependencies} and route in entries.map_resolutions:
                routes.add(route)
    return referenced_evidence({key: entries.map_resolutions[key] for key in routes})


def selection_map_proof_context(entries: GuideEntries, *, sources: Any,
                                map_catalog: MapCatalog | None = None) -> dict[str, Any]:
    """Forward qualified maps with their retained originals, without redeciding them.

    Callers authenticate the entry owner first. The existing provider reader
    verifies its admitted receipts/raw bytes; this projection must then match
    that exact owner's map, including the non-unique NPC locations.
    """
    if map_catalog is None:
        root = Path(__file__).resolve().parents[1] / "data/maps"
        map_catalog = MapCatalog.load(root / "catalog-12.1.5.70961.json", root / "UiMap-12.1.5.70961.csv")

    def original(value: Any, *, text: str, start: int, stop: int) -> dict[str, Any]:
        raw = value.raw_bytes
        decoded = raw.decode("utf-8")
        if (sha256(raw).hexdigest() != value.raw_sha256 or type(start) is not int or type(stop) is not int
                or not 0 <= start < stop <= len(decoded) or decoded[start:stop] != text):
            raise ValueError("Selection map original differs from its retained raw slice")
        return {"source_url": value.source_url, "raw_sha256": value.raw_sha256,
            "json_offset_unit": "decoded UTF-8 characters", "json_start": start, "json_stop": stop,
            "original_json": json.loads(text)}

    maps = {}
    for key, value in sorted(entries.map_resolutions.items()):
        if value.status != "resolved":
            continue
        target = value.target
        if (target is None or value.catalog_build != map_catalog.build
                or value.catalog_sha256 != map_catalog.source_sha256 or target.ui_map_id not in map_catalog.by_id):
            raise ValueError("Selection map proof has another qualified catalog or target")
        row = {"map_resolution": value.model_dump(mode="json", exclude={"coordinate_provenance"}),
            "map_resolution_sha256": digest(value.model_dump(mode="json")),
            "catalog_record": deepcopy(map_catalog.by_id[target.ui_map_id])}
        provenance = value.coordinate_provenance
        if provenance is not None and provenance.get("source_kind") == "retained_wiki_giver_coordinate_clause":
            row["wiki_coordinate_provenance"] = deepcopy(provenance)
            maps[key] = row
            continue
        if provenance is not None:
            kind = provenance.get("source_kind")
            if kind not in {"retained_live_wowhead_npc_mapper", "retained_live_wowhead_quest_start_with_npc_crosscheck"}:
                raise ValueError("Selection map proof has an unrecognized provider qualification")
            start_proof = provenance.get("quest_start")
            variant = provenance.get("offer_variant")
            if variant is not None:
                identifier = variant["external_coordinate_id"]
            elif start_proof is not None:
                identifier = "coordinate-" + digest({"npc_id": provenance["npc_id"],
                    "npc_raw": provenance["raw_sha256"], "quest_id": start_proof["quest_id"],
                    "quest_raw": start_proof["raw_sha256"], "giver": start_proof["npc_name"]})[:24]
            else:
                identifier = "coordinate-" + digest({"npc_id": provenance["npc_id"],
                    "raw": provenance["raw_sha256"]})[:24]
            mapper = sources.coordinate_observation(identifier)
            if (mapper is None or mapper.raw_sha256 != provenance["raw_sha256"]
                    or mapper.source_url != provenance["source_url"] or mapper.npc_id != target.npc_id
                    or mapper.name != provenance["name"] or mapper.json_start != provenance["json_start"]
                    or mapper.json_stop != provenance["json_stop"]
                    or sha256(mapper.mapper_json.encode()).hexdigest() != provenance["json_sha256"]):
                raise ValueError("Selection map provider differs from its exact qualified owner")
            npc_original = original(mapper, text=mapper.mapper_json, start=mapper.json_start, stop=mapper.json_stop)
            locations = npc_original["original_json"]
            matches = [record for record in locations.get(provenance["provider_map_key"], [])
                if record == provenance["raw_record"]]
            if (len(matches) != 1 or matches[0].get("uiMapId") != target.ui_map_id
                    or matches[0].get("uiMapName") != row["catalog_record"]["name"]):
                raise ValueError("Selection map original lacks its exact qualified map identity")
            row["provider_coordinate_id"] = identifier
            row["npc_original"] = npc_original
            row["provider_qualification"] = {name: deepcopy(provenance[name]) for name in (
                "qualification_policy", "page_environment_version", "coordinate_dataset_version",
                "coordinate_dataset_version_basis", "version_interpretation") if name in provenance}
            if start_proof is not None:
                start = sources.quest_start_observation(identifier)
                if (start is None or start.raw_sha256 != start_proof["raw_sha256"]
                        or start.source_url != start_proof["source_url"] or start.quest_id != target.quest_id
                        or start.npc_id != target.npc_id or start.json_start != start_proof["json_start"]
                        or start.json_stop != start_proof["json_stop"]
                        or abs(start.x / 100 - target.x) > 1e-12 or abs(start.y / 100 - target.y) > 1e-12
                        or json.loads(start.start_json) != start_proof["start_record"]):
                    raise ValueError("Selection map Start original differs from its exact qualified owner")
                row["quest_start_original"] = original(start, text=start.start_json,
                    start=start.json_start, stop=start.json_stop)
                row["quest_mapper_original"] = original(start, text=start.mapper_json,
                    start=start.mapper_json_start, stop=start.mapper_json_stop)
        maps[key] = row
    return {"schema_version": "selection_map_proof.v1",
        "maps": maps,
        "catalog_build": map_catalog.build, "catalog_source_sha256": map_catalog.source_sha256,
        "note": "Exact qualified map decisions and their retained originals. Provider area keys are not UiMapIDs; "
            "alternative locations remain visible and no unique spawn or game unlock is implied. "
            "Use this proof to judge your selection question; it does not change an entry, map or source-owner decision."}


def selection_phase(run: Any, basis: GuideBasis, entries: GuideEntries, *, child_guides: Sequence[PageMetadata] = (),
                    phase_name: str = "guide-entry-selection", max_turns: int = 4,
                    retained_selection_questions: Sequence[Question] = (),
                    decision_context_sha256: str | None = None,
                    owner_inputs: Any = None, retained_owner_inputs: Any = None,
                    selection_predecessor: Any = None,
                    selection_reconciliation_scope: Any = None) -> PreparedGuideSelection:
    """One accountable source-free choice over previously qualified subjects."""
    from dataclasses import asdict

    from pipeline.research.guide_delivery import packet_original_records, phase_original_records
    from pipeline.research.guide_owner_inputs import (
        handoff_sources,
        owner_state,
        prepare_selection_continuation,
        selection_predecessor_questions,
        verified_current_owner_inputs,
    )
    from pipeline.research.guide_selection_proposals import (
        SelectionPredecessor,
        selection_source_question_updates,
        validate_selection_source_precedence,
    )

    verified = owner_inputs or verified_current_owner_inputs(run, basis, entries, retained=retained_owner_inputs)
    verified.validate()
    if owner_state(verified.basis) != owner_state(basis) or owner_state(verified.entries) != owner_state(entries):
        raise ValueError("Selection inputs differ from their verified owner state")

    predecessor = selection_predecessor
    if predecessor is None and retained_owner_inputs is not None:
        retained_owner_inputs.validate()
        provenance = retained_owner_inputs.provenance
        if (retained_owner_inputs.selection_proposal is not None and provenance is not None
                and provenance.producers.selection_proposal is not None and provenance.producers.selection is not None):
            predecessor = SelectionPredecessor(proposal=provenance.producers.selection_proposal,
                entries=provenance.producers.entries, selection=provenance.producers.selection)
    prepared = (prepare_selection_continuation(verified, predecessor=predecessor, child_guides=child_guides,
                    **({"selection_reconciliation_scope": selection_reconciliation_scope}
                       if selection_reconciliation_scope is not None else {}))
                if predecessor is not None else None)
    adapter, continuation_context = prepared if prepared is not None else (None, None)
    retained_questions = tuple(Question.model_validate_json(q.model_dump_json()) for q in retained_selection_questions)
    source_updates = {}
    historical_questions = ()
    if predecessor is not None and adapter is None:
        bound_questions = selection_predecessor_questions(verified, predecessor)
        if retained_questions and retained_questions != bound_questions:
            raise ValueError("Selection continuation changed its predecessor question lineage")
        retained_questions = bound_questions
        from pydantic import TypeAdapter

        from pipeline.research.guide_correction_contracts import verify_artifact_binding

        previous_entries = TypeAdapter(GuideEntries).validate_python(
            verify_artifact_binding(predecessor.entries, verified.artifact_roots).value)
        source_updates = selection_source_question_updates(previous_entries.source_questions,
            entries.source_questions, retained_questions)
        historical_questions = tuple(q for q in retained_questions if q.key in source_updates)
        retained_questions = tuple(source_updates.get(q.key, q) for q in retained_questions)
    packet = {"subject": asdict(basis.metadata),
              "depiction_key": entries.source_packet.get("depiction_key"),
              "independent_boundary": basis.boundary.model_dump(mode="json"),
              "candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
              "frozen_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
              "prior_source_questions": [question.model_dump(mode="json") for question in entries.source_questions],
              "prior_question_targets": [{"key": key} for key in sorted({key for question in entries.source_questions
                                                                                for key in question.affected_keys})],
              "prior_source_phase_paths": list(entries.phase_paths),
              "quest_observations": [quest.model_dump(mode="json") for quest in entries.quests],
              "qualified_map_status": {key: {"status": value.status, "gaps": value.gaps}
                                       for key, value in entries.map_resolutions.items()},
              "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
              "child_guides": [asdict(child) for child in child_guides]}
    if entries.map_resolutions:
        packet["qualified_map_proof"] = selection_map_proof_context(entries, sources=run.sources)
    if adapter is None and basis.metadata.kind == "zone":
        packet["landmark_type_catalog"] = list(LANDMARK_TYPE_LABELS)
    from pipeline.research.guide_question_dependencies import accepted_roster_question_assessments

    relevance_assessments = accepted_roster_question_assessments(verified)
    if relevance_assessments:
        packet["qualified_roster_question_relevance"] = [{
            "owner": value.owner_assessment.model_dump(mode="json"),
            "independent": value.independent_assessment.model_dump(mode="json"),
            "retained_truth": "The exact original presence/classification question remains unknown. This source judgment changes only whether its precision is required for the retained actors."}
            for value in relevance_assessments]
    rank_context = pending_selection_rank_context(entries.cast, entries.source_questions)
    if rank_context is not None:
        packet["pending_rank_bookkeeping"] = rank_context
    if adapter is not None:
        selected = SelectionProposal.model_validate(adapter._baseline)
        source_updates = adapter.source_question_updates
        historical_questions = tuple(q for q in selected.questions if q.key in source_updates)
        retained_questions = tuple(source_updates.get(q.key, q) for q in selected.questions if q.key in adapter.editable_questions)
        current_questions = tuple(q for q in entries.source_questions if q.key in adapter.editable_questions)
        packet["prior_source_questions"] = [q.model_dump(mode="json") for q in current_questions]
        packet["locked_selection_choices"] = {"landmarks": selected.model_dump(mode="json")["landmarks"],
            "characters": selected.model_dump(mode="json")["characters"],
            "coverage": [row.model_dump(mode="json") for row in selected.coverage
                         if row.section not in adapter.editable_sections]}
        packet.pop("candidate_inventory")
        packet.pop("frozen_cast")
        context_path = f"editorial/{basis.metadata.id}/{phase_name}-continuation-context.json"
        run.save(context_path, continuation_context)
        packet["selection_continuation"] = {"artifact_path": context_path,
            "artifact_sha256": digest(continuation_context),
            "note": "Protected choices retain their earlier native authority. Submit only the owned question/coverage changes; this reference does not deliver original evidence."}
        required_sources = referenced_evidence(current_questions, retained_questions, basis.boundary,
            [row for row in selected.coverage if row.section in adapter.editable_sections])
        required_sources |= selection_question_map_sources(entries, (*current_questions, *retained_questions),
            page_id=basis.metadata.id)
        if "story_invitations" in adapter.editable_sections:
            required_sources |= referenced_evidence(entries.story_decisions, entries.map_resolutions)
    else:
        # This role owns choices and coverage, not the complete entry research
        # delivery pool. All existing proof dependencies and attached original
        # context are still selected by the ordinary source packet assembler.
        required_sources = referenced_evidence(entries.candidate_inventory or basis.inventory, entries.cast,
            entries.source_questions, retained_questions, basis.boundary, entries.story_decisions,
            entries.map_resolutions)
    packet.update(handoff_sources(verified, {}, required_sources,
        max_chars=run.config.editorial_input_target, max_records=256, library=run.library))
    if retained_questions:
        packet["retained_selection_questions"] = [q.model_dump(mode="json") for q in retained_questions]
        packet["decision_context_sha256"] = decision_context_sha256
        packet["prior_question_targets"] = [{"key": key} for key in sorted({key
            for question in (*entries.source_questions, *retained_questions) for key in question.affected_keys})]
    if source_updates:
        packet["latest_source_question_assessments"] = [q.model_dump(mode="json") for q in source_updates.values()]
        packet["historical_selection_questions"] = [q.model_dump(mode="json") for q in historical_questions]

    if set(packet_original_records(packet)) - verified.authorized_original_ids:
        raise ValueError("Selection packet contains originals without earlier owner authority")

    def assemble_rank_metadata(value: Any) -> SelectionProposal:
        proposal = SelectionProposal.model_validate(value.model_dump(mode="json"))
        pending = pending_selection_rank_obligations(entries.cast, proposal.questions)
        for row in proposal.coverage:
            if row.section == "characters":
                if row.provisional_obligations:
                    validate_pending_selection_rank_obligations(row.provisional_obligations,
                        cast=entries.cast, questions=proposal.questions, require_current_rows=True)
                row.provisional_obligations = deepcopy(pending)
        return proposal

    def validate(value: Any, ids: set[str]) -> None:
        # phase() separately proves all cited IDs were actually in this packet.
        assembled = assemble_rank_metadata(value)
        if adapter is None:
            validate_new_landmark_labels(assembled.landmarks)
        validate_question_continuity(assembled.questions, retained_questions)
        validate_question_continuity(assembled.questions, historical_questions)
        validate_selection_source_precedence(assembled.questions, source_updates)
        finalize_selection(assembled, basis=basis, entries=entries,
            library=run.library, child_guides=child_guides)

    remaining = int(run.remaining_before_phase(f"{basis.metadata.id}-research", f"{basis.metadata.id}-{phase_name}"))
    completed = (run.directory / f"editorial/{basis.metadata.id}/{phase_name}.json").exists()
    remaining = max(1, remaining) if completed else remaining - 2  # Chapter planning still needs its own scope.
    if remaining < 1:
        raise ValueError("Shared research allowance cannot cover entry selection and the reserved chapter plan")
    audit_path = f"editorial/{basis.metadata.id}/{phase_name}-metadata-audit.json"
    packet, audit = selection_packet_projection(packet, audit_path=audit_path, decision_views=True)
    run.save(audit_path, audit)
    phase = run.phase(basis.metadata.id, phase_name, f"{basis.metadata.id}-research", SelectionProposal,
        SELECTION_INSTRUCTION, packet, terminal="submit_guide_selection", max_turns=min(max_turns, remaining),
        source_tools=False, semantic_validator=validate,
        **({"proposal_adapter": adapter} if adapter is not None else {}))
    proposal = assemble_rank_metadata(phase.payload)
    if adapter is None:
        validate_new_landmark_labels(proposal.landmarks)
    current_originals = phase_original_records(phase)
    if adapter is None:
        _evidence(run.library, referenced_evidence(proposal), set(current_originals))
    validate_question_continuity(proposal.questions, retained_questions)
    phase_path = phase.artifact_path
    if any(row.provisional_obligations for row in proposal.coverage):
        # Keep the native producer immutable; save the actual host proposal as
        # a separate selected artifact with explicit producer/payload hashes.
        phase_path = f"editorial/{basis.metadata.id}/{phase_name}-host-proposal.json"
        run.save(phase_path, {"schema_version": "host_rank_selection_proposal.v1",
            "producer_phase": phase.artifact_path,
            "producer_payload_sha256": digest(phase.payload.model_dump(mode="json")),
            "payload": proposal.model_dump(mode="json"),
            "payload_sha256": digest(proposal.model_dump(mode="json"))})
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=run.library, child_guides=child_guides)
    originals = handoff_sources(verified, current_originals,
        referenced_evidence(proposal, entries.candidate_inventory or basis.inventory,
            basis.brief, basis.boundary, entries.cast, entries.story_decisions,
            entries.map_resolutions, entries.source_questions)
            | set(entries.source_packet.get("child_type_evidence_ids", [])),
        max_chars=run.config.editorial_input_target, max_records=256, library=run.library)
    run.save(f"editorial/{basis.metadata.id}/guide-selection.json", selection.model_dump(mode="json"))
    selected_inputs = verified_current_owner_inputs(run, basis, entries, selection=selection,
        selection_proposal=proposal, selection_phase_path=phase_path, retained=verified)
    return PreparedGuideSelection(selection, proposal, originals, frozenset(current_originals), phase_path, selected_inputs)


def character_metadata_proofs(selection: GuideSelection, entries: GuideEntries) -> list[CharacterFieldProof]:
    """Bind frozen canonical wiki links; authored name/description proofs come later."""
    if entries.cast is None:
        return []
    actors = {actor.id: actor for actor in entries.cast.actors}
    proofs = []
    for character in selection.characters:
        if character.id not in actors:
            raise ValueError("Character metadata has no frozen cast identity")
        ids = [proof.evidence_id for proof in actors[character.id].source_evidence]
        for view, portrait in (("default", character.default_identity), ("revealed", character.revealed_identity)):
            if portrait is not None and portrait.wiki_url is not None:
                proofs.append(CharacterFieldProof.model_validate(dict(character_id=character.id,
                    field_path=f"/{view}/wiki_url", evidence_ids=ids)))
    return proofs


def resolve_child_metadata(child_guides: Sequence[PageMetadata], *, entries: GuideEntries,
                           library: Any) -> ChildMetadataResolution:
    """Resolve a missing navigation icon from already-read exact-child proof.

    No source is fetched. A literal Infobox/type may establish the classification;
    a current candidate may also supply its explicit, original-backed metadata.
    Physical place labels such as Academy never imply Dungeon. Existing known
    kinds are preserved, while contradictory or absent proof remains a gap.
    """
    offered = set(entries.offered_evidence_ids)
    inventory = entries.candidate_inventory
    proof_ids: set[str] = set()
    gaps: list[str] = []
    children = []

    def kinds(value: str) -> set[str]:
        text = str(mwparserfromhell.parse(value).strip_code()).casefold()
        if re.search(r"\b(?:not|formerly|former|previously|removed)\b", text):
            return set()  # Mixed/negative classifications need an explicit source judgment.
        return set(re.findall(r"\b(?:dungeon|raid)\b", text))

    def scope_labels(record: dict[str, Any]) -> list[str]:
        labels = [*record.get("headings", []), *record.get("phase", [])]
        labels.extend(span["text"] for span in record.get("context_spans", [])
                      if span.get("kind") in {"edition", "tab", "quest_phase", "notice"})
        # Older delivered records predate the reader's parent-context metadata.
        # Use exact original coordinates only to conservatively recover labels;
        # absent parent_context_status still cannot establish an automatic lead.
        if record.get("field_id") and "parent_context_status" not in record:
            capture = library._captures[record["document_id"]]
            field = next((item for item in capture.fields if item.id == record["field_id"]), None)
            headings = {item.id: item for item in capture.headings}
            for block in capture.blocks:
                contains = field is not None and any(
                    (origin.raw_sha256, origin.locator_kind, origin.locator)
                    == (parent.raw_sha256, parent.locator_kind, parent.locator)
                    and origin.start is not None and parent.start is not None
                    and parent.start <= origin.start <= origin.stop <= parent.stop
                    for origin in field.origins for parent in block.origins
                )
                if contains:
                    heading = block.section_id
                    while heading is not None:
                        labels.append(headings[heading].text)
                        heading = headings[heading].parent_id
        return labels

    def historical(record: dict[str, Any]) -> bool:
        return any(re.search(r"\b(?:former|original|classic|legacy|historical|removed|previous)\b", label, re.I)
                   for label in scope_labels(record))

    def literal_types(record: dict[str, Any], *, qualified: bool = False) -> set[str]:
        labels = scope_labels(record)
        if historical(record) or labels and not qualified:
            return set()
        if (record.get("field_id") is not None and not qualified
                and record.get("parent_context_status") != "resolved"):
            return set()  # Missing/ambiguous parent scope cannot establish an unqualified lead field.
        if (record.get("field_name", "").strip().casefold() == "type"
                and "infobox" in record.get("field_group", "").casefold()):
            full = library._field_units[record["document_id"]].get(record.get("field_id"), {})
            if record.get("start") != 0 or record.get("end") != len(full.get("text", "")):
                return set()
            return kinds(record["text"])
        found: set[str] = set()
        if record.get("field_id") is None:
            for template in mwparserfromhell.parse(record["text"]).filter_templates():
                if str(template.name).strip().casefold() in {"infobox instance", "infobox dungeon", "infobox raid"}:
                    for parameter in template.params:
                        if str(parameter.name).strip().casefold() == "type":
                            found |= kinds(str(parameter.value))
        return found

    for child in child_guides:
        if child.kind != "instance":
            raise ValueError("Child navigation metadata requires instance guides")
        child_key = _url(child.wiki_url)[0]

        def matches_child_url(url: str) -> bool:
            try:
                return _url(url)[0] == child_key
            except ValueError:
                return False

        observed: dict[str, set[str]] = {}
        for eid in offered:
            row = library.record(eid)
            header = library.documents[row["document_id"]]
            if not matches_child_url(header["url"]):
                continue
            values = literal_types(row)
            if values:
                _evidence(library, [eid], offered)
                for value in values:
                    observed.setdefault(value, set()).add(eid)
        for candidate in inventory.candidates if inventory is not None else ():
            proposal = candidate.proposal
            if (proposal.kind != "instance" or proposal.scope.applicability != "current"
                    or proposal.scope.depiction_key != (inventory.depiction_key if inventory is not None else None)
                    or candidate.observed_wiki_url is None or _url(candidate.observed_wiki_url)[0] != child_key):
                continue
            for metadata in proposal.metadata:
                if metadata.field.replace("-", "_") not in {"instance_type", "instance_kind"}:
                    continue
                value = metadata.value.strip().casefold()
                support = [*proposal.identity_evidence_ids, *proposal.scope.evidence_ids, *metadata.evidence_ids]
                if value not in {"dungeon", "raid"} or not metadata.evidence_ids or set(support) - offered:
                    gaps.append("Child candidate type lacks offered identity/scope/classification proof: " + child.id)
                    continue
                _evidence(library, support, offered)
                supported = set()
                for eid in metadata.evidence_ids:
                    row = library.record(eid)
                    header = library.documents[row["document_id"]]
                    owns_article = matches_child_url(header["url"])
                    names_child = _contains(row["text"], proposal.observed_name) and any(
                        matches_child_url(link["url"]) for link in _links_in_excerpt(library, row)
                    )
                    if historical(row):
                        continue
                    if value in literal_types(row, qualified=True) and owns_article:
                        supported.add(eid)
                    elif row.get("field_id") is None and (owns_article or names_child) and kinds(row["text"]) == {value}:
                        supported.add(eid)
                if not supported:
                    gaps.append("Child candidate type is not established by its original classification: " + child.id)
                else:
                    observed.setdefault(value, set()).update(supported)
        if len(observed) > 1:
            gaps.append("Child instance type conflicts across offered original classifications: " + child.id)
        elif observed:
            value = next(iter(observed))
            proof_ids.update(observed[value])
            if child.instance_type is None:
                child = replace(child, instance_type=cast(Literal["dungeon", "raid"], value))
            elif child.instance_type != value:
                gaps.append("Known child instance type conflicts with offered original classification: " + child.id)
        if child.instance_type is None:
            gaps.append("Child guide has no source-qualified instance type: " + child.id)
        children.append(child)
    from pipeline.research.stage import _offered

    previous_ids = _offered(entries.source_packet)[0]
    packet = {**entries.source_packet, **select_guide_sources(library, offered_evidence_ids=offered,
        required_evidence_ids=previous_ids | proof_ids,
        max_chars=entries.source_packet.get("source_selection", {}).get("source_max_chars", 40000), max_records=1024),
        "child_type_evidence_ids": sorted(proof_ids)}
    updated = replace(entries, source_packet=packet, gaps=tuple(dict.fromkeys([*entries.gaps, *gaps])))
    return ChildMetadataResolution(tuple(children), updated, frozenset(proof_ids), tuple(dict.fromkeys(gaps)))
