"""Independent source and newcomer review of the exact v2 guide views.

The source editor sees originals and the frozen inventories. Newcomer readers
see only one actual visible page at a time, without those originals or hidden
portraits. Each public faction/disclosure context gets its own reader decision,
even when prose is identical. These are editorial checks, never release approval.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, ValidationError

from pipeline.addon.guide_v2 import format_guide, project_guide, validate_guide
from pipeline.contracts.guide_v2 import DISCLOSURE_POLICY, InstanceGuideV2, ViewContext, ZoneGuideV2
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_authoring import (
    BoundAuthorProse,
    GuideSelection,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
    _evidence,
    _validate_bound,
    authored_fields,
    decode_prepared_guide_plan,
)
from pipeline.research.guide_cast import (
    OPENING_RELATIONSHIP_GUIDANCE,
    CastSemanticReview,
    FinalizedCast,
    RankCoverageDecision,
    rank_coverage_inputs,
    validate_rank_coverage_decisions,
)
from pipeline.research.guide_editorial_policy import EDITORIAL_POLICY, EDITORIAL_REVIEW_CALIBRATION
from pipeline.research.guide_inventory import _links_in_excerpt, _url
from pipeline.research.guide_maps import MAP_QUALIFICATION_REVIEW_POLICY
from pipeline.research.guide_research import guide_publication_scope_packet
from pipeline.research.guide_stories import (
    STORY_ACCOUNT_REASONING_POLICY,
    QuestObservation,
    StoryDecisionPayload,
    story_family_id,
)
from pipeline.research.models import EditorialModel, Finding, Question, Text
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.wire import expand_source_records

Page = ZoneGuideV2 | InstanceGuideV2
Verdict = Literal["supported", "revise", "uncertain"]
DIMENSIONS = (
    "section_purposes", "standalone_history", "causal_story", "introductions",
    "major_story_focus", "in_world_voice", "card_usefulness", "disclosure_surface",
)
CORE_PROSE_DIMENSIONS = tuple(dimension for dimension in DIMENSIONS if dimension != "card_usefulness")

AAG_APPLICABILITY_VERSION = "descriptive_aag_whole_guide_review.v1"
AAG_APPLICABILITY_INSTRUCTION = """Apply section_applicability to this new descriptive At-a-Glance field.
At a Glance gives a short, vivid picture of what the whole place is like to someone
who has never been there. It is not a lore lesson, history synopsis, current-affairs
briefing or requirement to introduce every unfamiliar name. History's causal
completeness, chronology, concept introductions and essential historical coverage
belong to History; do not impose those teaching duties on /at_a_glance/text.
Physical traces of change may describe a place without recounting the change.
No landmark, mood, sensory category, narrative theme or feature count is required.
The dedicated descriptive-section review owns its detailed impression and flow
scores. This scope clarification grants no acceptance or factual permission:
continue checking every At-a-Glance claim, version, local spoiler, in-world voice,
visible link and other exposed surface. Report concrete misleading or unreadable
wording and integration defects when the actual text demonstrates them. Do not
invent outside lore or override source/safety findings because a separate review
exists. All other sections keep their own normal purposes and coverage duties.
"""


def _aag_applicability(run: Any) -> dict[str, Any] | None:
    # Frozen opt-in preserves byte-identical historical reviewer requests.
    from pipeline.aag.guide_adapter import web_aag_enabled
    from pipeline.research.guide_aag_stage import (
        AAG_STAGE_PROFILE,
        LEGACY_AAG_STAGE_PROFILE,
        PLACE_AAG_STAGE_PROFILE,
    )

    if web_aag_enabled(run):
        return {"schema_version": "aag_web_applicability.v1",
            "policy_sha256": digest(AAG_APPLICABILITY_INSTRUCTION + AAG_WEB_SOURCE_INSTRUCTION),
            "field_path": "/at_a_glance/text", "purpose": "short whole-place description",
            "historical_teaching_duties": False, "separate_descriptive_quality_review": True,
            "field_proof_owner": "independently checked web component"}
    if getattr(run, "manifest", {}).get("frozen", {}).get("aag_stage_profile") not in {AAG_STAGE_PROFILE, LEGACY_AAG_STAGE_PROFILE, PLACE_AAG_STAGE_PROFILE}:
        return None
    return {"schema_version": AAG_APPLICABILITY_VERSION,
        "policy_sha256": digest(AAG_APPLICABILITY_INSTRUCTION),
        "field_path": "/at_a_glance/text", "purpose": "short whole-place description",
        "historical_teaching_duties": False,
        "separate_descriptive_quality_review": True,
        "whole_guide_source_and_safety_checks": "unchanged"}

SOURCE_INSTRUCTION = """Independently review the exact whole guide against original sources and its checked opening.
In private citation metadata, {source_pointer_ref: n} means the exact four-field SourcePointer at source_pointer_definitions[n]
(zero-based). Read that definition at each referring position. This is lossless citation bookkeeping, not a new source passage or proof
of a claim. source_review_metadata_audit retains the full original metadata; its artifact reference grants no source evidence.
Respect review_scope. For core_prose_diagnostic, review only the supplied prose fields and their projections. Entry inventories were
deliberately excluded: do not report absent cards, missing entry coverage or lack of map/roster research as defects in this diagnostic.
required_entries_reviewed means checking the actual frozen selected-entry set (which may be empty), not certifying a complete inventory.
Missing explanations for institutions or concepts actually named in the prose remain valid defects. Only complete_guide reviews certify
all required sections and independently qualified entry coverage under the rules below.
An explicit publication_scope records independent approval to withhold specified precision, not an answer to its retained research
question. Do not call that same uncertainty a missing essential answer merely because its original audit flag remains. Check that the
actual guide obeys the exclusion and still supplies the approved essential explanation. Reintroduced precision, weakened causal history
or any other unresolved essential obligation remains a real defect; the scope decision cannot excuse it.
question_target_catalog supplies host-derived semantic addresses for retained story groups and qualified route IDs, including
unpublished routes. Use those exact keys for questions about those decisions. These private addresses grant no source evidence,
map qualification or permission to publish a card. Do not invent an address from a name or unrelated context string.
The writer's citations and plan are proposals, not proof. Check every supplied authored field, including headings, names, card labels,
and both real conditional portraits. Group fields only when one reason and evidence genuinely support all of them. Every factual clause
must be supported, time-correct and safe for that field; one supported clause does not excuse another. Preserve useful public historical
causes from mixed paragraphs; do not discard a whole paragraph because it also discusses a later outcome. Expansion labels alone are not
the local opening. Do not back-project later titles, allegiance, identities, creation events or quest resolutions into earlier accounts.
Preserve required meanings when reviewing revisions: a newly generic or shorter sentence can be individually true while losing a necessary prior-action
condition or qualification from the approved context. Check those required meanings explicitly on every changed field. A source-backed
condition phrased as an ordinary in-world action is not forbidden game mechanics, and reader preference cannot make it optional.
An old fact quoted in later dialogue is not automatically a protected local discovery. Establish what the displayed claim would
reveal about the unfolding local account; dialogue order alone does not establish when that historical fact became known. Do not
require every supported historical description to prove universal knowledge at the entrance. Genuine discoveries remain protected.
Check causal completeness as well as the truth of included clauses: when the history introduces a central PRIOR choice, bargain or cause,
compare its account with the originals for the known, spoiler-safe consequence needed to understand that development. Report a missing
consequence when it leaves the history's own central question unanswered. If a dispensable setup creates the gap, consider removing
that setup coherently instead of expanding its supporting episode; preserve the essential explanation either way. Do not demand every
minor detail, resolve an unfolding story, or expose protected identities or later outcomes merely to make an account feel finished.
Judge History by the important explanation it teaches, not the number of facts or names it retains. A short supported account can omit
incidental names, quantities, routes, genealogy and intermediate events when their omission preserves the causal meaning. Do not add
them back merely because an earlier plan or source mentions them. Required safe meanings still need actual support and clear teaching.
Assess repetition and distracting background against that purpose; identify the concrete low-value material rather than imposing a
word quota. Restore a genuinely necessary cause or introduction with a concise clause, not a new biography or side story.
Audit all six exact projections: initial roles, eligibility, concealed names/images/URLs, safe personas, map/giver identity and coordinates,
landmark/parent routes and wiki links. Revealed portraits reveal identity/presence only, never future coercion, allegiance or endings.
For a map resolution with story_access, entry_ref identifies the narrative opening while the map/contact and optional map quest_id may
identify a separately proved acquisition offer. Verify the original opening-to-item-to-acquisition-contact chain and the exact physical
destination, faction, depiction and safe initial contact; a mapped NPC alone proves no story access. An author or recipient is not
automatically the issuing contact. Keep known mandatory conditions genuine: earlier meaningful same-story steps require tracing the
beginning, unrelated gates do not become the plot, and access_only is the exact verified item-acquisition offer. Do not require real
gates to be optional or invent an unconditional alternative. This static guide may describe truthful conditional access; it must not
promise personal availability, print an unlock walkthrough or expose a later discovery through its contact, text or map target.
For story_access.destination_mode=opening_contact, the map instead identifies the opening's explicitly directed initial meeting, with
no public giver label. Verify the complete applicable original Objectives and Description, item/self-starting introduction, exact NPC
identity and opening-safe presence, faction/frame and independent NPC coordinate proof. No activity may precede that first meeting;
clearly ordered later activity is allowed. An End field, completion dialogue, arbitrary objective or later appearance is insufficient.
Keep the author, acquisition giver and directed recipient distinct, and retain genuine private acquisition conditions. The binding
does not promise personal progress availability or turn the recipient's position into quest-Start/End evidence.
Each projections item retains its view key and context; look up its exact display using projection_displays[item.display_id].
Identical displays share that object. You may group their view keys in one assessment, but cover all six keys exactly once.
The public page still includes hidden records and both conditional portraits; review those as well as every distinct display.
Spoiler safety covers what the addon exposes: visible text, link labels and URLs/fragments, images, and any automatic preview. A safe
label and safe canonical URL are not forbidden merely because the external wiki article contains later events or identities. Deliberate
external reading is optional deeper reading through the wiki gateway, outside the addon's displayed-content spoiler guarantee. Do not
require stripping such links or warn about every external article; still reject a URL or automatic surface that itself reveals a secret.
observed_selected_wiki_links retains one strictly verified original witness per selected destination, not an exhaustive occurrence index.
Each referenced_evidence_id names an original already delivered here; full source originals remain the factual authority. These nominal
destination witnesses prove an observed intended link, not current page existence/resolution, unread lore or publication safety.
Independently reassess major/supporting story decisions, grouping and important exclusions against the actual story accounts in
story_context and their originals. Frozen selection constrains the writer; it does not prove editorial importance. Distinguish the
importance of a setting/activity from the importance of this account: theme relevance or a coherent arc alone does not warrant a major
invitation. Substantial cultural, social and personal accounts remain eligible without warfare or region-wide change. Report unsupported
promotions or grouping decisions as structural selection findings with the actual supplied group/page target; keep insufficient research
explicit rather than inventing significance or trying to fix selection by rewriting a card. This does not relax the required character floor.
Review required/selected entries against the frozen independent selection/cast, not the writer's chosen names. A hidden real record counts;
an omitted person or prose mention replacing a required card does not. A friendly encounter participant is not automatically Enemy.
For a concealed real identity behind an opening-safe public persona, the cast's observed_name is the revealed identity; a different
source-qualified persona may supply its default portrait. Verify original proof that both names denote the same actor and that the
public persona is known at the opening. A public persona mistakenly frozen as the protected canonical identity can suppress a useful
default card: report that as a structural cast-framing defect, rather than asking the writer to repeat the canonical name, clear the
spoiler flag or invent an alias. A historical name alone neither reveals nor establishes that actor's current presence. Preserve a
source-supported historical account, including its safe name/link, when it does not connect that historical figure to the concealed
current persona or presence. A matching name alone is not a spoiler finding; inspect the actual connection exposed by the display.
Initial roles describe the source-qualified starting relationship, not a later encounter rank. Audit a routine-appearance assessment
against its positive original proof: known_routine_appearance or routine_appearance_identity_reveal permits a basic identity/nature/site
purpose profile when appearance timing or reconstruction is not a significant plot revelation. It does not assert that a later-formed
body already exists at entry or permit a creation recipe. Require a concrete source-backed explanation of the substantial story reveal
before concealing the whole actor merely for appearing later. A plot-revealing later-created actor still retains its real opt-in record
with protected presence and no opening relationship badge; its private plans or historical identity alone do not expose its current
involvement. Check every surface for that actual secret and opt-in text for later coercion, creation triggers, turns or fates. A routine
classification must not evade a genuine identity or presence reveal; keep existing figures under their independently proved policy.
An original locating the first conversation deeper inside does not by itself establish a later arrival, creation or change of intent.
An existing participant's sourced current presence and purpose may be explained without staging that later meeting or its intervening
events. Do not impose an entrance-only knowledge cutoff; retain protection when originals actually establish a later local development.
Review the retained exclusions of non-required current roster participants too: ordinary denizen types need not become Characters,
but significant allies or other story participants must not disappear merely because they are not encounters. Flag an unsupported
exclusion or an omitted significant participant; accounting for a source row does not itself select a public character card.
Independently challenge optional inclusions too: an upstream significant label or verified name/location is not proof that a portrait
contributes to this instance's account. Use candidate.local_relation and its originals to judge meaningful story, cultural or operational
relevance; quiet family figures and functionally important staff need not drive the main plot. An unsupported optional inclusion is a
structural cast-selection finding: target the actual supplied page's /characters collection and identify its supplied actor key in the explanation.
Do not turn that membership issue into a portrait rewrite, invent importance or expose later actions to justify it. Preserve every
independently required encounter, duplicate form and distinct group member; this does not impose a relevance filter on that coverage floor.
rank_coverage_inputs, when supplied, asks for an explicit independent coverage decision for each retained rank-only uncertainty.
Check its exact cast, page, pending-record hashes and delivered originals. Approve only when every potentially required actor has a
fully qualified real record and the remaining question concerns private encounter rank alone. Identity, current incarnation, presence,
eligibility, initial relationship, disclosure and distinct-member coverage gaps still block; never approve an omitted possible encounter.
Require affirmative original evidence of credible current encounter risk; elite status, ordinary presence, missing rank information or
repeated database identifiers alone cannot turn an optional inhabitant into conservatively required coverage.
Read pending.original_questions themselves: a page-scoped question is not a blanket waiver, and its wording must not contain any of
those broader uncertainties. The marker's rank-only label and its upstream selection do not establish that judgment.
Return rank_coverage_decisions with the exact supplied bindings and original proof, or reject with a reason. Approval means that actor
coverage is sufficient despite unanswered rank; it neither answers the original question nor permits public rank or database claims.
These decisions are separate from the prose verdict: coverage may be approved while other findings still require revision. Missing,
rejected or stale decisions cannot qualify cast coverage. Use [] when no rank_coverage_inputs are supplied.
Retained external coordinate/media provenance is separate from MediaWiki quotations; do not invent an evidence ID or SourcePointer for it.
Give exactly one field assessment per supplied path and one projection assessment per view key, combining paths/keys when appropriate.
Supported assessments need actually delivered original evidence. Findings name actual defects, not successful checks. Unknown essential
facts remain material questions; uninvestigated sources are open, source_unavailable requires a real unavailable outcome. A pass cannot
coexist with unsupported fields/views, unreviewed required entries or unresolved material findings/questions. Submit the source review.
"""

SOURCE_CONTEXT_INSTRUCTION = """
The versioned story_context preserves ALL candidate coverage, story groupings,
joins, alternatives, exclusions, map/access and cast duties, not just selected cards.
writer_evidence_ids and chapter source_evidence_ids map the actual native citation
bindings to originals; the host retains exact source pointers and their audit.
These IDs and all other nominal proof references grant no factual permission:
supported assessments must cite literal original source_records delivered here or
through a later original-source tool result. Independently challenge the frozen
decisions against those originals. The omitted-original directory is host audit;
bounded source functions and supplied document/context bookmarks remain available.
"""


READER_INSTRUCTION = """Read this one displayed Lorebook page as a newcomer with little lore knowledge. No source or writer plan is supplied.
Do not assume another page, summary, wiki article or another disclosure setting supplies an explanation missing here. Judge every listed
reader dimension. History must teach its own important names and concepts, explain why developments happened and connect meaningful
chapters. A genuinely single coherent account may use one chapter; several developments compressed under one question-like heading do
not become good history by meeting a count. At a Glance gives a brief, natural description of what being in the whole place is like
to someone never there. An accurate scenery inventory, appended landmark, event synopsis or faction list can fail completely.
Identify the overall impression the actual words create and whether their selected details support it; do not prescribe a mood or
require a particular feature. Unsupported sensory embellishment and generic mood filler fail too. Currently gives brief regional
orientation with concise role/context introductions where needed; instance Overview vividly synthesizes identity, origins and defining
lore. Cards give useful concise local context and appealing in-world invitations, rather than biographies, mechanics or task lists.
An invitation's brief prior-action condition can be necessary to avoid misdirecting a reader. Do not ask to strip such a condition merely
because it mentions a referral or earlier help: an in-world qualification is not itself a quest walkthrough. You have no source evidence
that the condition is optional or that a simpler unconditional route exists. Judge confusing wording without erasing required meaning.
When history makes a past choice, bargain or cause central to its story, ask whether it explains the meaningful consequence or leaves its
own main question hanging. Flag the actual confusing omission without inventing a result. When an optional setup creates that gap,
consider coherent removal as well as explanation; do not automatically enlarge a side story. An ongoing conflict can properly remain
unresolved; this check never requires a later ending or the exposure of a concealed identity.
Distinguish an essential missing explanation from an intentional opening mystery or an attributed fear whose cause or outcome remains
unknown. Neither requires inventing an answer or mechanism. Use material severity when missing understanding genuinely impairs the
main account; optional context or wording clarification is minor and does not by itself fail an otherwise understandable dimension.
The page should focus on substantial place-shaping stories, not incidental names or a universal warfare template. All lore and labels
read as an in-world regional guide/history book, without players, bosses, quests, unlocks or narrative-production knowledge.
History should deliver the shortest clear account of those stories. Fewer well-chosen subjects with brief introductions are preferable
to dense lists of names or long introductory detours. Notice repeated premises, conclusions, inventories and side stories that obscure
the main explanation. Do not demand omitted optional details simply to increase coverage; identify what the reader actually fails to
understand. Length alone is not an accuracy defect, and a short paragraph is not incomplete merely because it is short. Any length
guidance applies only to History and never reduces required cards, faction handling, source checks or spoiler protection.
Judge only this visible projection. Do not demand concealed names or infer absent people from an empty section. The normal reveal control
is not evidence of a particular secret. Note any visible implication of future allegiance, identity, outcomes or creation triggers.
The supplied public context records the reader's faction and deliberate conceal/reveal choice. A deliberately revealed view may
show identity/presence; that choice never permits later acts, allegiance changes or fates. Judge those boundaries independently.
Faction filtering can legitimately leave no Local Affairs cards or heading. Judge the usefulness of cards actually shown; absence alone
does not establish missing eligible coverage. Do not infer omitted entries, eligibility or inventory completeness from this projection.
The independent source editor checks selection completeness and faction eligibility against the full records and originals.
A significant plot-revealing return or restoration can be exposed without narrating its arrival. Identify the meaningful revelation
the display actually gives away; a routine threat's profile, room order or appearance timing alone is not evidence of a secret. Do not
invent a hidden identity, role change or concealed participant merely because the reader has not personally met someone at entry.
Review only what the addon exposes, including link labels, URLs/fragments, images and automatic previews. Do not treat a safe external
wiki link as a spoiler just because the article, when deliberately read outside the addon, may discuss later events or identities.
Record actual confusing/weak/misleading text as findings with exact visible paths; successful checks belong in reasons, not findings.
Assess exactly the dimensions listed in this packet, once each. In core_prose_diagnostic, absent entry cards and inventory completeness
are outside scope; do not turn their intentional exclusion into a section_purposes or other prose defect. Unexplained concepts actually
used in the prose remain in scope. A diagnostic pass judges only this prose, never complete-guide readiness. A pass cannot coexist with
a failed applicable dimension or unresolved material finding. Submit the reader review.
"""

SOURCE_INSTRUCTION += "\n\n" + MAP_QUALIFICATION_REVIEW_POLICY + "\n\n" + STORY_ACCOUNT_REASONING_POLICY
SOURCE_INSTRUCTION += "\n\nOpening character relationship meanings and proof requirements:\n" + OPENING_RELATIONSHIP_GUIDANCE
SOURCE_INSTRUCTION += """\nAn upstream role qualification is not factual authority for this review. Independently check the
delivered originals and counterevidence under these same meanings; reject unsupported actor, version, opening, phase or audience
applicability. Qualified ordinary hostility does not additionally require faction loyalty or a separate plot conflict.
"""
SOURCE_INSTRUCTION += "\n\nProduct criteria for assessing the guide:\n" + EDITORIAL_POLICY + "\n" + EDITORIAL_REVIEW_CALIBRATION
READER_INSTRUCTION += "\n\nProduct criteria for assessing the displayed page:\n" + EDITORIAL_POLICY + "\n" + EDITORIAL_REVIEW_CALIBRATION
READER_INSTRUCTION += """\n\nField-specific reader calibration: At a Glance appears beneath the location's name on a compact card.
A clear, natural noun-phrase caption is an approved format. Do not flag it as a fragment or demand an explicit subject merely to
make it a declarative sentence. This applies to the descriptive card, not to broken or confusing prose elsewhere. All existing
accuracy, readability, in-world perspective and local-spoiler checks remain in force.
For causal understanding, a known immediate objective and observable actions can be sufficient. Curiosity about a person's private
motive is not itself a missing essential explanation. Treat it as a defect only when necessary, supported, relevant meaning has been
omitted or the actual wording implies an unsupported motive. Identify the concrete missing connection when the account genuinely
cannot be followed; do not require invented psychology, future revelations or an uncertainty disclaimer merely to answer curiosity.
"""


class FieldAssessment(EditorialModel):
    field_paths: Annotated[list[Text], Field(min_length=1)]
    verdict: Verdict
    evidence_ids: list[Text]
    reason: Text


class ProjectionAssessment(EditorialModel):
    view_keys: Annotated[list[Text], Field(min_length=1)]
    verdict: Verdict
    evidence_ids: list[Text]
    reason: Text


class GuideSourceReview(EditorialModel):
    disposition: Literal["pass", "revise", "blocked"]
    fields: list[FieldAssessment]
    projections: list[ProjectionAssessment]
    required_entries_reviewed: bool
    findings: list[Finding]
    open_questions: list[Question]
    notes: list[Text]
    rank_coverage_decisions: list[RankCoverageDecision] = Field(default_factory=list)


class ReaderDimension(EditorialModel):
    dimension: Literal[
        "section_purposes", "standalone_history", "causal_story", "introductions",
        "major_story_focus", "in_world_voice", "card_usefulness", "disclosure_surface",
    ]
    verdict: Literal["pass", "revise", "blocked"]
    reason: Text


class GuideReaderReview(EditorialModel):
    disposition: Literal["pass", "revise", "blocked"]
    dimensions: list[ReaderDimension]
    findings: list[Finding]
    notes: list[Text]


@dataclass(frozen=True)
class GuideReviewView:
    key: str
    context: ViewContext
    display_sha256: str
    display: dict[str, Any]
    markdown: str


@dataclass(frozen=True)
class ReaderDecision:
    view_keys: tuple[str, ...]
    display_sha256: str
    review: GuideReaderReview
    phase_path: str


@dataclass(frozen=True)
class GuideReviewResult:
    page_sha256: str
    selection_sha256: str
    plan_sha256: str
    source_packet_sha256: str
    disclosure_policy: str
    views: tuple[GuideReviewView, ...]
    source_review: GuideSourceReview
    reader_reviews: tuple[ReaderDecision, ...]
    phase_paths: tuple[str, ...]
    offered_evidence_ids: tuple[str, ...]
    gaps: tuple[str, ...]
    cast_semantic_review: CastSemanticReview | None
    rank_coverage_gaps: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.gaps


def guide_review_views(page: Page) -> tuple[GuideReviewView, ...]:
    """Keep every supported view, even when its actual display is identical."""
    parsed = validate_guide(page)
    result = []
    for faction in ("Alliance", "Horde", "unknown"):
        for disclosure in ("concealed", "revealed"):
            context = ViewContext.model_validate({"faction": faction, "disclosure": disclosure})
            display = project_guide(parsed, context)
            result.append(GuideReviewView(
                key=f"view-{faction.lower()}-{disclosure}", context=context,
                display_sha256=digest(display), display=display, markdown=format_guide(parsed, context),
            ))
    return tuple(result)


def _source_projections(views: tuple[GuideReviewView, ...]) -> dict[str, Any]:
    """Share exact display objects while retaining every faction/disclosure context."""
    displays: dict[str, dict[str, Any]] = {}
    projections = []
    for view in views:
        displays.setdefault(view.display_sha256, view.display)
        projections.append({"key": view.key, "context": view.context.model_dump(mode="json"),
                            "display_sha256": view.display_sha256, "display_id": view.display_sha256})
    return {"projections": projections, "projection_displays": displays}


def _material(findings: list[Finding], questions: list[Question] | None = None) -> list[str]:
    return [finding.explanation for finding in findings if finding.severity == "material"] + [
        question.question for question in questions or [] if question.material and question.status != "resolved"
    ]


def validate_source_review(review: GuideSourceReview, *, field_paths: set[str], view_keys: set[str],
        aag_web_review: Mapping[str, Any] | None = None) -> None:
    checked = [path for assessment in review.fields for path in assessment.field_paths]
    projected = [key for assessment in review.projections for key in assessment.view_keys]
    if len(checked) != len(set(checked)) or set(checked) != field_paths:
        raise ValueError("Source review must cover every exact authored field once")
    if len(projected) != len(set(projected)) or set(projected) != view_keys:
        raise ValueError("Source review must cover all six exact projections once")
    assessments: list[FieldAssessment | ProjectionAssessment] = [*review.fields, *review.projections]
    for assessment in assessments:
        web_owned = (aag_web_review is not None and isinstance(assessment, FieldAssessment)
            and assessment.field_paths == ["/at_a_glance/text"]
            and aag_web_review.get("schema_version") == "aag_web_whole_review.v1")
        if assessment.verdict == "supported" and not assessment.evidence_ids and not web_owned:
            raise ValueError("Supported source assessments require original evidence")
    issues = _material(review.findings, review.open_questions)
    issues.extend("Independent rank-only coverage was rejected: " + decision.row_key
                  for decision in review.rank_coverage_decisions if decision.disposition == "reject")
    issues.extend(assessment.reason for assessment in assessments
                  if assessment.verdict != "supported")
    if not review.required_entries_reviewed:
        issues.append("Independent required-entry coverage was not reviewed")
    if (review.disposition == "pass") == bool(issues):
        raise ValueError("Source disposition contradicts its actual material findings or coverage")


def validate_reader_review(review: GuideReaderReview, *, applicable_dimensions: tuple[str, ...] = DIMENSIONS) -> None:
    dimensions = [item.dimension for item in review.dimensions]
    if len(dimensions) != len(set(dimensions)) or set(dimensions) != set(applicable_dimensions):
        raise ValueError("Reader review must assess each declared story/reader dimension once")
    if any(finding.evidence_ids for finding in review.findings):
        raise ValueError("A source-free reader cannot cite source evidence")
    issues = _material(review.findings)
    issues.extend(item.reason for item in review.dimensions if item.verdict != "pass")
    if (review.disposition == "pass") == bool(issues):
        raise ValueError("Reader disposition contradicts its actual material findings")


def _reader_fields(display: dict[str, Any]) -> list[dict[str, str]]:
    """Only rendered prose/labels, never hidden records or technical IDs."""
    result = []

    def visit(value: Any, path: str = "") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = path + "/" + key.replace("~", "~0").replace("/", "~1")
                if key in {"segments", "references", "map_target"}:
                    continue
                if key in {"name", "text", "heading", "type_label", "title", "giver_name", "role"} and isinstance(child, str):
                    result.append({"key": child_path, "text": child})
                else:
                    visit(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, path + "/" + str(index))

    visit(display)
    return result


def _visible_links(value: Any, path: str = "") -> list[dict[str, str]]:
    result = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = path + "/" + key
            if key == "wiki_url" and isinstance(child, str):
                result.append({"key": child_path, "url": child})
            else:
                result.extend(_visible_links(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.extend(_visible_links(child, path + "/" + str(index)))
    return result


def _references_only(value: Any) -> Any:
    """Private proof references cannot grant an original passage by themselves."""
    if isinstance(value, dict):
        return {("referenced_evidence_id" if key == "evidence_id" else key): _references_only(child)
                for key, child in value.items()}
    if isinstance(value, list):
        return [_references_only(child) for child in value]
    return value


def _selected_wiki_link_bindings(selection: GuideSelection, library: Any, packet: dict[str, Any]) -> list[dict[str, Any]]:
    """Expose one original witness per accepted URI, without granting evidence."""
    if library is None or not callable(getattr(library, "list_links", None)):
        return []  # No original-link recovery capability can establish a binding.

    def destination_key(url: str) -> tuple[str, str]:
        return _url(url)[0], unquote(urlsplit(url).fragment)

    destinations: dict[tuple[str, str], dict[str, list[str]]] = {}
    for item in _visible_links(selection.model_dump(mode="json")):
        destinations.setdefault(destination_key(item["url"]), {}).setdefault(item["url"], []).append(item["key"])
    wire = packet.get("source_records", [])
    rows = expand_source_records(wire) if isinstance(wire, dict) else wire
    offered = {row["evidence_id"] for row in rows}
    bindings = []
    witnessed: set[str] = set()
    for row in rows:
        eid = row["evidence_id"]
        try:
            _evidence(library, [eid], offered)
        except ValueError:
            continue
        original = library.record(eid)
        if any(row.get(key) != original.get(key) for key in (
            "document_id", "block_id", "block_index", "field_id", "start", "end", "text",
        )):
            continue
        for link in _links_in_excerpt(library, original):
            try:
                accepted = destinations.get(destination_key(link["url"]), {})
            except ValueError:
                continue
            if not link.get("origins"):
                continue
            for url, paths in accepted.items():
                if url in witnessed:
                    continue
                bindings.append({
                    "selection_paths": paths, "accepted_destination": url,
                    "referenced_evidence_id": eid, "document_id": row["document_id"],
                    "observed_label": link.get("text", link.get("anchor_text", "")),
                    "observed_target": link.get("href", link["url"]), "observed_url": link["url"],
                    "captured_block_range": {"block_id": link.get("block_id"),
                        "start": link.get("start"), "stop": link.get("stop")},
                    "original_origins": link["origins"],
                })
                witnessed.add(url)
    return bindings


AAG_VISUAL_SOURCE_INSTRUCTION = """The declared aag_visual_review supplies checked image-derived material only for
/at_a_glance/text. Independently inspect the attached pixels and their actual source/frame qualifications;
the earlier observation is not self-authenticating. Attachment order follows image_assets. Visual observation
IDs may support only that exact caption field or its unchanged presence in the declared projection keys.
Assess that field separately from body fields. Keep observations outside source_records. Do not use them
as proof for History, other prose, named links or unrelated facts. A visual finding targets this field;
a visual question uses this field's exact path in affected_keys. Textual claims retain exact original proof.
Previous approval does not force your verdict: report image contradictions, uncertain applicability or
local-to-regional exaggeration. The six reader roles receive no images or private source material.
"""

AAG_WEB_SOURCE_INSTRUCTION = """The declared aag_web_review is the exact independently checked owner of
/at_a_glance/text. It uses general web research, with a separate native factual/local-spoiler assessment;
its source accounts are labeled model-reported support, not captured wiki originals. Read that substantive
assessment and its support/limits. This field therefore has no wiki writer_evidence_ids: assess it in its
own FieldAssessment and leave evidence_ids empty when relying on this exact component. Do not invent wiki
IDs, treat missing captured excerpts alone as a defect, or impose the history writer's teaching duties.
This does not force a supported verdict: report actual contradictions, wrong depiction, local spoilers,
unresolved support or changed text/link semantics, targeting /at_a_glance/text for the fresh AAG owner.
Every other field and whole projection retains ordinary original-source requirements; this component
does not authorize claims in the guide body or its other fields.
"""


def build_aag_visual_source_context(*, caption: Any, bound: BoundAuthorProse,
        prepared: PreparedDraft, basis: Any, library: Any) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Reproduce only the exact composed caption's private visual proof."""
    from pipeline.research.guide_aag_caption import validate_aag_caption
    from pipeline.research.guide_aag_review import source_review_packet
    from pipeline.research.guide_delivery import packet_original_records
    from pipeline.research.guide_descriptive import _frame

    validate_aag_caption(caption, library=library)
    marker = bound.source_packet.get("aag_visual_component")
    if (caption.schema_version not in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"} or not marker
            or marker.get("caption_component_sha256") != caption.component_sha256
            or prepared.page.at_a_glance.text != caption.result.text
            or bound.draft.page.at_a_glance.text != caption.result.text
            or prepared.field_sources.get("/at_a_glance/text") != caption.field_sources.get("/at_a_glance/text")
            or not caption.brief.visual_observations):
        raise ValueError("Whole-guide visual review needs its exact bound At-a-Glance component")
    source = source_review_packet(caption=caption, package=caption.package, brief=caption.brief, library=library,
        current_frame=_frame(basis), current_originals=packet_original_records(basis.source_packet),
        **({"safety_only": True} if caption.schema_version == "prepared_aag_caption.v4" else {}))
    # Full private observations remain checking context, but they cannot create
    # permissions absent from the writer's selected material.
    source["visual_observations"] = source["writer_visual_observations"]
    projections = [view.key for view in guide_review_views(prepared.page) if any(
        row["key"] == "/at_a_glance/text" and row["text"] == caption.result.text
        for row in _reader_fields(view.display))]
    context = {"schema_version": "aag_whole_source_review.v1", "caption_component_sha256": caption.component_sha256,
        "bound_prose_sha256": bound.bound_prose_sha256, "projection_keys": projections,
        "source_context": {key: value for key, value in source.items() if key != "source_records"}}
    return context, packet_original_records(source)


