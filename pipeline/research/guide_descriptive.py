"""Source-led descriptive observations for the independent caption writer.

This is two bounded uses of the existing research/boundary phases, not another
research framework. The first role discovers descriptive meanings from original
passages; the second approves or rejects those exact meanings. Neither receives
an outline, researched accounts, selected cards, manuscript or previous caption.
The returned provenance records actual deliveries, never a cache-as-reading claim.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any, Literal

from pydantic import Field

from pipeline.contracts.guide_v2 import ID, SHA256
from pipeline.research.guide_authoring import WriterGap
from pipeline.research.guide_caption import (
    CAPTION_FIELD,
    CaptionAssignment,
    CaptionObservation,
    build_caption_assignment,
)
from pipeline.research.guide_delivery import (
    merge_original_records,
    original_delivery_receipt,
    packet_original_records,
    phase_original_records,
    validate_original_records,
)
from pipeline.research.guide_prompts import CAPTION_BASE_POLICY
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.models import EditorialModel, Text, validate_evidence_references
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import digest

DESCRIPTIVE_POLICY = "guide_caption_observations.v1"
DESCRIBE_INSTRUCTION = """Research descriptive observations for this place's
At a Glance writer. You are not drafting the caption. Read the supplied primary
originals and use focused original-source tools if essential descriptive proof is
missing. Follow relevant source context and scope; avoid a regional research
campaign. Your selection must let the writer convey what this place is like to
experience to someone who has never been here. Decide what gives the place its
overall character, then choose representative descriptive meanings that support
that impression. A collection of true local examples, named sites, faction
positions or current assignments can still be an inadequate descriptive basis.
Do not substitute a tour of interesting sites or a news briefing for this task.
If the available observations only describe individual sites or immediate
affairs, use the existing tools to read coherent regional or interior descriptive
passages and investigate the missing broader perspective. Several independently
supported observations may together establish the character; no single universal
description or special kind of feature is required. Keep local examples local
unless the originals justify their representativeness. Do not make the whole
region resemble one site or invent a unifying mood to bridge missing evidence.
The checked local opening is a truth and time guard, not a list of current
conditions, factions or events that the description must mention. For an
interior, convey the character of the place rather than an entrance directory
or a sequence of room labels; supported changes along its extent may contribute.
Choose flexible, source-backed observations about what the place is
like, including its surroundings, life, activity or overall character when those
matter. No category, mood, distinctive feature or event count is required. An
observation explains a useful descriptive meaning and its precise spatial and
temporal limits, rather than prescribing an adjective or finished sentence.
Sources may support an impression without using its exact adjective, but concrete
sensory claims need proof at the asserted place and time. Outside conditions do
not establish conditions throughout an interior. An activation/quest-progress
condition does not establish fictional perception or magic. Respect the checked
opening, original qualifications and protected facts. Do not infer present
conditions from a later outcome. Do not convert the boundary into a history
inventory. Do not select from prior captions, public History accounts or a pilot
answer list: none is provided. Cite only original evidence actually delivered to
this role. Report essential missing descriptive evidence as a focused material
writer_gap at /at_a_glance/text for the existing research owner, rather than
inventing observations. An empty observations list is valid when a gap prevents
any supported description. Return observations and gaps, no caption prose.
"""
ASSESS_DESCRIPTIVE_INSTRUCTION = """Independently assess each exact proposed
descriptive observation against its original passages and the checked opening.
Approve or reject each supplied key once; do not rewrite observations or add
facts. Verify original support, actual subject/spatial/temporal applicability and
necessary qualification, including any source framing, version or speaker. A
plausible mood is not proof of concrete sights, sounds or supernatural effects.
Do not turn game availability into fictional perception. Reject unsupported
interior extrapolation or later facts. A supported interpretive impression need
not repeat a source adjective. Judge these particular originals, without a fixed
taxonomy of acceptable moods or required descriptive features. Give original-
backed reasons for rejections. Identify essential descriptive gaps for the source
owner at /at_a_glance/text; never fill them by rewriting a proposed observation.
Also assess the proposed set as a basis for its actual purpose. Could it support
a coherent impression of what the place is like to experience, or does it merely
offer accurate site descriptions, current affairs or a list of notable features?
Approving every individual fact does not establish that the selection is useful.
When the set cannot support the intended overall impression, report a material
writer_gap at /at_a_glance/text explaining what descriptive perspective is missing,
even if every observation is individually true. Cumulative representative
evidence is valid; do not require one all-encompassing passage or generalize a
local circumstance beyond its original scope. Do not reject a basis merely for
lacking a preferred adjective, mood, sensory category or number of observations.
Return the exact proposal_sha256 and frame_sha256 supplied by the host. Only
approved meanings may reach the caption assignment. This check does not approve
a caption or a whole guide.
"""


class CaptionObservationProposal(EditorialModel):
    observations: list[CaptionObservation]
    writer_gaps: list[WriterGap]


class CaptionObservationDecision(EditorialModel):
    observation_key: ID
    decision: Literal["approve", "reject"]
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class CaptionObservationAssessment(EditorialModel):
    proposal_sha256: SHA256
    frame_sha256: SHA256
    decisions: list[CaptionObservationDecision]
    writer_gaps: list[WriterGap]


class DescriptivePhaseOrigin(EditorialModel):
    role: Literal["source", "independent_check"]
    operation_id: Text
    artifact_path: Text
    phase_input_sha256: SHA256
    output_sha256: SHA256
    original_delivery: dict[str, Any]


class PreparedCaptionObservations(EditorialModel):
    schema_version: Literal["prepared_caption_observations.v1"] = "prepared_caption_observations.v1"
    page_id: Text
    frame_sha256: SHA256
    proposal: CaptionObservationProposal
    assessment: CaptionObservationAssessment
    origins: list[DescriptivePhaseOrigin]
    accepted_observation_keys: list[ID]
    writer_gaps: list[WriterGap]
    assignment: CaptionAssignment | None


def _gap_fields(gaps: list[WriterGap]) -> None:
    if any(gap.field_path != CAPTION_FIELD for gap in gaps):
        raise ValueError("Descriptive research gaps belong only to the caption field")
    if len({gap.key for gap in gaps}) != len(gaps):
        raise ValueError("Duplicate descriptive research gap")


def validate_observation_proposal(proposal: CaptionObservationProposal, *, offered_evidence_ids: set[str]) -> None:
    proposal = CaptionObservationProposal.model_validate(proposal.model_dump(mode="json"))
    if len({row.key for row in proposal.observations}) != len(proposal.observations):
        raise ValueError("Duplicate descriptive observation")
    _gap_fields(proposal.writer_gaps)
    validate_evidence_references(proposal, offered_evidence_ids)
    if not proposal.observations and not any(gap.material for gap in proposal.writer_gaps):
        raise ValueError("Missing descriptive observations require a material source-owner gap")


def validate_observation_assessment(assessment: CaptionObservationAssessment, *, proposal: CaptionObservationProposal,
        frame_sha256: str, offered_evidence_ids: set[str]) -> None:
    assessment = CaptionObservationAssessment.model_validate(assessment.model_dump(mode="json"))
    if (assessment.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or assessment.frame_sha256 != frame_sha256):
        raise ValueError("Descriptive check binds another proposal or checked frame")
    keys = [row.observation_key for row in assessment.decisions]
    if len(keys) != len(set(keys)) or set(keys) != {row.key for row in proposal.observations}:
        raise ValueError("Descriptive check must decide each exact observation once")
    _gap_fields(assessment.writer_gaps)
    validate_evidence_references(assessment, offered_evidence_ids)


def _frame(basis: GuideBasis) -> dict[str, Any]:
    if (not basis.reconciled or basis.brief.depiction.status != "supported"
            or basis.boundary.disposition != "pass"
            or basis.brief.depiction.local_situation != basis.boundary.entry_situation):
        raise ValueError("Descriptive research requires the reconciled independent opening")
    return {"policy_version": DESCRIPTIVE_POLICY,
        "generation_policy": {"profile": "caption", "sha256": digest(CAPTION_BASE_POLICY)},
        "subject": asdict(basis.metadata),
        "checked_opening": basis.brief.depiction.model_dump(mode="json"),
        "checked_boundary_sha256": digest(basis.boundary.model_dump(mode="json")),
        "entry_situation": basis.boundary.entry_situation,
        "entry_basis_evidence_ids": list(basis.boundary.entry_basis_evidence_ids),
        "constraints": [row.model_dump(mode="json") for row in [*basis.brief.constraints, *basis.boundary.constraints]]}


def _source_packet(run: Any, basis: GuideBasis, accepted_originals: Mapping[str, dict[str, Any]],
        frame: dict[str, Any]) -> dict[str, Any]:
    originals = merge_original_records(accepted_originals)
    validate_original_records(run.library, originals)
    required = referenced_evidence(frame)
    if required - originals.keys():
        raise ValueError("Descriptive opening/constraint proof was not delivered to the accepted source owner")
    documents = run.library.documents
    primary_docs = {doc for doc, row in documents.items()
        if row.get("page_id") == basis.metadata.id and row.get("source_role") == "primary"}
    available = required | {eid for eid, row in originals.items() if row["document_id"] in primary_docs}
    max_chars = int(getattr(run.config, "editorial_input_target", 40000))
    # One bounded coherent starting passage per primary document. Choosing by
    # source coordinates avoids hand-selected descriptive cues or mood labels.
    orientation = []
    remaining = min(6000, max_chars // 4)
    for document_id in sorted(primary_docs):
        rows = sorted(((eid, originals[eid]) for eid in available - required
            if originals[eid]["document_id"] == document_id), key=lambda item: (
                item[1].get("block_index") is None, item[1].get("block_index") or 0,
                item[1].get("start", 0), item[0]))
        if rows and len(rows[0][1]["text"]) <= remaining:
            orientation.append(rows[0][0])
            remaining -= len(rows[0][1]["text"])
    sources = select_guide_sources(run.library, offered_evidence_ids=available,
        required_evidence_ids=required, orientation_evidence_ids=orientation, max_chars=max_chars)
    # Selection may add only exact already-delivered nearby passages. It cannot
    # authorize another read merely because a passage is in the library cache.
    selected = packet_original_records(sources)
    merge_original_records(selected, {eid: originals[eid] for eid in selected})
    return {**frame, "frame_sha256": digest(frame), **sources,
        "primary_documents": [{key: documents[doc][key] for key in ("document_id", "name", "url", "source_role")
            if key in documents[doc]} for doc in sorted(primary_docs)]}


def _origin(phase: Any, *, role: Literal["source", "independent_check"], packet: dict[str, Any],
        originals: Mapping[str, dict[str, Any]]) -> DescriptivePhaseOrigin:
    if not phase.artifact_path:
        raise ValueError("Descriptive research needs its actual accepted phase artifact")
    history = getattr(phase, "delivered_history", None) or phase.history
    if not history or history[0].get("role") != "user":
        raise ValueError("Descriptive provenance needs its actual delivered input packet")
    actual_packet = history[0]["content"]
    actual_packet = json.loads(actual_packet) if isinstance(actual_packet, str) else actual_packet
    # The source-enabled runner adds durable discovery handles. Preserve them in
    # the real input hash, without confusing them with original-source delivery.
    if {key: value for key, value in actual_packet.items() if key != "source_discovery_leads"} != packet:
        raise ValueError("Descriptive actual input differs from its host assignment")
    return DescriptivePhaseOrigin(role=role, operation_id=phase.operation_id, artifact_path=phase.artifact_path,
        phase_input_sha256=digest({"packet": actual_packet, "prior_history": None, "authorized_registry_corrections": None}),
        output_sha256=digest(phase.payload.model_dump(mode="json")), original_delivery=original_delivery_receipt(originals))


def research_caption_observations(run: Any, basis: GuideBasis, *,
        accepted_originals: Mapping[str, dict[str, Any]], max_turns: int,
        phase_prefix: str = "guide-caption-observations",
        correction_request: Mapping[str, Any] | None = None,
        correction_originals: Mapping[str, dict[str, Any]] | None = None) -> PreparedCaptionObservations:
    """Use existing source/boundary accounting; no independent provider or cache fallback.

    The caller authenticates basis/accepted_originals. `_Run.phase` authenticates
    current or replayed phase delivery. Source acquisition, if needed, is confined
    to the first role's existing source tools and shared finite allowance.
    """
    if type(max_turns) is not int or max_turns < 1:
        raise ValueError("Descriptive research needs a positive bounded phase allowance")
    frame = _frame(basis)
    frame_sha256 = digest(frame)
    source_packet = _source_packet(run, basis, accepted_originals, frame)
    if correction_request is not None or correction_originals is not None:
        if correction_request is None or correction_request.get("field_path") != CAPTION_FIELD:
            raise ValueError("Descriptive correction must target only the caption")
        additions = merge_original_records(correction_originals or {})
        accepted = merge_original_records(accepted_originals)
        validate_original_records(run.library, additions)
        if additions.keys() - accepted.keys() or any(accepted[key] != row for key, row in additions.items()):
            raise ValueError("Caption correction proof was not delivered to the accepted source return")
        required_correction = referenced_evidence(correction_request) | set(additions)
        if required_correction - accepted.keys():
            raise ValueError("Caption correction request cites undelivered original proof")
        source_packet.update(select_guide_sources(run.library, offered_evidence_ids=set(accepted),
            required_evidence_ids=set(packet_original_records(source_packet)) | required_correction,
            max_chars=int(getattr(run.config, "editorial_input_target", 40000))))
        source_packet["correction_request"] = dict(correction_request)
    source_phase = run.phase(basis.metadata.id, phase_prefix, basis.metadata.id + "-research",
        CaptionObservationProposal, DESCRIBE_INSTRUCTION, source_packet,
        terminal="submit_caption_observations", max_turns=max_turns, source_tools=True, policy_profile="caption",
        semantic_validator=lambda value, ids: validate_observation_proposal(value, offered_evidence_ids=ids))
    proposal = CaptionObservationProposal.model_validate(source_phase.payload.model_dump(mode="json"))
    source_originals = phase_original_records(source_phase)
    validate_original_records(run.library, source_originals)
    merge_original_records(source_originals, packet_original_records(source_packet))
    if packet_original_records(source_packet).keys() - source_originals.keys():
        raise ValueError("Descriptive source role did not receive its actual initial originals")
    validate_observation_proposal(proposal, offered_evidence_ids=set(source_originals))
    required = referenced_evidence(frame, proposal, correction_request or {}) | set(correction_originals or {})
    if required - source_originals.keys():
        raise ValueError("Descriptive proposal cites originals absent from its actual delivery")
    check_sources = select_guide_sources(run.library, offered_evidence_ids=required,
        required_evidence_ids=required, max_chars=int(getattr(run.config, "editorial_input_target", 40000)))
    check_packet = {**frame, "frame_sha256": frame_sha256,
        "proposal": proposal.model_dump(mode="json"), "proposal_sha256": digest(proposal.model_dump(mode="json")),
        **check_sources}
    if correction_request is not None:
        check_packet["correction_request"] = dict(correction_request)
    check_phase = run.phase(basis.metadata.id, phase_prefix + "-check", basis.metadata.id + "-boundary",
        CaptionObservationAssessment, ASSESS_DESCRIPTIVE_INSTRUCTION, check_packet,
        terminal="submit_caption_observation_check", max_turns=max_turns, source_tools=False, policy_profile="caption",
        semantic_validator=lambda value, ids: validate_observation_assessment(value, proposal=proposal,
            frame_sha256=frame_sha256, offered_evidence_ids=ids))
    assessment = CaptionObservationAssessment.model_validate(check_phase.payload.model_dump(mode="json"))
    check_originals = phase_original_records(check_phase)
    validate_original_records(run.library, check_originals)
    if original_delivery_receipt(check_originals) != original_delivery_receipt(packet_original_records(check_packet)):
        raise ValueError("Descriptive independent role did not receive its exact necessary originals")
    validate_observation_assessment(assessment, proposal=proposal, frame_sha256=frame_sha256,
        offered_evidence_ids=set(check_originals))
    accepted_keys = {row.observation_key for row in assessment.decisions if row.decision == "approve"}
    observations = [row for row in proposal.observations if row.key in accepted_keys]
    gaps = [row.model_copy(deep=True) for row in proposal.writer_gaps]
    existing_gaps = {row.key: row for row in gaps}
    for gap in assessment.writer_gaps:
        if gap.key in existing_gaps and existing_gaps[gap.key] != gap:
            raise ValueError("Independent descriptive check cannot rewrite the source owner's existing gap")
        if gap.key not in existing_gaps:
            gaps.append(gap.model_copy(deep=True))
    if not observations and not any(gap.material for gap in gaps):
        gaps.append(WriterGap(key="caption-descriptive-source", field_path=CAPTION_FIELD,
            explanation="No descriptive observation was independently eligible; return the focused gap to the source owner.",
            material=True, evidence_ids=sorted(referenced_evidence(assessment))))
    union = merge_original_records(accepted_originals, source_originals, check_originals)
    assignment = None
    if observations and not any(gap.material for gap in gaps):
        assignment = build_caption_assignment(page_id=basis.metadata.id, page_kind=basis.metadata.kind,
            page_name=basis.metadata.name, depiction_key=basis.inventory.depiction_key,
            checked_opening=basis.brief.depiction, boundary=basis.boundary, observations=observations,
            accepted_originals=union, library=run.library, additional_constraints=basis.brief.constraints)
    return PreparedCaptionObservations(page_id=basis.metadata.id, frame_sha256=frame_sha256,
        proposal=proposal, assessment=assessment, accepted_observation_keys=sorted(accepted_keys),
        origins=[_origin(source_phase, role="source", packet=source_packet, originals=source_originals),
            _origin(check_phase, role="independent_check", packet=check_packet, originals=check_originals)],
        writer_gaps=gaps, assignment=assignment)
