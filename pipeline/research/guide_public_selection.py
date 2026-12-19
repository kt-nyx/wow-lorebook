"""Choose what a guide needs to say, without changing its source authorities.

The proposal and independent assessment are ordinary bounded editorial phases.
Only the host freezes their accepted result. Callers must authenticate the basis,
entry owners and phase histories before supplying their hashes/delivered records;
loading this module's JSON models alone grants no owner authority. Historical
generation continues to use its original brief/boundary routing.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, Literal

from pydantic import Field, SerializeAsAny, field_validator

from pipeline.contracts.guide_v2 import SHA256
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_models import GuideBoundaryCheckPayload
from pipeline.research.guide_research import GuideBasis, effective_basis_obligations
from pipeline.research.models import (
    Account,
    BoundaryCheckPayload,
    Constraint,
    EditorialModel,
    Omission,
    PageBriefPayload,
    Question,
    Text,
    validate_evidence_references,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest

PUBLIC_SELECTION_POLICY = "guide_public_selection.v1"
PublicSection = Literal["identity", "present", "history", "landmarks", "story_invitations", "characters"]

PROPOSE_INSTRUCTION = """Decide the minimum public meaning this particular place needs.
Account and public_history essential flags are previous editorial judgments to
reconsider, not requirements to narrate every researched detail. Decide each exact
supplied obligation once: retain its useful meaning, narrow its public explanation,
or retain the episode privately. Explain its contribution to understanding this
place. Assign retained meanings to their actual section. A connected cause or
consequence needed to understand a retained claim must survive. If an optional
episode needs disproportionate explanation, omit that coherent episode instead
of keeping its positive claim without its qualification. Keep necessary context
and qualifications explicit and cite delivered originals. No fixed story, event,
mood or chapter count applies. This role cannot change the opening, original
facts, negative constraints, genuine access, protected identities/presences,
required current cast, navigation, questions or missing evidence. Mixed accuracy
restrictions stay intact even when an optional episode is omitted; request a
source-owner correction rather than editing such a restriction yourself.
For every retained or narrowed public meaning, copy each supplied
required_qualifications string exactly, character for character, into
public_meaning.qualifications. Do not paraphrase, shorten, normalize or move a
required qualification into necessary_context instead. For every obligation
whose authority is source, decision must be retain and public_meaning.statement
must copy minimum_meaning exactly, character for character. Its necessary_context
and reason may vary, but they cannot replace or change that statement or its
required qualifications. If a source-authority statement or required
qualification is wrong, request a source-owner correction; do not rewrite it in
this selection. Editorial-authority statements may still be narrowed or
paraphrased under the rules above.
Already qualified selected cards and landmarks remain host-owned inputs. An
account decision need not repeat every such card; do not remove or replace them
merely because their subjects are not repeated in an account's public meaning.
current_selection_context supplies the accepted selected landmarks, qualified
story invitations and current story-importance judgments. These are host-owned
decisions and routing, not additional original source evidence. A meaning assigned
to story_invitations must belong to an actual selected qualified invitation in
that context; this role cannot create another card, start or route. A supporting
minor account may be retained privately as a whole, or its useful meaning may
belong in an appropriate existing section. Do not treat an old account's essential
flag as overruling the current source owner's importance judgment. Keep routing
identifiers out of public_meaning prose and necessary_context.
"""

MATERIAL_OBJECTION_INSTRUCTION = """An objection must identify a retained claim
that is materially misleading or unintelligible, or indispensable place-level
meaning that is missing. Explain the concrete reader misunderstanding and cite
its original proof. Do not recursively demand a person's biography, earlier
causes or later consequences merely because they explain another true event.
Judge whether the selected local development is understandable at its actual
scope. Private research completeness and possible additional explanation do not
by themselves establish missing public meaning. All factual, opening, functional,
source-authority and necessary-qualification checks remain mandatory."""

COMBINED_PUBLIC_CONTRACT_INSTRUCTION = """Assess the complete public contract: proposed narrative meanings together with
immutable functional_obligations and the accepted selected-card conditions. These
retained obligations remain binding and are delivered to downstream planning and
writing even when an account public_meaning does not repeat them. Do not report
a condition as missing solely because it is absent from the narrative decisions
when it is already retained in that functional or selected-card context. Still
reject a proposal that contradicts or waives a retained condition, or important
meaning absent from both. Later guide prose must honor every required condition;
its presence in this assignment does not establish that an unwritten guide has
already expressed it correctly."""


CHECK_INSTRUCTION = "\n\n".join((MATERIAL_OBJECTION_INSTRUCTION, COMBINED_PUBLIC_CONTRACT_INSTRUCTION)) + "\n\n" + """Independently assess the proposed public selection against
the supplied original passages, checked opening and source/functional authorities.
Prior essential/public_history flags do not settle editorial relevance. For each
exact decision, check factual support, safety, minimum necessary public meaning,
context and qualification. Judge whether omitted episodes are genuinely optional;
reject an omission that loses an important cause, identity, change or consequence.
Keep qualifications when a positive claim survives. Separately assess whether any
important meaning is missing from the proposal, including omissions the proposer
did not notice. Return revise/blocked and an original-backed finding when needed.
Do not waive source facts, access, temporal exclusions, secrets, cast, navigation
or unknowns. Do not treat research/game availability as fictional perception.
This is one bounded independent assessment, not a new research campaign.
If a mixed source constraint both forbids an error and demands an optional
episode, mark source_authorities_compatible false and return it to its source
owner to separate those duties. Do not rewrite or waive the negative restriction.
An optional hook can be omitted coherently instead of requiring further events
to explain it. Do not demand every supported event or its mechanism just because
it appears in private research. Distinguish a genuinely missing cause needed to
understand a retained claim from optional background. Already qualified selected
cards and landmarks remain host-owned inputs; absence from an account proposal
does not show that they were removed. Findings must identify supported material
defects in this proposal, not carry-forward reminders or stylistic preferences.
Use current_selection_context to distinguish the current selected cards and
story judgments from the older brief's editorial priorities. It supplies accepted
host decisions, not original evidence for factual claims. A story_invitations
meaning must attach to an actual selected qualified card; reject a proposal that
requires an unselected or unqualified invitation. Optional minor accounts can be
omitted coherently; their presence in private research does not create a card.
"""


class FunctionalPublicObligation(EditorialModel):
    """Host-supplied existing coverage; selection has no mutation path for it."""

    key: Text
    kind: Literal["current_cast", "navigation", "access"]
    section: PublicSection
    statement: Text
    evidence_ids: list[Text]


class PublicMeaning(EditorialModel):
    statement: Text
    section: PublicSection
    necessary_context: list[Text]
    qualifications: list[Text]
    evidence_ids: list[Text] = Field(min_length=1)


class PublicSelectionDecision(EditorialModel):
    obligation_id: Text
    decision: Literal["retain", "narrow", "private"]
    public_meaning: PublicMeaning | None
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class PublicSelectionProposal(EditorialModel):
    decisions: list[PublicSelectionDecision]


class PublicDecisionAssessment(EditorialModel):
    obligation_id: Text
    source_supported: bool
    opening_safe: bool
    necessary_meaning_preserved: bool
    context_and_qualification_preserved: bool
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class PublicSelectionAssessment(EditorialModel):
    proposal_sha256: SHA256
    decisions: list[PublicDecisionAssessment]
    no_missing_important_meaning: bool
    source_authorities_compatible: bool
    findings: list[Text]
    evidence_ids: list[Text] = Field(min_length=1)
    disposition: Literal["pass", "revise", "blocked"]


class PublicSelectionEnvelope(EditorialModel):
    policy_version: Literal["guide_public_selection.v1"] = PUBLIC_SELECTION_POLICY
    page_id: Text
    page_kind: Literal["zone", "instance"]
    incarnation_sha256: SHA256
    checked_opening_sha256: SHA256
    basis_sha256: SHA256
    source_owner_sha256: SHA256
    entry_owner_sha256: SHA256
    functional_obligations_sha256: SHA256
    original_delivery: dict[str, Any]


class PublicSelectionObligation(EditorialModel):
    obligation_id: Text
    source_kind: Literal["account", "safe_material"]
    source_key: Text
    source_revision_sha256: SHA256
    minimum_meaning: Text
    required_qualifications: list[Text]
    evidence_ids: list[Text]
    authority: Literal["editorial", "source"]


class PublicOwnerDependency(EditorialModel):
    owner: Literal["basis", "entries", "selection", "boundary"]
    question: Question


class PublicSelectionAssignment(EditorialModel):
    envelope: PublicSelectionEnvelope
    obligations: list[PublicSelectionObligation]
    functional_obligations: list[FunctionalPublicObligation]
    # Audit copies are deliberately complete. Writer projection below is separate.
    original_brief: PageBriefPayload
    original_boundary: SerializeAsAny[BoundaryCheckPayload]
    remaining_dependencies: list[PublicOwnerDependency]
    remaining_omissions: list[Omission]
    source_records: list[dict[str, Any]]

    @field_validator("original_boundary", mode="before")
    @classmethod
    def preserve_boundary_contract(cls, value: Any) -> Any:
        if isinstance(value, dict) and "question_scope_decisions" in value:
            return GuideBoundaryCheckPayload.model_validate(value)
        return value


class GuidePublicSelection(EditorialModel):
    schema_version: Literal["guide_public_selection.v1"] = PUBLIC_SELECTION_POLICY
    envelope: PublicSelectionEnvelope
    assignment_sha256: SHA256
    proposal: PublicSelectionProposal
    proposal_sha256: SHA256
    independent_assessment: PublicSelectionAssessment
    assessment_sha256: SHA256
    proposer_original_delivery: dict[str, Any]
    assessor_original_delivery: dict[str, Any]
    selection_sha256: SHA256


def _hash(value: EditorialModel) -> str:
    return digest(value.model_dump(mode="json"))


def _unique(items: Sequence[str], label: str) -> None:
    if len(items) != len(set(items)):
        raise ValueError("Duplicate public selection " + label)


def build_public_selection_assignment(
    basis: GuideBasis, *, library: Any, source_owner_sha256: str,
    entry_owner_sha256: str, functional_obligations: Sequence[FunctionalPublicObligation] = (),
) -> PublicSelectionAssignment:
    """Bind checked host inputs; owner hashes come from authenticated producers."""
    if (not basis.reconciled or basis.brief.depiction.status != "supported"
            or basis.boundary.disposition != "pass"
            or basis.brief.depiction.local_situation != basis.boundary.entry_situation):
        raise ValueError("Public selection requires the reconciled checked opening")
    functional = [item.model_copy(deep=True) for item in functional_obligations]
    _unique([item.key for item in functional], "functional obligation")
    if any(item.kind == "access" and not item.evidence_ids for item in functional):
        raise ValueError("Genuine access obligations need original proof")
    current_research = basis.research.model_copy(update={"brief": basis.brief}, deep=True)
    effective = effective_basis_obligations(current_research, basis.boundary,
        offered_evidence_ids=basis.offered_evidence_ids)
    scope_safe_keys = {key for decision in effective.scope_decisions for key in decision.retained_safe_material_keys}
    obligations = [PublicSelectionObligation(obligation_id="account:" + item.key,
        source_kind="account", source_key=item.key, source_revision_sha256=_hash(item),
        minimum_meaning=item.purpose, required_qualifications=[item.scope.qualification] if item.scope.qualification else [],
        evidence_ids=list(item.evidence_ids), authority="editorial") for item in basis.brief.accounts]
    obligations.extend(PublicSelectionObligation(obligation_id="safe_material:" + item.key,
        source_kind="safe_material", source_key=item.key, source_revision_sha256=_hash(item),
        minimum_meaning=item.statement, required_qualifications=[], evidence_ids=list(item.evidence_ids),
        authority="source" if item.kind == "entry_condition" or item.key in scope_safe_keys
        or (item.kind == "early_role" and item.essential)
        else "editorial") for item in basis.boundary.safe_material_to_retain)
    _unique([item.obligation_id for item in obligations], "obligation")
    required = referenced_evidence(basis.brief, basis.boundary, *functional)
    if required - set(basis.offered_evidence_ids):
        raise ValueError("Public selection basis cites unread originals")
    # Select exact existing records only. No acquisition and no ID-only receipt.
    records = {eid: {key: value for key, value in library.record(eid).items() if key != "pointer"}
        for eid in sorted(required)}
    validate_original_records(library, records)
    dependencies = [PublicOwnerDependency(owner=current_research.question_phase(q.key), question=q.model_copy(deep=True))
        for q in [*effective.questions, *current_research.questions_for_phase("entries")]
        if q.material and q.status != "resolved"]
    dependencies.extend(PublicOwnerDependency(owner="boundary", question=q.model_copy(deep=True))
        for q in basis.boundary.open_questions if q.material and q.status != "resolved")
    frame = {"subject": asdict(basis.metadata), "brief": basis.brief.model_dump(mode="json"),
        "boundary": basis.boundary.model_dump(mode="json"), "research": basis.research.model_dump(mode="json"),
        "inventory": basis.inventory.model_dump(mode="json")}
    envelope = PublicSelectionEnvelope(page_id=basis.metadata.id, page_kind=basis.metadata.kind,
        incarnation_sha256=_hash(basis.brief.depiction), checked_opening_sha256=digest({
            "entry_situation": basis.boundary.entry_situation,
            "entry_basis_evidence_ids": basis.boundary.entry_basis_evidence_ids}), basis_sha256=digest(frame),
        source_owner_sha256=source_owner_sha256, entry_owner_sha256=entry_owner_sha256,
        functional_obligations_sha256=digest([item.model_dump(mode="json") for item in functional]),
        original_delivery=original_delivery_receipt(records))
    return PublicSelectionAssignment(envelope=envelope, obligations=obligations, functional_obligations=functional,
        original_brief=basis.brief.model_copy(deep=True), original_boundary=basis.boundary.model_copy(deep=True),
        remaining_dependencies=dependencies, remaining_omissions=[item.model_copy(deep=True)
            for item in [*effective.omissions, *current_research.omissions_for_phase("entries")]],
        source_records=list(records.values()))


def validate_public_selection_proposal(proposal: PublicSelectionProposal, *, assignment: PublicSelectionAssignment,
        offered_evidence_ids: set[str]) -> None:
    """Check references/authority; independent assessment owns semantic judgment."""
    obligations = {item.obligation_id: item for item in assignment.obligations}
    _unique([item.obligation_id for item in proposal.decisions], "decision")
    if {item.obligation_id for item in proposal.decisions} != obligations.keys():
        raise ValueError("Public selection must decide every exact source obligation")
    validate_evidence_references(proposal, offered_evidence_ids)
    allowed = ({"identity", "present", "history", "landmarks", "story_invitations"}
        if assignment.envelope.page_kind == "zone" else {"identity", "present", "history", "characters"})
    for decision in proposal.decisions:
        obligation, meaning = obligations[decision.obligation_id], decision.public_meaning
        if (decision.decision == "private") != (meaning is None):
            raise ValueError("Private retention has no public claim; retained decisions need a meaning")
        if obligation.authority == "source" and (decision.decision != "retain" or meaning is None
                or meaning.statement != obligation.minimum_meaning):
            raise ValueError("Public selection cannot waive or rewrite source/access authority: "
                f"obligation {decision.obligation_id!r}, fields decision and public_meaning.statement. "
                "Set decision='retain' and copy minimum_meaning exactly, character for character, "
                f"into public_meaning.statement: {obligation.minimum_meaning!r}. "
                "Context notes may vary; request a source-owner correction if this authority is wrong.")
        if meaning is not None:
            if meaning.section not in allowed:
                raise ValueError("Public meaning assigned to an incompatible guide section")
            missing = set(obligation.required_qualifications) - set(meaning.qualifications)
            if missing:
                raise ValueError("A retained positive claim must keep its source qualification: "
                    f"obligation {decision.obligation_id!r}, field public_meaning.qualifications. "
                    "Copy each missing required_qualifications string exactly, character for character, "
                    f"into that list, without paraphrasing or moving it to necessary_context: {sorted(missing)!r}. "
                    "Request a source-owner correction if a required qualification is wrong.")


def validate_public_selection_assessment(assessment: PublicSelectionAssessment, *, proposal: PublicSelectionProposal,
        assignment: PublicSelectionAssignment, offered_evidence_ids: set[str]) -> None:
    if assessment.proposal_sha256 != _hash(proposal):
        raise ValueError("Independent public assessment binds a stale proposal")
    _unique([item.obligation_id for item in assessment.decisions], "assessment")
    if {item.obligation_id for item in assessment.decisions} != {item.obligation_id for item in assignment.obligations}:
        raise ValueError("Independent public assessment must assess every exact decision")
    validate_evidence_references(assessment, offered_evidence_ids)
    if assessment.disposition == "pass" and (assessment.findings or not assessment.no_missing_important_meaning
            or not assessment.source_authorities_compatible
            or any(not (item.source_supported and item.opening_safe and item.necessary_meaning_preserved
                and item.context_and_qualification_preserved) for item in assessment.decisions)):
        raise ValueError("Independent public acceptance cannot leave missing meaning or source defects")


def _checked_delivery(library: Any, records: Mapping[str, dict[str, Any]], required: set[str]) -> dict[str, Any]:
    checked = merge_original_records(records)
    validate_original_records(library, checked)
    if required - checked.keys():
        raise ValueError("Public selection proof was not actually delivered as original text")
    return original_delivery_receipt(checked)


def freeze_public_selection(proposal: PublicSelectionProposal, assessment: PublicSelectionAssessment, *,
        assignment: PublicSelectionAssignment, library: Any,
        proposer_originals: Mapping[str, dict[str, Any]], assessor_originals: Mapping[str, dict[str, Any]]) -> GuidePublicSelection:
    """Freeze only after checking each independent phase's actual original reads."""
    # Both roles must literally receive the checked opening and source authorities,
    # not just whichever proof IDs appeared in their own reply.
    base_ids = {row["evidence_id"] for row in assignment.source_records}
    proposer_receipt = _checked_delivery(library, proposer_originals, base_ids | referenced_evidence(proposal))
    assessor_receipt = _checked_delivery(library, assessor_originals, base_ids | referenced_evidence(proposal, assessment))
    validate_public_selection_proposal(proposal, assignment=assignment, offered_evidence_ids=set(proposer_originals))
    validate_public_selection_assessment(assessment, proposal=proposal, assignment=assignment,
        offered_evidence_ids=set(assessor_originals))
    if assessment.disposition != "pass":
        raise ValueError("Public selection has no independent acceptance")
    value = dict(envelope=assignment.envelope.model_copy(deep=True), assignment_sha256=_hash(assignment),
        proposal=proposal.model_copy(deep=True), proposal_sha256=_hash(proposal),
        independent_assessment=assessment.model_copy(deep=True), assessment_sha256=_hash(assessment),
        proposer_original_delivery=proposer_receipt, assessor_original_delivery=assessor_receipt)
    return GuidePublicSelection(**value, selection_sha256=digest({key: item.model_dump(mode="json")
        if isinstance(item, EditorialModel) else item for key, item in value.items()}))


