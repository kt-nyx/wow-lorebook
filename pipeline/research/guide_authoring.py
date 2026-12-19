"""Whole-guide planning, immutable card structure and host-compiled lore links.

Research chooses and verifies the subjects before writing. The writer explains
them in connected prose; it cannot change a destination, relationship or roster.
Only the host turns delivered evidence IDs into pointers and exact final phrases
into link segments. Structural readiness here is not source-editor approval.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.addon.guide_v2 import validate_guide
from pipeline.contracts.guide_v2 import (
    ID,
    SHA256,
    CharacterDisclosure,
    CharacterEntry,
    GuidePlan,
    ImageReference,
    InitialRoles,
    InstanceGuideV2,
    Landmark,
    MapTarget,
    PageID,
    PlannedChapter,
    PlannedIntroduction,
    RichText,
    StoryInvitation,
    WikiURL,
    ZoneGuideV2,
)
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_inventory import _links_in_excerpt
from pipeline.research.guide_prompts import POLICY
from pipeline.research.guide_question_dependencies import (
    AcceptedQuestionAssessment,
    OwnerQuestionRef,
    PlanQuestionDependency,
    QuestionIdentity,
    resolve_plan_question_dependencies,
)
from pipeline.research.guide_source_fidelity import SOURCE_FIDELITY_POLICY
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.runtime import digest
from pipeline.research.wire import expand_source_records

if TYPE_CHECKING:
    from pipeline.research.guide_public_selection import EffectivePublicObligations

Mode = Literal["complete_guide", "core_prose_diagnostic"]
Page = ZoneGuideV2 | InstanceGuideV2

PLAN_INSTRUCTION = """Plan a coherent whole guide before writing. Use the host's
immutable selected entries and established opening/frame; do not select a smaller
cast or replace an entry with a prose mention. Explain the main causal story in
meaningful ordered chapters, with readable purposes, developments, concise first
introductions and transitions. Each history stands alone for a newcomer who has
not read its summary or wiki links. Cover the host's required_chapter_account_keys
in History. Preserve other essential whole-guide meanings for their suitable
sections; do not force current-only or identity-only accounts into chapters.
Plan the shortest sufficient account of each major development. Research can be
comprehensive without the History becoming comprehensive. Plan the minimum
public explanation in each required or selected account's purpose and independently retained safe meaning;
its full premise is supporting research, not a development checklist. Include an
optional example only when its contribution to the chapter's explanation is clear;
a true illustration of continuity or activity alone need not become History.
Decide the story's emphasis here, before writing: the development that most
changed this place needs clear narrative weight, with lesser biographies,
organizational origins and local tasks subordinate to that explanation. Do not
let a source-rich side episode obscure a decisive regional or institutional turn.
A development list is an explanatory outline, not a requirement to expand every
available detail. Prefer a direct motive/action/consequence to a chain of minor
events. Do not introduce an incidental subject merely to create another
introduction, biography or transition. Keep any extra detail only when removing
it would make the main account materially harder to understand.
When history_experiment is supplied, use its current overall History length as
the soft reference; do not halve it again. Apply its additional History guidance;
the in-world voice is the permanent default. This editorial assignment supplies no factual authority and
cannot override original evidence, the checked opening, selection or editing scope.
Use developments to connect consequential changes, not merely list successive
roles or events. Allocate concise sourced introductions and causal bridges where
the reader needs them, including meaningful consequences for places and people.
Introduce a needed change of identity or role before later events depend on it;
do not postpone that explanation until after using the changed identity.
Select the essential explanatory connections for the chapter, rather than a
compressed inventory of supporting biography or intermediate actions. A personal
story can be central: retain what explains this place's defining account, and
leave optional details in the research instead of making them new narrative hooks.
Leave routine referral and prerequisite proof in research, rather than planning
it as history merely because it established access or the opening.
summary_field_assignment gives the host's purpose and placement for the page's
summary field, not source evidence. Essential present-only accounts may belong
in Characters or Currently; they do not automatically require an instance Overview
paragraph. Preserve their necessary meaning in the appropriate section.
planner_metadata_audit retains host bookkeeping and the writer's link catalog;
it grants no source evidence. Plan from the supplied originals, selected entries
and required account keys; link compilation belongs to the later writer stage.
Honor explicit publication_scope decisions and their exclusion constraints. The retained research question and essential omission
remain factually unanswered audit records, not an instruction to fill excluded precision. Preserve the supported essential explanation
identified by the independent boundary; narrowing a precise assertion does not authorize dropping the story.
independent_cast.pending_rank_coverage permits provisional writing only: the qualified mapped actor is represented even though its
private encounter rank remains unknown. Preserve every frozen character. Keep the original questions and pending records private;
do not plan rank or numeric-identifier explanations, invent a rank, or add a missing-lore gap solely for that marked rank question.
Independent source qualification is still required before publication. No other cast, membership, identity, presence, relationship or
disclosure uncertainty is covered by this provisional writing permission.
When provisional_rank_drafting is supplied, retain its exact rank-question references in question_dependencies unchanged.
Their unresolved state awaits independent page-bound review, not another source_gap_request or invented encounter-rank answer.
Bring the past account close enough to the supported local opening to explain
the present, without planning current-status chapters. A brief final bridge can
name the resulting tensions without resolving them; Currently owns their broad
present condition. Do not invent a conflict or prescribe a particular ending.
Avoid incidental task quantities or a list of things visitors must do. Plan
focused thematic chapter purposes so the writer can give them title-case titles;
do not use questions or mechanically mirror wiki headings.
Cite delivered original evidence IDs, never invent source pointers. Keep missing
essential explanation as an explicit unresolved question; do not delete that
part of the story to claim completion. The host owns card identities and hashes.
unresolved_questions contains only unresolved issues that block the required
proposed guide. Every item makes the plan incomplete, even if its wording calls
it private or nonblocking. Keep nonblocking research questions, optional unused
precision and private audit notes in the existing qualified source owner; do not
copy them into plan blockers. Honor their existing publication exclusions without
inventing an answer or dropping an essential explanation. Return an empty list
when the required proposed guide has no unresolved blockers.
""" + "\n" + SOURCE_FIDELITY_POLICY

WRITE_INSTRUCTION = """Write the entire page against the frozen guide plan and
selection. Preserve planned chapter IDs/order and all structural card values.
When allowed_prose_fields and prior_manuscript are supplied, revise only those
exact authored fields. Preserve every other text and its field_evidence binding,
and retain the prior card/chapter order. All reviewers' mapped corrections are
included in that allowance; a correction outside it is context, not permission
to rewrite another field. Return the complete page, with normal evidence and
lore-link proposals; strict link compilation and full review still apply.
When structural_correction is supplied, return the same complete AuthorDraftPayload.
Its edits identify authorized cards by collection and stable card_id. Added cards
need all their normal prose/proof; removed cards alone may disappear. For updated
cards, only listed allowed_authored_suffixes may change. Preserve every other
text, source binding, link intention and writer gap by stable chapter/card identity.
Keep every retained chapter/card in its prior relative order. An insertion can
move array indices: all final field_evidence and link/gap paths must name the
actual final indices of those same identities. Do not rewrite History, other cards
or the page introduction to accommodate an entry correction. Prior manuscript and
metadata are retained work, not permission to import unoffered new facts.
approved_lore_targets is a column table: each rows item has the values named by
columns, in that order. Its evidence_ids establish observed names at exact link
destinations, not the surrounding lore claims. Ground those claims in the supplied
original source text. writer_metadata_audit retains the full host link catalog.
Review feedback identifies a problem, not new factual evidence or permission to
reveal a discovery. When originals do not establish a safe answer, preserve their
uncertainty rather than inventing motives or previewing a later interaction.
When revising, preserve established source-backed conditions and attributed warnings unless the originals require correcting their
truth, timing or disclosure. An intentional opening mystery or attributed fear does not require an invented answer or mechanism.
An allowed field grants editing scope, not permission to drop its required meaning. Reader advice to remove a truthful in-world
prior-action condition as routine referral bookkeeping conflicts with the qualified access record: reject that direction and retain
the necessary condition concisely. Do not replace it with a generic invitation that silently loses the warning. Review feedback is
not evidence that a required condition became optional, and excitement or smoother prose does not waive it.
Prefer the smallest explanatory clause or transition that restores essential understanding, rather than an incidental task or fight recap.
A publication_scope decision withholds only its specified precision; it supplies no factual answer. Honor its linked exclusion
constraints while explaining the retained supported account. Do not turn research uncertainty into an in-world claim that inhabitants
or historians are uncertain, and do not print question/cutoff metadata. Original questions and omissions remain private audit records.
When independent_cast.pending_rank_coverage is supplied, preserve its mapped character and write only supported identity and local
purpose. The marked rank question remains unanswered and private; do not supply a Boss/mini-boss classification, numeric identifiers,
or an in-world claim about uncertainty. Do not create a missing-prose gap solely because this marked private rank is unresolved.
This permits a provisional manuscript, not publication approval; independent source qualification remains required. All other genuine
cast, membership, identity, presence, relationship and disclosure gaps retain their normal obligations.
History is the main explanatory story: introduce unfamiliar names/concepts when
they first matter, explain causes and connections, and avoid biography detours.
Choose fewer supporting details before shortening sentences. Preserve a small
number of clear, connected sentences rather than compressing every earlier name
into a dense catalogue. An essential account key requires its useful meaning,
not all the incidental particulars in its research notes or chapter outline.
Do not restate a chapter's premise or finish with a moral that merely repeats
what its events already show. Keep transitions brief and substantive.
When history_style_revision.guidance is supplied, honor its explicit History
length reference and soft targets. Halve a prior length only when the guidance
explicitly requests that; a current-length target must not be halved again.
The targets are preferences, never
permission to truncate, invent facts, hide a missing cause, strip necessary
introductions or alter other sections. Essential explanations take priority;
cut lower-value subjects and repeated framing to make room for them.
When history_experiment is supplied, keep its supplied current overall History
length approximately unchanged; do not halve it again. Apply its clarity and
additional History guidance within the authorized fields. The in-world voice is
the permanent default for all public prose. This is editorial guidance,
never factual authority or permission to change the authorized editing scope,
frozen structure, checked opening or source-backed meaning.
Briefly identify pivotal new names by who they are and their local role. Avoiding
biography detours does not excuse an unexplained change that drives the story.
When an important identity or role changes, name the resulting identity or role
and explain its needed source-backed connection. Describing the event alone must
not leave the new identity for the reader to infer.
Do not replace a missing invitation with referral or access procedure in History.
History primarily explains past causes and developments, with only a short
closing bridge into the present where useful. It must not become a second
Currently section through detailed present conditions or ongoing investigations.
Currently is a few sentences of broad regional orientation, not a second history
or a list of every local conflict. An instance Overview explains what the place
is, its origins and defining lore; it is not merely a present-status report.
At a glance and cards are concise, but no global word cap may truncate the story
or cast. At a glance uses one or two natural sentences to convey what this place
is like to someone never there. Choose supported details that create a coherent
overall impression, without requiring a feature list or an appended landmark.
Necessary lore can contribute to that impression. Landmarks have brief meaningful blurbs; story
invitations express the appeal and safe opening stakes of their major story in
an appropriate in-world voice, while preserving necessary access qualifications.
Characters convey supported personality, identity and local stakes, not a fact
list, mechanics, future turns or full biography. Preserve openly stated motives
even when an identity is enigmatic; do not invent unexplained aspirations.
For a significant person whose choices drive the story, use the supplied concise
prior context that makes that purpose understandable. A job or hunt alone may
not explain the choice. Functional roles need no invented personal biography.
Describe inhabitants' purposes directly, rather than anticipating when the
reader will meet them or reciting incidental task quantities.
Known ordinary portraits are identical under both disclosure settings. Revealed portraits
reveal protected identity/presence only, never later allegiance or fate.
Write plain final strings: leave RichText.segments and page.references empty.
Supply evidence IDs for each authored string field, using exact JSON-pointer
leaves such as /history_sections/0/body/text. Propose lore links separately by
field_path, exact final phrase and approved target_id; never propose byte/character
offsets or fabricate URLs. History links belong at first explanatory mentions
across its chapters; each standalone card is an independent context. The host
attaches a label-specific original witness for each proposed link.
context_evidence_ids is optional; any supplied IDs must be offered originals.
Do not infer that similarly named or differently
capitalized URLs are equivalent. Ambiguous same-name references require this
original canonical context evidence. Record real
writer gaps outside the prose. Diagnostic mode is explicitly not a complete
guide and cannot substitute for missing card research.
The packet lists required field_evidence paths and optional populated frozen
wiki_url paths separately. Frozen URL proof is optional and never substitutes
for authored text proof. Listed card indices follow selection order only; you
may reorder cards, but evidence paths must use their actual final page indices.
"""


WRITER_CONTEXT_INSTRUCTION = """
The writer_context contains the exact selected subjects' meanings and current obligations.
It is derived guidance, not original evidence. summary_field_assignment states the host's
summary-field purpose; apply it when placing supported plan material. It cannot change
frozen field permissions, required accounts/cards or source and disclosure obligations.
Preserve selected significance, local relationships,
initial access/meeting conditions, faction and disclosure distinctions, and genuine uncertainty.
pending_rank_coverage permits a provisional mapped actor without asserting an unknown rank;
keep that private uncertainty out of published prose. Upstream qualification archives remain with
the host; do not redo selection, grouping, map qualification or completeness decisions.
"""


class LandmarkSpec(EditorialModel):
    id: ID
    name: Text
    place_type: str
    type_label: Text
    wiki_url: WikiURL | None
    image: ImageReference | None
    instance_kind: Literal["dungeon", "raid"] | None
    target_guide_id: str | None


class StorySpec(EditorialModel):
    id: ID
    story_family_id: ID
    entry_variant_id: ID
    faction: Literal["alliance", "horde", "shared"]
    entry_ref: ID
    map_target: MapTarget
    giver_name: Text | None
    wiki_url: WikiURL | None


class PortraitSpec(EditorialModel):
    name: Text
    wiki_url: WikiURL | None
    image: ImageReference | None
    approved_names: list[Text] = Field(default_factory=list)


class CharacterSpec(EditorialModel):
    id: ID
    audience: Literal["alliance", "horde", "shared"]
    initial_roles: InitialRoles
    disclosure: CharacterDisclosure
    default_identity: PortraitSpec | None
    revealed_identity: PortraitSpec


class GuideSelection(EditorialModel):
    """Host-selected structure. Unknown inventory cannot certify an empty list."""

    page_id: PageID
    name: Text
    wiki_url: WikiURL
    parent_zone_id: str | None
    landmarks: list[LandmarkSpec]
    story_invitations: list[StorySpec]
    characters: list[CharacterSpec]
    inventory_complete: bool
    inventory_gaps: list[Text]

    @model_validator(mode="after")
    def page_kind_and_keys(self) -> Self:
        is_zone = self.page_id.startswith("zone-")
        if is_zone and (self.characters or self.parent_zone_id is not None):
            raise ValueError("Zone selection cannot contain Characters or parent navigation")
        if not is_zone and (
            self.landmarks or self.story_invitations or self.parent_zone_id is None
        ):
            raise ValueError(
                "Instance selection requires parent navigation and instance sections only"
            )
        for items in (self.landmarks, self.story_invitations, self.characters):
            if len({item.id for item in items}) != len(items):
                raise ValueError("Duplicate selected entry ID")
        if len({item.entry_variant_id for item in self.story_invitations}) != len(
            self.story_invitations
        ):
            raise ValueError("Duplicate selected story entry variant")
        return self


def _landmark_spec(item: Landmark) -> LandmarkSpec:
    return LandmarkSpec.model_validate(item.model_dump(mode="json", exclude={"summary"}))


def _story_spec(item: StoryInvitation) -> StorySpec:
    return StorySpec.model_validate(
        item.model_dump(mode="json", exclude={"title", "call_to_action"})
    )


def _character_spec(item: CharacterEntry) -> CharacterSpec:
    return CharacterSpec(
        id=item.id,
        audience=item.audience,
        initial_roles=item.initial_roles,
        disclosure=item.disclosure,
        default_identity=PortraitSpec.model_validate(
            item.default.model_dump(mode="json", exclude={"description"})
        )
        if item.default
        else None,
        revealed_identity=PortraitSpec.model_validate(
            item.revealed.model_dump(mode="json", exclude={"description"})
        ),
    )


def selection_from_page(
    page: Page, *, inventory_complete: bool = False, inventory_gaps: list[str] | None = None
) -> GuideSelection:
    """Extract structure from independently prepared entries, discarding prose."""
    page = validate_guide(page)
    return GuideSelection(
        page_id=page.zone_id if isinstance(page, ZoneGuideV2) else page.instance_id,
        name=page.name,
        wiki_url=page.wiki_url,
        parent_zone_id=page.parent_zone_id if isinstance(page, InstanceGuideV2) else None,
        landmarks=[_landmark_spec(item) for item in page.landmarks]
        if isinstance(page, ZoneGuideV2)
        else [],
        story_invitations=[_story_spec(item) for item in page.story_invitations]
        if isinstance(page, ZoneGuideV2)
        else [],
        characters=[_character_spec(item) for item in page.characters]
        if isinstance(page, InstanceGuideV2)
        else [],
        inventory_complete=inventory_complete,
        inventory_gaps=inventory_gaps or [],
    )


class ChapterProposal(EditorialModel):
    id: ID
    purpose: Text
    developments: Annotated[list[Text], Field(min_length=1)]
    introductions: list[PlannedIntroduction]
    transition_to_next: Text | None
    account_keys: list[Text]
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class PlanProposal(EditorialModel):
    main_story: Text
    chapters: Annotated[list[ChapterProposal], Field(min_length=1)]
    unresolved_questions: list[Text] = Field(
        description=(
            "Only unresolved issues blocking the required proposed guide. Every item "
            "makes the plan incomplete. Nonblocking research questions, private audit "
            "notes and optional unused precision remain in the qualified source owner, "
            "not this list. Do not omit an essential explanation to claim completion. "
            "Use an empty list when no required-guide blockers remain."
        )
    )
    single_chapter_justification: Text | None = None
    single_chapter_evidence_ids: list[Text] = Field(default_factory=list)


class PlanSourceGapRequest(EditorialModel):
    """A new essential source request; never an already accepted owner question."""

    key: Text
    requested_owner: Literal["basis", "entries"]
    question: Text
    affected_keys: list[Text] = Field(min_length=1)
    evidence_ids: list[Text]
    next_source_or_null: Text | None
    reason: Text


class PlanProposalV2(EditorialModel):
    """New plans link source unknowns by immutable owner/key/revision."""

    schema_version: Literal["guide_plan_proposal.v2"] = "guide_plan_proposal.v2"
    main_story: Text
    chapters: Annotated[list[ChapterProposal], Field(min_length=1)]
    question_dependencies: list[PlanQuestionDependency] = Field(description=(
        "Exact supplied owner question references and their dependent meanings/entries. "
        "Do not copy questions as free text, invent a new owner/key, or list optional unused precision. "
        "Each remaining material owner question must remain linked; only a qualified source disposition clears it."))
    source_gap_requests: list[PlanSourceGapRequest] = Field(default_factory=list, description=(
        "New essential source questions discovered while planning, not already present in the exact owner catalog. "
        "These requests remain blocking pending source-owner work; they grant no question identity or factual answer. "
        "Leave optional unused precision out of this list."))


class PreparedGuidePlan(EditorialModel):
    mode: Mode
    plan: GuidePlan
    plan_sha256: SHA256
    selection_sha256: SHA256
    gaps: list[Text]
    single_chapter_justification: Text | None = None
    single_chapter_sources: list[SourcePointer] = Field(default_factory=list)


class PreparedGuidePlanV2(PreparedGuidePlan):
    schema_version: Literal["prepared_guide_plan.v2"] = "prepared_guide_plan.v2"
    effective_public_selection_sha256: SHA256
    question_dependencies: list[PlanQuestionDependency]
    remaining_question_dependencies: list[PlanQuestionDependency]
    source_gap_requests: list[PlanSourceGapRequest] = Field(default_factory=list)


def decode_plan_proposal(value: Mapping[str, Any] | PlanProposal | PlanProposalV2) -> PlanProposal | PlanProposalV2:
    raw = value.model_dump(mode="json") if isinstance(value, EditorialModel) else dict(value)
    version = raw.get("schema_version")
    if version == "guide_plan_proposal.v2":
        return PlanProposalV2.model_validate_json(json.dumps(raw))
    if version is not None:
        raise ValueError("Unsupported plan proposal version")
    return PlanProposal.model_validate(raw)


def decode_prepared_guide_plan(value: Mapping[str, Any] | PreparedGuidePlan) -> PreparedGuidePlan:
    raw = value.model_dump(mode="json") if isinstance(value, EditorialModel) else dict(value)
    version = raw.get("schema_version")
    if version == "prepared_guide_plan.v2":
        return PreparedGuidePlanV2.model_validate_json(json.dumps(raw))
    if version is not None:
        raise ValueError("Unsupported prepared guide plan version")
    return PreparedGuidePlan.model_validate(raw)


def owner_question_maps(basis: Any, owner: Any) -> tuple[dict[QuestionIdentity, Question], dict[QuestionIdentity, Question]]:
    """Keep origin questions separate from their accepted current dispositions."""
    owner.validate()
    origins: dict[QuestionIdentity, Question] = {}
    current: dict[QuestionIdentity, Question] = {}
    for question in owner.basis.research.brief.open_questions:
        identity = (owner.basis.research.question_phase(question.key), question.key)
        origins[identity] = question.model_copy(deep=True)
    for question in basis.brief.open_questions:
        identity = (basis.research.question_phase(question.key), question.key)
        current[identity] = question.model_copy(deep=True)
        origins.setdefault(identity, question.model_copy(deep=True))
    for question in owner.entries.source_questions:
        identity = ("entries", question.key)
        origins.setdefault(identity, question.model_copy(deep=True))
        # The current authoring brief may already contain the lawful final
        # disposition of this old entry question; never overwrite it with audit.
        current.setdefault(identity, question.model_copy(deep=True))
    from pipeline.research.guide_models import validate_question_continuity

    for question in owner.selection_proposal.questions if owner.selection_proposal else []:
        matches = [identity for identity in origins if identity[1] == question.key]
        if len(matches) > 1:
            raise ValueError("Ambiguous original owner for a final question disposition")
        identity = matches[0] if matches else ("selection", question.key)
        if matches:
            validate_question_continuity([question], [origins[identity]])
        origins.setdefault(identity, question.model_copy(deep=True))
        current[identity] = question.model_copy(deep=True)
    # A passed independent boundary cannot contain an unresolved material
    # question. Any remaining boundary issue still lives in effective.blockers;
    # do not relabel its owner or discard it to fit this planning reference type.
    return origins, current


def planning_question_packet(questions: Mapping[QuestionIdentity, Question], *,
        origin_questions: Mapping[QuestionIdentity, Question] | None = None) -> list[dict[str, Any]]:
    origins = questions if origin_questions is None else origin_questions
    return [{"question_ref": OwnerQuestionRef(owner=identity[0], key=identity[1],
                question_sha256=digest(origins[identity].model_dump(mode="json"))).model_dump(mode="json"),
            "original_question": origins[identity].model_dump(mode="json"),
            "current_question": question.model_dump(mode="json"), "dependent_keys": list(question.affected_keys)}
        for identity, question in sorted(questions.items())]


def _evidence(
    library: SourceLibrary, ids: Collection[str], offered: Collection[str]
) -> list[SourcePointer]:
    if set(ids) - set(offered):
        raise ValueError("Authoring evidence was not delivered to this role")
    pointers = []
    for eid in dict.fromkeys(ids):
        record = library.record(eid)
        pointer = library.pointer_for(eid)
        if (
            pointer is None
            or record.get("pointer_status") != "resolved"
            or record.get("source_provenance") == "legacy_derived_parser_observation"
            or library.resolve(pointer, document_id=record["document_id"])["text"] != record["text"]
        ):
            raise ValueError("Authoring requires exact original source evidence")
        pointers.append(pointer)
    return pointers


def finalize_guide_plan(
    proposal: PlanProposal | PlanProposalV2,
    *,
    selection: GuideSelection,
    depiction_key: str,
    library: SourceLibrary,
    offered_evidence_ids: Collection[str],
    required_account_keys: Collection[str],
    allowed_account_keys: Collection[str],
    mode: Mode = "complete_guide",
    effective_public_obligations: EffectivePublicObligations | None = None,
    origin_questions: Mapping[QuestionIdentity, Question] | None = None,
    current_questions: Mapping[QuestionIdentity, Question] | None = None,
    accepted_question_assessments: Sequence[AcceptedQuestionAssessment] = (),
    owner_inputs: Any = None,
    rank_drafting_context: Mapping[str, Any] | None = None,
    rank_requirement_effects: Any = None,
) -> PreparedGuidePlan:
    """Freeze mandatory entries and convert only real evidence IDs to pointers."""
    proposal = decode_plan_proposal(proposal)
    selection = GuideSelection.model_validate(selection.model_dump(mode="json"))
    quality = isinstance(proposal, PlanProposalV2)
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    if rank_requirement_effects is not None:
        from pipeline.research.guide_selection_corrections import QualifiedRankRequirements

        if not isinstance(rank_requirement_effects, QualifiedRankRequirements):
            raise ValueError("Rank plan effect requires qualified component authority")
        rank_requirement_effects.validate_plan(proposal, selection)
    rank_drafting = None
    if rank_drafting_context is not None:
        rank_drafting = provisional_rank_drafting(owner_inputs, selection)
        if rank_drafting is None or dict(rank_drafting_context) != rank_drafting.packet():
            raise ValueError("Plan provisional rank context differs from its exact verified selected owner")
    remaining: tuple[PlanQuestionDependency, ...] = ()
    if quality:
        if effective_public_obligations is None or effective_public_obligations.page_id != selection.page_id:
            raise ValueError("Plan V2 requires the accepted current page's effective public obligations")
        if origin_questions is None or current_questions is None:
            raise ValueError("Plan V2 requires exact original and current owner question maps")
        required_account_keys = effective_public_obligations.history_account_keys
        allowed_account_keys = effective_public_obligations.allowed_account_keys
        pending = {(row.owner, row.question.key) for row in effective_public_obligations.remaining_dependencies
            if row.owner != "boundary"}
        supplied_dependencies = {(row.question_ref.owner, row.question_ref.key) for row in proposal.question_dependencies}
        if pending - supplied_dependencies:
            raise ValueError("Plan V2 omitted a required exact owner-question dependency")
        for dependency in proposal.question_dependencies:
            identity = (dependency.question_ref.owner, dependency.question_ref.key)
            question = current_questions.get(identity)
            if question is not None and not question.material and question.status != "resolved":
                raise ValueError("Optional unused precision is not a required plan dependency")
        remaining = resolve_plan_question_dependencies(proposal.question_dependencies,
            origin_questions=origin_questions, current_questions=current_questions,
            accepted_assessments=accepted_question_assessments, rank_requirement_effects=rank_requirement_effects)
        if len({request.key for request in proposal.source_gap_requests}) != len(proposal.source_gap_requests):
            raise ValueError("Duplicate new planning source request")
        known_targets = {selection.page_id, *(row.id for row in [*selection.landmarks, *selection.characters, *selection.story_invitations]),
            *(row.id for row in proposal.chapters), *(row.obligation_id for row in effective_public_obligations.meanings),
            *(row.obligation_id.split(":", 1)[1] for row in effective_public_obligations.meanings),
            *(key for question in current_questions.values() for key in question.affected_keys)}
        for request in proposal.source_gap_requests:
            if set(request.affected_keys) - known_targets:
                raise ValueError("New planning source request targets an unknown meaning or entry")
            _evidence(library, request.evidence_ids, offered_evidence_ids)
    elif effective_public_obligations is not None or origin_questions is not None or current_questions is not None or accepted_question_assessments:
        raise ValueError("Historical plan semantics cannot consume new public/question authority")
    covered = {key for chapter in proposal.chapters for key in chapter.account_keys}
    if covered - set(allowed_account_keys):
        raise ValueError("Plan names an unknown established account")
    gaps = [] if rank_drafting is not None else list(selection.inventory_gaps)
    if quality:
        assert effective_public_obligations is not None
        remaining_identities = {(row.question_ref.owner, row.question_ref.key) for row in remaining
            if rank_drafting is None or not rank_drafting.permits_question(
                (row.question_ref.owner, row.question_ref.key), current_questions[(row.question_ref.owner, row.question_ref.key)])}
        # Resolve source-linked question blockers through the same qualified
        # assessments, while every omission/constraint/boundary blocker survives.
        question_blockers = {f"Unresolved {row.owner} question: {row.question.key}": (row.owner, row.question.key)
            for row in effective_public_obligations.remaining_dependencies}
        effective_blockers = (rank_drafting.effective_blockers(effective_public_obligations)
            if rank_drafting is not None else effective_public_obligations.blockers)
        gaps.extend(blocker for blocker in effective_blockers
            if blocker not in question_blockers or question_blockers[blocker] in remaining_identities
            or question_blockers[blocker][0] == "boundary")
        gaps.extend(f"Unresolved owner question: {row.question_ref.owner}:{row.question_ref.key}" for row in remaining
            if (row.question_ref.owner, row.question_ref.key) in remaining_identities)
        gaps.extend(f"New source question ({row.requested_owner}/{row.key}): {row.question}" for row in proposal.source_gap_requests)
    else:
        gaps.extend(proposal.unresolved_questions)
    gaps.extend(
        f"Essential story account is not planned: {key}"
        for key in sorted(set(required_account_keys) - covered)
    )
    if not selection.inventory_complete and rank_drafting is None:
        gaps.append("Independent selected-entry inventory is incomplete")
    if mode == "core_prose_diagnostic":
        gaps.append("Core-prose diagnostic: NOT a complete guide")
    elif not quality and len(proposal.chapters) == 1 and not proposal.single_chapter_justification:
        gaps.append(
            "A genuinely single-arc history needs a source-backed justification for independent review"
        )
    if not quality and proposal.single_chapter_justification and not proposal.single_chapter_evidence_ids:
        raise ValueError("Single-chapter justification needs original source evidence")
    plan = GuidePlan(
        page_id=selection.page_id,
        depiction_key=depiction_key,
        main_story=proposal.main_story,
        chapters=[
            PlannedChapter(
                id=item.id,
                purpose=item.purpose,
                developments=item.developments,
                introductions=item.introductions,
                transition_to_next=item.transition_to_next,
                source_refs=_evidence(library, item.evidence_ids, offered_evidence_ids),
            )
            for item in proposal.chapters
        ],
        selected_landmark_ids=[item.id for item in selection.landmarks],
        selected_story_variant_ids=[item.entry_variant_id for item in selection.story_invitations],
        selected_character_ids=[item.id for item in selection.characters],
        unresolved_questions=list(dict.fromkeys(gaps)),
    )
    if quality:
        assert effective_public_obligations is not None
        return PreparedGuidePlanV2(mode=mode, plan=plan, plan_sha256=digest(plan.model_dump(mode="json")),
            selection_sha256=digest(selection.model_dump(mode="json")), gaps=list(dict.fromkeys(gaps)),
            effective_public_selection_sha256=effective_public_obligations.selection_sha256,
            question_dependencies=[row.model_copy(deep=True) for row in proposal.question_dependencies],
            remaining_question_dependencies=[row.model_copy(deep=True) for row in remaining],
            source_gap_requests=[row.model_copy(deep=True) for row in proposal.source_gap_requests])
    return PreparedGuidePlan(
        mode=mode,
        plan=plan,
        plan_sha256=digest(plan.model_dump(mode="json")),
        selection_sha256=digest(selection.model_dump(mode="json")),
        gaps=list(dict.fromkeys(gaps)),
        single_chapter_justification=proposal.single_chapter_justification,
        single_chapter_sources=_evidence(
            library, proposal.single_chapter_evidence_ids, offered_evidence_ids
        ),
    )


class AuthorFieldEvidence(EditorialModel):
    field_path: Annotated[str, Field(pattern=r"^/")]
    evidence_ids: Annotated[list[Text], Field(min_length=1)]


class WriterGap(EditorialModel):
    key: ID
    field_path: Annotated[str, Field(pattern=r"^/")]
    explanation: Text
    material: bool
    evidence_ids: list[Text]


class ApprovedLoreTarget(EditorialModel):
    id: ID
    wiki_url: WikiURL
    evidence_ids: Annotated[list[Text], Field(min_length=1)]
    labels: list[Text] = Field(default_factory=list)


class HistoricalLoreTargetExclusion(EditorialModel):
    target_id: ID
    reason: Literal["missing_current_literal_label_witness"]


class CurrentLoreCatalogEligibility(EditorialModel):
    """Current target eligibility, never native or historical factual approval."""

    schema_version: Literal["current_lore_catalog_eligibility.v1"] = "current_lore_catalog_eligibility.v1"
    offered_catalog_sha256: SHA256
    eligible_catalog_sha256: SHA256
    eligible_targets: list[ApprovedLoreTarget]
    excluded_targets: list[HistoricalLoreTargetExclusion]
    required_target_ids: list[ID]


class LoreLinkOccurrence(EditorialModel):
    field_path: Annotated[str, Field(pattern=r"^/")]
    exact_phrase: Text
    target_id: ID
    target_uri: WikiURL | None = None
    context_evidence_ids: list[Text] = Field(default_factory=list, description="Optional offered original evidence IDs. The host attaches a qualified witness for the selected target and exact label; supplied IDs must still be valid offered originals. Similar names or case variants do not establish URL equivalence.")
    context_text: Text | None = None


class AuthorDraftPayload(EditorialModel):
    page: Annotated[ZoneGuideV2 | InstanceGuideV2, Field(discriminator="schema_version")]
    field_evidence: list[AuthorFieldEvidence]
    writer_gaps: list[WriterGap]
    lore_links: list[LoreLinkOccurrence]


class LinkWitnessAssembly(EditorialModel):
    """Private record of model choices and deterministic source attachment."""

    original_proposals: list[LoreLinkOccurrence]
    original_proposals_sha256: SHA256
    assembled_proposals: list[LoreLinkOccurrence]
    assembled_proposals_sha256: SHA256
    label_witnesses: dict[str, dict[str, list[Text]]]


class PreparedDraft(EditorialModel):
    mode: Mode
    page: Annotated[ZoneGuideV2 | InstanceGuideV2, Field(discriminator="schema_version")]
    plan_sha256: SHA256
    selection_sha256: SHA256
    draft_sha256: SHA256
    page_sha256: SHA256
    structurally_complete: bool
    status: Literal[
        "awaiting_source_review", "incomplete", "core_prose_diagnostic", "links_pending"
    ]
    gaps: list[Text]
    field_sources: dict[str, list[SourcePointer]]
    bound_prose_sha256: SHA256 | None = None
    link_proposals_sha256: SHA256 | None = None
    link_assembly: LinkWitnessAssembly | None = None


class BoundAuthorProse(EditorialModel):
    """Retained manuscript and source bindings before strict link compilation.

    This is a private authoring artifact, never a publication approval. The
    original draft remains untouched when a separate link proposal is repaired.
    """

    mode: Mode
    draft: AuthorDraftPayload
    original_draft_sha256: SHA256
    plan_sha256: SHA256
    selection_sha256: SHA256
    gaps: list[Text]
    field_sources: dict[str, list[SourcePointer]]
    lore_targets: list[ApprovedLoreTarget]
    offered_evidence_ids: list[Text]
    source_packet: dict[str, Any]
    source_packet_sha256: SHA256
    source_snapshot_sha256: SHA256
    bound_prose_sha256: SHA256


class LinkRepairPayload(EditorialModel):
    bound_prose_sha256: SHA256
    lore_links: list[LoreLinkOccurrence]


def _rich_fields(page: Page) -> dict[str, RichText]:
    result = {"/at_a_glance/text": page.at_a_glance}
    result["/currently/text" if isinstance(page, ZoneGuideV2) else "/overview/text"] = (
        page.currently if isinstance(page, ZoneGuideV2) else page.overview
    )
    result.update(
        {
            f"/history_sections/{i}/body/text": item.body
            for i, item in enumerate(page.history_sections)
        }
    )
    if isinstance(page, ZoneGuideV2):
        result.update(
            {f"/landmarks/{i}/summary/text": item.summary for i, item in enumerate(page.landmarks)}
        )
        result.update(
            {
                f"/story_invitations/{i}/call_to_action/text": item.call_to_action
                for i, item in enumerate(page.story_invitations)
            }
        )
    else:
        for i, item in enumerate(page.characters):
            if item.default is not None:
                result[f"/characters/{i}/default/description/text"] = item.default.description
            result[f"/characters/{i}/revealed/description/text"] = item.revealed.description
    return result


def authored_fields(page: Page) -> dict[str, str]:
    """Exact string leaves the whole-page writer controls and must support."""
    result = {key: value.text for key, value in _rich_fields(page).items()}
    result["/name"] = page.name
    result.update(
        {
            f"/history_sections/{i}/heading": item.heading
            for i, item in enumerate(page.history_sections)
        }
    )
    if isinstance(page, ZoneGuideV2):
        result.update(
            {
                f"/story_invitations/{i}/title": item.title
                for i, item in enumerate(page.story_invitations)
            }
        )
        for i, landmark in enumerate(page.landmarks):
            result[f"/landmarks/{i}/name"] = landmark.name
            result[f"/landmarks/{i}/type_label"] = landmark.type_label
        for i, story in enumerate(page.story_invitations):
            if story.giver_name is not None:
                result[f"/story_invitations/{i}/giver_name"] = story.giver_name
    else:
        for i, character in enumerate(page.characters):
            if character.default is not None:
                result[f"/characters/{i}/default/name"] = character.default.name
            result[f"/characters/{i}/revealed/name"] = character.revealed.name
    return result


def frozen_url_fields(page: Page) -> dict[str, str]:
    """Populated immutable wiki destinations may carry optional original proof."""
    result = {"/wiki_url": page.wiki_url}
    if isinstance(page, ZoneGuideV2):
        for collection in ("landmarks", "story_invitations"):
            for i, item in enumerate(getattr(page, collection)):
                if item.wiki_url is not None:
                    result[f"/{collection}/{i}/wiki_url"] = item.wiki_url
    else:
        for i, character in enumerate(page.characters):
            for view in ("default", "revealed"):
                portrait = getattr(character, view)
                if portrait is not None and portrait.wiki_url is not None:
                    result[f"/characters/{i}/{view}/wiki_url"] = portrait.wiki_url
    return result


def summary_field_assignment(selection: GuideSelection) -> dict[str, Any]:
    """Place supported meanings without granting factual or structural authority."""
    is_zone = selection.page_id.startswith("zone-")
    return {
        "field_path": "/currently/text" if is_zone else "/overview/text",
        "purpose": (
            "A few sentences about the region's broad condition and main ongoing concerns, "
            "with concise introductions; leave detailed local roles to their appropriate cards."
            if is_zone else
            "A brief vivid synthesis of the place's identity, origins and defining lore. "
            "Do not use this field for an entrance directory, expedition roster or first obstacle."
        ),
        "present_actor_context": "/currently/text" if is_zone else "/characters",
        "factual_authority": False,
    }


def planned_field_evidence_paths(
    selection: GuideSelection, plan: PreparedGuidePlan
) -> dict[str, list[str]]:
    """Describe final string paths without fabricating prose or fixing card order."""
    required = ["/name", "/at_a_glance/text"]
    optional = ["/wiki_url"]
    required.append(
        "/currently/text" if selection.page_id.startswith("zone-") else "/overview/text"
    )
    for i, _chapter in enumerate(plan.plan.chapters):
        required.extend([f"/history_sections/{i}/heading", f"/history_sections/{i}/body/text"])
    for i, landmark in enumerate(selection.landmarks):
        required.extend(
            [f"/landmarks/{i}/name", f"/landmarks/{i}/type_label", f"/landmarks/{i}/summary/text"]
        )
        if landmark.wiki_url is not None:
            optional.append(f"/landmarks/{i}/wiki_url")
    for i, story in enumerate(selection.story_invitations):
        required.extend(
            [f"/story_invitations/{i}/title", f"/story_invitations/{i}/call_to_action/text"]
        )
        if story.giver_name is not None:
            required.append(f"/story_invitations/{i}/giver_name")
        if story.wiki_url is not None:
            optional.append(f"/story_invitations/{i}/wiki_url")
    for i, character in enumerate(selection.characters):
        for view, portrait in (
            ("default", character.default_identity),
            ("revealed", character.revealed_identity),
        ):
            if portrait is not None:
                required.extend(
                    [f"/characters/{i}/{view}/name", f"/characters/{i}/{view}/description/text"]
                )
                if portrait.wiki_url is not None:
                    optional.append(f"/characters/{i}/{view}/wiki_url")
    return {"required_authored_fields": required, "optional_frozen_url_fields": optional}


def _same_observed_wiki_destination(observed: str, target: str) -> bool:
    """Compare URI transport spelling without changing either saved identity.

    Use the existing case-sensitive MediaWiki title key, decoding escapes once.
    Do not drop a query, fragment, origin or malformed UTF-8/percent sequence.
    This is an original-witness check only, never acquisition or alias authority.
    """
    from urllib.parse import unquote, urlsplit

    from pipeline.research.guide_inventory import _url

    def identity(value: str) -> tuple[str, bool, str]:
        if re.search(r"%(?![0-9A-Fa-f]{2})", value) or "?" in value.split("#", 1)[0]:
            raise ValueError("Invalid observed wiki URI transport")
        parsed = urlsplit(value)
        # _url predates this comparison and uses forgiving unquote. Check both
        # components strictly first so different invalid bytes cannot alias.
        unquote(parsed.path, encoding="utf-8", errors="strict")
        unquote(parsed.fragment, encoding="utf-8", errors="strict")
        return _url(value)[0], "#" in value, parsed.fragment

    try:
        return identity(observed) == identity(target)
    except ValueError:
        return False


def _same_selected_structure(observed: dict[str, Any], expected: dict[str, Any], *,
        library: SourceLibrary, offered_evidence_ids: Collection[str]) -> bool:
    """Compare frozen metadata without rewriting native or selected bytes.

    Only article-URI transport spelling may differ, and only with a literal
    witness in the originals actually offered to this writer. This does not
    grant an alias, redirect, new source, role or disclosure decision.
    """
    documents = None
    witnesses: dict[str, bool] = {}

    def wiki_slot(path: tuple[Any, ...]) -> bool:
        return (path == ("wiki_url",)
            or len(path) == 3 and path[0] in {"landmarks", "story_invitations"}
                and isinstance(path[1], int) and path[2] == "wiki_url"
            or len(path) == 4 and path[0] == "characters" and isinstance(path[1], int)
                and path[2] in {"default_identity", "revealed_identity"} and path[3] == "wiki_url")

    def witnessed(uri: str) -> bool:
        nonlocal documents
        if uri not in witnesses:
            if documents is None:
                documents = library.documents
            found = False
            for evidence_id in offered_evidence_ids:
                row = library.record(evidence_id)
                header = documents[row["document_id"]]
                if (_same_observed_wiki_destination(header["url"], uri)
                        or any(_same_observed_wiki_destination(link["url"], uri)
                            for link in _links_in_excerpt(library, row))):
                    found = True
                    break
            witnesses[uri] = found
        return witnesses[uri]

    def same(actual: Any, selected: Any, path: tuple[Any, ...] = ()) -> bool:
        if actual == selected:
            return True
        if isinstance(actual, dict) and isinstance(selected, dict):
            return actual.keys() == selected.keys() and all(same(actual[key], selected[key], (*path, key))
                for key in selected)
        if isinstance(actual, list) and isinstance(selected, list):
            return len(actual) == len(selected) and all(same(a, b, (*path, index))
                for index, (a, b) in enumerate(zip(actual, selected, strict=True)))
        return (wiki_slot(path) and isinstance(actual, str) and isinstance(selected, str)
            and _same_observed_wiki_destination(actual, selected) and witnessed(selected))

    return same(observed, expected)


def _target_labels(
    target: ApprovedLoreTarget, library: SourceLibrary, ids: Collection[str]
) -> set[str]:
    labels = set()
    for eid in ids:
        row = library.record(eid)
        header = library.document_header(row["document_id"])
        if _same_observed_wiki_destination(header["url"], target.wiki_url):
            labels.add(header["name"])
        for link in _links_in_excerpt(library, row):
            if _same_observed_wiki_destination(link["url"], target.wiki_url):
                labels.add(link.get("text", link.get("anchor_text", "")))
    return {label for label in labels if label.strip()}


def _link_scope(path: str) -> str:
    if path.startswith("/history_sections/"):
        return "history"
    return path


def _phrase_spans(text: str, phrase: str) -> list[tuple[int, int]]:
    return [match.span() for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", text)]


def _lore_label_key(label: str) -> str:
    """Compare source names across apostrophe typography without changing text spans."""
    return label.replace("‘", "'").replace("’", "'").casefold()


def _current_lore_target_witnesses(
    target: ApprovedLoreTarget, *, library: SourceLibrary, offered_evidence_ids: Collection[str],
) -> dict[str, list[str]] | None:
    """Return None only for absent literal labels; source failures still raise."""
    _evidence(library, target.evidence_ids, offered_evidence_ids)
    observed: dict[str, list[str]] = {}
    for eid in sorted(set(target.evidence_ids)):
        for label in _target_labels(target, library, [eid]):
            observed.setdefault(_lore_label_key(label), []).append(eid)
    labels = sorted({_lore_label_key(label) for label in target.labels} or set(observed))
    if not labels or any(label not in observed for label in labels):
        return None
    return {label: sorted(set(observed[label])) for label in labels}


def _lore_label_witnesses(
    targets: Collection[ApprovedLoreTarget], *, library: SourceLibrary,
    offered_evidence_ids: Collection[str],
) -> dict[str, dict[str, list[str]]]:
    """Index each approved label only by its own exact, offered original proofs."""
    if (len({target.id for target in targets}) != len(targets)
            or len({target.wiki_url for target in targets}) != len(targets)):
        raise ValueError("Approved lore targets need unique IDs and canonical destinations")
    result = {}
    for target in targets:
        witnesses = _current_lore_target_witnesses(target, library=library, offered_evidence_ids=offered_evidence_ids)
        if witnesses is None:
            raise ValueError("Writer link label lacks an exact positive original witness: " + target.id)
        result[target.id] = witnesses
    return result


def _validate_historical_original_encoding(
    library: SourceLibrary, records: Mapping[str, dict[str, Any]],
) -> None:
    """Keep exact JSON field types at this new historical qualification seam."""
    from pipeline.research.guide_delivery import validate_original_records

    validate_original_records(library, records)
    for key, row in records.items():
        canonical = library.record(key)
        for field, value in row.items():
            expected = canonical[field]
            if hasattr(expected, "model_dump"):
                expected = expected.model_dump(mode="json")
            if digest(value) != digest(expected):
                raise ValueError("Historical original differs from its exact source field encoding: " + key + ":" + field)


def qualify_current_lore_catalog(
    targets: Collection[ApprovedLoreTarget], *, library: SourceLibrary,
    offered_evidence_ids: Collection[str], source_records: Mapping[str, dict[str, Any]],
    required_target_ids: Collection[str],
) -> CurrentLoreCatalogEligibility:
    """Explicitly qualify a historical offer for a new working context.

    The caller authenticates the archive and computes the required target IDs
    from accepted effective proposals, public references and fixed URLs. Rejected
    raw intentions alone are provenance, not active target requirements. Every
    original record and pointer is checked before any target can be excluded.
    """
    from pipeline.research.guide_delivery import merge_original_records

    records = merge_original_records(source_records)
    offered = set(offered_evidence_ids)
    if set(records) != offered:
        raise ValueError("Current catalog source closure differs from its complete delivered originals")
    _validate_historical_original_encoding(library, records)
    _evidence(library, sorted(offered), offered)
    checked = [ApprovedLoreTarget.model_validate(target.model_dump(mode="json")) for target in targets]
    if (len({target.id for target in checked}) != len(checked)
            or len({target.wiki_url for target in checked}) != len(checked)):
        raise ValueError("Approved lore targets need unique IDs and canonical destinations")
    required = set(required_target_ids)
    if required - {target.id for target in checked}:
        raise ValueError("Current catalog lacks a required retained target")
    eligible, excluded = [], []
    for target in checked:
        witnesses = _current_lore_target_witnesses(target, library=library, offered_evidence_ids=offered)
        if witnesses is not None:
            eligible.append(target)
        elif target.id in required:
            raise ValueError("Required retained target lacks a current literal witness: " + target.id)
        else:
            excluded.append(HistoricalLoreTargetExclusion(target_id=target.id,
                reason="missing_current_literal_label_witness"))
    return CurrentLoreCatalogEligibility(
        offered_catalog_sha256=digest([target.model_dump(mode="json") for target in checked]),
        eligible_catalog_sha256=digest([target.model_dump(mode="json") for target in eligible]),
        eligible_targets=eligible, excluded_targets=excluded, required_target_ids=sorted(required))


def requalify_recorded_lore_catalog(
    targets: Collection[ApprovedLoreTarget], *, recorded: CurrentLoreCatalogEligibility,
    library: SourceLibrary, offered_evidence_ids: Collection[str],
    source_records: Mapping[str, dict[str, Any]], required_target_ids: Collection[str],
) -> CurrentLoreCatalogEligibility:
    """Revalidate an exact historical choice without growing that choice.

    The caller authenticates the saved qualification. Run today's complete
    classifier first, so missing/changed originals, invalid pointers and target
    evidence remain fatal even for excluded targets. Every retained selection
    must still be currently positive. Saved exclusions describe the birth-time
    choice; they do not claim that those targets remain invalid today.
    """
    offered_targets = list(targets)
    current = qualify_current_lore_catalog(offered_targets, library=library,
        offered_evidence_ids=offered_evidence_ids, source_records=source_records,
        required_target_ids=required_target_ids)
    saved = CurrentLoreCatalogEligibility.model_validate(recorded.model_dump(mode="json"))
    selected_ids = [target.id for target in saved.eligible_targets]
    excluded_ids = [row.target_id for row in saved.excluded_targets]
    offered_ids = {target.id for target in offered_targets}
    if (saved.offered_catalog_sha256 != current.offered_catalog_sha256
            or saved.eligible_catalog_sha256 != digest([target.model_dump(mode="json")
                                                       for target in saved.eligible_targets])
            or len(set(selected_ids)) != len(selected_ids)
            or len(set(excluded_ids)) != len(excluded_ids)
            or set(selected_ids) & set(excluded_ids)
            or set(selected_ids) | set(excluded_ids) != offered_ids):
        raise ValueError("Recorded catalog changed its exact offered/selected/partition inventory")
    expected_selected = [target for target in offered_targets if target.id in set(selected_ids)]
    expected_excluded = [target.id for target in offered_targets if target.id not in set(selected_ids)]
    if (digest([target.model_dump(mode="json") for target in saved.eligible_targets])
            != digest([target.model_dump(mode="json") for target in expected_selected])
            or excluded_ids != expected_excluded):
        raise ValueError("Recorded catalog changed selected targets or offered-relative order")
    required = sorted(set(required_target_ids))
    if (saved.required_target_ids != required or set(required) - set(selected_ids)
            or set(selected_ids) - {target.id for target in current.eligible_targets}):
        raise ValueError("Recorded catalog lost exact required coverage or current positive witnesses")
    return saved


def _attach_lore_link_witnesses(
    bound: BoundAuthorProse, occurrences: list[LoreLinkOccurrence], *, library: SourceLibrary,
) -> LinkWitnessAssembly:
    """Attach proof, leaving all semantic target and final-passage choices intact."""
    # Reject provenance violations even when the host can find a valid replacement.
    for occurrence in occurrences:
        _evidence(library, occurrence.context_evidence_ids, bound.offered_evidence_ids)
    witnesses = _lore_label_witnesses(
        bound.lore_targets, library=library, offered_evidence_ids=bound.offered_evidence_ids,
    )
    by_id = {target.id: target for target in bound.lore_targets}
    assembled = []
    for occurrence in occurrences:
        target = by_id.get(occurrence.target_id)
        if target is None:
            raise ValueError(
                "Lore occurrence names an unknown final text field or approved target: "
                f"field={occurrence.field_path}, target={occurrence.target_id}"
            )
        if occurrence.target_uri is not None and occurrence.target_uri != target.wiki_url:
            raise ValueError("Lore occurrence destination differs from the approved canonical identity")
        matching = witnesses[target.id].get(_lore_label_key(occurrence.exact_phrase))
        if not matching:
            raise ValueError(
                "Lore link lacks an offered exact label/canonical destination witness: "
                f"field={occurrence.field_path}, phrase={occurrence.exact_phrase!r}, target={target.id}"
            )
        assembled.append(occurrence.model_copy(update={"context_evidence_ids": [matching[0]]}))
    return LinkWitnessAssembly(
        original_proposals=occurrences,
        original_proposals_sha256=digest([item.model_dump(mode="json") for item in occurrences]),
        assembled_proposals=assembled,
        assembled_proposals_sha256=digest([item.model_dump(mode="json") for item in assembled]),
        label_witnesses=witnesses,
    )


def compile_lore_links(
    page: Page,
    occurrences: list[LoreLinkOccurrence],
    *,
    targets: list[ApprovedLoreTarget],
    library: SourceLibrary,
    offered_evidence_ids: Collection[str],
) -> Page:
    """Compile first occurrences from exact final Unicode strings, never offsets."""
    page = validate_guide(page)
    fields = _rich_fields(page)
    if page.references or any(value.segments for value in fields.values()):
        raise ValueError("Writer must leave link segments/references empty; the host compiles them")
    by_id = {target.id: target for target in targets}
    if len(by_id) != len(targets) or len({target.wiki_url for target in targets}) != len(targets):
        raise ValueError("Approved lore targets need unique IDs and canonical destinations")
    labels = {}
    for target in targets:
        _evidence(library, target.evidence_ids, offered_evidence_ids)
        observed = _target_labels(target, library, target.evidence_ids)
        observed_keys = {_lore_label_key(label) for label in observed}
        if not observed or any(
            _lore_label_key(label) not in observed_keys for label in target.labels
        ):
            raise ValueError(
                "Lore target/label is not an observed article link or header identity: " + target.id
            )
        labels[target.id] = {_lore_label_key(label) for label in (target.labels or list(observed))}
    expanded = list(occurrences)
    if isinstance(page, InstanceGuideV2):
        for occurrence in occurrences:
            if occurrence.field_path.startswith("/characters/"):
                parts = occurrence.field_path.split("/")
                if len(parts) > 4 and parts[2].isdigit() and int(parts[2]) < len(page.characters):
                    entry = page.characters[int(parts[2])]
                    if (
                        not entry.disclosure.identity_is_spoiler
                        and not entry.disclosure.presence_is_spoiler
                    ):
                        twin = (
                            occurrence.field_path.replace("/default/", "/revealed/")
                            if "/default/" in occurrence.field_path
                            else occurrence.field_path.replace("/revealed/", "/default/")
                        )
                        if twin != occurrence.field_path and not any(
                            item.field_path == twin
                            and item.exact_phrase == occurrence.exact_phrase
                            and item.target_id == occurrence.target_id
                            for item in expanded
                        ):
                            expanded.append(occurrence.model_copy(update={"field_path": twin}))
    spans: dict[str, list[tuple[int, int, str]]] = {}
    resolved = []
    for occurrence in expanded:
        if occurrence.field_path not in fields or occurrence.target_id not in by_id:
            raise ValueError(
                f"Lore occurrence names an unknown final text field or approved target: field={occurrence.field_path}, target={occurrence.target_id}"
            )
        target = by_id[occurrence.target_id]
        if isinstance(page, InstanceGuideV2) and "/default/" in occurrence.field_path:
            parts = occurrence.field_path.split("/")
            if parts[1] == "characters" and parts[2].isdigit():
                character = page.characters[int(parts[2])]
                if character.disclosure.identity_is_spoiler and (
                    target.id == character.id
                    or (
                        target.wiki_url == character.revealed.wiki_url
                        and character.default is not None
                        and character.default.wiki_url != target.wiki_url
                    )
                ):
                    raise ValueError(
                        "A protected safe persona cannot link to its concealed canonical identity"
                    )
        if occurrence.target_uri is not None and occurrence.target_uri != target.wiki_url:
            raise ValueError(
                "Lore occurrence destination differs from the approved canonical identity"
            )
        field_text = fields[occurrence.field_path].text
        if not _phrase_spans(field_text, occurrence.exact_phrase):
            raise ValueError(
                f"Lore phrase does not occur in the exact final field text: field={occurrence.field_path}, target={occurrence.target_id}"
            )
        phrase_key = _lore_label_key(occurrence.exact_phrase)
        if phrase_key not in labels[target.id]:
            raise ValueError(
                f"Lore phrase is not a source-observed name/label for this target: field={occurrence.field_path}, target={occurrence.target_id}"
            )
        ambiguous = sum(phrase_key in names for names in labels.values()) > 1
        if ambiguous:
            _evidence(library, occurrence.context_evidence_ids, offered_evidence_ids)
            if phrase_key not in {
                _lore_label_key(label)
                for label in _target_labels(target, library, occurrence.context_evidence_ids)
            }:
                raise ValueError(
                    "Ambiguous same-name link needs exact observed canonical context evidence: "
                    f"field={occurrence.field_path}, phrase={occurrence.exact_phrase!r}, target={occurrence.target_id}"
                )
            if (
                len(_phrase_spans(field_text, occurrence.exact_phrase)) > 1
                and occurrence.context_text is None
            ):
                raise ValueError(
                    "Ambiguous repeated name needs an exact distinguishing final context string: "
                    f"field={occurrence.field_path}, phrase={occurrence.exact_phrase!r}, target={occurrence.target_id}"
                )
        path = occurrence.field_path
        if (
            path.startswith("/history_sections/")
            and not ambiguous
            and occurrence.context_text is None
        ):
            path = next(
                key
                for key, value in fields.items()
                if key.startswith("/history_sections/")
                and _phrase_spans(value.text, occurrence.exact_phrase)
            )
        if occurrence.context_text is not None:
            if fields[path].text.count(occurrence.context_text) != 1:
                raise ValueError(
                    f"Lore context must identify one exact final-text passage: field={path}, target={occurrence.target_id}"
                )
            within = _phrase_spans(occurrence.context_text, occurrence.exact_phrase)
            if len(within) != 1:
                raise ValueError(
                    f"Lore context must contain one exact linked phrase: field={path}, target={occurrence.target_id}"
                )
            start = fields[path].text.index(occurrence.context_text) + within[0][0]
        else:
            start = _phrase_spans(fields[path].text, occurrence.exact_phrase)[0][0]
        resolved.append((path, start, start + len(occurrence.exact_phrase), target.id))
    # Proposal array order is not reading order, particularly when one identity
    # has several observed aliases. Choose the first actual final occurrence.
    field_order = {path: index for index, path in enumerate(fields)}
    linked_scopes = set()
    for path, start, stop, target_id in sorted(
        resolved, key=lambda item: (field_order[item[0]], item[1], item[2])
    ):
        scope = (_link_scope(path), target_id)
        if scope not in linked_scopes:
            linked_scopes.add(scope)
            spans.setdefault(path, []).append((start, stop, target_id))
    payload = page.model_dump(mode="json")
    used = set()
    for path, items in spans.items():
        original = fields[path].text
        segments = []
        cursor = 0
        for start, stop, target_id in sorted(items):
            if start < cursor:
                raise ValueError("Overlapping lore links need a more precise final phrase")
            if start > cursor:
                segments.append({"text": original[cursor:start], "reference_id": None})
            segments.append({"text": original[start:stop], "reference_id": target_id})
            used.add(target_id)
            cursor = stop
        if cursor < len(original):
            segments.append({"text": original[cursor:], "reference_id": None})
        parent: Any = payload
        parts = path.strip("/").split("/")[:-1]
        for part in parts:
            parent = parent[int(part)] if isinstance(parent, list) else parent[part]
        parent["segments"] = segments
    payload["references"] = [
        {"id": target.id, "wiki_url": target.wiki_url} for target in targets if target.id in used
    ]
    return validate_guide(payload)


def bind_author_prose(
    draft: AuthorDraftPayload,
    *,
    prepared_plan: PreparedGuidePlan,
    selection: GuideSelection,
    library: SourceLibrary,
    offered_evidence_ids: Collection[str],
    lore_targets: list[ApprovedLoreTarget],
    source_packet: dict[str, Any] | None = None,
    rank_requirement_effects: Any = None,
    aag_caption: Any = None,
    retained_requirements: Any = None,
) -> BoundAuthorProse:
    """Retain verified manuscript structure and bindings before compiling links."""
    draft = AuthorDraftPayload.model_validate(draft.model_dump(mode="json"))
    selection = GuideSelection.model_validate(selection.model_dump(mode="json"))
    if prepared_plan.selection_sha256 != digest(
        selection.model_dump(mode="json")
    ) or prepared_plan.plan_sha256 != digest(prepared_plan.plan.model_dump(mode="json")):
        raise ValueError("Frozen plan or selected-entry snapshot changed before writing")
    if retained_requirements is not None:
        from pipeline.research.guide_retained_authoring import RetainedRequirements
        if rank_requirement_effects is not None or not isinstance(retained_requirements, RetainedRequirements):
            raise ValueError("Retained warning effects require one qualified current authoring context")
        retained_requirements.validate_draft(draft, selection)
    if rank_requirement_effects is not None:
        from pipeline.research.guide_selection_corrections import QualifiedRankRequirements

        if not isinstance(rank_requirement_effects, QualifiedRankRequirements):
            raise ValueError("Rank warning effect requires qualified component authority")
        rank_requirement_effects.validate_draft(draft, selection)
    page = draft.page
    if page.references or any(value.segments for value in _rich_fields(page).values()):
        raise ValueError("Writer must leave link segments/references empty; the host compiles them")
    observed = selection_from_page(
        page,
        inventory_complete=selection.inventory_complete,
        inventory_gaps=selection.inventory_gaps,
    )

    # Entry ordering can serve the story; structural identity cannot change.
    def structural(value: GuideSelection) -> dict[str, Any]:
        result = value.model_dump(mode="json")
        for key in ("landmarks", "story_invitations", "characters"):
            result[key] = sorted(result[key], key=lambda item: item["id"])
        return result

    actual_structure, expected_structure = structural(observed), structural(selection)
    expected_characters = {item["id"]: item for item in expected_structure["characters"]}
    for character in actual_structure["characters"]:
        expected = expected_characters.get(character["id"])
        if expected is None:
            continue
        for view in ("default_identity", "revealed_identity"):
            if character[view] is not None and expected[view] is not None:
                allowed = {expected[view]["name"], *expected[view]["approved_names"]}
                if character[view]["name"] in allowed:
                    character[view]["name"] = expected[view]["name"]
            if character[view] is not None:
                character[view].pop("approved_names", None)
            if expected[view] is not None:
                expected[view].pop("approved_names", None)
    if not _same_selected_structure(actual_structure, expected_structure,
            library=library, offered_evidence_ids=offered_evidence_ids):
        raise ValueError(
            "Writer changed or omitted frozen page/card identity, navigation, map, audience or disclosure data"
        )
    if [item.id for item in page.history_sections] != [
        item.id for item in prepared_plan.plan.chapters
    ]:
        raise ValueError(
            "Writer changed planned chapter identities/order or dropped required history"
        )
    required = authored_fields(page)
    supplied = {item.field_path: item for item in draft.field_evidence}
    duplicates = sorted(
        path
        for path, count in Counter(item.field_path for item in draft.field_evidence).items()
        if count > 1
    )
    unknown = sorted(set(supplied) - set(required) - set(frozen_url_fields(page)))
    if duplicates or unknown:
        raise ValueError(f"Invalid field_evidence paths; duplicate={duplicates}; unknown={unknown}")
    # Visual evidence belongs only to the independently prepared AAG component.
    # It never enters CaptureLibrary or the body writer's original-text pool.
    visual_ids: set[str] = set()
    aag_binding = None
    web_binding = None
    if getattr(aag_caption, "schema_version", None) == "aag_web_component.v1":
        from pipeline.aag.guide_adapter import validate_web_component, web_field_binding

        validate_web_component(aag_caption)
        if (page.at_a_glance.text != aag_caption.result.text
                or getattr(page, "zone_id", getattr(page, "instance_id", None)) != aag_caption.page_id):
            raise ValueError("Fresh AAG prose differs from its checked component")
        if "/at_a_glance/text" in supplied:
            raise ValueError("Fresh AAG uses its separate web component, not wiki field evidence")
        web_binding = web_field_binding(aag_caption)
        required.pop("/at_a_glance/text", None)
    elif aag_caption is not None:
        from pipeline.research.guide_aag_caption import validate_aag_caption
        from pipeline.research.guide_caption import CAPTION_FIELD

        if aag_caption.schema_version not in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
            raise ValueError("Visual AAG binding requires its versioned prepared component")
        validate_aag_caption(aag_caption, library=library)
        visual_ids = {row.id for row in aag_caption.brief.visual_observations}
        if not visual_ids:
            raise ValueError("Visual AAG binding has no delivered visual observations")
        item = supplied.get(CAPTION_FIELD)
        if (not aag_caption.ready or item is None
                or item.evidence_ids != aag_caption.result.evidence_ids
                or page.at_a_glance.text != aag_caption.result.text):
            raise ValueError("Visual AAG prose or evidence differs from its prepared component")
        aag_binding = {"schema_version": "aag_visual_field_binding.v1",
            "caption_component_sha256": aag_caption.component_sha256,
            "assignment_sha256": aag_caption.assignment_sha256,
            "text_sha256": digest(aag_caption.result.text),
            "evidence_ids": aag_caption.result.evidence_ids,
            "visual_observation_ids": sorted(visual_ids),
            "field_sources": [p.model_dump(mode="json")
                for p in aag_caption.field_sources[CAPTION_FIELD]]}
    packet = dict(source_packet or {})
    prior_web_binding = packet.get("aag_web_component")
    if prior_web_binding is not None and prior_web_binding != web_binding:
        raise ValueError("Fresh AAG field binding lacks its exact checked component")
    if web_binding is not None:
        packet["aag_web_component"] = web_binding
    prior_aag_binding = packet.get("aag_visual_component")
    if prior_aag_binding is not None and prior_aag_binding != aag_binding:
        raise ValueError("Visual AAG source binding lacks its exact prepared component")
    if aag_binding is not None:
        packet["aag_visual_component"] = aag_binding
    sources = {}
    for field_path, item in supplied.items():
        if aag_binding is not None and field_path == "/at_a_glance/text":
            sources[field_path] = aag_caption.field_sources[field_path]
        else:
            sources[field_path] = _evidence(library, item.evidence_ids, offered_evidence_ids)
    if web_binding is not None:
        sources["/at_a_glance/text"] = []
    gaps = list(prepared_plan.gaps)
    gaps.extend(
        f"Authored field lacks original evidence: {path}"
        for path in sorted(set(required) - set(supplied))
    )
    for index, gap in enumerate(draft.writer_gaps):
        if (aag_binding is not None and gap.field_path == "/at_a_glance/text"
                and gap in aag_caption.result.writer_gaps):
            _evidence(library, [eid for eid in gap.evidence_ids if eid not in visual_ids],
                offered_evidence_ids)
        else:
            _evidence(library, gap.evidence_ids, offered_evidence_ids)
        effect = retained_requirements if retained_requirements is not None else rank_requirement_effects
        if gap.material and (effect is None or not effect.permits_warning(index, gap)):
            gaps.append(gap.explanation)
    offered = sorted(set(offered_evidence_ids))
    bound = BoundAuthorProse(
        mode=prepared_plan.mode,
        draft=draft,
        original_draft_sha256=digest(draft.model_dump(mode="json")),
        plan_sha256=prepared_plan.plan_sha256,
        selection_sha256=prepared_plan.selection_sha256,
        gaps=list(dict.fromkeys(gaps)),
        field_sources=sources,
        lore_targets=lore_targets,
        offered_evidence_ids=offered,
        source_packet=packet,
        source_packet_sha256=digest(packet),
        source_snapshot_sha256=_source_snapshot(library, offered),
        bound_prose_sha256="0" * 64,
    )
    # Reparse so mutable caller objects cannot change this saved snapshot.
    bound = BoundAuthorProse.model_validate(bound.model_dump(mode="json"))
    bound.bound_prose_sha256 = _bound_fingerprint(bound)
    return bound


def validate_prose_revision(
    bound: BoundAuthorProse, *, prior_draft: AuthorDraftPayload, allowed_fields: Collection[str]
) -> None:
    """Keep a targeted revision inside the previously reviewed prose fields.

    Compare bound page fields and stable entry order, not serialization order
    of evidence rows. Lore links remain subject to the ordinary global compiler
    and repair; the prior raw proposals may not be the accepted repaired links.
    """
    prior = prior_draft.page.model_dump(mode="json")
    current = bound.draft.page.model_dump(mode="json")
    for key in ("history_sections", "landmarks", "story_invitations", "characters"):
        if [item["id"] for item in prior.get(key, [])] != [item["id"] for item in current.get(key, [])]:
            raise ValueError("Targeted revision changed reviewed entry order; retain prior card/chapter order")
    before, after = authored_fields(prior_draft.page), authored_fields(bound.draft.page)
    allowed = set(allowed_fields)
    if not allowed or allowed - set(before) or set(before) != set(after):
        raise ValueError("Targeted revision requires exact existing allowed_prose_fields")
    changed = sorted(path for path in before if path not in allowed and before[path] != after[path])
    if changed:
        raise ValueError(f"Targeted revision changed untouched prose fields {changed[:8]}; edit only allowed_prose_fields")
    previous_proofs = {item.field_path: frozenset(item.evidence_ids) for item in prior_draft.field_evidence}
    current_proofs = {item.field_path: frozenset(item.evidence_ids) for item in bound.draft.field_evidence}
    changed_proofs = sorted(path for path in previous_proofs.keys() | current_proofs.keys()
        if path not in allowed and previous_proofs.get(path) != current_proofs.get(path))
    if changed_proofs:
        raise ValueError(f"Targeted revision changed untouched field_evidence bindings {changed_proofs[:8]}; retain prior bindings")


def _source_snapshot(library: SourceLibrary, ids: Collection[str]) -> str:
    return digest(
        [
            {
                "evidence_id": eid,
                "record": {
                    key: value for key, value in library.record(eid).items() if key != "pointer"
                },
                "pointer": pointer.model_dump(mode="json")
                if (pointer := library.pointer_for(eid))
                else None,
            }
            for eid in sorted(set(ids))
        ]
    )


def _bound_fingerprint(bound: BoundAuthorProse) -> str:
    value = bound.model_dump(mode="json", exclude={"bound_prose_sha256", "original_draft_sha256"})
    value["draft"].pop("lore_links")
    return digest(value)


def _validate_bound(bound: BoundAuthorProse, library: SourceLibrary | None = None) -> None:
    if (
        bound.original_draft_sha256 != digest(bound.draft.model_dump(mode="json"))
        or bound.bound_prose_sha256 != _bound_fingerprint(bound)
        or bound.source_packet_sha256 != digest(bound.source_packet)
    ):
        raise ValueError("Frozen manuscript, source bindings or link-repair context changed")
    if library is not None and bound.source_snapshot_sha256 != _source_snapshot(
        library, bound.offered_evidence_ids
    ):
        raise ValueError("Frozen original source records changed before link compilation")


def _prepared_from_bound(
    bound: BoundAuthorProse,
    page: Page,
    *,
    occurrences: Collection[LoreLinkOccurrence] | None = None,
    link_assembly: LinkWitnessAssembly | None = None,
    pending_reason: str | None = None,
) -> PreparedDraft:
    status: Literal[
        "core_prose_diagnostic", "incomplete", "awaiting_source_review", "links_pending"
    ] = (
        "links_pending"
        if pending_reason is not None
        else "core_prose_diagnostic"
        if bound.mode == "core_prose_diagnostic"
        else "incomplete"
        if bound.gaps
        else "awaiting_source_review"
    )
    gaps = [*bound.gaps]
    if pending_reason is not None:
        gaps.append("Lore links pending: " + pending_reason)
    return PreparedDraft(
        mode=bound.mode,
        page=page,
        plan_sha256=bound.plan_sha256,
        selection_sha256=bound.selection_sha256,
        draft_sha256=bound.original_draft_sha256,
        page_sha256=digest(page.model_dump(mode="json")),
        structurally_complete=not gaps and bound.mode == "complete_guide",
        status=status,
        gaps=list(dict.fromkeys(gaps)),
        field_sources=bound.field_sources,
        bound_prose_sha256=bound.bound_prose_sha256,
        link_proposals_sha256=digest([item.model_dump(mode="json") for item in occurrences])
        if occurrences is not None
        else None,
        link_assembly=link_assembly,
    )


def prepare_unlinked_draft(bound: BoundAuthorProse, reason: str) -> PreparedDraft:
    """Keep a reviewable plain manuscript, explicitly blocked on link completion."""
    _validate_bound(bound)
    if not reason.strip():
        raise ValueError("Pending link preparation needs its actual blocking reason")
    return _prepared_from_bound(bound, validate_guide(bound.draft.page), pending_reason=reason)


def finalize_bound_links(
    bound: BoundAuthorProse,
    occurrences: Collection[LoreLinkOccurrence],
    *,
    library: SourceLibrary,
) -> PreparedDraft:
    """Compile only proposal metadata against the original frozen manuscript."""
    _validate_bound(bound, library)
    proposals = [
        LoreLinkOccurrence.model_validate(item.model_dump(mode="json")) for item in occurrences
    ]
    from pipeline.research.guide_inventory import _url, packet_withheld_public_link_keys

    blocked = packet_withheld_public_link_keys(bound.source_packet or {}, library=library,
        offered_evidence_ids=bound.offered_evidence_ids)
    target_uris = {target.id: target.wiki_url for target in bound.lore_targets}
    if blocked and any(_url(uri)[0] in blocked for item in proposals
            if (uri := item.target_uri or target_uris.get(item.target_id)) is not None):
        raise ValueError("Lore link reintroduces an explicitly withheld character article")
    assembly = _attach_lore_link_witnesses(bound, proposals, library=library)
    page = compile_lore_links(
        bound.draft.page,
        assembly.assembled_proposals,
        targets=bound.lore_targets,
        library=library,
        offered_evidence_ids=bound.offered_evidence_ids,
    )
    return _prepared_from_bound(
        bound, page, occurrences=assembly.assembled_proposals, link_assembly=assembly,
    )


def finalize_author_draft(
    draft: AuthorDraftPayload,
    *,
    prepared_plan: PreparedGuidePlan,
    selection: GuideSelection,
    library: SourceLibrary,
    offered_evidence_ids: Collection[str],
    lore_targets: list[ApprovedLoreTarget],
) -> PreparedDraft:
    """Backward-compatible strict binding and compilation; invalid links still fail."""
    bound = bind_author_prose(
        draft,
        prepared_plan=prepared_plan,
        selection=selection,
        library=library,
        offered_evidence_ids=offered_evidence_ids,
        lore_targets=lore_targets,
    )
    return finalize_bound_links(bound, draft.lore_links, library=library)


def cast_field_proofs(
    draft: AuthorDraftPayload, *, metadata_proofs: Collection[Any] = ()
) -> list[Any]:
    """Adapt authored string leaves to the cast validator's parent-field paths.

    Source-proved wiki/image metadata is supplied by the entries stage; the
    writer's final name/description evidence replaces any earlier prose proof.
    """
    from pipeline.research.guide_cast import CharacterFieldProof

    if not isinstance(draft.page, InstanceGuideV2):
        if metadata_proofs:
            raise ValueError("Zone guides do not have character-field proofs")
        return []
    result = {(proof.character_id, proof.field_path): proof for proof in metadata_proofs}
    for field in draft.field_evidence:
        parts = field.field_path.strip("/").split("/")
        if len(parts) < 4 or parts[0] != "characters" or not parts[1].isdigit():
            continue
        index = int(parts[1])
        if index >= len(draft.page.characters):
            raise ValueError("Character proof index is outside the final page")
        suffix = "/" + "/".join(parts[2:])
        if suffix.endswith("/description/text"):
            suffix = suffix.removesuffix("/text")
        if suffix not in {
            "/default/name",
            "/default/description",
            "/default/wiki_url",
            "/default/image",
            "/revealed/name",
            "/revealed/description",
            "/revealed/wiki_url",
            "/revealed/image",
        }:
            continue
        proof = CharacterFieldProof.model_validate(
            {
                "character_id": draft.page.characters[index].id,
                "field_path": suffix,
                "evidence_ids": field.evidence_ids,
            }
        )
        result[(proof.character_id, proof.field_path)] = proof
    return list(result.values())


def planner_packet_projection(packet: Mapping[str, Any], *, audit_path: str,
        decision_views: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Remove only planner-irrelevant metadata, preserving the full host packet."""
    from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt

    projected, receipt = project_owner_handoff_receipt(packet)
    audit: dict[str, Any] = {"schema_version": "guide_planner_packet_audit.v1", "removed_metadata": {}}
    if receipt is not None:
        audit["removed_metadata"]["owner_input_handoff"] = receipt
    if decision_views:
        from pipeline.research.guide_role_views import project_role_decisions

        role_audit = project_role_decisions(projected)
        if role_audit is not None:
            audit["removed_metadata"]["qualified_decision_views"] = role_audit
    if "approved_lore_targets" in projected:
        audit["removed_metadata"]["approved_lore_targets"] = projected.pop("approved_lore_targets")
    if "source_selection" in projected:
        manifest = projected["source_selection"]
        removed = {}
        # Omitted originals are exact reread handles for this source-enabled phase.
        for key in ("mandatory_evidence_ids", "selected_evidence_ids"):
            if key in manifest:
                removed[key] = manifest.pop(key)
                manifest.setdefault(key.removesuffix("_ids") + "_count", len(removed[key]))
        if removed:
            audit["removed_metadata"]["source_selection"] = removed
    projected["planner_metadata_audit"] = {
        "artifact_path": audit_path, "artifact_digest": digest(audit),
        "note": "The exact removed link catalog and source-selection ID lists remain in the host audit and full host packet. "
                "This reference grants no source evidence or authority; supplied originals and structural obligations are unchanged."
                + (" The complete owner source-authority receipt is retained in that audit, not model factual permission."
                   if receipt is not None else ""),
    }
    return projected, audit