def validate_aag_whole_source_delivery(context: Mapping[str, Any], directory: Any, operation_id: str) -> None:
    from pipeline.research.visual_evidence import image_delivery_from_operation

    if context.get("schema_version") != "aag_whole_source_review.v1":
        raise ValueError("Unknown whole-guide visual review proof")
    delivery = image_delivery_from_operation(directory, operation_id)
    expected = [(row["id"], row["bytes_sha256"]) for row in context["source_context"]["image_assets"]]
    if [(row.asset_id, row.bytes_sha256) for row in delivery.attachments] != expected:
        raise ValueError("Whole-guide source reviewer did not receive its exact bound pixels")


def _validate_supported_originals(review: GuideSourceReview, library: Any, offered: set[str], *,
        aag_visual_review: Mapping[str, Any] | None = None) -> None:
    visual = ({row["id"] for row in aag_visual_review["source_context"]["visual_observations"]}
        if aag_visual_review else set())
    projection_keys = set(aag_visual_review["projection_keys"]) if aag_visual_review else set()
    if visual & offered:
        raise ValueError("Visual source IDs cannot enter textual original authority")
    assessments: list[FieldAssessment | ProjectionAssessment] = [*review.fields, *review.projections]
    for assessment in assessments:
        if visual & set(assessment.evidence_ids):
            if (isinstance(assessment, FieldAssessment) and assessment.field_paths != ["/at_a_glance/text"]
                    or isinstance(assessment, ProjectionAssessment) and set(assessment.view_keys) - projection_keys):
                raise ValueError("Visual source proof cannot authorize body fields or unrelated projections")
        if assessment.verdict != "supported":
            continue
        for eid in assessment.evidence_ids:
            if eid in visual:
                continue
            if eid not in offered:
                raise ValueError("Supported review evidence was not delivered to this role")
            record = library.record(eid)
            pointer = library.pointer_for(eid)
            if (pointer is None or record.get("pointer_status") != "resolved"
                    or record.get("source_provenance") == "legacy_derived_parser_observation"
                    or library.resolve(pointer, document_id=record["document_id"])["text"] != record["text"]):
                raise ValueError("Supported review assessments require exact original passages, not context-only or derived records")
    for finding in review.findings:
        if visual & set(finding.evidence_ids) and any(
                target.field_or_null != "/at_a_glance/text" for target in finding.targets):
            raise ValueError("Visual source findings must target At-a-Glance")
    for question in review.open_questions:
        if visual & set(question.evidence_ids) and set(question.affected_keys) != {"/at_a_glance/text"}:
            raise ValueError("Visual source questions must target At-a-Glance")