@dataclass(frozen=True)
class EffectivePublicObligations:
    """One derived view for planning, writing, coverage and readiness consumers."""

    page_id: str
    selection_sha256: str
    meanings: tuple[PublicSelectionDecision, ...]
    functional_obligations: tuple[FunctionalPublicObligation, ...]
    source_constraints: tuple[Constraint, ...]
    remaining_dependencies: tuple[PublicOwnerDependency, ...]
    remaining_omissions: tuple[Omission, ...]
    public_brief: PageBriefPayload
    public_boundary: BoundaryCheckPayload
    superseded_obligation_ids: tuple[str, ...]

    def required_for_section(self, section: str) -> tuple[PublicSelectionDecision, ...]:
        return tuple(row for row in self.meanings if row.public_meaning and row.public_meaning.section == section)

    @property
    def history_account_keys(self) -> frozenset[str]:
        return frozenset(row.obligation_id.split(":", 1)[1] for row in self.required_for_section("history"))

    @property
    def allowed_account_keys(self) -> frozenset[str]:
        # Current/identity meanings must not be pulled into History as a backdoor.
        return self.history_account_keys

    @property
    def blockers(self) -> tuple[str, ...]:
        return tuple([*(f"Unresolved {row.owner} question: {row.question.key}" for row in self.remaining_dependencies),
            *(f"Essential omission: {row.subject}" for row in self.remaining_omissions if row.essential),
            *(f"Unresolved material constraint: {row.key}" for row in self.source_constraints
                if row.material and row.disposition == "unresolved")])

    def packet(self) -> dict[str, Any]:
        return {"schema_version": "effective_public_obligations.v1", "page_id": self.page_id,
            "selection_sha256": self.selection_sha256,
            "required_meanings": [item.model_dump(mode="json") for item in self.meanings],
            "functional_obligations": [item.model_dump(mode="json") for item in self.functional_obligations],
            "source_constraints": [item.model_dump(mode="json") for item in self.source_constraints],
            "remaining_owner_dependencies": [item.model_dump(mode="json") for item in self.remaining_dependencies],
            "superseded_obligation_ids": list(self.superseded_obligation_ids),
            "authority": "Accepted meanings replace prior editorial maxima only; original facts, constraints, access, cast and navigation remain binding."}