def plan_phase(
    run: Any,
    *,
    selection: GuideSelection,
    depiction_key: str,
    packet: dict[str, Any],
    max_turns: int,
    name: str = "guide-plan-0",
    mode: Mode = "complete_guide",
    allow_source_tools: bool = True,
    semantic_validator: Any = None,
    effective_public_obligations: EffectivePublicObligations | None = None,
    owner_questions: Mapping[QuestionIdentity, Question] | None = None,
    origin_questions: Mapping[QuestionIdentity, Question] | None = None,
) -> Any:
    """Use the existing run's research role, ledger and bounded phase runner."""
    audit_path = f"editorial/{selection.page_id}/{name}-metadata-audit.json"
    model: type[PlanProposal] | type[PlanProposalV2] = PlanProposal
    instruction = PLAN_INSTRUCTION
    if effective_public_obligations is not None:
        if effective_public_obligations.page_id != selection.page_id or owner_questions is None:
            raise ValueError("New planning requires its current page obligations and exact owner questions")
        packet = {**packet, "brief": effective_public_obligations.public_brief.model_dump(mode="json"),
            "independent_boundary": effective_public_obligations.public_boundary.model_dump(mode="json"),
            "effective_public_obligations": effective_public_obligations.packet(),
            "required_chapter_account_keys": sorted(effective_public_obligations.history_account_keys),
            "allowed_chapter_account_keys": sorted(effective_public_obligations.allowed_account_keys),
            "owner_question_dependencies": planning_question_packet(owner_questions, origin_questions=origin_questions)}
        model = PlanProposalV2
        instruction = PLAN_INSTRUCTION.split("\nunresolved_questions contains", 1)[0] + """
Return PlanProposalV2. question_dependencies binds exact supplied owner/key/original
question_sha256 references to their affected meanings or entries. Include every
remaining required owner question. Never copy a question as unlinked prose, invent
an answer, relabel its owner or make optional unused precision a blocker. New
missing essential proof belongs in source_gap_requests for the responsible source
owner; do not invent an accepted question identity or resolve that request yourself.
Every source_gap_request remains a blocker; optional unused precision stays private.
Required public meanings replace prior editorial maxima;
source facts, constraints, access, current cast and navigation remain binding.
Use one chapter or several as the coherent source-backed account needs. A single
chapter has no extra justification requirement. Judge coverage and connection.
""" + "\n" + SOURCE_FIDELITY_POLICY
    elif owner_questions is not None or origin_questions is not None:
        raise ValueError("Historical planning cannot consume new question-reference context")
    projected, audit = planner_packet_projection({**packet,
        "guide_selection": selection.model_dump(mode="json"),
        "summary_field_assignment": summary_field_assignment(selection),
        "depiction_key": depiction_key, "authoring_mode": mode}, audit_path=audit_path, decision_views=True)
    run.save(audit_path, audit)
    return run.phase(
        selection.page_id,
        name,
        f"{selection.page_id}-research",
        model,
        POLICY + instruction,
        projected,
        terminal="submit_guide_plan",
        max_turns=max_turns,
        source_tools=allow_source_tools,
        semantic_validator=semantic_validator,
    )