def _coverage_gaps(page: Page, selection: GuideSelection, cast: FinalizedCast | None, *, owner_inputs: Any = None) -> list[str]:
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting

    rank_drafting = provisional_rank_drafting(owner_inputs, selection)
    gaps = [] if rank_drafting is not None else list(selection.inventory_gaps)
    if not selection.inventory_complete and rank_drafting is None:
        gaps.append("Independent selected-entry inventory is incomplete")
    actual_id = page.zone_id if isinstance(page, ZoneGuideV2) else page.instance_id
    if actual_id != selection.page_id:
        raise ValueError("Review selection belongs to another guide")
    collections = ((page.landmarks, selection.landmarks), (page.story_invitations, selection.story_invitations)) if isinstance(page, ZoneGuideV2) else ((page.characters, selection.characters),)
    if any({item.id for item in actual} != {item.id for item in expected} for actual, expected in collections):
        gaps.append("Actual guide omits or invents a frozen selected entry")
    if isinstance(page, InstanceGuideV2):
        if page.parent_zone_id != selection.parent_zone_id:
            gaps.append("Actual instance parent differs from frozen navigation")
        if cast is not None:
            if cast.inventory.page_id != page.instance_id:
                raise ValueError("Independent cast belongs to another instance")
            gaps.extend(cast.gaps)
            if {actor.id for actor in cast.inventory.actors} - {entry.id for entry in page.characters}:
                gaps.append("Independent required/selected cast lacks real character records")
    return gaps


