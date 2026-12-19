"""Establish an independently checked source basis before any guide is written.

The researcher can follow sources and propose explanations. A separate reader
determines the place's opening situation from originals, without those proposed
explanations. Reconciliation then makes the research brief obey that check.
This approves a research basis, not a complete cast, story-card set or manuscript.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, cast

from pipeline.research.guide_editorial_policy import RESEARCH_EDITORIAL_POLICY
from pipeline.research.guide_inventory import _normal as normalize_observed_name
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import (
    CandidateRepairPayload,
    GuideBoundaryCheckPayload,
    GuideCandidateInventory,
    GuideQuestionScopeDecision,
    GuideResearchPayload,
    validate_question_continuity,
)
from pipeline.research.guide_source_fidelity import SOURCE_FIDELITY_POLICY
from pipeline.research.models import (
    BoundaryCheckPayload,
    Omission,
    PageBriefPayload,
    Question,
    validate_evidence_references,
    validate_reference_keys,
)
from pipeline.research.packets import referenced_evidence, select_source_packet
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError, digest
from pipeline.research.wire import expand_source_records

RESEARCH_INSTRUCTION = """Research the requested region or instance as the basis of a complete in-world guide.
Discover what substantially explains its identity and present condition. Form questions from the sources: culture, ecology, religion,
mystery, exploration, industry and conflict can matter in different combinations. Do not impose a warfare checklist, fixed story count,
or pilot-zone answer list. Explain necessary causes, unfamiliar institutions and transitions, not merely names and chronology.
When a principal actor changes role, allegiance or authority in the proposed history, research the concise causal connection needed
to follow it. For a defining bargain or disaster, retain what it changed for the place and its inhabitants as well as its motive and action.
Keep these supported connections in the brief; do not assume the reader knows them or expand unrelated biographies to supply them.
For each account, purpose states the minimum public explanation and stakes why losing it would impair understanding of this place.
Keep fuller supporting facts in premise and evidence; essential applies to that minimum meaning, not every researched incident.
Do not promote a procedure, illustrative survival anecdote or supporting biography into a separate essential explanation merely because
it is true. A personal or industrial development remains central when it substantially explains this place's identity or change.
Follow observed links to important people, places, institutions and original story accounts beyond the first article. Search and link
directories are discovery leads, not facts. Use inspect_roster, inspect_story_structure, inspect_media and inspect_quest_fields when useful;
literal Questbox fields can be read together with their original offer, Notes, arrival and completion accounts. Follow accessible relevant
template gaps explicitly. Preserve speakers, tabs, headings, table columns and version context. No implicit template expansion is assumed.
Research may read outcomes and future accounts to understand story unity and the actual opening; that does not permit publishing them.
Establish the persistent Retail incarnation and its initial LOCAL story position separately, including mixed-era child instances and
faction differences. Test earlier plausible local states in that same incarnation. Keep prior public causes distinct from later discoveries.
The basis_scope identifies ONE page being prepared, not an approval of every related guide. For a zone, research the prior history and
safe public identity of a child place as needed here; the child's own opening, interior dialogue and character relationships are assessed
when that instance is prepared. Do not make those later assessments prerequisites for this page. Whole-catalog compatibility is checked
after the individual guides exist. For either page type, investigate a later episode only when it can change a proposed public claim,
essential earlier explanation or entry condition. A supported exclusion of an unfolding investigation does not require discovering every
fact it will reveal. Preserve independently supported older history; do not suppress it merely because a later episode revisits the topic.
Propose source-backed landmark/instance/story candidates for zones and character candidates for instances. Required roster members and
significant non-encounter actors need coverage; an encounter row proves membership, not hostility or an initial relationship. Unknown
audience is unknown, never shared. Do not assign significance from a hub, chain length, encounter column or title alone.
For a place candidate, required means necessary PUBLIC representation in this guide, not a duty to research, inspect or consider it.
Distinguish a substantial regional/geographic anchor or a place with distinct historical meaning from a minor quest site, service,
temporary hub or small local operation. An important organization or activity at a site does not by itself make that site an important
landmark. Infobox capitals, major settlements, map labels and source lists are discovery/significance signals to assess, not automatic
publication requirements. Keep worthwhile optional candidates available without marking every researched place required.
Research spatial and narrative containment before assigning mandatory coverage. When a surrounding place and its child instance describe
one location and the same meaningful lore context, normally propose one public landmark card rather than two overlapping cards. Preserve
the child's mandatory guide navigation through its instance candidate; the surrounding place may be optional with an explanation that
its identity/context can be represented in that combined card. Make both separate public cards required only when originals establish
substantial independent meaning needed to understand each. Do not drop child navigation, conflate distinct locations, or use a fixed
landmark count. Explain the general significance and representation judgment from sources, not a pilot answer list.
Candidate scope uses the exact supplied depiction_key and representation_refs. Candidate facts cite only delivered original evidence IDs;
they can be retained at terminal submission without another fetch. Catalog targets and metadata are discovery aids, not editorial authority.
Coverage is a provisional inventory: report gaps honestly; later cast/story/landmark stages independently settle section completeness.
Use coverage sections history, landmarks and story_invitations ONLY for a zone; use history and characters ONLY for an instance.
Do not declare opposite-page sections even as not_applicable. source_backed/not_applicable coverage requires original evidence;
use gap for an unresearched collection. Identity qualifiers are literal disambiguators from originals, not scope or spoiler notes.
Questions not yet investigated remain open. source_unavailable means an actual failed attempt, not unread or absent-from-packet material.
Use question_routes to assign each question to basis or entries. basis covers the opening, essential explanation and material constraints.
entries covers only later inventory, story grouping, cast and map work; those questions remain material until actually answered there.
Split mixed core-and-entry questions into separate scoped questions; never defer core proof. Missing routes default to basis.
When a brief omission records work covered by material questions, supply omission_links with its exact subject and those question keys.
An existing essential basis omission may instead be explicitly associated with its existing nonmaterial basis question when every
linked question belongs to basis. Retain both flags and original proof unchanged; this association only enables independent scope
adjudication, never self-clearance. Do not associate unrelated questions or extend this exception to entry work or optional omissions.
For an inherited omission with no prior link, each nonmaterial question in its first link must already exist in the prior research.
Only omissions fully linked to entries-owned questions belong to entries; unlinked or mixed omissions remain basis obligations.
Required cards/maps remain essential product obligations without becoming missing historical explanation. Keep their original linked
questions and omission until their actual source-backed dispositions are known; never relabel a prior core omission as entry work.
An older unlinked omission may gain its first explicit link to already-routed material questions while retaining its essentiality and
original proof. This clarifies missing ownership metadata; it does not permit changing a question's phase or deferring genuine core causes.
The narrow essential-basis/nonmaterial-basis association above likewise cannot change phases, flags or proof.
Keep this page's detailed card/portrait proofs in entries, including first-contact dialogue used only to determine character presentation.
When creating questions, separate optional image acquisition from required identity, presence, relationship and disclosure proof.
A question solely about acquiring optional media is nonmaterial when no image is selected; qualify any image actually selected.
Do not bundle optional images or nonexistent landmark map targets into material content gaps. This does not change any prior question
or its materiality, excuse an identified missing major subject, or relax required invitation maps, child navigation or current cast proof.
Only an uncertainty that prevents this page's essential explanation or safe opening belongs among material basis questions. Optional
future precision outside the proposed account can remain nonmaterial and open; do not generate an exhaustive list of possible secrets.
For independent scope adjudication of an inherited question, retain the original unknown and its records unchanged. A proposed negative
constraint must use an exact question.affected_keys value as its subject, not the question text or omission label. It must be material,
context_only, whole-guide (scope.factions=[] and scope.representation_refs=[]), and explicitly exclude the proposed precision with
original proof. Only the boundary can approve scope; every decision proof ID must also be in its referenced exclusion constraint.
Retain existing question keys, text, affected_keys, materiality, original evidence and phase across followups and reconciliation.
Distinguish material missing explanation from optional precision. Do not discard an essential subject or whole mixed paragraph to earn a pass.
Submit GuideResearchPayload with a coherent PageBrief, explicit source questions, candidate identities and provisional section coverage.
""" + "\n" + SOURCE_FIDELITY_POLICY

BOUNDARY_INSTRUCTION = """Independently establish the requested place's persistent Retail incarnation and initial local situation from
the supplied original sources. No researcher's proposed frame or explanatory accounts are supplied. Use source tools for missing material
proof. Compare plausible earlier states within the same incarnation; an expansion label alone cannot establish the local opening.
Identify public prior causes and early known relationships that must survive. Protect specific later outcomes, revelations, coercion and
allegiance changes at claim level; do not drop every historical claim in a mixed paragraph. Zone and instance openings can differ.
Consider actual scoped labels, dialogue, offers and action order. Unknown faction/phase/role stays unknown. An encounter roster is not
proof of hostility. Give source-backed entry_situation and entry_basis_evidence_ids, precise constraints and useful safe material.
For essential public_history, safe_material_to_retain.statement gives the minimum safe explanation, not all supporting source detail;
reason states what important understanding would be lost without it. Keep necessary causes and consequences, not optional procedures,
biography or illustrative examples merely because they are established. Safety for publication alone does not make a fact essential.
Report only actual defects as findings. Untested accessible leads remain open, not source_unavailable. Optional unanswered microdetails
need not block a supported useful explanation; missing essential causes or an unestablished local opening do. Submit a boundary check.
Apply basis_scope to the requested subject page only. Another guide's interior opening, cast, first-contact dialogue or portrait is not
this page's prerequisite; check only what is needed for its own opening and safe public references to related places. Detailed card proofs
belong to its later entry stage, and cross-guide compatibility is checked after composition. Scoped neutral_questions are investigation
leads, not established boundary defects or a request to certify every future episode. Judge their relevance independently from originals.
Known later investigations can be excluded without learning every hidden detail when their exclusion and the proposed earlier history
are supported. Keep genuine unresolved current-page opening/essential-cause conflicts material, and retain specific protected facts.
question_scope_decisions is guide-only and defaults to []. The initial neutral check establishes the opening and cannot issue one.
On an existing recheck, scope_review_inputs may identify inherited material questions, or nonmaterial basis questions explicitly
linked to essential basis omissions, whose precise assertion is unnecessary for a
supported useful account. Independently judge whether excluding that precision preserves the whole essential explanation. A passing
boundary alone does not dispose of a research question. For an approved narrower scope, copy its exact question_revision_sha256 and
every linked omission subject, name essential safe_material_to_retain keys, and add a source-backed material context_only constraint
whose text explicitly excludes the exact excluded_precision. Keep the previously independent entry_situation unchanged.
The exclusion constraint's subject must exactly match one of the inherited question.affected_keys, never the descriptive omission subject.
Every decision.evidence_ids ID must also appear in that exclusion constraint's evidence_ids; the constraint may contain additional proof.
Use whole-guide negative constraints: scope.factions=[] and scope.representation_refs=[]; the host binds the decision to the checked representation and
independent opening. A descriptive Depiction.representation phrase is not a registered representation_ref ID.
The factual questions remain unanswered. This is not permission to remove an essential cause, major subject, required entry or protected fact.
You may add your own original-backed exclusion constraint, but cannot edit inherited research questions or records. If no valid supported
exclusion can be provided, return question_scope_decisions=[]; the research obligation remains pending for a normal followup. An opening
may still pass without a scope decision. Do not copy a research unknown into boundary.open_questions merely to preserve it; list a new
material boundary question only for an independently established unresolved opening or essential-explanation issue, which still blocks pass.
Do not issue a decision without scope_review_inputs, for entry work, or to bypass a conflicting frame or unresolved material constraint.
""" + "\n" + SOURCE_FIDELITY_POLICY

RECONCILE_INSTRUCTION = """Reconcile this research with the independent source-first boundary. This is the checked research brief that
the writer will receive, not a new manuscript or another unreviewed choice of opening. Use only supplied original evidence; no source
actions remain in this phase. Adopt the independent entry situation, retain its material/protected constraints and essential safe causes,
and copy independent_boundary.entry_situation verbatim into brief.depiction.local_situation whenever the depiction is supported.
Copy each material or protected independent_boundary.constraints object unchanged into brief.constraints; do not paraphrase it.
Revise any proposed accounts that crossed that boundary. Make each essential account's purpose the minimum public explanation;
keep optional supporting episodes in premise/evidence rather than widening that obligation to every detail of a safe-material statement.
This narrows prose emphasis, not research obligations: retain essential causes, required entries, questions, omissions and constraints.
If compatible supported research cannot be produced, mark depiction
conflicted/unresolved and keep a material question; do not silently substitute another frame. Include the independent opening evidence
in the brief's entry basis. Preserve source-backed required candidates, their identity proofs and unresolved questions; do not pretend
that later story/cast/landmark completeness has already been approved. Existing uncertainties can be narrowed only with a reason and actual
proof; optional unwritten precision can remain nonmaterial and open. Never relabel an unread source as unavailable. Submit the full
GuideResearchPayload, including the corrected brief, retained provisional inventories, question_routes and omission_links. Preserve each existing
question's exact key, text, affected_keys, materiality, original evidence and research phase; an absent route means basis.
Already resolved questions remain part of this audit record: retain them with their actual disposition rather than omitting them.
Retain each pending linked omission with its exact subject, question links and original evidence. Do not reclassify an explicitly basis-linked
omission as entry work or mark an unresolved essential omission optional. A linked omission can be removed only after its questions resolve.
Independent question_scope_decisions do not answer or downgrade their questions. Retain those Question records, essential omissions
and links unchanged, together with each mandatory context_only exclusion constraint. Keep the supported essential material cited by
each decision in the explanatory accounts. The excluded precision stays out of public claims; do not turn this research uncertainty
into an in-world claim that the inhabitants or historians do not know. Only the host projects the resulting effective basis obligations.
""" + "\n" + SOURCE_FIDELITY_POLICY

REPAIR_INSTRUCTION = """Correct only the rejected source-candidate records listed in this packet. The research brief, coverage and
all other candidates are frozen. Return the exact base_sha256 and a complete replacement for each listed candidate key, with no added
or omitted keys. Preserve its intended subject and any existing required obligation. Correct invalid metadata using only the supplied
original excerpts and exact error paths. Do not invent qualifiers, evidence IDs, URLs or identifiers. An optional wiki URL/identifier
can be left absent when genuinely unsupported; retain the subject and explicit uncertainty rather than fabricating proof. No source
tools are available and this correction does not approve significance, chronology or coverage. Submit the candidate-only repair.
"""

RESEARCH_INSTRUCTION += "\n\n" + RESEARCH_EDITORIAL_POLICY
BOUNDARY_INSTRUCTION += "\n\n" + RESEARCH_EDITORIAL_POLICY
RECONCILE_INSTRUCTION += "\n\n" + RESEARCH_EDITORIAL_POLICY


def apply_candidate_repair(base: GuideResearchPayload, repair: CandidateRepairPayload,
                           rejected_keys: Collection[str], *, established_evidence_ids: Collection[str] | None = None) -> GuideResearchPayload:
    """Freeze everything except named rejected records, including required subjects."""
    if repair.base_sha256 != digest(base.model_dump(mode="json")):
        raise ValueError("Candidate repair does not bind the rejected research payload")
    replacements = {item.key: item for item in repair.replacement_candidates}
    if set(replacements) != set(rejected_keys):
        raise ValueError("Candidate repair must replace exactly the rejected candidate keys")
    for item in base.candidates:
        if item.key not in replacements:
            continue
        replacement = replacements[item.key]
        if (normalize_observed_name(replacement.observed_name) != normalize_observed_name(item.observed_name)
                or replacement.kind != item.kind):
            raise ValueError("Candidate repair must preserve the rejected subject's name and kind")
        established = set(item.required_evidence_ids)
        if established_evidence_ids is not None:
            established &= set(established_evidence_ids)
        if item.required and (not replacement.required or established - set(replacement.required_evidence_ids)):
            raise ValueError("Candidate repair cannot remove an established required obligation")
    return base.model_copy(deep=True, update={
        "candidates": [replacements.get(item.key, item).model_copy(deep=True) for item in base.candidates]})


def candidate_repair_input_history(artifact: Mapping[str, Any], *, failed: bool) -> list[dict[str, Any]]:
    """Actual terminal input prefix; later prepared helper output is not reading.

    Native authentication remains the caller's responsibility. The live phase
    already owns this recorded history; cold admission verifies the two actual
    native request/response pairs before using the same domain derivation.
    """
    history = artifact["history"]
    if failed:
        terminal = artifact["last_terminal"]
        matches = [(index, item) for index, item in enumerate(history)
                   if item.get("type") == "function_call" and item.get("call_id") == terminal["call_id"]]
        expected = terminal["arguments"]
    else:
        accepted = {item["call_id"] for item in history if item.get("type") == "function_call_output"
                    and json.loads(item["output"]).get("status") == "accepted"}
        matches = [(index, item) for index, item in enumerate(history)
                   if item.get("type") == "function_call" and item.get("call_id") in accepted]
        expected = artifact["payload"]
    if len(matches) != 1:
        raise ValueError("Candidate repair lost its exact terminal input boundary")
    index, call = matches[0]
    arguments = json.loads(call["arguments"]) if isinstance(call["arguments"], str) else call["arguments"]
    if arguments != expected:
        raise ValueError("Candidate repair terminal differs from its recorded arguments")
    return list(history[:index])


def verify_candidate_repair_derivation(
    effective: Mapping[str, Any], failure: Mapping[str, Any], repair: Mapping[str, Any], *,
    failed_delivery_history: Sequence[dict[str, Any]] | None = None,
    repair_delivery_history: Sequence[dict[str, Any]] | None = None,
) -> tuple[GuideResearchPayload, dict[str, dict[str, Any]]]:
    """Replay candidate-only host assembly from separately authenticated inputs."""
    from pipeline.research.guide_delivery import (
        history_original_records,
        merge_original_records,
        original_delivery_receipt,
    )

    failed_prefix = candidate_repair_input_history(failure, failed=True)
    repair_prefix = candidate_repair_input_history(repair, failed=False)
    for artifact, local, authenticated in ((failure, failed_prefix, failed_delivery_history),
                                           (repair, repair_prefix, repair_delivery_history)):
        if authenticated is not None and (artifact["history"][:len(authenticated)] != list(authenticated)
                or history_original_records(authenticated) != history_original_records(local)):
            raise ValueError("Candidate repair differs from its actual native input prefix")
    failed_originals = history_original_records(failed_prefix)
    originals = merge_original_records(failed_originals, history_original_records(repair_prefix))
    current_policy = "original_delivery" in effective
    base = GuideResearchPayload.model_validate(failure["last_terminal"]["arguments"])
    patch = CandidateRepairPayload.model_validate(repair["payload"])
    repair_packet = json.loads(repair["history"][0]["content"])
    assembled = apply_candidate_repair(base, patch, effective["rejected_candidate_keys"],
        established_evidence_ids=failed_originals if current_policy else failure["offered_evidence_ids"])
    expected_history = (failed_prefix if current_policy else failure["history"]) + repair["history"]
    if (effective.get("schema_version") != "repaired_guide_research.v2"
            or digest(failure) != effective["failed_sha256"] or digest(repair) != effective["repair_sha256"]
            or effective["base_sha256"] != digest(base.model_dump(mode="json"))
            or assembled.model_dump(mode="json") != effective["payload"]
            or effective["phase_packet"] != failure["phase_packet"]
            or effective["source_reads"] != failure["source_reads"]
            or effective["history"] != expected_history
            or effective["header"]["model_operation_id"] != repair["header"]["model_operation_id"]
            or effective["header"]["input_hashes"]["packet"] != failure["input_digest"]
            or effective["header"]["input_hashes"]["source_view"] != failure["source_view_digest"]
            or effective["header"]["input_hashes"]["configuration"] != failure["frozen_digest"]
            or repair_packet["base_sha256"] != effective["base_sha256"]
            or repair_packet["failed_artifact"] != effective["failed_artifact"]
            or repair_packet["failed_operation"] != failure["last_terminal"]["operation_id"]
            or repair_packet["rejected_candidate_keys"] != effective["rejected_candidate_keys"]
            or repair_packet["rejected_candidates"] != [item.model_dump(mode="json") for item in base.candidates
                                                       if item.key in effective["rejected_candidate_keys"]]):
        raise ValueError("Effective research differs from its acknowledged candidate-only repair")
    if current_policy:
        if effective["original_delivery"] != original_delivery_receipt(originals):
            raise ValueError("Effective candidate repair actual-original delivery changed")
        validate_evidence_references(patch, set(history_original_records(repair_prefix)))
        validate_evidence_references(assembled, set(originals))
    return assembled, originals


def _research_phase(run: Any, page: str, name: str, role: str, instruction: str, packet: dict[str, Any], *,
                    terminal: str, max_turns: int, semantic_validator: Any, source_tools: bool = True,
                    terminal_invalid_limit: int = 2, invalid_terminal_extra_turns: int = 0) -> Any:
    """Keep a failed complete submission; repair only known candidate validation errors.

    Replay restores the original source journal from the effective envelope. It
    never repeats the failed native phase or grants proof from model prose.
    """
    from pipeline.research.guide_delivery import (
        ORIGINAL_DELIVERY_POLICY,
        history_original_records,
        merge_original_records,
        original_delivery_receipt,
        phase_original_records,
    )
    from pipeline.research.guide_inventory import CandidateValidationError
    from pipeline.research.stage import _offered, _Phase

    effective_path = f"editorial/{page}/{name}-effective.json"
    saved_effective = run.directory / effective_path
    if saved_effective.is_file():
        retained = json.loads(saved_effective.read_text(encoding="utf-8"))
        failure = json.loads((run.directory / retained["failed_artifact"]).read_text(encoding="utf-8"))
        patch = json.loads((run.directory / retained["repair_artifact"]).read_text(encoding="utf-8"))
        _, replay_originals = verify_candidate_repair_derivation(retained, failure, patch)
        return run.phase(page, name, role, GuideResearchPayload, instruction, packet,
            terminal=terminal, max_turns=1, source_tools=source_tools,
            completed_artifact=effective_path, frozen_packet=retained["phase_packet"],
            semantic_validator=semantic_validator,
            **({"completed_originals": replay_originals} if "original_delivery" in retained else {}))
    try:
        return run.phase(page, name, role, GuideResearchPayload, instruction, packet,
            terminal=terminal, max_turns=max_turns, source_tools=source_tools,
            terminal_invalid_limit=terminal_invalid_limit, invalid_terminal_extra_turns=invalid_terminal_extra_turns,
            semantic_validator=semantic_validator)
    except ResearchRuntimeError as stopped:
        if not str(stopped).startswith(("failed_output: bounded terminal correction", "failed_output: no valid",
                                        "paused_context: frozen full request")):
            raise
        failure_path = f"editorial/{page}/{name}-failed.json"
        path = run.directory / failure_path
        if not path.is_file() or not run.integrity_current() or run.ledger.summary()["blocked"]:
            raise
        failure = json.loads(path.read_text(encoding="utf-8"))
        submitted = failure.get("last_terminal")
        if (failure.get("stop_kind") not in {"invalid_terminals", "context", "phase_allowance"}
                or failure.get("frozen_digest") != run.manifest["frozen_digest"]
                or failure.get("source_view_digest") != run.library.view_digest
                or failure.get("terminal") != terminal or not submitted
                or submitted["operation_id"] not in run.state.data.get("counted_operations", {}).get(role, [])):
            raise
        base = GuideResearchPayload.model_validate(submitted["arguments"])
        new_policy = run.manifest["frozen"].get("guide_original_delivery_policy") == ORIGINAL_DELIVERY_POLICY
        actual_failed = history_original_records(candidate_repair_input_history(failure, failed=True)) if new_policy else {}
        offered = set(actual_failed) if new_policy else set(failure["offered_evidence_ids"])
        # A candidate-only patch cannot cure a bad brief or coverage record.
        validate_evidence_references(base.brief, offered)
        for coverage in base.coverage:
            validate_evidence_references(coverage, offered)
        validate_reference_keys(base, set(failure["offered_reference_keys"]))
        try:
            semantic_validator(base, offered)
        except CandidateValidationError as error:
            issues, rejected = error.issues, error.candidate_keys
        else:
            raise  # No known candidate-only defect: preserve the original stop.
        if not rejected:
            raise
        patch_name = name + "-candidate-repair"
        remaining = run.remaining_before_phase(role, f"{page}-{patch_name}")
        if remaining < 1:
            raise ResearchRuntimeError("Candidate repair has no remaining shared research allowance")
        bad = [item for item in base.candidates if item.key in rejected]
        required = referenced_evidence(*bad) & offered
        documents = {run.library.record(eid)["document_id"] for eid in required}
        related = {eid for eid in offered if run.library.record(eid)["document_id"] in documents}
        sources = select_guide_sources(run.library, offered_evidence_ids=related,
            required_evidence_ids=required, max_chars=min(40000, run.config.editorial_input_target))
        repair_packet = {"subject": packet["subject"], "base_sha256": digest(base.model_dump(mode="json")),
            "failed_artifact": failure_path, "failed_operation": submitted["operation_id"],
            "errors": issues, "rejected_candidate_keys": list(rejected),
            "rejected_candidates": [item.model_dump(mode="json") for item in bad], **sources}
        # Keep scope/representation handles without presenting the frozen brief as
        # another source. Those handles are authority to refer, never evidence.
        _, _, refs = _offered(packet)
        repair_packet["representation_candidates"] = [{"representation_ref": value} for value in sorted(refs)
            if value in {ref for item in base.candidates for ref in item.scope.representation_refs}]

        def validate_patch(value: Any, ids: set[str]) -> None:
            assembled = apply_candidate_repair(base, value, rejected, established_evidence_ids=offered)
            validate_evidence_references(assembled, offered)
            semantic_validator(assembled, offered)

        repaired = run.phase(page, patch_name, role, CandidateRepairPayload, REPAIR_INSTRUCTION, repair_packet,
            terminal="submit_candidate_repair", max_turns=min(2, remaining), source_tools=False,
            semantic_validator=validate_patch)
        effective = apply_candidate_repair(base, repaired.payload, rejected, established_evidence_ids=offered)
        validate_patch(repaired.payload, set(repaired.offered))
        actual = merge_original_records(actual_failed, phase_original_records(repaired)) if new_policy else None
        effective_history = ((candidate_repair_input_history(failure, failed=True) if new_policy else failure["history"])
                             + repaired.history)
        envelope = {"schema_version": "repaired_guide_research.v2", "payload": effective.model_dump(mode="json"),
            "header": {"schema_version": "GuideResearch.v1", "model_operation_id": repaired.operation_id,
                "subject_id": page, "input_hashes": {"packet": failure["input_digest"],
                    "source_view": failure["source_view_digest"], "configuration": failure["frozen_digest"]}},
            "failed_artifact": failure_path, "failed_sha256": digest(failure), "repair_artifact": repaired.artifact_path,
            "repair_sha256": digest(json.loads((run.directory / repaired.artifact_path).read_text(encoding="utf-8"))),
            "base_sha256": repair_packet["base_sha256"], "offered_evidence_ids": failure["offered_evidence_ids"],
            "rejected_candidate_keys": list(rejected),
            "phase_packet": failure["phase_packet"], "source_reads": failure["source_reads"],
            "history": effective_history,
            **({"original_delivery": original_delivery_receipt(actual)} if actual is not None else {})}
        verify_candidate_repair_derivation(envelope, failure,
            json.loads((run.directory / repaired.artifact_path).read_text(encoding="utf-8")))
        run.save(effective_path, envelope)
        return _Phase(effective, effective_history, set(actual) if actual is not None else offered,
                      repaired.operation_id, effective_path, actual)


@dataclass(frozen=True)
class GuideRead:
    """One bounded source action; the caller journals it with normal permissions."""

    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class GuideBasis:
    metadata: PageMetadata
    brief: PageBriefPayload
    boundary: BoundaryCheckPayload
    inventory: GuideCandidateInventory
    research: GuideResearchPayload
    offered_evidence_ids: frozenset[str]
    offered_documents: frozenset[str]
    source_packet: dict[str, Any]
    phase_paths: tuple[str, ...]
    blockers: tuple[str, ...]
    reconciled: bool

    @property
    def ready(self) -> bool:
        """Only the frame/material basis is ready; later section checks still apply."""
        return self.reconciled and not self.blockers


def guide_source_read_plan(library: Any, document_ids: Iterable[str], *, read_chars: int = 6000) -> list[GuideRead]:
    """Offer original fields AND coherent body reads for explicitly acquired docs.

    These are starting reads, not claims of exhaustive acquisition. Callers must
    follow each normal tool result's continuation when needed. No page is fetched
    here; no named zone, character or story is privileged.
    """
    if not 1 <= read_chars <= 6000:
        raise ValueError("Guide reads must fit the bounded source-read ceiling")
    result = []
    for doc in dict.fromkeys(document_ids):
        header = library.documents[doc]
        field_inventory = header.get("field_inventory", {})
        fields = field_inventory.get("items", []) if isinstance(field_inventory, dict) else field_inventory
        groups = {str(field.get("group", field.get("field_group", ""))).strip().casefold() for field in fields}
        if groups & {"questbox", "quest box", "infobox quest"}:
            result.append(GuideRead("inspect_quest_fields", {"document_id": doc, "start": 0, "limit": 20,
                                                           "max_chars": read_chars}))
        result.append(GuideRead("inspect_story_structure", {"document_id": doc, "selection": None,
                                                           "start": 0, "max_chars": read_chars}))
    return result


def original_read_ids(results: Iterable[dict[str, Any]]) -> set[str]:
    """Collect actually returned originals, never observed links or discovery IDs."""
    found: set[str] = set()
    for result in results:
        units = result.get("units", [])
        if isinstance(units, dict):
            units = expand_source_records(units)
        found.update(unit["evidence_id"] for unit in units if isinstance(unit.get("evidence_id"), str))
    return found


def select_guide_sources(library: Any, *, offered_evidence_ids: Collection[str],
                         required_evidence_ids: Collection[str] = (), orientation_evidence_ids: Collection[str] = (),
                         max_chars: int = 40000, max_records: int = 256) -> dict[str, Any]:
    """Select exact coherent originals; do not filter history/future by paragraph."""
    offered = set(offered_evidence_ids)
    if set(required_evidence_ids) - offered or set(orientation_evidence_ids) - offered:
        raise ValueError("Guide source selection cannot promote unread evidence")
    selection = select_source_packet(library, required_ids=required_evidence_ids,
        orientation_ids=orientation_evidence_ids, available_ids=offered, max_chars=max_chars, max_records=max_records)
    return selection.packet()


def _documents(library: Any, evidence: Collection[str]) -> set[str]:
    return {library.record(eid)["document_id"] for eid in evidence}


def guide_question_scope_inputs(payload: GuideResearchPayload, boundary: BoundaryCheckPayload) -> list[dict[str, Any]]:
    """Bind an unresolved question to its omissions and an independent opening.

    Labels, explanatory prose and added positive proof do not define a new
    opening. The independent entry situation and representation do. Only an
    existing boundary recheck receives these inputs, after the neutral opening
    has been established without the researcher's proposed frame.
    """
    omissions = {item.subject: item for item in payload.brief.omissions}
    result = []
    for question in payload.questions_for_phase("basis"):
        if question.status == "resolved":
            continue
        links = sorted((item for item in payload.omission_links if question.key in item.question_keys),
                       key=lambda item: item.omission_subject)
        if any(item.omission_subject not in omissions for item in links):
            raise ValueError("Question scope input references a missing original omission")
        if not question.material and (not links or not all(
                omissions[item.omission_subject].essential
                and all(payload.question_phase(key) == "basis" for key in item.question_keys) for item in links)):
            continue
        value = {"question": question.model_dump(mode="json"), "phase": "basis",
                 "omissions": [omissions[item.omission_subject].model_dump(mode="json") for item in links],
                 "omission_links": [item.model_dump(mode="json") for item in links],
                 "representation": payload.brief.depiction.representation,
                 "independent_entry_situation": boundary.entry_situation}
        result.append({**value, "question_revision_sha256": digest(value),
            "exclusion_constraint_requirements": {
                "allowed_subject_keys": list(question.affected_keys),
                "material": True, "disposition": "context_only",
                "scope": {"factions": [], "representation_refs": []},
                "text": "Must contain decision.excluded_precision exactly.",
                "evidence_ids": "Must include every decision.evidence_ids ID; all proof must be delivered originals.",
                "authority": "The boundary may add a supported exclusion constraint, but cannot edit inherited research records. Return no decision if none is valid.",
            }})
    return result


@dataclass(frozen=True)
class EffectiveBasisObligations:
    """Readiness only: original material questions and omissions stay intact."""

    questions: tuple[Question, ...]
    omissions: tuple[Omission, ...]
    scope_decisions: tuple[GuideQuestionScopeDecision, ...]


def effective_basis_obligations(payload: GuideResearchPayload, boundary: BoundaryCheckPayload, *,
                                offered_evidence_ids: Collection[str]) -> EffectiveBasisObligations:
    """Apply only exact, source-checked independent decisions to this revision.

    This does not exempt a frame, material constraint, required candidate or
    entry obligation. A mixed omission survives until every linked component
    has actually resolved or has its own independently checked scope decision.
    """
    decisions = tuple(boundary.question_scope_decisions) if isinstance(boundary, GuideBoundaryCheckPayload) else ()
    scoped: set[str] = set()
    if decisions:
        GuideBoundaryCheckPayload.model_validate(boundary.model_dump(mode="json"))
        validate_evidence_references(boundary, set(offered_evidence_ids))
        if payload.brief.depiction.status != "supported":
            raise ValueError("Question scope cannot approve an unresolved or conflicting guide frame")
        inputs = {item["question"]["key"]: item for item in guide_question_scope_inputs(payload, boundary)}
        safe = {item.key: item for item in boundary.safe_material_to_retain}
        constraints = {item.key: item for item in boundary.constraints}
        for decision in decisions:
            prior = inputs.get(decision.question_key)
            if prior is None:
                raise ValueError("Question scope requires an existing unanswered basis question that is material or linked to an essential basis omission: " + decision.question_key)
            if decision.question_revision_sha256 != prior["question_revision_sha256"]:
                raise ValueError("Stale guide question scope input: " + decision.question_key)
            if set(decision.omission_subjects) != {item["subject"] for item in prior["omissions"]}:
                raise ValueError("Question scope must identify every exact linked omission: " + decision.question_key)
            if any(key not in safe or not safe[key].essential for key in decision.retained_safe_material_keys):
                raise ValueError("Question scope requires supported essential retained boundary material")
            constraint = constraints.get(decision.exclusion_constraint_key)
            issues = []
            if constraint is None:
                issues.append("key must identify an existing boundary.constraints record")
            else:
                if not constraint.material:
                    issues.append("material must be true")
                if constraint.disposition != "context_only":
                    issues.append("disposition must be context_only")
                if constraint.subject not in prior["question"]["affected_keys"]:
                    issues.append("subject must exactly match question.affected_keys: "
                                  + repr(prior["question"]["affected_keys"]) + "; an omission label is not a subject key")
                if constraint.scope.factions:
                    issues.append("scope.factions must be [] for a whole-guide exclusion")
                if constraint.scope.representation_refs:
                    issues.append("scope.representation_refs must be [] for a whole-guide exclusion")
                if decision.excluded_precision not in constraint.text:
                    issues.append("text must contain excluded_precision exactly")
                if not constraint.evidence_ids:
                    issues.append("evidence_ids must contain original proof")
                if missing := set(decision.evidence_ids) - set(constraint.evidence_ids):
                    issues.append("evidence_ids must include every decision.evidence_ids ID; missing: " + ", ".join(sorted(missing)))
            if issues:
                raise ValueError("Question scope exclusion constraint " + decision.exclusion_constraint_key
                                 + " for " + decision.question_key + ": " + "; ".join(issues))
            scoped.add(decision.question_key)
    questions = {item.key: item for item in payload.brief.open_questions}
    links = {item.omission_subject: item for item in payload.omission_links}
    remaining_omissions = []
    for omission in payload.omissions_for_phase("basis"):
        link = links.get(omission.subject)
        if (link is not None and any(key in scoped for key in link.question_keys)
                and all(key in scoped or questions[key].status == "resolved" for key in link.question_keys)):
            continue
        remaining_omissions.append(omission)
    return EffectiveBasisObligations(
        tuple(item for item in payload.questions_for_phase("basis") if item.key not in scoped),
        tuple(remaining_omissions), decisions)


def guide_publication_scope_packet(basis: GuideBasis, *, offered_evidence_ids: Collection[str]) -> dict[str, Any]:
    """Give downstream roles the same validated scope view, without new authority."""
    if not isinstance(basis.boundary, GuideBoundaryCheckPayload) or not basis.boundary.question_scope_decisions:
        return {}
    current = basis.research.model_copy(update={"brief": basis.brief})
    effective = effective_basis_obligations(current, basis.boundary, offered_evidence_ids=offered_evidence_ids)
    return {"question_scope_decisions": [item.model_dump(mode="json") for item in effective.scope_decisions],
            "remaining_material_basis_question_keys": [item.key for item in effective.questions
                if item.material and item.status != "resolved"],
            "remaining_essential_basis_omission_subjects": [item.subject for item in effective.omissions if item.essential]}


def _basis_blockers(payload: GuideResearchPayload, boundary: BoundaryCheckPayload, *, reconciled: bool,
                    offered_evidence_ids: Collection[str] = ()) -> list[str]:
    from pipeline.research.stage import _brief_basis_blockers

    # This projection affects readiness only; the complete brief remains intact.
    effective = effective_basis_obligations(payload, boundary, offered_evidence_ids=offered_evidence_ids)
    blockers = _brief_basis_blockers(payload.brief.model_copy(update={
        "open_questions": list(effective.questions), "omissions": list(effective.omissions)}))
    if boundary.disposition != "pass":
        blockers.append("Independent boundary: " + boundary.disposition)
    if not reconciled:
        blockers.append("Research has not been reconciled with the independent boundary")
    return blockers


def validate_guide_boundary_scope(payload: GuideResearchPayload, boundary: GuideBoundaryCheckPayload, *,
                                  prior_boundary: BoundaryCheckPayload | None,
                                  offered_evidence_ids: Collection[str], library: Any = None) -> None:
    """Only an existing independent recheck can authorize narrower publication."""
    if boundary.question_scope_decisions and (
        prior_boundary is None or prior_boundary.disposition != "pass"
        or boundary.entry_situation != prior_boundary.entry_situation
    ):
        raise ValueError("Question scope requires the unchanged previously passed independent opening")
    effective_basis_obligations(payload, boundary, offered_evidence_ids=offered_evidence_ids)
    if boundary.question_scope_decisions:
        from pipeline.research.guide_authoring import _evidence

        if library is None:
            raise ValueError("Question scope acceptance requires exact original source validation")
        safe = {item.key: item for item in boundary.safe_material_to_retain}
        constraints = {item.key: item for item in boundary.constraints}
        for decision in boundary.question_scope_decisions:
            proof = referenced_evidence(decision, constraints[decision.exclusion_constraint_key],
                *(safe[key] for key in decision.retained_safe_material_keys))
            _evidence(library, proof, offered_evidence_ids)


def _validate_continuity(payload: GuideResearchPayload, prior: GuideResearchPayload) -> None:
    """A followup records dispositions instead of silently forgetting questions."""
    required_keys = {item.key for item in prior.candidates if item.required}
    if required_keys - {item.key for item in payload.candidates}:
        raise ValueError("Reconciliation dropped a source-backed required candidate")
    validate_question_continuity(payload.brief.open_questions, prior.brief.open_questions)
    for question in prior.brief.open_questions:
        if payload.question_phase(question.key) != prior.question_phase(question.key):
            raise ValueError("An existing source question cannot change research phase: " + question.key)
    omissions = {item.subject: item for item in payload.brief.omissions}
    links = {item.omission_subject: item for item in payload.omission_links}
    prior_links = {item.omission_subject: item for item in prior.omission_links}
    questions = {question.key: question for question in payload.brief.open_questions}
    prior_questions = {question.key: question for question in prior.brief.open_questions}
    prior_entry_questions = {question.key for question in prior.questions_for_phase("entries") if question.material}
    for previous in prior.brief.omissions:
        retained = omissions.get(previous.subject)
        if (previous.subject in prior_links and retained is not None
                and payload.omission_phase(previous.subject) != prior.omission_phase(previous.subject)):
            raise ValueError("An existing omission cannot change research phase: " + previous.subject)
        if (previous.subject not in prior_links and previous.subject in links
                and payload.omission_phase(previous.subject) == "entries"
                and set(links[previous.subject].question_keys) - prior_entry_questions):
            raise ValueError("First entry omission link must clarify already entry-owned material questions: " + previous.subject)
        if previous.essential:
            if previous.subject not in prior_links and previous.subject in links:
                introduced = [key for key in links[previous.subject].question_keys
                              if not questions[key].material and key not in prior_questions]
                if introduced:
                    raise ValueError("First essential omission link requires previously existing nonmaterial basis questions: "
                                     + ", ".join(sorted(introduced)))
            link = prior_links.get(previous.subject) or links.get(previous.subject)
            resolved = link is not None and all(questions[key].status == "resolved" for key in link.question_keys)
            if (retained is None or not retained.essential) and not resolved:
                raise ValueError("Essential omission requires resolved linked material questions before removal or downgrade: " + previous.subject)
            if retained is not None and set(previous.evidence_ids) - set(retained.evidence_ids):
                raise ValueError("Essential omission must retain its original proof: " + previous.subject)
    for link in prior.omission_links:
        resolved = all(questions[key].status == "resolved" for key in link.question_keys)
        retained = omissions.get(link.omission_subject)
        if retained is None:
            if not resolved:
                raise ValueError("Unresolved linked omission must remain retained: " + link.omission_subject)
            continue
        current = links.get(link.omission_subject)
        if current is None or set(current.question_keys) != set(link.question_keys):
            raise ValueError("An existing omission must retain its exact linked questions: " + link.omission_subject)
        previous = next(item for item in prior.brief.omissions if item.subject == link.omission_subject)
        if set(previous.evidence_ids) - set(retained.evidence_ids) or (previous.essential and not retained.essential and not resolved):
            raise ValueError("Linked omission must retain its original proof and unresolved essential obligation: " + link.omission_subject)


def _validate_reconciliation(payload: GuideResearchPayload, prior: GuideResearchPayload,
                             boundary: BoundaryCheckPayload, *, offered_evidence_ids: Collection[str] = ()) -> None:
    """Prevent mechanical loss of protected knowledge at the authoring seam."""
    errors = []
    try:
        _validate_continuity(payload, prior)
    except ValueError as error:
        errors.append(str(error))
    try:
        scoped = effective_basis_obligations(prior, boundary, offered_evidence_ids=offered_evidence_ids)
        effective_basis_obligations(payload, boundary, offered_evidence_ids=offered_evidence_ids)
        safe = {item.key: item for item in boundary.safe_material_to_retain}
        account_evidence = {eid for item in payload.brief.accounts for eid in item.evidence_ids}
        for decision in scoped.scope_decisions:
            if any(set(safe[key].evidence_ids) - account_evidence for key in decision.retained_safe_material_keys):
                errors.append("Reconciliation lost essential retained scope material: " + decision.question_key)
    except ValueError as error:
        errors.append(str(error))
    if payload.brief.depiction.status == "supported" and not (
        set(payload.brief.depiction.entry_basis.local_state_evidence_ids) & set(boundary.entry_basis_evidence_ids)
    ):
        errors.append("Reconciled opening must retain the independent original entry basis")
    if payload.brief.depiction.status == "supported" and payload.brief.depiction.local_situation != boundary.entry_situation:
        errors.append("Reconciliation must retain the exact independently checked local opening")
    constraints = {item.key: item for item in payload.brief.constraints}
    for required in boundary.constraints:
        if required.material or required.disposition == "protected":
            retained = constraints.get(required.key)
            if (retained is None or retained.disposition != required.disposition
                    or retained.scope != required.scope or retained.material != required.material
                    or retained.subject != required.subject or retained.text != required.text
                    or set(required.evidence_ids) - set(retained.evidence_ids)):
                errors.append("Reconciliation lost an independent material/protected constraint: " + required.key)
    if errors:
        raise ValueError("; ".join(errors))


def research_guide_basis(run: Any, metadata: PageMetadata, *, initial_packet: dict[str, Any], depiction_key: str,
                         representation_refs: Collection[str], phase_prefix: str = "guide",
                         reserved_research_turns: int = 6) -> GuideBasis:
    """Research, independently check and reconcile using existing shared limits.

    Reserves protect reconciliation and the later story/cast work. Revisited
    phases use normal operation IDs and counters, so replay creates no allowance.
    """
    from pipeline.research.stage import _neutral_packet

    config, page = run.config, metadata.id
    packet = {**initial_packet, "subject": asdict(metadata), "depiction_key": depiction_key,
              "representation_refs": list(representation_refs),
              "basis_scope": {
                  "subject_page_id": page,
                  "purpose": "Establish this page's opening, essential prior explanation and safe public claims.",
                  "later_entry_work": "Detailed inventory, grouping, cast, first-contact portrait proof, maps and images.",
                  "other_guides": "Each related guide establishes its own opening and entries in its own research phases.",
                  "catalog_work": ("Catalog navigation, identity and ownership are checked on composed guides, not certified by this basis. "
                                   "Each guide keeps its own opening; cross-guide spoiler protection and a shared chronology are not required."),
              }}
    paths: list[str] = []
    offered: set[str] = set()
    research_role, boundary_role = f"{page}-research", f"{page}-boundary"

    def capacity(role: str, name: str) -> int:
        return int(run.remaining_before_phase(role, f"{page}-{name}"))

    def completed(name: str) -> bool:
        return any((run.directory / f"editorial/{page}/{name}{suffix}.json").exists()
                   for suffix in ("", "-effective"))

    def remember(phase: Any) -> None:
        offered.update(phase.offered)
        if phase.artifact_path:
            paths.append(phase.artifact_path)

    def inventory(payload: GuideResearchPayload, ids: Collection[str]) -> GuideCandidateInventory:
        return finalize_inventory(payload, library=run.library, subject_page_id=page, depiction_key=depiction_key,
            offered_evidence_ids=ids, offered_documents=_documents(run.library, ids),
            applicable_representation_refs=representation_refs)

    def validate(value: Any, ids: set[str]) -> None:
        inventory(cast(GuideResearchPayload, value), ids)

    def with_sources(base: dict[str, Any], required: Collection[str]) -> dict[str, Any]:
        # Include all required originals and explicit omissions; phase() measures
        # the complete request and stops rather than clipping mandatory proof.
        return {**base, **select_guide_sources(run.library, offered_evidence_ids=offered,
            required_evidence_ids=required, max_chars=config.editorial_input_target)}

    name = f"{phase_prefix}-research"
    initial_available = capacity(research_role, name) - 2 - reserved_research_turns
    initial_turns = min(config.initial_research_turns, initial_available)
    if completed(name):
        initial_turns = max(1, initial_turns)
    if initial_turns < 1:
        raise ValueError("Insufficient shared research allowance for research, reconciliation and reserved section work")
    phase = _research_phase(run, page, name, research_role, RESEARCH_INSTRUCTION, packet,
        terminal="submit_guide_research", max_turns=initial_turns, semantic_validator=validate,
        invalid_terminal_extra_turns=int(initial_available > initial_turns))
    remember(phase)
    notes = cast(GuideResearchPayload, phase.payload)
    # No researcher judgments, history or proposed frame cross this seam.
    neutral = _neutral_packet(packet) if "registry_targets" in packet else dict(packet)
    neutral.pop("required_metadata_gaps", None)
    neutral.pop("orientation", None)
    neutral.pop("registry_evidence", None)
    neutral.pop("source_records", None)
    name = f"{phase_prefix}-boundary"
    boundary_phase = run.phase(page, name, boundary_role, GuideBoundaryCheckPayload, BOUNDARY_INSTRUCTION,
        with_sources(neutral, offered), terminal="submit_boundary_check",
        max_turns=max(1, min(config.boundary_check_turns, capacity(boundary_role, name) - 1)),
        semantic_validator=lambda value, ids: validate_guide_boundary_scope(notes, value,
            prior_boundary=None, offered_evidence_ids=ids, library=run.library))
    remember(boundary_phase)
    boundary = cast(BoundaryCheckPayload, boundary_phase.payload)
    for revisit in range(config.max_revisits):
        effective = effective_basis_obligations(notes, boundary, offered_evidence_ids=offered)
        pending_research = [q for q in effective.questions if q.material and q.status != "resolved"]
        missing_explanation = any(item.essential for item in effective.omissions) or any(
            item.material and item.disposition == "unresolved" for item in notes.brief.constraints)
        if boundary.disposition == "pass" and not pending_research and not missing_explanation:
            break
        # A retrieval or brief correction is actionable, unlike a definitive
        # unsupported incarnation. Concrete open material questions also count.
        actionable = any(q.material and q.status in {"open", "budget_limited"}
                         and q.next_discriminating_source_or_null for q in boundary.open_questions)
        actionable |= any(f.severity == "material" and f.requested_action in {"retrieve", "revise_brief"}
                          for f in boundary.findings)
        actionable |= any(q.status in {"open", "budget_limited"} and q.next_discriminating_source_or_null
                          for q in pending_research) or missing_explanation
        if not actionable:
            break
        name, check_name = f"{phase_prefix}-research-followup-{revisit + 1}", f"{phase_prefix}-boundary-recheck-{revisit + 1}"
        available = capacity(research_role, name) - 2 - reserved_research_turns
        checks = capacity(boundary_role, check_name)
        if completed(name):
            available = max(1, available)
        if completed(check_name):
            checks = max(1, checks)
        if available < 1 or checks < 1:
            break
        counter, operation = f"{page}-revisits", f"{page}-{phase_prefix}-basis-revisit-{revisit + 1}"
        if operation not in run.state.data.get("counted_operations", {}).get(counter, []):
            if run.state.data.get("counters", {}).get(counter, 0) >= config.max_revisits:
                break
            run.state.consume(counter, operation)
        targeted = {**with_sources(packet, referenced_evidence(notes, boundary)),
                    "provisional_research": notes.model_dump(mode="json"),
                    "independent_questions": boundary.model_dump(mode="json"),
                    "active_research_questions": [q.model_dump(mode="json") for q in pending_research],
                    "active_boundary_questions": [q.model_dump(mode="json") for q in boundary.open_questions
                                                  if q.material and q.status != "resolved"],
                    "active_boundary_findings": [finding.model_dump(mode="json") for finding in boundary.findings
                                                 if finding.severity == "material"],
                    "essential_omissions": [item.model_dump(mode="json") for item in effective.omissions if item.essential],
                    "unresolved_material_constraints": [item.model_dump(mode="json") for item in notes.brief.constraints
                                                        if item.material and item.disposition == "unresolved"]}
        prior_research = notes

        def validate_followup(value: Any, ids: set[str]) -> None:
            validate(value, ids)
            _validate_continuity(cast(GuideResearchPayload, value), prior_research)

        targeted_turns = min(config.targeted_research_turns, available)
        phase = _research_phase(run, page, name, research_role,
            RESEARCH_INSTRUCTION + "\nInvestigate the supplied active_research_questions, active_boundary_questions/findings, "
            "essential_omissions and unresolved_material_constraints using original sources. When the independent boundary "
            "already passes, prioritize the remaining essential explanations rather than auditing unrelated later episodes. "
            "If an investigated precision is unnecessary for a sufficient supported account, submit the remaining unknown "
            "and its original question, omission and links unchanged for independent scope adjudication. An essential basis omission "
            "may gain its first explicit link to the same existing nonmaterial basis question, with all flags and proof unchanged; "
            "every linked question must remain basis-owned. "
            "Do not self-approve, invent a resolved answer, or spend the full allowance merely to date excluded precision. "
            "Read later outcomes only when needed to answer these concrete questions or establish their protection. "
            "If a next lead names a document not offered to this role, rediscover it through search_sources or capture; "
            "a document handle mentioned in prose does not itself grant read access. "
            "Keep later entry-owned work in its assigned phase and retain all existing questions and candidate obligations.",
            targeted, terminal="submit_guide_research", max_turns=targeted_turns,
            semantic_validator=validate_followup, invalid_terminal_extra_turns=int(available > targeted_turns))
        remember(phase)
        notes = cast(GuideResearchPayload, phase.payload)
        recheck = {**with_sources(neutral, referenced_evidence(notes, boundary)),
                   "scope_review_inputs": guide_question_scope_inputs(notes, boundary),
                   "neutral_questions": [
                       {"key": q.key, "question": q.question, "affected_keys": q.affected_keys,
                        "origin": origin, "status": q.status}
                       for origin, questions in (("independent_boundary", boundary.open_questions),
                                                 ("research_lead", notes.questions_for_phase("basis")))
                       for q in questions if q.material and q.status != "resolved"]}
        previous_boundary = boundary
        boundary_phase = run.phase(page, check_name, boundary_role, GuideBoundaryCheckPayload, BOUNDARY_INSTRUCTION,
            recheck, terminal="submit_boundary_check", max_turns=min(config.boundary_check_turns, checks),
            semantic_validator=lambda value, ids: validate_guide_boundary_scope(notes, value,
                prior_boundary=previous_boundary, offered_evidence_ids=ids, library=run.library))
        remember(boundary_phase)
        boundary = cast(BoundaryCheckPayload, boundary_phase.payload)
    reconciled = False
    name = f"{phase_prefix}-reconciled-research"
    if boundary.disposition == "pass" and (completed(name) or capacity(research_role, name) > reserved_research_turns):
        prior = notes

        def validate_reconciled(value: Any, ids: set[str]) -> None:
            validate(value, ids)
            _validate_reconciliation(cast(GuideResearchPayload, value), prior, boundary, offered_evidence_ids=ids)

        final_packet = {**with_sources(packet, referenced_evidence(notes, boundary)),
                        "provisional_research": notes.model_dump(mode="json"),
                        "independent_boundary": boundary.model_dump(mode="json")}
        phase = _research_phase(run, page, name, research_role, RECONCILE_INSTRUCTION, final_packet,
            terminal="submit_reconciled_research", max_turns=max(1, min(3, capacity(research_role, name) - reserved_research_turns)),
            source_tools=False, semantic_validator=validate_reconciled, terminal_invalid_limit=3)
        remember(phase)
        notes = cast(GuideResearchPayload, phase.payload)
        reconciled = True
    documents = _documents(run.library, offered)
    blockers = _basis_blockers(notes, boundary, reconciled=reconciled, offered_evidence_ids=offered)
    return GuideBasis(metadata, notes.brief, boundary, inventory(notes, offered), notes, frozenset(offered),
        frozenset(documents), with_sources({}, referenced_evidence(notes, boundary)), tuple(paths), tuple(blockers), reconciled)