def writer_packet_projection(
    packet: Mapping[str, Any], *, library: SourceLibrary, audit_path: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compact nominal link bookkeeping; keep every original and the host catalog."""
    from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt

    projected, receipt = project_owner_handoff_receipt(packet)
    audit: dict[str, Any] = {"schema_version": "guide_writer_packet_audit.v1", "removed_metadata": {}}
    if receipt is not None:
        audit["removed_metadata"]["owner_input_handoff"] = receipt
    if "source_selection" in projected:
        manifest = projected["source_selection"]
        removed = {}
        for key in ("mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids"):
            if key in manifest:
                removed[key] = manifest.pop(key)
                manifest.setdefault(key.removesuffix("_ids") + "_count", len(removed[key]))
        if removed:
            audit["removed_metadata"]["source_selection"] = removed
    if "approved_lore_targets" in projected:
        original_targets = projected["approved_lore_targets"]
        audit["removed_metadata"]["approved_lore_targets"] = original_targets
        records = packet.get("source_records", [])
        if isinstance(records, dict):
            records = expand_source_records(records)
        offered = {record["evidence_id"] for record in records}
        targets = [ApprovedLoreTarget.model_validate(raw) for raw in original_targets]
        label_witnesses = _lore_label_witnesses(
            targets, library=library, offered_evidence_ids=offered,
        )
        audit["label_witnesses"] = label_witnesses
        rows = []
        for target in targets:
            names = target.labels or list(label_witnesses[target.id])
            witnesses = list(dict.fromkeys(
                next(eid for eid in target.evidence_ids
                     if eid in label_witnesses[target.id][_lore_label_key(name)])
                for name in names
            ))
            rows.append([target.id, target.wiki_url, witnesses, list(target.labels)])
        projected["approved_lore_targets"] = {"columns": ["id", "wiki_url", "evidence_ids", "labels"], "rows": rows}
    projected["writer_metadata_audit"] = {
        "artifact_path": audit_path, "artifact_digest": digest(audit),
        "note": "The exact full link catalog and source-selection ID lists remain in the host audit and full host packet. "
                "The table retains every target, destination and label with positive original name proofs; "
                "supplied originals and factual authority are unchanged."
                + (" The complete owner source-authority receipt is retained in that audit, not model factual permission."
                   if receipt is not None else ""),
    }
    return projected, audit


def validate_historical_writer_originals(
    host_packet: Mapping[str, Any], *,
    authenticated_prefix_originals: Mapping[str, dict[str, Any]], library: SourceLibrary,
) -> None:
    """Check all old literals against actual delivery and the source reader.

    The caller must authenticate the native operation/prefix first. This helper
    cannot authenticate caller-supplied history and grants no target permission.
    """
    from pipeline.research.guide_delivery import (
        merge_original_records,
        packet_original_records,
    )

    original = packet_original_records(host_packet)
    prefix = merge_original_records(authenticated_prefix_originals)
    if set(original) - set(prefix):
        raise ValueError("Historical writer literals were absent from the authenticated native prefix")
    # Existing delivery policy permits only an optional pointer difference when
    # every other literal/scope field agrees. Neither input is rewritten.
    merge_original_records(original, {key: prefix[key] for key in original})
    for key, row in original.items():
        if (digest({name: value for name, value in row.items() if name != "pointer"})
                != digest({name: value for name, value in prefix[key].items() if name != "pointer"})):
            raise ValueError("Historical writer literal encoding changed in its native prefix")
        if "pointer" in row and "pointer" in prefix[key] and digest(row["pointer"]) != digest(prefix[key]["pointer"]):
            raise ValueError("Historical writer pointer encoding changed in its native prefix")
    _validate_historical_original_encoding(library, original)
    _validate_historical_original_encoding(library, prefix)
    _evidence(library, list(prefix), set(prefix))


def validate_historical_writer_packet_encoding(
    host_packet: Mapping[str, Any], wire_packet: Mapping[str, Any], audit: Mapping[str, Any], *, audit_path: str,
) -> None:
    """Reproduce only the recorded writer-audit v1 encoding.

    The caller authenticates the exact native prefix and audit artifact, then
    separately calls validate_historical_writer_originals. Recorded positive
    labels explain the old table; they never qualify a current destination.
    Unknown formats, missing records or mismatched tables have no fallback.
    """
    from pipeline.research.guide_delivery import packet_original_records
    from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt

    def archived_label_key(label: str) -> str:
        # This is the writer-audit v1 spelling rule, not a lookup in the current
        # link interpreter. A future current label policy must not change it.
        return label.replace("‘", "'").replace("’", "'").casefold()

    if audit.get("schema_version") != "guide_writer_packet_audit.v1":
        raise ValueError("Unsupported historical writer metadata audit")
    projected, receipt = project_owner_handoff_receipt(host_packet)
    expected_audit: dict[str, Any] = {"schema_version": "guide_writer_packet_audit.v1", "removed_metadata": {}}
    if receipt is not None:
        expected_audit["removed_metadata"]["owner_input_handoff"] = receipt
    if "source_selection" in projected:
        manifest = projected["source_selection"]
        if not isinstance(manifest, dict):
            raise ValueError("Historical writer source-selection metadata is not an object")
        removed = {}
        for key in ("mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids"):
            if key in manifest:
                ids = manifest.pop(key)
                if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
                    raise ValueError("Historical writer source-selection IDs have an unknown encoding")
                removed[key] = ids
                manifest.setdefault(key.removesuffix("_ids") + "_count", len(ids))
        if removed:
            expected_audit["removed_metadata"]["source_selection"] = removed
    if "approved_lore_targets" in projected:
        original_targets = projected["approved_lore_targets"]
        if not isinstance(original_targets, list):
            raise ValueError("Historical host catalog is not the full target list")
        targets = [ApprovedLoreTarget.model_validate(raw) for raw in original_targets]
        if (len({target.id for target in targets}) != len(targets)
                or len({target.wiki_url for target in targets}) != len(targets)):
            raise ValueError("Historical catalog has ambiguous target identities")
        expected_audit["removed_metadata"]["approved_lore_targets"] = original_targets
        witnesses = audit.get("label_witnesses")
        if not isinstance(witnesses, dict) or set(witnesses) != {target.id for target in targets}:
            raise ValueError("Historical writer audit lacks its complete recorded target witnesses")
        offered = set(packet_original_records({"source_records": host_packet.get("source_records", [])}))
        rows = []
        for target in targets:
            labels = witnesses[target.id]
            if (not isinstance(labels, dict) or not labels
                    or any(not isinstance(label, str) or not label
                           or label != archived_label_key(label) for label in labels)):
                raise ValueError("Historical writer label witnesses have an unknown encoding")
            if target.labels and set(labels) != {archived_label_key(label) for label in target.labels}:
                raise ValueError("Historical writer labels differ from the full offered target")
            if set(target.evidence_ids) - offered:
                raise ValueError("Historical target witness was not in the literal host packet")
            for ids in labels.values():
                if (not isinstance(ids, list) or not ids
                        or not all(isinstance(item, str) and item for item in ids)
                        or ids != sorted(set(ids)) or set(ids) - set(target.evidence_ids)):
                    raise ValueError("Historical writer label proof is not an exact offered target witness")
            names = target.labels or list(labels)
            selected = list(dict.fromkeys(
                next(eid for eid in target.evidence_ids if eid in labels[archived_label_key(name)])
                for name in names))
            rows.append([target.id, target.wiki_url, selected, list(target.labels)])
        expected_audit["label_witnesses"] = witnesses
        projected["approved_lore_targets"] = {"columns": ["id", "wiki_url", "evidence_ids", "labels"], "rows": rows}
    if digest(dict(audit)) != digest(expected_audit):
        raise ValueError("Historical writer audit differs from its exact full host metadata")
    projected["writer_metadata_audit"] = {
        "artifact_path": audit_path, "artifact_digest": digest(expected_audit),
        "note": "The exact full link catalog and source-selection ID lists remain in the host audit and full host packet. "
                "The table retains every target, destination and label with positive original name proofs; "
                "supplied originals and factual authority are unchanged."
                + (" The complete owner source-authority receipt is retained in that audit, not model factual permission."
                   if receipt is not None else ""),
    }
    if digest(dict(wire_packet)) != digest(projected):
        raise ValueError("Historical writer wire packet differs from its authenticated host encoding")


def write_phase(
    run: Any,
    *,
    selection: GuideSelection,
    prepared_plan: PreparedGuidePlan,
    packet: dict[str, Any],
    max_turns: int,
    name: str = "guide-draft-0",
    semantic_validator: Any = None,
) -> Any:
    """One whole-page writer; frozen research evidence is supplied by the host."""
    if (
        prepared_plan.selection_sha256 != digest(selection.model_dump(mode="json"))
        or prepared_plan.plan_sha256 != digest(prepared_plan.plan.model_dump(mode="json"))
        or prepared_plan.plan.page_id != selection.page_id
    ):
        raise ValueError("Prepare and freeze the actual selection/chapter plan before writing")
    audit_path = f"editorial/{selection.page_id}/{name}-metadata-audit.json"
    projected, audit = writer_packet_projection({**packet,
        "guide_selection": selection.model_dump(mode="json"),
        "summary_field_assignment": summary_field_assignment(selection),
        "prepared_plan": prepared_plan.model_dump(mode="json"),
        "planned_field_evidence_paths": planned_field_evidence_paths(selection, prepared_plan)},
        library=run.library, audit_path=audit_path)
    run.save(audit_path, audit)
    context_instruction = WRITER_CONTEXT_INSTRUCTION if "writer_context" in projected else ""
    return run.phase(
        selection.page_id,
        name,
        f"{selection.page_id}-writer",
        AuthorDraftPayload,
        POLICY + WRITE_INSTRUCTION + context_instruction,
        projected,
        terminal="submit_guide_draft",
        max_turns=max_turns,
        source_tools=False,
        semantic_validator=semantic_validator,
    )


LINK_REPAIR_INSTRUCTION = """Repair only the lore-link proposals for this frozen manuscript.
Return its exact bound_prose_sha256 and the replacement lore_links list. You cannot
rewrite text, evidence bindings, names, roles, destinations, visibility or card order.
Use only the supplied approved targets and source-observed labels. exact_phrase must
occur verbatim in its final text field and match an approved label. Normally omit
context_text; use it only when needed to distinguish ambiguous repeated names, and
then copy one unique exact passage containing the linked phrase exactly once.
approved_lore_targets is a column table: each rows item has the values named by
columns, in that order. Its evidence_ids establish observed names at exact link
destinations, not surrounding lore claims. writer_metadata_audit retains the full
host link catalog; it grants no new evidence or permission to change the manuscript.
The host attaches an original witness for the selected target and exact label.
context_evidence_ids is optional; supplied IDs must be offered originals.
Similar names or differently capitalized URLs are not proof that destinations
are equivalent. Witness originals must be actually supplied in this packet.
Keep useful verified link intentions; do not hide unresolved failures by
inventing targets, dropping all links or changing prose. The host compiles segments
and checks all identity, first-mention, overlap and disclosure rules afterward.
"""


def finalize_link_repair(
    bound: BoundAuthorProse,
    repair: LinkRepairPayload,
    *,
    library: SourceLibrary,
) -> PreparedDraft:
    """A repair can replace links, never the manuscript to which they belong."""
    repair = LinkRepairPayload.model_validate(repair.model_dump(mode="json"))
    if repair.bound_prose_sha256 != bound.bound_prose_sha256:
        raise ValueError("Link repair belongs to a different frozen manuscript")
    if bound.draft.lore_links and not repair.lore_links:
        raise ValueError(
            "Link repair removed every original link proposal; retain links_pending until useful links are resolved"
        )
    return finalize_bound_links(bound, repair.lore_links, library=library)


def link_repair_phase(
    run: Any,
    *,
    bound: BoundAuthorProse,
    error: str,
    max_turns: int,
    name: str = "guide-links-0",
) -> Any:
    """Conditional source-free repair using the existing writer role and allowance."""
    _validate_bound(bound, run.library)

    def validate(value: Any, ids: set[str]) -> None:
        repair = LinkRepairPayload.model_validate(value.model_dump(mode="json"))
        context_ids = {
            eid for occurrence in repair.lore_links for eid in occurrence.context_evidence_ids
        }
        if context_ids - ids:
            raise ValueError("Link repair context evidence was not delivered to this repair")
        prepared = finalize_link_repair(bound, repair, library=run.library)
        assert prepared.link_assembly is not None
        attached_ids = {
            eid for occurrence in prepared.link_assembly.assembled_proposals
            for eid in occurrence.context_evidence_ids
        }
        if attached_ids - ids:
            raise ValueError("Link repair attached witness was not delivered to this repair")

    page_id = (
        bound.draft.page.zone_id
        if isinstance(bound.draft.page, ZoneGuideV2)
        else bound.draft.page.instance_id
    )
    audit_path = f"editorial/{page_id}/{name}-metadata-audit.json"
    projected, audit = writer_packet_projection({
        **bound.source_packet,
        "bound_prose_sha256": bound.bound_prose_sha256,
        "frozen_page": bound.draft.page.model_dump(mode="json"),
        "frozen_field_evidence": [item.model_dump(mode="json") for item in bound.draft.field_evidence],
        "frozen_writer_gaps": [item.model_dump(mode="json") for item in bound.draft.writer_gaps],
        "plan_sha256": bound.plan_sha256,
        "selection_sha256": bound.selection_sha256,
        "approved_lore_targets": [item.model_dump(mode="json") for item in bound.lore_targets],
        "original_link_proposals": [item.model_dump(mode="json") for item in bound.draft.lore_links],
        "link_compilation_error": error,
    }, library=run.library, audit_path=audit_path)
    run.save(audit_path, audit)
    return run.phase(
        page_id,
        name,
        f"{page_id}-writer",
        LinkRepairPayload,
        POLICY + LINK_REPAIR_INSTRUCTION,
        projected,
        terminal="submit_guide_links",
        max_turns=max_turns,
        source_tools=False,
        semantic_validator=validate,
    )