def source_review_packet_projection(packet: Mapping[str, Any], *, audit_path: str,
        assignment_audit: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Share exact typed citation metadata without changing originals or public data."""
    from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt

    projected, receipt = project_owner_handoff_receipt(packet)
    audit: dict[str, Any] = {"schema_version": "guide_source_review_metadata_audit.v1",
        "original_packet_digest": digest(packet), "source_pointer_occurrences": []}
    if receipt is not None:
        audit["owner_input_handoff"] = receipt
    if assignment_audit is not None:
        audit["assignment"] = deepcopy(dict(assignment_audit))
    definitions: list[dict[str, Any]] = []
    indices: dict[bytes, int] = {}

    def encode(value: Any, path: tuple[str | int, ...]) -> Any:
        if not isinstance(value, dict) or set(value) != set(SourcePointer.model_fields):
            return value
        try:
            SourcePointer.model_validate(value, strict=True)
        except ValidationError:
            return value
        key = canonical_bytes(value)
        if key not in indices:
            indices[key] = len(definitions)
            definitions.append(deepcopy(value))
        audit["source_pointer_occurrences"].append({"path": list(path), "value": deepcopy(value)})
        return {"source_pointer_ref": indices[key]}

    def slot(value: Any, parts: tuple[str | None, ...], path: tuple[str | int, ...] = ()) -> Any:
        if not parts:
            return encode(value, path)
        part, rest = parts[0], parts[1:]
        if part is None and isinstance(value, list):
            for index, child in enumerate(value):
                value[index] = slot(child, rest, (*path, index))
        elif isinstance(part, str) and isinstance(value, dict) and part in value:
            value[part] = slot(value[part], rest, (*path, part))
        return value

    # These are SourcePointer fields in the existing authoring/inventory types.
    # Never scan arbitrary JSON, original records, display objects or map data.
    paths: list[tuple[str | None, ...]] = [
        ("authored_fields", None, "writer_source_refs", None),
        ("chapter_plan", "plan", "chapters", None, "source_refs", None),
        ("chapter_plan", "single_chapter_sources", None),
    ]
    for prefix in (("story_context", "candidate_inventory"), ("candidate_inventory",)):
        for collection in ("candidates", "coverage"):
            paths.append((*prefix, collection, None, "source_evidence", None, "source_ref"))
    for prefix in (("independent_cast",), ("story_context", "independent_cast")):
        paths.append((*prefix, "inventory", "actors", None, "source_refs", None))
        for collection in ("actors", "rows", "pending_rank_coverage"):
            paths.append((*prefix, collection, None, "source_evidence", None, "source_ref"))
        paths.append((*prefix, "source_coverage", None, "source_ref"))
    for path in paths:
        slot(projected, path)
    if definitions:
        projected["source_pointer_definitions"] = definitions
    if "source_selection" in projected:
        manifest = projected["source_selection"]
        audit["source_selection"] = deepcopy(manifest)
        keys = ("mandatory_evidence_ids", "selected_evidence_ids", "omitted_evidence_ids") if assignment_audit is not None else (
            "mandatory_evidence_ids", "selected_evidence_ids")
        for key in keys:
            if key in manifest:
                manifest[key.removesuffix("_ids") + "_count"] = len(manifest.pop(key))
    projected["source_review_metadata_audit"] = {
        "artifact_path": audit_path, "artifact_digest": digest(audit),
        "note": "Exact original citation metadata and source-selection lists remain in the host audit. "
                "The dictionary and this provenance reference grant no additional source evidence or review approval.",
    }
    return projected, audit


class GuideSourceQuestionTarget(EditorialModel):
    """A private decision address, not evidence or an approved public card."""

    kind: Literal["story_group", "story_route"]
    key: Text
    group_key: Text
    route_key: Text | None = None
    quest_key: Text


def _story_question_targets(page_id: str, entries: Any) -> list[GuideSourceQuestionTarget]:
    """Use the same group-owned route namespace as map qualification."""
    if entries is None or entries.story_decisions is None:
        return []
    decisions = StoryDecisionPayload.model_validate(entries.story_decisions)
    quests = [QuestObservation.model_validate(quest) for quest in entries.quests]
    lookup = {quest.key: quest for quest in quests}
    if len(lookup) != len(quests):
        raise ValueError("Source review question targets require unique observed quest keys")
    targets = []
    for group in decisions.groups:
        if group.identity_anchor_quest_key not in lookup:
            raise ValueError("Source review question target has no observed story anchor")
        family = story_family_id(page_id, lookup[group.identity_anchor_quest_key])
        targets.append(GuideSourceQuestionTarget(kind="story_group", key=group.key,
            group_key=group.key, quest_key=group.identity_anchor_quest_key))
        for entry in group.entries:
            if entry.quest_key not in lookup:
                raise ValueError("Source review question target has no observed entry quest")
            targets.append(GuideSourceQuestionTarget(kind="story_route", key=family + "-" + entry.route_key,
                group_key=group.key, route_key=entry.route_key, quest_key=entry.quest_key))
    if len({target.key for target in targets}) != len(targets):
        raise ValueError("Source review question targets must have unique qualified keys")
    return targets


def review_guide(
    run: Any, *, prepared_draft: PreparedDraft, selection: GuideSelection,
    prepared_plan: PreparedGuidePlan, basis: Any, cast: FinalizedCast | None = None,
    story_context: Mapping[str, Any] | None = None, max_turns: int = 2,
    phase_prefix: str = "guide-review-0", source_tools: bool = True,
    bound_prose: BoundAuthorProse | None = None, plan_proposal: PlanProposal | None = None,
    entries: Any = None, selection_proposal: Any = None, owner_inputs: Any = None,
    current_delivery_records: Mapping[str, dict[str, Any]] | None = None,
    effective_public_obligations: Any = None,
    aag_caption: Any = None,
) -> GuideReviewResult:
    """Use the run's ordinary review allowance; make no release approval.

    Budget at least one source decision plus one for each public view context,
    with the normal retry/correction reserve. No allowance is created here.
    The caller must refresh basis.source_packet with actual original records for
    the final plan/draft/cast/story proofs; private proof references are not
    substitutes for delivering those passages to this independent reviewer.
    """
    draft = PreparedDraft.model_validate(prepared_draft.model_dump(mode="json"))
    aag_applicability = _aag_applicability(run)
    applicability_instruction = "\n\n" + AAG_APPLICABILITY_INSTRUCTION if aag_applicability else ""
    selected = GuideSelection.model_validate(selection.model_dump(mode="json"))
    plan = decode_prepared_guide_plan(prepared_plan)
    page = validate_guide(draft.page)
    page_hash, selection_hash = digest(page.model_dump(mode="json")), digest(selected.model_dump(mode="json"))
    if (draft.page_sha256 != page_hash or draft.selection_sha256 != selection_hash
            or plan.selection_sha256 != selection_hash or draft.plan_sha256 != plan.plan_sha256
            or plan.plan_sha256 != digest(plan.plan.model_dump(mode="json"))):
        raise ValueError("Exact draft, chapter plan or frozen selection changed before review")
    if [chapter.id for chapter in page.history_sections] != [chapter.id for chapter in plan.plan.chapters]:
        raise ValueError("Actual history differs from the frozen chapter plan")
    if max_turns < 1:
        raise ValueError("A positive existing phase allowance is required")
    publication_scope = {**basis.source_packet.get("publication_scope", {}),
        **guide_publication_scope_packet(basis, offered_evidence_ids=getattr(basis, "offered_evidence_ids", ()))}
    assignment = None
    review_sources = basis.source_packet
    visual_context = None
    web_context = None
    visual_originals: dict[str, dict[str, Any]] = {}
    visual_ids: set[str] = set()
    if bound_prose is not None and bound_prose.source_packet.get("aag_web_component"):
        from pipeline.aag.guide_adapter import (
            validate_web_component,
            web_field_binding,
            web_review_context,
        )

        if getattr(aag_caption, "schema_version", None) != "aag_web_component.v1":
            raise ValueError("Fresh whole-guide review requires its exact web component")
        validate_web_component(aag_caption, basis=basis)
        if (bound_prose.source_packet["aag_web_component"] != web_field_binding(aag_caption)
                or draft.page.at_a_glance.text != aag_caption.result.text
                or draft.page.at_a_glance.segments):
            raise ValueError("Whole-guide AAG text, links or proof changed after independent checking")
        web_context = web_review_context(aag_caption)
    if bound_prose is not None and bound_prose.source_packet.get("aag_visual_component"):
        if aag_caption is None:
            raise ValueError("Visual whole-guide review requires its bound caption component")
        visual_context, visual_originals = build_aag_visual_source_context(caption=aag_caption,
            bound=bound_prose, prepared=draft, basis=basis, library=run.library)
        visual_ids = {row["id"] for row in visual_context["source_context"]["visual_observations"]}
    if bound_prose is not None:
        from pipeline.research.guide_delivery import packet_original_records
        from pipeline.research.guide_owner_inputs import handoff_sources
        from pipeline.research.guide_research import select_guide_sources
        from pipeline.research.guide_source_review_context import build_source_review_assignment

        if plan_proposal is None:
            raise ValueError("Source review needs its actual native chapter evidence")
        if draft.mode != "core_prose_diagnostic" and (entries is None or entries.cast != cast):
            raise ValueError("Source review cast differs from its complete qualified context")
        _validate_bound(bound_prose, run.library)
        for binding in bound_prose.draft.field_evidence:
            if visual_context and binding.field_path == "/at_a_glance/text":
                from pipeline.research.guide_aag_caption import aag_caption_evidence_pointers

                pointers = aag_caption_evidence_pointers(binding.evidence_ids, package=aag_caption.package,
                    brief=aag_caption.brief, library=run.library)
            else:
                pointers = _evidence(run.library, binding.evidence_ids, bound_prose.offered_evidence_ids)
            if pointers != draft.field_sources.get(binding.field_path, []):
                raise ValueError("Source review native field evidence differs from its bound pointers")
        proposed_chapters = {chapter.id: chapter for chapter in plan_proposal.chapters}
        plan_ids = (set(owner_inputs.authorized_original_ids) | set(current_delivery_records or {})
                    if owner_inputs is not None else set(basis.offered_evidence_ids) | set(bound_prose.offered_evidence_ids))
        for chapter in plan.plan.chapters:
            if (chapter.id not in proposed_chapters or _evidence(run.library, proposed_chapters[chapter.id].evidence_ids,
                    plan_ids) != chapter.source_refs):
                raise ValueError("Source review native plan evidence differs from its bound pointers")
        if _evidence(run.library, getattr(plan_proposal, "single_chapter_evidence_ids", []), plan_ids) != plan.single_chapter_sources:
            raise ValueError("Source review single-chapter evidence differs from its bound pointers")
        assignment = build_source_review_assignment(basis=basis, selection=selected, prepared_plan=plan,
            bound_prose=bound_prose, prepared_draft=draft, plan_proposal=plan_proposal, entries=entries,
            selection_proposal=selection_proposal, publication_scope=publication_scope,
            effective_public_obligations=effective_public_obligations,
            **({"aag_visual_ids": visual_ids} if visual_context else {}))
        if owner_inputs is not None:
            from pipeline.research.guide_workflow import validate_authoring_owner_inputs

            owner_inputs.validate()
            if (owner_inputs.selection != selected or owner_inputs.entries != entries
                    or owner_inputs.selection_proposal != selection_proposal):
                raise ValueError("Source review context differs from its verified owner state")
            validate_authoring_owner_inputs(owner_inputs, basis, selected, library=run.library, extra_packet={
                "candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
                "selection_proposal": selection_proposal.model_dump(mode="json"),
                "independent_cast": cast.model_dump(mode="json") if cast else None,
                "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
                "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
                "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}})
            review_sources = handoff_sources(owner_inputs, current_delivery_records or {}, assignment.required_original_ids,
                max_chars=run.config.editorial_input_target, max_records=1024, library=run.library)
        else:
            # Explicit core-prose/isolated callers retain their actual source
            # eligibility; no cache-wide or nominal-reference permission union.
            allowed = set(basis.offered_evidence_ids) | set(bound_prose.offered_evidence_ids) | set(packet_original_records(basis.source_packet))
            review_sources = select_guide_sources(run.library, offered_evidence_ids=allowed,
                required_evidence_ids=assignment.required_original_ids,
                max_chars=run.config.editorial_input_target, max_records=1024)
    if visual_context:
        from pipeline.research.guide_delivery import merge_original_records, packet_original_records

        records = merge_original_records(packet_original_records(review_sources), visual_originals)
        review_sources = {**review_sources, "source_records": list(records.values())}
        for key in ("units", "registry_evidence", "orientation"):
            review_sources.pop(key, None)
    views = guide_review_views(page)
    core_diagnostic = draft.mode == "core_prose_diagnostic"
    applicable_dimensions = CORE_PROSE_DIMENSIONS if core_diagnostic else DIMENSIONS
    fields = authored_fields(page)
    field_inventory = [{"key": path, "field_path": path, "text": text,
                        "writer_source_refs": [pointer.model_dump(mode="json") for pointer in draft.field_sources.get(path, [])]}
                       for path, text in fields.items()]
    independent_cast = _references_only(cast.model_dump(mode="json")) if cast is not None and not core_diagnostic else None
    review_story_context = _references_only(dict(story_context or {})) if not core_diagnostic else {}
    if assignment is not None:
        field_inventory = [{"key": path, "field_path": path, "text": text,
                            "writer_evidence_ids": list(assignment.field_original_ids[path])} for path, text in fields.items()]
        review_story_context = _references_only(assignment.context.model_dump(mode="json"))
        independent_cast = review_story_context.pop("independent_cast")
    if (independent_cast is not None and "independent_cast" in review_story_context
            and digest(review_story_context["independent_cast"]) == digest(independent_cast)):
        # The full independent cast remains above; retain any differing context.
        del review_story_context["independent_cast"]
    source_packet = {
        **review_sources,
        "review_scope": draft.mode,
        "scope_note": "Assess only the supplied prose and projections. Missing entry inventories are intentional, not review defects. "
                      "required_entries_reviewed applies only to the actual frozen selected set, not complete-guide coverage."
        if core_diagnostic else "Review all required guide sections and selected entries.",
        "subject": {"id": selected.page_id},
        "checked_basis": {
            "brief": (basis.brief if effective_public_obligations is None
                      else effective_public_obligations.public_brief).model_dump(mode="json"),
            "boundary": (basis.boundary if effective_public_obligations is None
                         else effective_public_obligations.public_boundary).model_dump(mode="json")},
        "frozen_selection": selected.model_dump(mode="json", exclude={"inventory_complete", "inventory_gaps"} if core_diagnostic else set()),
        "chapter_plan": assignment.chapter_plan if assignment is not None else plan.model_dump(mode="json", exclude={"gaps"} if core_diagnostic else set()),
        "independent_cast": independent_cast,
        "story_context": review_story_context,
        "public_page": page.model_dump(mode="json"),
        "authored_fields": field_inventory,
        **_source_projections(views),
    }
    if effective_public_obligations is not None:
        if effective_public_obligations.page_id != selected.page_id:
            raise ValueError("Source review public meanings belong to a different guide")
        source_packet["effective_public_obligations"] = effective_public_obligations.packet()
        source_packet["public_selection_review_scope"] = (
            "Assess this accepted public meaning, not every earlier editorial essential flag. "
            "Optional researched episodes retained privately are not automatically missing public content. "
            "Still challenge important missing causes, mistaken selection, lost qualifications and safety defects "
            "with original-backed findings; acceptance is not an instruction to overlook them.")
    if publication_scope:
        source_packet["publication_scope"] = publication_scope
    if cast is not None and isinstance(page, InstanceGuideV2) and not core_diagnostic:
        pending_rank = rank_coverage_inputs(cast, page)
        if pending_rank:
            source_packet["rank_coverage_inputs"] = pending_rank
    # Missing invitations still have exact scoped questions in the frozen
    # selection proposal. Offer those semantic targets to the source editor;
    # absent cards cannot otherwise supply their IDs through the public page.
    # These handles grant neither source evidence nor permission to alter cards.
    proposal = review_story_context.get("selection_proposal")
    if isinstance(proposal, Mapping):
        prior_questions = [Question.model_validate(question) for question in proposal.get("questions", [])]
        source_packet["prior_question_targets"] = [{"key": key} for key in sorted({
            key for question in prior_questions for key in question.affected_keys
        })]
    if not core_diagnostic:
        source_packet["question_target_catalog"] = [target.model_dump(mode="json")
            for target in _story_question_targets(selected.page_id, entries)]
    source_packet["observed_selected_wiki_links"] = _selected_wiki_link_bindings(selected, run.library, review_sources)
    if aag_applicability is not None:
        source_packet["section_applicability"] = aag_applicability
    if web_context is not None:
        source_packet["aag_web_review"] = web_context
    image_kwargs = {}
    if visual_context:
        from pipeline.research.visual_evidence import ImageAssetV1, image_attachments

        source_packet.update(aag_visual_review=visual_context,
            image_assets=visual_context["source_context"]["image_assets"],
            visual_observations=visual_context["source_context"]["visual_observations"])
        assets = [ImageAssetV1.model_validate(row) for row in source_packet["image_assets"]]
        image_kwargs = {"image_attachments": image_attachments(assets, run.library.store),
            "visual_evidence_ids": visual_ids}

    def check_source(payload: Any, offered: set[str]) -> None:
        reviewed = GuideSourceReview.model_validate(payload.model_dump(mode="json"))
        validate_source_review(reviewed,
                               field_paths=set(fields), view_keys={view.key for view in views},
                               **({"aag_web_review": web_context} if web_context else {}))
        _validate_supported_originals(reviewed, run.library, offered - visual_ids,
            **({"aag_visual_review": visual_context} if visual_context else {}))
        if cast is not None and isinstance(page, InstanceGuideV2) and not core_diagnostic:
            text_offered = offered - visual_ids
            validate_rank_coverage_decisions(cast, page, reviewed.rank_coverage_decisions,
                library=run.library, offered_evidence_ids=text_offered,
                offered_documents={run.library.record(eid)["document_id"] for eid in text_offered})
        elif reviewed.rank_coverage_decisions:
            raise ValueError("Rank coverage decisions require a complete instance cast review")

    audit_path = f"editorial/{selected.page_id}/{phase_prefix}-source-metadata-audit.json"
    projected_source, source_audit = source_review_packet_projection(source_packet, audit_path=audit_path,
        assignment_audit=assignment.host_audit if assignment is not None else None)
    run.save(audit_path, source_audit)
    source = run.phase(selected.page_id, phase_prefix + "-source", selected.page_id + "-review",
                       GuideSourceReview, SOURCE_INSTRUCTION + (SOURCE_CONTEXT_INSTRUCTION if assignment is not None else "")
                       + applicability_instruction + ("\n\n" + AAG_VISUAL_SOURCE_INSTRUCTION if visual_context else "")
                       + ("\n\n" + AAG_WEB_SOURCE_INSTRUCTION if web_context else ""), projected_source,
                       terminal="submit_guide_source_review", max_turns=max_turns,
                       source_tools=source_tools and not core_diagnostic, semantic_validator=check_source, **image_kwargs)
    if visual_context:
        validate_aag_whole_source_delivery(visual_context, run.directory, source.operation_id)
    source_review = GuideSourceReview.model_validate(source.payload.model_dump(mode="json"))
    rank_gaps = validate_rank_coverage_decisions(cast, page, source_review.rank_coverage_decisions,
        library=run.library, offered_evidence_ids=source.offered,
        offered_documents={run.library.record(eid)["document_id"] for eid in source.offered}) if (
            cast is not None and isinstance(page, InstanceGuideV2) and not core_diagnostic) else []
    readers, paths = [], [source.artifact_path]
    # Equal prose does not imply equal disclosure/audience permission. Keep each
    # public context independent rather than lending a representative's verdict
    # to another faction or deliberate reveal choice.
    for index, representative in enumerate(views):
        visible_fields = _reader_fields(representative.display)
        visible_links = _visible_links(representative.display)
        targets = {selected.page_id, representative.key, *(item["key"] for item in visible_fields + visible_links)}
        packet = {"subject": {"id": selected.page_id}, "review_scope": draft.mode,
                  "scope_note": "Assess the supplied prose only. Absent entry cards and their inventories are intentionally outside scope, "
                                "not defects under any dimension. A pass here does not certify complete-guide coverage."
                  if core_diagnostic else "Assess this complete guide's visible text and entry cards. Faction-filtered absence alone is not "
                                          "a coverage defect; the source editor checks selection completeness and eligibility.",
                  "view": {"key": representative.key,
                  "context": representative.context.model_dump(mode="json"),
                  "visible_fields": visible_fields, "visible_links": visible_links,
                  "markdown": representative.markdown}, "dimensions": list(applicable_dimensions)}
        if aag_applicability is not None:
            packet["section_applicability"] = aag_applicability

        def check_reader(payload: Any, _: set[str]) -> None:
            reviewed = GuideReaderReview.model_validate(payload.model_dump(mode="json"))
            validate_reader_review(reviewed, applicable_dimensions=applicable_dimensions)
            if any(target.key not in targets for finding in reviewed.findings for target in finding.targets):
                raise ValueError("Reader finding targets an unoffered or concealed field")

        decision = run.phase(selected.page_id, f"{phase_prefix}-reader-{index}", selected.page_id + "-review",
                             GuideReaderReview, READER_INSTRUCTION + applicability_instruction, packet,
                             terminal="submit_guide_reader_review", max_turns=max_turns,
                             source_tools=False, semantic_validator=check_reader)
        readers.append(ReaderDecision((representative.key,), representative.display_sha256,
                                      GuideReaderReview.model_validate(decision.payload.model_dump(mode="json")),
                                      decision.artifact_path))
        paths.append(decision.artifact_path)
    gaps = [*draft.gaps, *plan.gaps, *_coverage_gaps(page, selected, cast, owner_inputs=owner_inputs), *rank_gaps]
    if not basis.ready:
        gaps.append("Independent opening/source basis is not ready")
    if draft.mode != "complete_guide" or not draft.structurally_complete:
        gaps.append("Diagnostic or structurally incomplete guide cannot pass complete-guide review")
    if source_review.disposition != "pass":
        gaps.extend(_material(source_review.findings, source_review.open_questions))
        assessments: list[FieldAssessment | ProjectionAssessment] = [*source_review.fields, *source_review.projections]
        gaps.extend(item.reason for item in assessments if item.verdict != "supported")
        if not source_review.required_entries_reviewed:
            gaps.append("Independent required-entry coverage was not reviewed")
    for reader in readers:
        if reader.review.disposition != "pass":
            gaps.extend(_material(reader.review.findings))
            gaps.extend(item.reason for item in reader.review.dimensions if item.verdict != "pass")
    cast_review = None
    if not gaps and cast is not None:
        cast_review = CastSemanticReview(inventory_sha256=digest(cast.model_dump(mode="json")), page_sha256=page_hash,
                                        disposition="pass", reviewed_actor_ids=[entry.id for entry in cast.inventory.actors],
                                        complete_roster_reviewed=True,
                                        rank_coverage_decisions=source_review.rank_coverage_decisions,
                                        reason="Independent exact-source and source-free reader checks passed for every declared view")
    return GuideReviewResult(page_hash, selection_hash, plan.plan_sha256, digest(source_packet), DISCLOSURE_POLICY,
                             views, source_review, tuple(readers), tuple(paths), tuple(sorted(source.offered)),
                             tuple(dict.fromkeys(gaps)), cast_review, tuple(rank_gaps))