def effective_public_obligations(selection: GuidePublicSelection, *, assignment: PublicSelectionAssignment,
        library: Any, proposer_originals: Mapping[str, dict[str, Any]],
        assessor_originals: Mapping[str, dict[str, Any]]) -> EffectivePublicObligations:
    """Recheck exact host revision and independent delivery before every derivation.

    Callers rebuild assignment from the currently authenticated owners. A writer
    cannot authorize a changed statement by returning a modified effective view.
    Cold replay must supply independently authenticated original phase histories.
    """
    checked = freeze_public_selection(selection.proposal, selection.independent_assessment,
        assignment=assignment, library=library, proposer_originals=proposer_originals, assessor_originals=assessor_originals)
    if checked != selection:
        raise ValueError("Public selection differs from its accepted owner, basis, opening or original delivery")
    meanings = tuple(row.model_copy(deep=True) for row in selection.proposal.decisions if row.public_meaning is not None)
    by_id = {row.obligation_id: row for row in meanings}
    accounts = []
    for original in assignment.original_brief.accounts:
        decision = by_id.get("account:" + original.key)
        if decision is None:
            continue
        meaning = decision.public_meaning
        assert meaning is not None
        slot = {"landmarks": "location", "story_invitations": "activity", "characters": "character"}.get(meaning.section, meaning.section)
        accounts.append(Account.model_validate({**original.model_dump(mode="json"), "purpose": meaning.statement,
            "premise": " ".join([meaning.statement, *meaning.necessary_context, *meaning.qualifications]),
            "stakes": decision.reason, "essential": True, "preferred_slots": [slot], "evidence_ids": meaning.evidence_ids}))
    # Existing source-owner scope decisions still govern unknown precision. The
    # full unchanged questions/omissions remain in original_brief's private audit.
    scoped_questions = {row.question_key for row in getattr(assignment.original_boundary, "question_scope_decisions", [])}
    brief = assignment.original_brief.model_copy(deep=True, update={"accounts": accounts,
        "open_questions": [row.model_copy(deep=True) for row in assignment.original_brief.open_questions
            if row.key not in scoped_questions],
        "omissions": [row.model_copy(deep=True) for row in assignment.remaining_omissions]})
    safe = []
    for original in assignment.original_boundary.safe_material_to_retain:
        decision = by_id.get("safe_material:" + original.key)
        if decision is None:
            continue
        meaning = decision.public_meaning
        assert meaning is not None
        safe.append(original.model_copy(deep=True, update={"statement": " ".join([
            meaning.statement, *meaning.necessary_context, *meaning.qualifications]),
            "essential": True, "evidence_ids": list(meaning.evidence_ids), "reason": decision.reason}))
    boundary = assignment.original_boundary.model_copy(deep=True, update={"safe_material_to_retain": safe})
    return EffectivePublicObligations(selection.envelope.page_id, selection.selection_sha256, meanings,
        tuple(item.model_copy(deep=True) for item in assignment.functional_obligations),
        tuple(item.model_copy(deep=True) for item in [*brief.constraints, *boundary.constraints]),
        tuple(item.model_copy(deep=True) for item in assignment.remaining_dependencies),
        tuple(item.model_copy(deep=True) for item in assignment.remaining_omissions), brief, boundary,
        tuple(item.obligation_id for item in assignment.obligations))


def reassess_public_selection(run: Any, *, assignment: PublicSelectionAssignment,
        proposer: Any, current_selection_context: Mapping[str, Any]) -> tuple[GuidePublicSelection, str]:
    """One fresh blind check; the proposal and its original producer stay unchanged."""
    packet = {**assignment.model_dump(mode="json"), "current_selection_context": dict(current_selection_context)}
    if proposer.packet != packet:
        raise ValueError("Public reassessment requires the exact unchanged native proposal context")
    proposal = PublicSelectionProposal.model_validate(proposer.artifact["payload"])
    prefix = "guide-public-selection-reassessment"
    assessor = run.phase(assignment.envelope.page_id, prefix + "-check", assignment.envelope.page_id + "-boundary",
        PublicSelectionAssessment, CHECK_INSTRUCTION,
        {**packet, "proposal": proposal.model_dump(mode="json"), "proposal_sha256": _hash(proposal)},
        terminal="submit_public_selection_check", max_turns=1, source_tools=False,
        semantic_validator=lambda value, ids: validate_public_selection_assessment(value,
            proposal=proposal, assignment=assignment, offered_evidence_ids=ids))
    assessment = PublicSelectionAssessment.model_validate(assessor.payload.model_dump(mode="json"))
    selection = freeze_public_selection(proposal, assessment, assignment=assignment, library=run.library,
        proposer_originals=phase_original_records(proposer), assessor_originals=phase_original_records(assessor))
    run.save(f"editorial/{assignment.envelope.page_id}/{prefix}-accepted.json", selection.model_dump(mode="json"))
    return selection, prefix


def run_public_selection(run: Any, *, assignment: PublicSelectionAssignment,
        phase_prefix: str = "guide-public-selection", max_turns: int = 2,
        initial_feedback: tuple[PublicSelectionProposal, PublicSelectionAssessment] | None = None,
        max_pairs: int = 2, current_selection_context: Mapping[str, Any] | None = None,
        proposal_guard: Any = None, revision_scope: Mapping[str, Any] | None = None,
        ) -> tuple[GuidePublicSelection, EffectivePublicObligations, str]:
    """At most two proposal/check pairs under the run's existing finite limits.

    A qualified prior pair consumes the first opportunity. Feedback advises the
    new proposer without importing a conversation or changing source authority.
    Each independent assessor sees only the current proposal and exact assignment.
    The successful prefix identifies the actual native producers for the receipt.
    """
    if max_turns < 1:
        raise ValueError("Public selection needs a positive bounded phase allowance")
    if max_pairs not in (1, 2):
        raise ValueError("Public selection permits at most two proposal/check pairs")
    page = assignment.envelope.page_id
    packet = assignment.model_dump(mode="json")
    if current_selection_context is not None:
        if (current_selection_context.get("schema_version") != "public_selection_current_context.v1"
                or current_selection_context.get("page_id") != page
                or current_selection_context.get("entry_owner_sha256") != assignment.envelope.entry_owner_sha256):
            raise ValueError("Public selection context differs from its current selected owner")
        packet["current_selection_context"] = deepcopy(dict(current_selection_context))
    base_ids = {row["evidence_id"] for row in assignment.source_records}
    feedback = initial_feedback
    first_pair = 0
    if feedback is not None:
        proposal, assessment = feedback
        validate_public_selection_proposal(proposal, assignment=assignment, offered_evidence_ids=base_ids)
        validate_public_selection_assessment(assessment, proposal=proposal, assignment=assignment,
            offered_evidence_ids=base_ids)
        if assessment.disposition != "revise" or not assessment.source_authorities_compatible:
            raise ValueError("Public selection feedback requires a compatible revise; return blocked authority to its source owner")
        first_pair = 1
    for pair in range(first_pair, max_pairs):
        prefix = phase_prefix if pair == 0 else phase_prefix + "-revision-1"
        instruction = PROPOSE_INSTRUCTION
        if feedback is not None:
            instruction += "\nRevise the prior proposal using this advisory independent assessment. " \
                "It grants no factual authority: judge it against the unchanged assignment and delivered originals. " \
                "Do not treat optional preferences or carry-forward reminders as missing material meaning.\n" \
                + json.dumps({"prior_proposal": feedback[0].model_dump(mode="json"),
                    "prior_assessment": feedback[1].model_dump(mode="json"), "factual_authority": False},
                    ensure_ascii=False, sort_keys=True)
        if revision_scope is not None:
            instruction += "\nOnly public_meaning in these exact rejected rows may change. Preserve every other row field, " \
                "decision, section, proof ID, reason and row order exactly. This is editing authority, not source evidence.\n" \
                + json.dumps(dict(revision_scope), ensure_ascii=False, sort_keys=True)

        def validate_proposal(value: Any, ids: set[str]) -> None:
            candidate = PublicSelectionProposal.model_validate(value.model_dump(mode="json"))
            validate_public_selection_proposal(candidate, assignment=assignment, offered_evidence_ids=ids)
            if proposal_guard is not None:
                proposal_guard(candidate)

        proposer = run.phase(page, prefix, page + "-research", PublicSelectionProposal,
            instruction, deepcopy(packet), terminal="submit_public_selection", max_turns=max_turns,
            source_tools=False, semantic_validator=validate_proposal)
        proposal = PublicSelectionProposal.model_validate(proposer.payload.model_dump(mode="json"))
        if proposal_guard is not None:
            proposal_guard(proposal)
        assessor = run.phase(page, prefix + "-check", page + "-boundary", PublicSelectionAssessment,
            CHECK_INSTRUCTION, {**deepcopy(packet), "proposal": proposal.model_dump(mode="json"), "proposal_sha256": _hash(proposal)},
            terminal="submit_public_selection_check", max_turns=max_turns, source_tools=False,
            semantic_validator=lambda value, ids: validate_public_selection_assessment(
                PublicSelectionAssessment.model_validate(value.model_dump(mode="json")), proposal=proposal,
                assignment=assignment, offered_evidence_ids=ids))
        assessment = PublicSelectionAssessment.model_validate(assessor.payload.model_dump(mode="json"))
        originals = dict(proposer_originals=phase_original_records(proposer), assessor_originals=phase_original_records(assessor))
        _checked_delivery(run.library, originals["proposer_originals"], base_ids | referenced_evidence(proposal))
        _checked_delivery(run.library, originals["assessor_originals"], base_ids | referenced_evidence(proposal, assessment))
        validate_public_selection_proposal(proposal, assignment=assignment,
            offered_evidence_ids=set(originals["proposer_originals"]))
        validate_public_selection_assessment(assessment, proposal=proposal, assignment=assignment,
            offered_evidence_ids=set(originals["assessor_originals"]))
        if assessment.disposition == "blocked" or not assessment.source_authorities_compatible:
            raise ValueError("Public selection is blocked; return the incompatible or unresolved authority to its source owner")
        if assessment.disposition == "pass":
            selection = freeze_public_selection(proposal, assessment, assignment=assignment, library=run.library, **originals)
            effective = effective_public_obligations(selection, assignment=assignment, library=run.library, **originals)
            run.save(f"editorial/{page}/{prefix}-accepted.json", selection.model_dump(mode="json"))
            return selection, effective, prefix
        feedback = proposal, assessment
    raise ValueError("Public selection remains incomplete after its bounded proposal/check pairs; no independent acceptance")
